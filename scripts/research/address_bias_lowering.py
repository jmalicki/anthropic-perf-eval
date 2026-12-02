"""Lower a framed, linear kernel from frozen logical coordinates onto header8."""

from bisect import bisect_right
from collections import Counter, defaultdict
from copy import deepcopy
from dataclasses import dataclass
import heapq
from itertools import count

from scripts.inspect_schedule import slot_effects
from scripts.research.frozen_frame_envelope import analyze, scratch_liveness, singleton, words as span
from upstream.tests import frozen_problem as f

WIDTH = f.VLEN
WORDS = range(f.SCRATCH_SIZE)
ZERO, ONE = 0, 1437
CAPACITY = f.SLOT_LIMITS


def footprint(engine, slot):
    writes, reads = slot_effects(engine, slot)
    return tuple(
        {word for base, width in intervals for word in range(base, base + width)} for intervals in (reads, writes)
    )


@dataclass
class Operand:
    pos: int
    width: int
    defs: tuple
    bias: int = 0


@dataclass
class Instruction:
    tick: int
    engine: str
    slot: list
    operands: tuple
    writes: tuple
    bias: int = 0


def addresses(slot, engine):
    op = slot[0]
    if engine == "load" and op != "const":
        if op == "load_offset":
            raise ValueError("load_offset needs distinct destination/address lane lowering")
        return 2
    if engine == "store":
        return 1
    return None


def inputs(engine, slot):
    op = slot[0]
    if engine == "alu":
        return ((2, 1), (3, 1))
    if engine == "valu":
        if op == "vbroadcast":
            return ((2, 1),)
        return tuple((p, WIDTH) for p in range(2, len(slot)))
    if engine == "load":
        return () if op == "const" else ((2, 1),)
    if engine == "store":
        return ((1, 1), (2, WIDTH if op == "vstore" else 1))
    if engine == "flow":
        if op == "add_imm":
            return ((2, 1),)
        width = WIDTH if op == "vselect" else 1
        if op in {"select", "vselect"}:
            return tuple((p, width) for p in (2, 3, 4))
    raise ValueError((engine, slot))


def new_slot(bundle, engine, slot):
    slots = bundle.setdefault(engine, [])
    if len(slots) >= CAPACITY[engine]:
        raise ValueError(("full engine", engine, slot))
    slots.append(slot)


def split_uses(tape, skip, native_addresses=frozenset()):
    # Version IDs are (defining bundle, physical scratch word).
    entry = {word: (-1, word) for word in WORDS}
    definitions, usage = entry.copy(), defaultdict(list)
    instructions, producers = [], {}
    for tick, bundle in enumerate(tape):
        commit = {}
        for engine, slots in bundle.items():
            for index, slot in enumerate(slots):
                specs = inputs(engine, slot)
                reads, writes = footprint(engine, slot)
                assert reads == {slot[p] + i for p, width in specs for i in range(width)}
                address = addresses(slot, engine)
                if (tick, engine, index) in native_addresses or (engine == "load" and (tick, index) in skip):
                    address = None
                operands = []
                for position, width in specs:
                    bias = int(position == address)
                    reaching = tuple(definitions[slot[position] + j] for j in range(width))
                    operand = Operand(position, width, reaching, bias)
                    operands.append(operand)
                    for version in reaching:
                        usage[version].append(operand)
                written = tuple((tick, word) for word in sorted(writes))
                instr = Instruction(tick, engine, slot, tuple(operands), written)
                instructions.append(instr)
                for version in written:
                    _, word = version
                    # Different engine writes to the same word would make the
                    # reaching definitions sensitive to simulator iteration order.
                    assert word not in commit, (tick, word, instr)
                    commit[word] = version
                    producers[version] = instr
        definitions.update(commit)
    return instructions, usage, producers


def fold_bias(instructions, usage, producers, blocked):
    folded = Counter()
    for instr in reversed(instructions):
        uses = [user.bias for version in instr.writes for user in usage[version]]
        if not uses or set(uses) != {1}:
            continue
        op = instr.slot[0]
        if (instr.tick, instr.engine, instr.slot[1]) in blocked:
            continue
        if op in {"const", "add_imm"}:
            instr.slot[-1] += 1
        else:
            options = {
                "+": ((0,), (1,)),
                "-": ((0,),),
                "multiply_add": ((2,),),
                "select": ((1, 2),),
                "vselect": ((1, 2),),
                "vbroadcast": ((0,),),
            }.get(op)
            if options is None:
                continue

            # Prefer versions with no existing unshifted consumers and whose
            # producer can cheaply materialize the shifted word.
            def price(indices):
                selected = [instr.operands[i] for i in indices]
                cost = 0
                for operand in selected:
                    for version in operand.defs:
                        others = [other for other in usage[version] if all(other is not item for item in selected)]
                        producer = producers.get(version)
                        cost += 4 * any(other.bias == 0 for other in others)
                        cost += producer is None or producer.slot[0] not in {"const", "add_imm", "vbroadcast"}
                return cost

            for index in min(options, key=price):
                instr.operands[index].bias = 1
        instr.bias = 1
        folded[instr.engine, op] += 1
    return folded


def readback_lanes(tape):
    """Mark only lanes that can reach a load address, store address or store data."""
    instructions, _, producers = split_uses(tape, set())
    needed = defaultdict(set)
    live = set()
    for instr in reversed(instructions):
        if instr.engine in {"load", "store"}:
            lane_reads = [range(op.width) for op in instr.operands]
        else:
            lanes = [lane for lane, version in enumerate(instr.writes) if version in live]
            lane_reads = [([0] if lanes else []) if op.width == 1 else lanes for op in instr.operands]
        for operand, lanes in zip(instr.operands, lane_reads, strict=True):
            needed[id(operand)].update(lanes)
            live.update(operand.defs[lane] for lane in lanes)
    return instructions, producers, needed, live


def lane_shift(tape):
    """Retarget observed lanes to the next lane of a load with an unused tail."""
    writes, _ = scratch_liveness(tape)
    instructions, producers, needed, live = readback_lanes(tape)
    uses = defaultdict(list)
    writes_at = defaultdict(list)
    for tick, row in enumerate(writes):
        for word in row:
            writes_at[word].append(tick)
    for user in instructions:
        for operand in user.operands:
            reached = {
                id(producers[operand.defs[lane]]) for lane in needed[id(operand)] if operand.defs[lane] in producers
            }
            for producer in reached:
                uses[producer].append((user, operand))
    changed = set()
    for instr in instructions:
        if instr.engine != "load" or instr.slot[0] != "vload":
            continue
        tick, slot, produced = instr.tick, instr.slot, set(instr.writes)
        if instr.writes[-1] in live:
            continue
        consumers = uses[id(instr)]
        for user, operand in consumers:
            meaningful = [operand.defs[lane] for lane in needed[id(operand)]]
            if not set(meaningful) <= produced or user.slot[operand.pos] + operand.width >= len(WORDS):
                break
            for _, word in meaningful:
                later = writes_at[word + 1]
                first = bisect_right(later, tick)
                if first < len(later) and later[first] < user.tick:
                    break
            else:
                continue
            break
        else:
            changed.add((tick, next(i for i, s in enumerate(tape[tick]["load"]) if s is slot)))
            for user, operand in consumers:
                user.slot[operand.pos] += 1
    return changed


def slide_destination(tape, rebound):
    """Keep the original operands when the scratch word before a load is dead."""
    writes, live = scratch_liveness(tape)
    shifted = set()
    for tick, bundle in enumerate(tape):
        occupied = set(writes[tick])
        for index, slot in enumerate(bundle.get("load", ())):
            if slot[0] != "vload" or (tick, index) in rebound:
                continue
            dest = slot[1]
            following = live[tick + 1]
            if dest and dest - 1 not in following | occupied and dest + WIDTH - 1 not in following:
                slot[1] -= 1
                shifted.add((tick, index))
                occupied.add(dest - 1)
    return shifted


def shadow_requests(instructions, producers, ones):
    """Group identical versions translated for several memory consumers."""
    requests = defaultdict(list)
    for instr in instructions:
        for operand in instr.operands:
            ready = [producers[v].bias if v in producers else 0 for v in operand.defs]
            if all(bias == operand.bias for bias in ready):
                continue
            if operand.width == 1 and operand.bias == 1 and operand.defs[0] == (-1, ZERO):
                instr.slot[operand.pos] = ONE
                continue
            if (
                ones is not None
                and operand.bias == 1
                and all(tick == -1 and word < WIDTH for tick, word in operand.defs)
            ):
                instr.slot[operand.pos] = ONE if operand.width == 1 else ones
                continue
            shifts = tuple(operand.bias - bias for bias in ready)
            assert set(shifts) <= {0, 1}, (instr, operand, shifts)
            requests[operand.defs, shifts].append((instr, operand))
    return requests


class NoShadowSpace(Exception):
    pass


def place_shadows(tape, requests, ones, inserted, reserved, calendar):
    """Allocate shadow words and coissue in latency-safe ALU or FLOW slots."""
    writes, live = calendar
    placement = Counter()
    constants = {ZERO, ONE} | (span(ones) if ones is not None else set())
    items = []
    serial = count()

    def queue(versions, shifts, uses):
        heapq.heappush(items, (uses[0][0].tick, -len(versions), next(serial), versions, shifts, uses))

    for (versions, shifts), uses in requests.items():
        queue(versions, shifts, sorted(uses, key=lambda pair: pair[0].tick))

    def locate(width, issue, last, before=False):
        # At issue the old source may still be read, then the new destination
        # must remain isolated through every consuming bundle.
        conflict = constants | set.union(
            set(),
            *writes[issue : last + 1],
            *live[issue + (0 if before else 1) : last + 1],
            *reserved[issue : last + 1],
        )
        for base in WORDS:
            if base + width > len(WORDS):
                break
            if not span(base, width) & conflict:
                return base
        return None

    def coissue(first, last, ready, width, vectorable):
        for issue in range(first - 1, ready - 1, -1):
            options = [("alu", width)] + ([("flow", 1)] if width == 1 else [])
            if vectorable:
                options.insert(0, ("valu", 1))
            for engine, slots in options:
                if len(tape[issue].get(engine, ())) + slots > CAPACITY[engine]:
                    continue
                dest = locate(width, issue, last)
                if dest is not None:
                    return issue, dest, tape[issue], engine
        return None

    while items:
        first, _, _, versions, shifts, uses = heapq.heappop(items)
        ready = max(tick for tick, _ in versions) + 1
        last, width = uses[-1][0].tick, len(versions)
        vectorable = ones is not None and width == WIDTH and set(shifts) == {1}
        chosen = coissue(first, last, ready, width, vectorable)
        if chosen is None and last > first and locate(width, first, last, before=True) is None:
            cutoff = next(i for i, (use, _) in enumerate(uses) if use.tick > first)
            queue(versions, shifts, uses[cutoff:])
            uses = uses[:cutoff]
            last = first
            chosen = coissue(first, last, ready, width, vectorable)
            placement["split_lifetimes"] += 1
        if chosen is None:
            assert ready <= first
            # A bundle placed before the consumer observes all reaching defs.
            dest = locate(width, first, last, before=True)
            if dest is None:
                raise NoShadowSpace({(u.tick, u.engine, u.slot[1]) for u, _ in uses})
            groups = inserted[first].setdefault("extra", [])
            engine, cost = ("valu", 1) if vectorable else ("alu", width)
            if not groups or len(groups[-1].get(engine, ())) + cost > CAPACITY[engine]:
                groups.append({})
            chosen = first, dest, groups[-1], engine
            placement["inserted_ops"] += cost
        else:
            placement["coissued_ops"] += 1 if chosen[3] != "alu" else width
        issue, dest, bundle, engine = chosen
        if engine == "valu":
            new_slot(bundle, engine, ["+", dest, versions[0][1], ones])
            assert all(word == versions[0][1] + lane for lane, (_, word) in enumerate(versions))
            placement["vector_shadows"] += 1
        else:
            for relative, ((_, source), bias) in enumerate(zip(versions, shifts, strict=True)):
                if engine == "alu":
                    new_slot(bundle, engine, ["+", dest + relative, source, ONE if bias else ZERO])
                else:
                    new_slot(bundle, engine, ["add_imm", dest + relative, source, bias])
        for tick in range(issue, last + 1):
            reserved[tick].update(span(dest, width))
        for use, operand in uses:
            use.slot[operand.pos] = dest
    return placement


def find_address_carriers(tape, moved, image, initial_scratch):
    """Find unchanged reaching versions proved equal to a singleton address plus one."""
    sites = defaultdict(list)
    for tick, bundle in enumerate(tape):
        for engine in ("load", "store"):
            for index, slot in enumerate(bundle.get(engine, ())):
                field = addresses(slot, engine)
                if field is not None and not (engine == "load" and (tick, index) in moved):
                    sites[tick].append((engine, index, field, slot[field]))

    candidates = {}

    def observe(tick, state):
        needs = []
        for engine, index, field, word in sites[tick]:
            value = state[word]
            if value is not None and len(value) == 1:
                needs.append((engine, index, field, singleton(next(iter(value)) + 1)))
        if not needs:
            return
        pool = defaultdict(list)
        for word, value in enumerate(state):
            if value is not None and len(value) == 1:
                pool[value].append(word)
        for engine, index, field, target in needs:
            if pool[target]:
                candidates[tick, engine, index] = (field, pool[target])

    analyze(tape, image, scratch_entry=initial_scratch, observe_scratch=observe, prior_lane_loads=frozenset(moved))

    _, usage, producers = split_uses(tape, moved)
    writes, _ = scratch_liveness(tape)
    current = {}
    selected = {}
    for tick, bundle in enumerate(tape):
        for engine, slots in bundle.items():
            for index, _ in enumerate(slots):
                site = tick, engine, index
                if site not in candidates:
                    continue
                field, options = candidates[site]

                def cost(word):
                    version = current.get(word, (-1, word))
                    maker = producers.get(version)
                    can_fold = maker is not None and maker.slot[0] in {
                        "const",
                        "+",
                        "-",
                        "add_imm",
                        "multiply_add",
                        "vselect",
                        "vbroadcast",
                    }
                    ordinary_use = any(operand.bias == 0 for operand in usage[version])
                    return can_fold, not ordinary_use, -len(usage[version]), word

                selected[site] = field, min(options, key=cost)
        current.update((word, (tick, word)) for word in writes[tick])
    return selected


def lower(tape, ones, image, initial_scratch):
    tape = deepcopy(tape)
    moves = lane_shift(tape)
    moves |= slide_destination(tape, moves)
    carriers = find_address_carriers(tape, moves, image, initial_scratch)
    for (tick, engine, slot), (field, word) in carriers.items():
        tape[tick][engine][slot][field] = word
    blocked = set()
    while True:
        try:
            return lower_with_blocklist(tape, blocked, ones, moves, carriers)
        except NoShadowSpace as exc:
            (newly_blocked,) = exc.args
            if newly_blocked <= blocked:
                raise
            blocked.update(newly_blocked)


def lower_with_blocklist(tape, blocked, ones, move, carriers):
    tape = deepcopy(tape)
    instructions, usage, producers = split_uses(tape, move, carriers)
    folded = fold_bias(instructions, usage, producers, blocked)
    from scripts.research import address_bias_packing as packing

    requests = shadow_requests(instructions, producers, ones)
    calendar = scratch_liveness(tape)
    vectors = {key: uses for key, uses in requests.items() if len(key[0]) > 1}
    scalars = {key: uses for key, uses in requests.items() if len(key[0]) == 1}
    inserted = defaultdict(dict)
    reserved = [set() for _ in tape]
    placement = place_shadows(tape, vectors, ones, inserted, reserved, calendar)
    selected, packing_stats = packing.select(tape, scalars, instructions, usage, producers, ones, calendar, reserved)
    packing.apply(tape, scalars, selected, ones, inserted, reserved)
    placement.update(place_shadows(tape, scalars, ones, inserted, reserved, calendar))
    result, source_pcs = [], []
    for tick, bundle in enumerate(tape):
        result.extend(inserted.get(tick, {}).get("extra", ()))
        source_pcs.append(len(result))
        result.append(bundle)
    assert all(len(slots) <= CAPACITY[e] for b in result for e, slots in b.items())
    return (
        result,
        source_pcs,
        {
            "folded": {f"{engine}/{opcode}": n for (engine, opcode), n in sorted(folded.items())},
            "blocked_folds": len(blocked),
            "lane_skips": len(move),
            "lane_sites": sorted(move),
            "existing_carriers": dict(Counter(e for _, e, _ in carriers)),
            "packing": packing_stats,
            "shadow_versions": len(requests),
            **placement,
            "added_body_bundles": len(result) - len(tape),
        },
    )


def adapt_entry(tape, source_events, ones=None):
    """Feed the frozen header view to the donor and the real view to its frame."""
    tape = deepcopy(tape)
    assert all(not write & {ZERO, ONE} for write in scratch_liveness(tape)[0])
    # The donor frame uses 1437 as an immutable zero. Move those uses to the
    # existing immutable zero so 1437 can supply the local address delta.
    for bundle in tape:
        for engine, slots in bundle.items():
            for slot in slots:
                for pos, width in inputs(engine, slot):
                    if slot[pos] == ONE and width == 1:
                        slot[pos] = ZERO
                    assert not slot[pos] <= ONE < slot[pos] + width
    first = tape[0]["load"][0]
    assert first[0] == "vload" and first[2] == ZERO
    header = first[1]
    seen = set()
    entry_reads = []
    for tick, event in enumerate(source_events):
        for slot_order, (bases, width) in enumerate(event.loads):
            if {b + i for b in bases for i in range(width)} & (span(0, 7) - seen):
                entry_reads.append((tick, slot_order, bases, width))
        seen.update(event.must_write)
    assert entry_reads == [(0, 0, {0}, WIDTH)]
    # Match the one operation carrying this entry snapshot to the frame's
    # spill cell. The donor's own consumers still see the synthetic header.
    write, live = scratch_liveness(tape)
    uses = [
        (tick, slot)
        for tick, bundle in enumerate(tape)
        for slot in bundle.get("store", ())
        if slot[0] == "vstore" and slot[2] == header and 0 < tick < 6
    ]
    ((spill_tick, spill),) = uses
    unavailable = set.union(live[0], *live[: spill_tick + 1], *write[: spill_tick + 1], {ZERO, ONE})
    backup = next(base for base in WORDS if base + WIDTH <= len(WORDS) and not span(base) & unavailable)
    rounds = next(word for word in WORDS if word not in unavailable | span(backup))
    spill[2] = backup
    tape[0]["load"].pop(0)
    new_slot(tape[0], "alu", ["+", header, rounds, ZERO])
    for lane in range(1, 7):
        new_slot(
            tape[0],
            "alu",
            ["-" if lane in (4, 5, 6) else "+", header + lane, backup + lane - 1, ONE if lane >= 4 else ZERO],
        )
    new_slot(tape[0], "alu", ["+", header + 7, backup + 7, ZERO])
    prefix = [{"load": [["const", ONE, 1], ["load", rounds, ZERO]]}, {"load": [["vload", backup, ONE]]}]
    if ones is not None:
        new_slot(prefix[1], "valu", ["vbroadcast", ones, ONE])
    return prefix, tape, {"backup_scratch": backup, "rounds_scratch": rounds, "spill_tick": spill_tick}
