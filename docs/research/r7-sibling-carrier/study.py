"""Price a paired-row D7 pointer carrier on the native stride-four layout."""

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
import gzip
from hashlib import sha256
import json
from pathlib import Path
import random

from problem import SCRATCH_SIZE, SLOT_LIMITS, VLEN
from scripts.inspect_schedule import slot_effects
from verification.scratch_lane_demand import load_demand


DUAL16_SHA = "8ba50f954b5e9a384568285de24574fad4601a3256cc09bc87e82b3fabd2aac4"
MASK = (1 << 32) - 1
DTIME = 0.4
STAGED_PACKS = 4
D5_OFFSETS = (320, 370)
MODES = ("address", "pair-vector", "pair-scalar")
PACK_MASK = 0xB55A4F09
SEEDS = (1, 67, 123, 9241)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def wire(tape):
    return json.dumps(tape, separators=(",", ":")).encode()


def source_sites(tape):
    """Find the source address port, original per-item reads and exact late observer."""
    users = defaultdict(list)
    active = {}
    slots = {}
    demand = load_demand(tape)
    for date, bundle in enumerate(tape):
        advance = {}
        for engine, group in bundle.items():
            for index, slot in enumerate(group):
                ref = date, engine, index
                slots[ref] = slot
                written, read = slot_effects(engine, slot)
                for base, width in read:
                    for word in range(base, base + width):
                        users[word, active.get(word)].append(ref)
                for base, width in written:
                    for word in range(base, base + width):
                        require(word not in advance, "ambiguous scratch version")
                        advance[word] = ref
        active.update(advance)

    sites = {}
    for ref, slot in slots.items():
        if slot[0] != "multiply_add":
            continue
        _, dest, _, _, _ = slot
        taps = []
        observers = []
        for lane in range(VLEN):
            consumers = users[dest + lane, ref]
            loads = [user for user in consumers if slots[user][0] == "vload" and demand[user[0], slots[user][1]] == 224]
            if len(loads) != 1:
                break
            taps.extend(loads)
            observers.append(set(consumers) - set(loads))
        else:
            (observer,) = observers[0]
            require(all(uses == {observer} for uses in observers), "nonuniform successor ports")
            require(slots[observer][0] == "+" and observer[1] == "valu", "expected one vector address add")
            sites[ref] = (slot, taps, observer)
    return sites


def source_check(tape, sites):
    import problem
    from upstream.tests import frozen_problem

    report = []
    cut_data = {}
    for machine in (problem, frozen_problem):
        for seed in SEEDS:
            rng = random.Random(seed)
            tree = machine.Tree(10, [rng.randrange(1 << 30) for _ in range(2047)])
            inputs = machine.Input([0] * 256, [rng.randrange(1 << 30) for _ in range(256)], 16)
            image = machine.build_mem_image(tree, inputs)
            sibling_ranges = set()
            pack_writers = set()
            armed = defaultdict(list)
            for ref, (slot, taps, _) in sites.items():
                for lane, tap in enumerate(taps):
                    armed[tap[0]].append((tap, ref, lane))
            issued = defaultdict(list)
            for ref, (slot, _, _) in sites.items():
                issued[ref[0]].append((ref, slot))
            snapshots = {}
            writers = {}
            d5 = {}
            d7 = {}
            d5_bases = {image[4] + offset: row for row, offset in enumerate(D5_OFFSETS)}
            pack_bases = {image[5] + 8 * row: row for row in range(STAGED_PACKS)}
            native_pack_writers = {}

            class Trace(machine.Machine):
                def step(self, instr, core):
                    for slot in instr.get("load", ()):
                        if slot[0] != "vload":
                            continue
                        base = core.scratch[slot[2]]
                        if base not in d5_bases:
                            continue
                        row = d5_bases[base]
                        record = self.mem[base : base + VLEN]
                        slab = image[5]
                        if record[3:5] != [slab + 16 * row + 8, slab + 16 * row]:
                            continue
                        root = 31 + row
                        tree_words = (2 * root + 1, 2 * root + 2, root)
                        require(record[:3] == [tree.values[w] ^ PACK_MASK for w in tree_words], "wrong D5 source words")
                        require(all(w in writers for w in range(base, base + 5)), "D5 payload lacks committed producer")
                        require(row not in d5 or d5[row] == record, "different source D5 packet versions")
                        d5[row] = record
                    for ref, slot in issued[self.cycle]:
                        _, _, branch, stride, anchor = slot
                        snapshots[ref] = tuple(
                            (
                                core.scratch[branch + lane],
                                core.scratch[stride + lane],
                                core.scratch[anchor + lane],
                            )
                            for lane in range(VLEN)
                        )
                    for tap, ref, lane in armed[self.cycle]:
                        bit, stride, anchor = snapshots[ref][lane]
                        require(bit in (0, 1) and stride == MASK - 3, "address is not H-4*bit")
                        addr_register = tape[tap[0]]["load"][tap[2]][2]
                        old = core.scratch[addr_register]
                        require(old == anchor - 4 * bit, "observed R7 address disagrees with carrier")
                        require(image[5] <= anchor <= image[5] + 504, "pair outside D7 slab")
                        require((anchor - image[5]) % 8 == 0, "pair must align with one producer VSTORE")
                        pair_writer = {writers.get(word) for word in range(anchor, anchor + VLEN)}
                        require(len(pair_writer) == 1 and None not in pair_writer, "pair not an intact stored payload")
                        pack_writers.update(pair_writer)
                        if anchor in pack_bases:
                            row = pack_bases[anchor]
                            require(
                                pair_writer == {native_pack_writers.get(row)}, "D7 pair read misses recorded producer"
                            )
                            require(d7[row] == self.mem[anchor : anchor + VLEN], "D7 pair payload changed")
                        base = 0 if bit else 4
                        require(
                            self.mem[anchor + base + 1 : anchor + base + 4] == self.mem[old + 5 : old + 8],
                            "paired read disagrees on observable fields",
                        )
                        sibling_ranges.add(anchor - image[5])
                    for index, slot in enumerate(instr.get("store", ())):
                        opcode, addr, value = slot
                        base = core.scratch[addr]
                        if opcode == "vstore" and base in pack_bases:
                            row = pack_bases[base]
                            record = core.scratch[value : value + VLEN]
                            roots = (127 + 2 * row, 128 + 2 * row)
                            data = [
                                [tree.values[w] ^ PACK_MASK for w in (root, 2 * root + 1, 2 * root + 2)]
                                for root in roots
                            ]
                            if record[1:4] == data[0] and record[5:8] == data[1]:
                                require(row not in d7, "duplicate D7 source producer")
                                d7[row] = record
                                native_pack_writers[row] = self.cycle, opcode, index
                        for word in range(core.scratch[addr], core.scratch[addr] + (8 if opcode == "vstore" else 1)):
                            writers[word] = (self.cycle, opcode, index)
                    super().step(instr, core)

            control = Trace(image, tape, machine.DebugInfo({}))
            control.run()
            spec = list(image)
            for _ in machine.reference_kernel2(spec):
                pass
            values = image[6]
            require(control.mem[values : values + 256] == spec[values : values + 256], "reference mismatch")
            require(control.mem[: image[5]] == image[: image[5]], "protected frame mismatch")
            require(control.mem[values + 256 :] == image[values + 256 :], "trailing frame mismatch")
            require(
                set(d5) == set(range(len(D5_OFFSETS))) and set(d7) == set(range(STAGED_PACKS)),
                "source replay did not obtain every exact fixture payload",
            )
            ordered_d5 = [d5[row] for row in range(len(D5_OFFSETS))]
            ordered_d7 = [d7[row] for row in range(STAGED_PACKS)]
            cut_data[machine.__name__, seed] = ordered_d5, ordered_d7
            report.append(
                {
                    "abi": machine.__name__,
                    "seed": seed,
                    "observed_loads": sum(map(len, armed.values())),
                    "distinct_pair_ranges": len(sibling_ranges),
                    "distinct_last_writers": len(pack_writers),
                    "fixture_payload_sha256": sha256(wire((ordered_d5, ordered_d7))).hexdigest(),
                    "d7_fixture_writer_cycles": [native_pack_writers[row][0] for row in range(STAGED_PACKS)],
                }
            )
    return report, cut_data


@dataclass(frozen=True)
class Issue:
    engine: str
    slot: tuple
    preds: tuple
    mode: str | tuple[str, ...] | None


class Builder:
    """Lower an acyclic, fresh-scratch case fixture to real machine slots."""

    def __init__(self, start):
        self.top = start
        self.ops = []
        self.writer = {}
        self.live_ins = start
        self.dead_padding = set()

    def fresh(self, width=1, *, dead_padding=0):
        base = self.top
        self.top += width + dead_padding
        self.dead_padding.update(range(base + width, self.top))
        require(self.top <= SCRATCH_SIZE, "fixture exceeds physical scratch capacity")
        return base

    def add(self, engine, slot, *, mode=None, after=()):
        dest, src = slot_effects(engine, slot)
        predecessors = set(after)
        for base, width in src:
            for word in range(base, base + width):
                if word in self.writer:
                    predecessors.add(self.writer[word])
                else:
                    require(word < self.live_ins or word in self.dead_padding, "uninitialized local read")
        ref = len(self.ops)
        self.ops.append(Issue(engine, tuple(slot), tuple(sorted(predecessors)), mode))
        for base, width in dest:
            for word in range(base, base + width):
                require(word not in self.writer, "fixture write is not single assignment")
                self.writer[word] = ref
        return ref

    def scalar(self, opcode, a, b, mode=None, *, dest=None):
        dest = self.fresh() if dest is None else dest
        self.add("alu", (opcode, dest, a, b), mode=mode)
        return dest

    def imm(self, base, offset):
        dest = self.fresh()
        self.add("flow", ("add_imm", dest, base, offset))
        return dest

    def vec(self, opcode, *args, mode=None):
        dest = self.fresh(VLEN)
        self.add("valu", (opcode, dest, *args), mode=mode)
        return dest

    def select(self, predicate, yes, no, mode=None):
        result = self.fresh(VLEN)
        self.add("flow", ("vselect", result, predicate, yes, no), mode=mode)
        return result


def fixture_prefix(*, plain_only=False):
    # These ABI and semantic cut ports are shared. The D5 anchor fields
    # are acquired by real VLOADs of the staged five-field records.
    payload = 0
    d5_addresses, mix5, h, low, mix7, child8, bias9, bias10, input_mix8 = range(32, 97, 8)
    zero, one, negative_four, two, abi_word = 104, 105, 106, 107, 108
    mix6 = 120
    b = Builder(128)
    slab = b.fresh()
    b.add("load", ("load", slab, abi_word))
    stores = defaultdict(list)
    for pack in range(STAGED_PACKS):
        base = slab if pack == 0 else b.imm(slab, 8 * pack)
        original = b.add("store", ("vstore", base, payload + pack * VLEN), mode=None if plain_only else "address")
        stores["address"].append(original)
        for mode in () if plain_only else MODES[1:]:
            staged = b.fresh(VLEN)
            # The fixture copies six data lanes into the new contiguous
            # payload. A native placement may prove cheaper lane rebinding.
            for lane in range(VLEN):
                first, second = (
                    (base, negative_four)
                    if lane == 0
                    else (base, zero)
                    if lane == 4
                    else (payload + pack * VLEN + lane, zero)
                )
                b.add("alu", ("+", staged + lane, first, second), mode=mode)
            stores[mode].append(b.add("store", ("vstore", base, staged), mode=mode))

    high0, high1, node5, node6 = (b.fresh(VLEN) for _ in range(4))
    for lane in range(VLEN):
        record = b.fresh(VLEN)
        b.add("load", ("vload", record, d5_addresses + lane))
        b.scalar("+", record + 3, zero, dest=high0 + lane)
        b.scalar("+", record + 4, zero, dest=high1 + lane)
        child = b.fresh()
        b.add("flow", ("select", child, h + lane, record, record + 1))
        b.scalar("^", record + 2, mix5 + lane, dest=node5 + lane)
        b.scalar("^", child, mix6 + lane, dest=node6 + lane)
    b.add("store", ("vstore", 116, node5))
    b.add("store", ("vstore", 117, node6))
    return b, stores, (h, low, mix7, child8, bias9, bias10, input_mix8, zero, one, negative_four, two, high0, high1)


def fixture():
    b, stores, ports = fixture_prefix()
    h, low, mix7, child8, bias9, bias10, input_mix8, zero, one, negative_four, two, high0, high1 = ports
    anchor = b.select(h, high1, high0)
    vector_minus_four = b.vec("vbroadcast", negative_four, mode="address")
    bit = b.vec("&", low, b.vec("vbroadcast", one))
    original_pointer = b.vec("multiply_add", bit, vector_minus_four, anchor, mode="address")
    vector_two = b.vec("vbroadcast", two)

    for mode in MODES:
        staging = stores[mode]
        paired = mode != "address"
        node7, node8 = b.fresh(VLEN), b.fresh(VLEN)
        p9 = b.fresh(VLEN) if paired else b.vec("+", original_pointer, bias9, mode=mode)
        for index in range(VLEN):
            address = anchor + index if paired else original_pointer + index
            packed = b.fresh(VLEN, dead_padding=4 if paired else 0)
            b.add("load", ("vload", packed, address), mode=mode, after=staging)
            if paired:
                if mode == "pair-vector":
                    low_lanes = b.vec("vbroadcast", bit + index, mode=mode)
                else:
                    low_lanes = b.fresh(4, dead_padding=4)
                    for lane in range(4):
                        b.scalar("+", bit + index, zero, mode, dest=low_lanes + lane)
                chosen = b.select(low_lanes, packed, packed + 4, mode=mode)
                pointer, root, left, right = range(chosen, chosen + 4)
            else:
                pointer = original_pointer + index
                root, left, right = range(packed + 5, packed + 8)
            child = b.fresh()
            b.add("flow", ("select", child, child8 + index, left, right), mode=mode)
            b.scalar("^", root, mix7 + index, mode, dest=node7 + index)
            b.scalar("^", child, input_mix8 + index, mode, dest=node8 + index)
            if paired:
                b.scalar("+", pointer, bias9 + index, mode, dest=p9 + index)
        p10 = b.vec("multiply_add", p9, vector_two, bias10, mode=mode)
        for col, word in enumerate((node7, node8, p9, p10)):
            b.add("store", ("vstore", 112 + col, word), mode=mode)
    return b


def solve(
    builder, forced, modes=MODES, *, hint=None, capture_hint=False, budget=DTIME, improve_on=None, strengthen=None
):
    from ortools.sat.python import cp_model

    ops = builder.ops
    horizon = len(ops)
    model = cp_model.CpModel()
    choice = {name: model.new_bool_var(name) for name in modes}
    model.add_exactly_one(choice.values())
    if forced is not None:
        model.add(choice[forced] == 1)
    dates = [model.new_int_var(0, horizon - 1, f"t{ref}") for ref in range(horizon)]
    makespan = model.new_int_var(1, horizon, "makespan")
    if improve_on is not None:
        model.add(makespan < improve_on)
    by_engine = defaultdict(list)

    def choices_for(op):
        return set(modes) if op.mode is None else {op.mode} if isinstance(op.mode, str) else set(op.mode)

    for ref, op in enumerate(ops):
        tick = dates[ref]
        if op.mode is None:
            live = True
            interval = model.new_fixed_size_interval_var(tick, 1, f"i{ref}")
        else:
            modes_for_op = choices_for(op)
            if len(modes_for_op) == 1:
                live = choice[next(iter(modes_for_op))]
            else:
                live = model.new_bool_var(f"present{ref}")
                model.add(live == sum(choice[name] for name in modes if name in modes_for_op))
            interval = model.new_optional_fixed_size_interval_var(tick, 1, live, f"i{ref}")
            model.add(tick == 0).only_enforce_if(live.Not())
        by_engine[op.engine].append(interval)
        for pred in op.preds:
            require(choices_for(op) <= choices_for(ops[pred]), "unguarded cross-arm dependency")
            model.add(tick >= dates[pred] + 1).only_enforce_if(live)
        model.add(tick < makespan).only_enforce_if(live)
    resources = {
        engine: model.add_cumulative(intervals, [1] * len(intervals), SLOT_LIMITS[engine])
        for engine, intervals in by_engine.items()
    }
    model.minimize(makespan)
    if strengthen is not None:
        strengthen(model, choice, dates, resources, makespan)
    if hint is not None:
        hinted_mode, ticks, finish = hint
        require(hinted_mode in modes and len(ticks) == len(dates), "invalid feasible incumbent")
        for name, flag in choice.items():
            model.add_hint(flag, name == hinted_mode)
        for date, tick in zip(dates, ticks, strict=True):
            model.add_hint(date, tick)
        model.add_hint(makespan, finish)

    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(model)
    result = {
        "requested_dtime": budget,
        "consumed_dtime": solver.response_proto.deterministic_time,
        "status": solver.status_name(status),
        "bound": solver.best_objective_bound,
    }
    if status not in (cp_model.FEASIBLE, cp_model.OPTIMAL):
        return result, None
    (mode,) = [name for name, guard in choice.items() if solver.value(guard)]
    timeline = [{} for _ in range(solver.value(makespan))]
    counts = Counter()
    for ref, op in enumerate(ops):
        if mode in choices_for(op):
            tick = solver.value(dates[ref])
            timeline[tick].setdefault(op.engine, []).append(op.slot)
            counts[op.engine] += 1
    result.update(
        {
            "objective": len(timeline),
            "selected": mode,
            "issues": counts,
            "issued_path_sha256": sha256(wire(timeline)).hexdigest(),
        }
    )
    if capture_hint:
        result["hint"] = mode, [solver.value(date) for date in dates], len(timeline)
    return result, timeline


def replay(builder, tape, mode, cut_data):
    import problem
    from upstream.tests import frozen_problem

    sample_count = 0
    for abi in (problem, frozen_problem):
        for seed in SEEDS:
            rng = random.Random(seed)
            tree = abi.Tree(10, [rng.randrange(1 << 30) for _ in range(2047)])
            test = abi.Input([0] * 256, [rng.randrange(1 << 30) for _ in range(256)], 16)
            image = abi.build_mem_image(tree, test)
            slab, values = image[5:7]
            d5, d7 = cut_data[abi.__name__, seed]
            for offset, packet in zip(D5_OFFSETS, d5, strict=True):
                address = image[4] + offset
                image[address : address + VLEN] = packet
            machine = abi.Machine(image, tape, abi.DebugInfo({}))
            scratch = machine.cores[0].scratch
            scratch[: builder.live_ins] = [rng.randrange(1 << 32) for _ in range(builder.live_ins)]
            for word in builder.dead_padding:
                scratch[word] = rng.randrange(1 << 32)
            scratch[104:109] = [0, 1, MASK - 3, 2, 5]
            scratch[112:118] = [values + 8 * field for field in range(6)]
            for pack, payload in enumerate(d7):
                scratch[pack * VLEN : (pack + 1) * VLEN] = payload
            fields = [tuple(payload[lane + 1 : lane + 4]) for payload in d7 for lane in (0, 4)]

            wanted = list(image)
            wanted[slab : slab + 8 * STAGED_PACKS] = scratch[: 8 * STAGED_PACKS]
            if mode != "address":
                for row in range(len(fields)):
                    wanted[slab + row * 4] = slab + 4 * row - 4
            for lane in range(VLEN):
                parent, high, low = (lane >> 2) & 1, (lane >> 1) & 1, lane & 1
                anchor = slab + 16 * parent + 8 - 8 * high
                scratch[32 + lane] = image[4] + D5_OFFSETS[parent]
                scratch[40 + lane] = rng.randrange(1 << 32)
                scratch[120 + lane] = rng.randrange(1 << 32)
                scratch[48 + lane] = high
                scratch[56 + lane] = (rng.randrange(1 << 31) << 1) | low
                scratch[64 + lane] = rng.randrange(1 << 32)
                child_bit = rng.randrange(2)
                scratch[72 + lane] = child_bit
                scratch[80 + lane] = (-1539 + lane % 4) & MASK
                scratch[88 + lane] = (9 - image[4] - lane % 2) & MASK
                scratch[96 + lane] = rng.randrange(1 << 32)
                row = (anchor - slab) // 4 + 1 - low
                root, left, right = fields[row]
                p7 = anchor - 4 * low
                p9 = (p7 + scratch[80 + lane]) & MASK
                p10 = (2 * p9 + scratch[88 + lane]) & MASK
                wanted[values + lane] = root ^ scratch[64 + lane]
                wanted[values + 8 + lane] = (left if child_bit else right) ^ scratch[96 + lane]
                wanted[values + 16 + lane] = p9
                wanted[values + 24 + lane] = p10
                d5_left, d5_right, d5_root = d5[parent][:3]
                wanted[values + 32 + lane] = d5_root ^ scratch[40 + lane]
                wanted[values + 40 + lane] = (d5_left if high else d5_right) ^ scratch[120 + lane]
            machine.run()
            require(machine.cycle == len(tape), "lowered schedule has a different executed makespan")
            require(machine.mem == wanted, f"incorrect output or frame for {mode} ABI {image[4]} seed {seed}")
            sample_count += 1
    return sample_count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    args = parser.parse_args()
    raw = args.source.read_bytes()
    tape = json.loads(gzip.decompress(raw) if raw.startswith(b"\x1f\x8b") else raw)
    if isinstance(tape, dict):
        tape = tape["instrs"]
    require(sha256(wire(tape)).hexdigest() == DUAL16_SHA, "unexpected ordered dual16 source")
    sites = source_sites(tape)
    require(len(sites) == 32, "changed source cohort")
    observed, cut_data = source_check(tape, sites)
    source_issues = Counter()
    for bundle in tape:
        source_issues.update({engine: len(group) for engine, group in bundle.items()})
    builder = fixture()
    results = {}
    for mode in (*MODES, None):
        row, lowered = solve(builder, mode)
        if lowered:
            row["replays"] = replay(builder, lowered, row["selected"], cut_data)
        results[mode or "open"] = row
    print(
        json.dumps(
            {
                "source_sha256": DUAL16_SHA,
                "source_groups": len(sites),
                "source_issues": dict(source_issues),
                "source_pooled_arithmetic": source_issues["alu"] + VLEN * source_issues["valu"],
                "actual_source": observed,
                "scratch_extent_for_both_graphs": builder.top,
                "producer_packs_in_fixture": STAGED_PACKS,
                "results": results,
            },
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
