"""Place one verified packed lookup against an existing scratch calendar."""

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import random

from packed_lookup import discover
from problem import SCRATCH_SIZE, SLOT_LIMITS
from scripts.inspect_schedule import slot_effects
from scripts.research.native_dispatch_pair import materialize_from_bits
from verification.scratch_lane_demand import load_demand
from verification.ssa_equivalence import Layout, recorded_shape

SSA_SHA = "84b67184f2f5983588e585be863c43c7d9969cec7283f91088943a5c341cf43b"
KERNEL_SHA = "d282b6b6b705427dfad2ebf1f29a06e04421fc46de2663552d84b884ebb41213"
WIDTH = 8


class PlacementError(ValueError):
    """This source or cut does not support the fixed-calendar substitution."""


def require(condition, explanation):
    if not condition:
        raise PlacementError(explanation)


def scalar_words(ranges):
    return {word for base, width in ranges for word in range(base, base + width)}


def signature(cycle, engine, slot):
    return cycle, engine, tuple(str(word) for word in slot)


@dataclass
class Placement:
    candidate: dict
    cut: int
    bases: dict
    keys: list
    release: list
    removed: set
    select: tuple
    predicate: int
    root_users: list
    child_users: list
    old_words: list
    scope: dict


class Physical:
    def __init__(self, source, tape):
        self.tape = tape
        self.ssa = {op["id"]: op for op in source["ssa_ops"]}
        self.defs = {int(op["dest"][1:].split("_")[0]): op for op in self.ssa.values() if op["dest"]}
        self.addr = source["vreg_to_addr"]
        refs = {}
        self.writes = defaultdict(list)
        self.users = defaultdict(list)
        self.effects = {}
        for cycle, bundle in enumerate(tape):
            pending = {}
            for engine, slots in bundle.items():
                for index, slot in enumerate(slots):
                    ref = cycle, engine, index
                    sig = signature(cycle, engine, slot)
                    require(sig not in refs, "ambiguous physical slot binding")
                    refs[sig] = ref
                    dest, src = map(scalar_words, slot_effects(engine, slot))
                    self.effects[ref] = dest, src
                    for addr in src:
                        self.users[addr, self.reaches(addr, cycle)].append(ref)
                    for addr in dest:
                        require(addr not in pending, "simultaneous scratch writers")
                        pending[addr] = ref
            for addr, ref in pending.items():
                self.writes[addr].append(ref)

        self.refs = {}
        represented = set()
        for op in source["ops"]:
            sig = signature(op["cycle"], op["engine"], op["slot"])
            require(sig in refs and sig not in represented, "physical op map differs from tape")
            represented.add(sig)
            self.refs[op["id"]] = refs[sig]
        require(len(represented) == len(refs), "physical op map does not cover tape")
        self.demand = load_demand(tape)

    def reaches(self, word, cut):
        return next((ref for ref in reversed(self.writes[word]) if ref[0] < cut), None)

    def slot(self, ref):
        cycle, engine, index = ref
        return self.tape[cycle][engine][index]

    def vector(self, op):
        vid = int(self.ssa[op]["dest"][1:].split("_")[0])
        return self.addr[f"VReg {{ id: {vid}, width: Vector }}"]

    def producer_ids(self, op):
        return [self.defs[src["VReg"]["id"]]["id"] for src in self.ssa[op]["srcs"] if "VReg" in src]

    def address_cover(self, op, keys):
        if op in keys or self.ssa[op]["opcode"] not in ("vselect", "multiply_add"):
            return set()
        parents = [self.address_cover(parent, keys) for parent in self.producer_ids(op)]
        return {op}.union(*parents)

    def key_versions(self, keys, cover):
        versions = []
        for op in keys:
            base = self.vector(op)
            users = [self.refs[node] for node in cover if op in self.producer_ids(node)]
            words = tuple(range(base, base + WIDTH))
            require(users and all(set(words) <= self.effects[ref][1] for ref in users), "missing physical key port")
            expected = tuple(self.reaches(word, users[0][0]) for word in words)
            require(all(expected), "undefined key lane")
            require(
                all(tuple(self.reaches(word, ref[0]) for word in words) == expected for ref in users),
                "physical key ports read different versions",
            )
            versions.append((base, expected))
        return versions

    def blocked(self, removed):
        """Each word's required physical write-to-last-read intervals, with old-value ordering."""
        busy = [0] * SCRATCH_SIZE
        for (word, writer), uses in self.users.items():
            latest = max((ref[0] for ref in uses if ref not in removed), default=None)
            if writer in removed or latest is None:
                continue
            born = 4 * writer[0] + 1 if writer else 0
            busy[word] |= (1 << (4 * latest + 1)) - (1 << born)
        for word, writers in self.writes.items():
            for ref in writers:
                if ref not in removed:
                    busy[word] |= 1 << (4 * ref[0] + 1)
        return busy


def first_fit(busy, requests, cut):
    start = 4 * cut - 1
    bases = {}
    free_words = {}
    for name, width, last in requests:
        end = start if last is None else 4 * last
        span = (1 << (end + 1)) - (1 << start)
        free_words[name] = sum(not bits & span for bits in busy)
        base = next(
            (base for base in range(SCRATCH_SIZE + 1 - width) if not any(b & span for b in busy[base : base + width])),
            None,
        )
        if base is None:
            return None
        for word in range(base, base + width):
            busy[word] |= span
        bases[name] = base
    return bases, free_words


def plans(physical, candidate, failures, reserved=None):
    f = physical
    require(candidate["key_to_row"] == list(reversed(range(WIDTH))), "non-reverse row encoding")
    require(candidate["known_abi_calendar_checked"], "source calendar unverified")
    table_writers = candidate["all_table_word_writers"]
    require(len(table_writers) == 24 and all(len(ops) == 1 for ops in table_writers), "table has other writers")
    table_ready = max(f.refs[writer[0]][0] for writer in table_writers) + 1
    loads = [f.refs[op] for op in candidate["source_vloads"]]
    require(all(f.demand[ref[0], f.slot(ref)[1]] == 7 for ref in loads), "unexpected physical load demand")
    keys = candidate["key_defs"]
    cover = f.address_cover(candidate["address_def"], set(keys))
    versions = f.key_versions(keys, cover)
    ports = candidate["consumer_ports"]
    selects = {f.refs[port["child_select"]] for port in ports}
    require(len(selects) == 2, "expected two child half-selects")
    select = min(selects)
    predicate = f.slot(select)[2]
    require(
        all(
            f.slot(ref)[2] == predicate
            and all(
                f.reaches(word, ref[0]) == f.reaches(word, select[0]) for word in range(predicate, predicate + WIDTH)
            )
            for ref in selects
        ),
        "child half-selects use different predicate versions",
    )
    roots = [f.refs[port["root_xor"]] for port in ports]
    children = [f.refs[port["child_xor"]] for port in ports]
    require(len({*roots, *children}) == 16, "scalar output XOR ports required")
    removed = set(loads) | selects
    address_slots = {f.refs[op] for op in cover}
    if all(set(f.users[word, ref]) <= removed | address_slots for ref in address_slots for word in f.effects[ref][0]):
        removed.update(address_slots)

    rebinding = []
    child_lanes = defaultdict(set)
    for port, load, root, child in zip(ports, loads, roots, children, strict=True):
        old_root = f.slot(load)[1] + 2
        old_select = f.refs[port["child_select"]]
        old_child = f.slot(old_select)[1] + port["selector_lane"]
        require(f.reaches(old_root, root[0]) == load, "root physical reaching version differs")
        require(f.reaches(old_child, child[0]) == old_select, "child physical reaching version differs")
        require(set(f.users[old_root, load]) <= {root} | removed, "unexpected root slot consumer")
        require(set(f.users[old_child, old_select]) <= {child} | removed, "unexpected child slot consumer")
        child_lanes[old_select].add(old_child)
        rebinding.append((old_root, old_child))

    # The unchanged footprint conservatively rejects any removed select's
    # output lane with an unaccounted physical read, even when dead.
    require(
        all(
            not (set(f.users[word, ref]) - removed) for ref in selects for word in f.effects[ref][0] - child_lanes[ref]
        ),
        "other parity of a child select has physical readers",
    )
    earliest = max(table_ready, 1 + max(ref[0] for _, writers in versions for ref in writers))
    latest = min(ref[0] for ref in [*roots, select])
    busy = f.blocked(removed)
    if reserved is not None:
        busy = [a | b for a, b in zip(busy, reserved, strict=True)]
    requests = scratch_requests(roots, children, select)
    if earliest > latest:
        failures["key release after output deadline"] += 1
        return
    key_cuts = 0
    found = False
    for cut in range(earliest, latest + 1):
        if any(f.reaches(base + lane, cut) != ref for base, writers in versions for lane, ref in enumerate(writers)):
            continue
        key_cuts += 1
        occupied = busy[:]
        for base, _ in versions:
            for word in range(base, base + WIDTH):
                occupied[word] |= 1 << (4 * cut - 1)
        assignment = first_fit(occupied, requests, cut)
        if assignment:
            found = True
            bases, free_words = assignment
            release = [[ref[0] for ref in writers] for _, writers in versions]
            yield Placement(
                candidate,
                cut,
                bases,
                [base for base, _ in versions],
                release,
                removed,
                select,
                predicate,
                roots,
                children,
                rebinding,
                free_words,
            )

    if not key_cuts:
        failures["at least one original key lane overwritten at every cut"] += 1
    elif not found:
        failures["first-fit dense scratch placement failed at all key-preserving cuts"] += 1


def scratch_requests(roots, children, select):
    return [
        ("table", 24, None),
        ("root", WIDTH, max(ref[0] for ref in roots)),
        ("left", WIDTH, max(ref[0] for ref in children)),
        ("right", WIDTH, select[0]),
        ("state", 20, None),
        ("broadcast", WIDTH, None),
        ("partial_key", WIDTH, None),
        ("key", WIDTH, None),
        ("scalars", 5, None),
    ]


def lower_offer(physical, p, entry_pc, *, retained_words=None):
    # Pay for the ABI Indices pointer and the two additional pack addresses.
    # Scratch[0] is a valid existing address only in the original preamble:
    # the inserted fragment instead loads its own numerical zero.
    zero, mask, two, pointer, offset = range(p.bases["scalars"], p.bases["scalars"] + 5)
    table = p.bases["table"]
    indices_offset = p.candidate["table_base_indices_relative"]
    setup = [
        {"load": [("const", zero, 0), ("const", pointer, 5)]},
        {"load": [("load", pointer, pointer)]},
        {"flow": [("add_imm", pointer, pointer, indices_offset)]},
        {"load": [("vload", table, pointer)], "flow": [("add_imm", offset, pointer, 8)]},
        {"load": [("vload", table + 8, offset)], "flow": [("add_imm", offset, pointer, 16)]},
        {"load": [("vload", table + 16, offset)]},
    ]
    if indices_offset == 0:
        del setup[2]
    if retained_words is not None:
        require(len(retained_words) == 24, "expected three stored payload vectors")
        setup = [{"load": [("const", zero, 0)]}]
    scratch = {0: zero, 9: mask, 10: two}

    def bind(logical, physical_base, width):
        for lane in range(width):
            scratch[logical + lane] = physical_base + lane

    for logical, name, width in (
        (1, "key", WIDTH),
        (32, "table", 24),
        (96, "state", 20),
        (160, "broadcast", WIDTH),
        (168, "partial_key", WIDTH),
    ):
        bind(logical, p.bases[name], width)
    if retained_words is not None:
        scratch.update({32 + i: word for i, word in enumerate(retained_words)})
    for lane, base in enumerate(p.keys):
        bind(128 + lane * WIDTH, base, WIDTH)
    for lane in range(WIDTH):
        for field, name in enumerate(("left", "right", "root")):
            bind(64 + 3 * lane + field, p.bases[name] + lane, 1)

    def rewrite_fragment(engine, slot):
        op, *values = slot
        if engine in ("alu", "valu") or op == "jump_indirect":
            values = [scratch[operand] for operand in values]
        elif engine == "load":
            values[0] = scratch[values[0]]
        return (op, *values)

    fragment = materialize_from_bits(entry_pc + len(setup), reverse_records=True)
    fragment = [
        {engine: [rewrite_fragment(engine, slot) for slot in slots] for engine, slots in bundle.items()}
        for bundle in fragment
    ]
    edits = {p.select: ("vselect", p.bases["left"], p.predicate, p.bases["left"], p.bases["right"])}
    for lane, (root, child) in enumerate(zip(p.root_users, p.child_users, strict=True)):
        for ref, old, new in (
            (root, p.old_words[lane][0], p.bases["root"] + lane),
            (child, p.old_words[lane][1], p.bases["left"] + lane),
        ):
            op, dest, a, b = physical.slot(ref)
            require(op == "^" and (a == old) != (b == old), "original XOR operand binding mismatch")
            edits[ref] = (op, dest, new if a == old else a, new if b == old else b)

    return setup + fragment, edits


def install(physical, offers, *, producer_edits=None):
    require(
        all(slot[0] in ("select", "vselect", "add_imm") for bundle in physical.tape for slot in bundle.get("flow", ())),
        "dispatch insertion requires a straight-line source",
    )
    edits = dict(producer_edits or {})
    removed = set()
    insertions = {}
    shift = 0
    for p, words in sorted(offers, key=lambda pair: pair[0].cut):
        require(p.cut not in insertions, "multiple dispatch regions at one cut")
        region, replacements = lower_offer(physical, p, p.cut + shift, retained_words=words)
        require(not (p.removed | replacements.keys()) & (removed | edits.keys()), "overlapping edits")
        removed.update(p.removed)
        edits.update(replacements)
        insertions[p.cut] = region
        shift += len(region)
    remapped = []
    for cycle, bundle in enumerate(physical.tape):
        remapped.extend(insertions.get(cycle, ()))
        mapped = {}
        for engine, slots in bundle.items():
            for index, slot in enumerate(slots):
                ref = cycle, engine, index
                if ref in edits or ref not in removed:
                    mapped.setdefault(engine, []).append(edits.get(ref, slot))
        remapped.append(mapped)
    require(all(len(slots) <= SLOT_LIMITS[engine] for b in remapped for engine, slots in b.items()), "issue overflow")
    return remapped


def compile_offer(physical, placement):
    return install(physical, [(placement, None)])


def replay(tape, changed, shape):
    import problem
    from upstream.tests import frozen_problem

    results = []
    rounds, batch, height = shape
    seeds = (0, 1, 67, 123, 9241)
    for abi in (problem, frozen_problem):
        for seed in seeds:
            rng = random.Random(seed)
            tree = abi.Tree(height, [rng.randrange(1 << 30) for _ in range((1 << (height + 1)) - 1)])
            case = abi.Input([0] * batch, [rng.randrange(1 << 30) for _ in range(batch)], rounds)
            image = abi.build_mem_image(tree, case)
            reference = list(image)
            for _ in abi.reference_kernel2(reference):
                pass
            baseline = abi.Machine(image, tape, abi.DebugInfo({}))
            baseline.enable_pause = False
            baseline.run()
            observed = Counter()

            class Measured(abi.Machine):
                def step(self, instr, core):
                    observed.update({engine: len(slots) for engine, slots in instr.items()})
                    return super().step(instr, core)

            trial = Measured(image, changed, abi.DebugInfo({}))
            trial.enable_pause = False
            trial.run()
            require(baseline.mem == trial.mem, f"full memory differs at {abi.__name__} seed {seed}")
            values = image[6]
            require(trial.mem[values : values + batch] == reference[values : values + batch], "wrong reference values")
            slab = image[5]
            require(trial.mem[:slab] == image[:slab], "changed protected prefix")
            require(trial.mem[values + batch :] == image[values + batch :], "changed protected tail")
            results.append(
                {
                    "abi": abi.__name__,
                    "seed": seed,
                    "baseline_cycles": baseline.cycle,
                    "trial_cycles": trial.cycle,
                    "trial_issues": dict(observed),
                }
            )
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("--output-tape", type=Path)
    args = parser.parse_args()
    source_bytes = args.source.read_bytes()
    kernel_bytes = args.kernel.read_bytes()
    require(sha256(source_bytes).hexdigest() == SSA_SHA, "unexpected native SSA digest")
    require(sha256(kernel_bytes).hexdigest() == KERNEL_SHA, "unexpected native kernel digest")
    source = json.loads(source_bytes)
    tape = json.loads(kernel_bytes)["instrs"]
    shape = recorded_shape(source)
    f = Physical(source, tape)
    by_abi = [discover(source, Layout.from_params(*shape, upstream=flag))["records"] for flag in (False, True)]
    require(by_abi[0] == by_abi[1], "ABI-dependent lookup descriptors")
    outcomes = Counter()
    offers = []
    naively_aliased = 0
    for candidate in by_abi[0]:
        original = [f.slot(f.refs[op])[1] for op in candidate["source_vloads"]]
        naively_aliased += len({base + lane for base in original for lane in range(3)}) < 24
        try:
            found = list(plans(f, candidate, outcomes))
        except PlacementError as exc:
            outcomes[str(exc)] += 1
            continue
        if found:
            outcomes["accepted group"] += 1
            offers.extend(found)
    require(offers, "no positive placement in archived source")
    offer = max(offers, key=lambda p: (len(p.removed), -p.cut))
    changed = compile_offer(f, offer)
    physical_bytes = json.dumps(changed, separators=(",", ":")).encode()
    replay_rows = replay(tape, changed, shape)
    if args.output_tape is not None:
        with args.output_tape.open("xb") as output:
            output.write(physical_bytes)
    baseline_issues = {
        engine: sum(len(bundle.get(engine, ())) for bundle in tape)
        for engine in sorted(SLOT_LIMITS)
        if any(engine in bundle for bundle in tape)
    }
    trial_issues = replay_rows[0]["trial_issues"]
    require(all(row["trial_issues"] == trial_issues for row in replay_rows), "unequal executed path charge")
    issue_floor = {
        kind: {engine: (amount + SLOT_LIMITS[engine] - 1) // SLOT_LIMITS[engine] for engine, amount in counts.items()}
        for kind, counts in (("baseline", baseline_issues), ("trial", trial_issues))
    }
    print(
        json.dumps(
            {
                "source_sha256": SSA_SHA,
                "kernel_sha256": KERNEL_SHA,
                "trial_instrs_sha256": sha256(physical_bytes).hexdigest(),
                "trial_program_bundles": len(changed),
                "annotation": offer.candidate["annotation"],
                "key_to_row": offer.candidate["key_to_row"],
                "table_base_indices_relative": offer.candidate["table_base_indices_relative"],
                "table_source_writers": offer.candidate["writer_ids"],
                "table_tree_origin_field_order": offer.candidate["tree_origin_field_order"],
                "placement_census": outcomes,
                "available_offers": len(offers),
                "aliased_original_outputs": naively_aliased,
                "cut": offer.cut,
                "key_bases": offer.keys,
                "key_issue_dates": offer.release,
                "scratch_bases": offer.bases,
                "free_words_before_each_allocation": offer.scope,
                "inserted_child_select_source_tick": offer.select[0],
                "root_xor_ticks": [ref[0] for ref in offer.root_users],
                "child_xor_ticks": [ref[0] for ref in offer.child_users],
                "removed_source_slots": sorted(offer.removed),
                "baseline_issues": baseline_issues,
                "fixed_issue_engine_floors": issue_floor,
                "replay": replay_rows,
            },
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
