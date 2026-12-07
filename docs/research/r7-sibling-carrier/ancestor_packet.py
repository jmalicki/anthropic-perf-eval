"""Place an ancestor in a sibling-window pad and advance its gather."""

import argparse
import gzip
from hashlib import sha256
from itertools import product
import json
from pathlib import Path
import random

import problem
from scripts.inspect_schedule import slot_effects
from study import (
    D5_OFFSETS,
    DUAL16_SHA,
    MASK,
    PACK_MASK,
    SEEDS,
    STAGED_PACKS,
    VLEN,
    Builder,
    DTIME,
    require,
    load_demand,
    solve,
    source_check,
    source_sites,
    wire,
)


MODES = ("address", "ancestor")
D56_WITNESS = (15, 20, 25, 30)
NATIVE_D5_RUNS = (6, 2, 6, 2, 6, 8, 2)


def independent_slots(starts, width):
    return len({word for start in starts for word in range(start, start + width)})


def geometry(starts):
    # Closely spaced parent rows require distinct arbitrary tree values
    # and pointer identities. The source address geometry is from #753.
    starts = sorted(starts)
    runs = []
    for index, start in enumerate(starts):
        if index and start == starts[index - 1] + 5:
            runs[-1] += 1
        else:
            require(not index or start >= starts[index - 1] + 8, "D5 runs overlap unexpectedly")
            runs.append(1)
    require(tuple(runs) == NATIVE_D5_RUNS and set(D56_WITNESS) <= set(starts), "unexpected D5 source geometry")
    witness = D56_WITNESS
    positions = independent_slots(witness, VLEN)
    require(positions < 6 * len(witness), "uniform six-field obstruction vanished")
    require(independent_slots((0, 6), VLEN) == 14, "independent seven-field control changed")
    maximum_extra = sum(min(run, VLEN - 5) for run in NATIVE_D5_RUNS)
    require(sum(NATIVE_D5_RUNS) == 32 and maximum_extra == 18, "unexpected shape of native D5 runs")
    resident_fields = {1, 2, 3, 5, 6, 7}
    separation = next(
        gap
        for gap in range(1, VLEN + 1)
        if not (resident_fields & set(range(gap, gap + VLEN)))
        or not ({word + gap for word in resident_fields} & set(range(VLEN)))
    )
    max_window_fields = max(
        len(set(range(start, start + VLEN)) & {base + lane for base in (0, separation) for lane in (1, 2, 3)})
        for start in range(-VLEN, 2 * VLEN)
    )
    require(separation == 7 and max_window_fields == 4, "unexpected direct selector bound")
    direct_select_floor = (3 * VLEN + max_window_fields - 1) // max_window_fields
    for high, low in product((0, 1), repeat=2):
        h = 8 - 8 * high
        old_pointer = h - 4 * low
        wanted = tuple(range(old_pointer + 5, old_pointer + 8))
        first = h + (1 if low else 5)
        require(wanted == tuple(range(first, first + 3)), "paired child algebra changed")
        require(h not in wanted and set(wanted) <= set(range(h, h + VLEN)), "ancestor is not in a free word")
    return {
        "six_field_hall_witness_tree_starts": witness,
        "six_field_words_required": 6 * len(witness),
        "positions_in_union": positions,
        "independent_two_row_seven_field_positions": independent_slots((0, 6), VLEN),
        "boolean_assignments": 4,
        "native_tree_relative_d5_starts": starts,
        "native_stride_five_run_lengths": runs,
        "maximum_rows_with_a_sixth_field_when_all_keep_five": maximum_extra,
        "minimum_rows_missing_at_least_two_when_all_keep_five": sum(NATIVE_D5_RUNS) - maximum_extra,
        "resident_pair_minimum_scratch_separation": separation,
        "direct_selector_maximum_useful_words": max_window_fields,
        "direct_three_field_vselect_floor_per_group": direct_select_floor,
    }


def producer_audit(source):
    """Trace exact tree-word/XOR-constant provenance in the native preamble."""
    from upstream.tests import frozen_problem

    starts = set()
    reports = []
    demand = load_demand(source)

    def tree_tag(word, bias=PACK_MASK):
        return "tree", word, bias

    for abi in (problem, frozen_problem):
        for seed in SEEDS:
            rng = random.Random(seed)
            tree = abi.Tree(10, [rng.randrange(1 << 30) for _ in range(2047)])
            inputs = abi.Input([0] * 256, [rng.randrange(1 << 30) for _ in range(256)], 16)
            image = abi.build_mem_image(tree, inputs)
            tree_base, slab = image[4:6]
            memory = {tree_base + word: tree_tag(word, 0) for word in range(len(tree.values))}
            scratch = {}
            born = {}
            packs = {}
            pad_reads = []

            class Trace(abi.Machine):
                def step(self, instr, core):
                    regs = core.scratch
                    updates = {}
                    for engine in ("load", "alu", "valu", "flow"):
                        for slot in instr.get(engine, ()):
                            op = slot[0]
                            writes, _ = slot_effects(engine, slot)
                            for start, width in writes:
                                updates.update(dict.fromkeys(range(start, start + width)))
                            if op in ("load", "load_offset", "vload"):
                                _, dest, addr, *rest = slot
                                if rest:
                                    dest += rest[0]
                                    addr += rest[0]
                                base = regs[addr]
                                width = VLEN if op == "vload" else 1
                                site = core.pc - 1
                                live = demand.get((site, dest), (1 << width) - 1) if op == "vload" else 1
                                for lane in range(width):
                                    word = base + lane
                                    updates[dest + lane] = memory.get(word)
                                    relative = word - slab
                                    if 0 <= relative < 512 and relative % VLEN == 0 and relative // VLEN in packs:
                                        pad_reads.append((site, relative, bool(live & (1 << lane))))
                                if op == "vload" and tree_base <= base < slab:
                                    triple = [memory.get(base + offset) for offset in range(3)]
                                    for root in range(31, 63):
                                        if triple == [tree_tag(word) for word in (2 * root + 1, 2 * root + 2, root)]:
                                            starts.add(base - tree_base)
                                            break
                            elif op == "const":
                                _, dest, value = slot
                                updates[dest] = "const", value & MASK
                            elif op == "vbroadcast":
                                _, dest, operand = slot
                                for lane in range(VLEN):
                                    updates[dest + lane] = scratch.get(operand)
                            elif op in ("^", "+") and engine in ("alu", "valu"):
                                _, dest, left, right = slot
                                for lane in range(VLEN if engine == "valu" else 1):
                                    lhs, rhs = scratch.get(left + lane), scratch.get(right + lane)
                                    if lhs and rhs and lhs[0] == "const":
                                        lhs, rhs = rhs, lhs
                                    if lhs and rhs and lhs[0] == "tree" and rhs[0] == "const":
                                        if op == "^":
                                            updates[dest + lane] = tree_tag(lhs[1], lhs[2] ^ rhs[1])
                                        elif rhs[1] == 0:
                                            updates[dest + lane] = lhs
                    for op, addr, operand in instr.get("store", ()):
                        base = regs[addr]
                        width = VLEN if op == "vstore" else 1
                        if width == VLEN and slab <= base < slab + 512 and (base - slab) % VLEN == 0:
                            pack = (base - slab) // VLEN
                            roots = 127 + 2 * pack, 128 + 2 * pack
                            triple0, triple1 = (
                                [tree_tag(w) for w in (root, 2 * root + 1, 2 * root + 2)] for root in roots
                            )
                            observed = [scratch.get(operand + lane) for lane in range(VLEN)]
                            if observed[1:4] == triple0 and observed[5:8] == triple1:
                                ancestor = tree_tag(63 + pack)
                                require(ancestor in born, "ancestor is not ready before the native store")
                                require(pack not in packs, "duplicate native paired producer")
                                resident = sorted(word for word, tag in scratch.items() if tag == ancestor)
                                packs[pack] = {
                                    "store_tick": self.cycle,
                                    "first_proven_writer_tick": born[ancestor],
                                    "resident_scratch": resident,
                                }
                        for lane in range(width):
                            memory[base + lane] = scratch.get(operand + lane)
                    super().step(instr, core)
                    for word, tag in updates.items():
                        if tag and tag[0] == "tree":
                            require(
                                regs[word] == tree.values[tag[1]] ^ tag[2],
                                "traced tag disagrees with native word",
                            )
                            born.setdefault(tag, self.cycle)
                    scratch.update(updates)

            machine = Trace(image, source, abi.DebugInfo({}))
            machine.run()
            require(set(packs) == set(range(64)), "did not prove every source D7 VSTORE")
            missing = [pack for pack, entry in sorted(packs.items()) if not entry["resident_scratch"]]
            reports.append(
                {
                    "abi": abi.__name__,
                    "seed": seed,
                    "proved_native_pair_stores": len(packs),
                    "ancestor_resident_at_store": len(packs) - len(missing),
                    "rows_needing_lifetime_extension": missing,
                    "original_pad_physical_reads_after_staging": len(pad_reads),
                    "original_pad_demanded_reads_after_staging": sum(live for _, _, live in pad_reads),
                    "pack_trace_sha256": sha256(wire(sorted(packs.items()))).hexdigest(),
                }
            )
    return starts, reports


def program():
    """Build matched closed physical SSA. Only original scalar hash inputs cross the cut."""
    b = Builder(136)
    payload, d5_address, mix5 = 0, 32, 48
    zero, one, minus_four, two, indices_word = range(72, 77)
    cached_ancestor = 80
    slab = b.fresh()
    b.add("load", ("load", slab, indices_word))
    stages = {mode: [] for mode in MODES}
    for pack in range(STAGED_PACKS):
        address = slab if not pack else b.imm(slab, VLEN * pack)
        original = payload + VLEN * pack
        stages["address"].append(b.add("store", ("vstore", address, original), mode="address"))
        parent = b.fresh(VLEN)
        for lane in range(VLEN):
            word = cached_ancestor + pack if lane == 0 else original + lane
            b.scalar("+", word, zero, "ancestor", dest=parent + lane)
        stages["ancestor"].append(b.add("store", ("vstore", address, parent), mode="ancestor"))

    high0, high1, mixed5 = (b.fresh(VLEN) for _ in range(3))
    d5_children = []
    for lane in range(VLEN):
        packet = b.fresh(VLEN)
        b.add("load", ("vload", packet, d5_address + lane))
        b.scalar("+", packet + 3, zero, dest=high0 + lane)
        b.scalar("+", packet + 4, zero, dest=high1 + lane)
        b.scalar("^", packet + 2, mix5 + lane, dest=mixed5 + lane)
        d5_children.append((packet, packet + 1))
    one_vector = b.vec("vbroadcast", one)
    negative_stride = b.vec("vbroadcast", minus_four)
    terminal_scale = b.vec("vbroadcast", two)

    literals = {}

    def literal(value):
        if value not in literals:
            scalar = b.fresh()
            b.add("load", ("const", scalar, value & MASK))
            literals[value] = b.vec("vbroadcast", scalar)
        return literals[value]

    for a, k, op, d, shift in problem.HASH_STAGES:
        literal(k)
        if a == op == "+" and d == "<<":
            literal((1 << shift) + 1)
        else:
            literal(shift)
    for value in (-1539, -1538, -1537, -1536):
        literal(value)

    def constant(value):
        scalar = b.fresh()
        b.add("load", ("const", scalar, value))
        return scalar

    tree = b.fresh()
    b.add("load", ("load", tree, constant(4)))
    terminal_right = b.scalar("-", constant(9), tree)
    terminal_left = b.scalar("-", terminal_right, one)
    bias_inputs = b.vec("vbroadcast", terminal_left), b.vec("vbroadcast", terminal_right)

    def hash_vector(value, mode, *, lazy):
        for a, k, op, d, shift in problem.HASH_STAGES:
            if lazy and (a, k, op, d, shift) == ("^", PACK_MASK, "^", ">>", 16):
                value = b.vec("^", value, b.vec(">>", value, literals[shift], mode=mode), mode=mode)
            elif a == op == "+" and d == "<<":
                value = b.vec("multiply_add", value, literals[(1 << shift) + 1], literals[k], mode=mode)
            else:
                left = b.vec(a, value, literals[k], mode=mode)
                right = b.vec(d, value, literals[shift], mode=mode)
                value = b.vec(op, left, right, mode=mode)
        return value

    lazy5 = hash_vector(mixed5, None, lazy=True)
    h5 = b.vec("&", lazy5, one_vector)
    anchor = b.select(h5, high1, high0)
    shared_top, shared_writers = b.top, dict(b.writer)
    extent = shared_top
    observers = {}
    for mode in MODES:
        b.top, b.writer = shared_top, dict(shared_writers)
        paired = mode == "ancestor"
        node6 = b.fresh(VLEN)
        packets = []
        for lane in range(VLEN):
            if paired:
                packet = b.fresh(VLEN, dead_padding=5)
                b.add("load", ("vload", packet, anchor + lane), mode=mode, after=stages[mode])
                packets.append(packet)
                child = packet
            else:
                child = b.fresh()
                left, right = d5_children[lane]
                b.add("flow", ("select", child, h5 + lane, left, right), mode=mode)
            b.scalar("^", child, lazy5 + lane, mode, dest=node6 + lane)
        lazy6 = hash_vector(node6, mode, lazy=True)
        low6 = b.vec("&", lazy6, one_vector, mode=mode)
        if not paired:
            address7 = b.vec("multiply_add", low6, negative_stride, anchor, mode=mode)
            for lane in range(VLEN):
                packet = b.fresh(VLEN)
                b.add("load", ("vload", packet, address7 + lane), mode=mode, after=stages[mode])
                packets.append(packet)

        node7, node8 = b.fresh(VLEN), b.fresh(VLEN)
        children = []
        for lane, packet in enumerate(packets):
            if paired:
                predicates = b.fresh(3, dead_padding=5)
                for field in range(3):
                    b.scalar("+", low6 + lane, zero, mode, dest=predicates + field)
                selected = b.select(predicates, packet + 1, packet + 5, mode=mode)
                root, left, right = range(selected, selected + 3)
            else:
                root, left, right = range(packet + 5, packet + 8)
            b.scalar("^", root, lazy6 + lane, mode, dest=node7 + lane)
            children.append((left, right))
        lazy7 = hash_vector(node7, mode, lazy=True)
        h7 = b.vec("&", lazy7, one_vector, mode=mode)
        for lane, (left, right) in enumerate(children):
            child = b.fresh()
            b.add("flow", ("select", child, h7 + lane, left, right), mode=mode)
            b.scalar("^", child, lazy7 + lane, mode, dest=node8 + lane)
        true8 = hash_vector(node8, mode, lazy=False)
        l8 = b.vec("^", b.vec("&", true8, one_vector, mode=mode), one_vector, mode=mode)

        yes = b.select(h7, literals[-1539], literals[-1537], mode=mode)
        no = b.select(h7, literals[-1538], literals[-1536], mode=mode)
        bias9 = b.select(l8, yes, no, mode=mode)
        if paired:
            partial = b.vec("+", anchor, bias9, mode=mode)
            address9 = b.vec("multiply_add", low6, negative_stride, partial, mode=mode)
        else:
            address9 = b.vec("+", address7, bias9, mode=mode)

        def mix_raw(address, state):
            mixed = b.fresh(VLEN)
            for lane in range(VLEN):
                packet = b.fresh(VLEN)
                b.add("load", ("vload", packet, address + lane), mode=mode)
                b.scalar("^", packet + 7, state + lane, mode, dest=mixed + lane)
            return mixed

        true9 = hash_vector(mix_raw(address9, true8), mode, lazy=False)
        bit9 = b.vec("^", b.vec("&", true9, one_vector, mode=mode), one_vector, mode=mode)
        bias10 = b.select(bit9, *bias_inputs, mode=mode)
        address10 = b.vec("multiply_add", address9, terminal_scale, bias10, mode=mode)
        mixed10 = mix_raw(address10, true9)
        observers[mode] = address9, address10
        for column, word in enumerate((mixed5, lazy6, lazy7, true8, true9, mixed10)):
            b.add("store", ("vstore", 96 + column, word), mode=mode)
        extent = max(extent, b.top)
    b.top = extent
    return b, observers


def replay(builder, instructions, mode, cut, observer):
    from upstream.tests import frozen_problem

    cases = []
    for abi in (problem, frozen_problem):
        for seed in SEEDS:
            rng = random.Random(seed)
            tree = abi.Tree(10, [rng.randrange(1 << 30) for _ in range(2047)])
            inputs = abi.Input([0] * 256, [rng.randrange(1 << 30) for _ in range(256)], 16)
            image = abi.build_mem_image(tree, inputs)
            slab, values = image[5:7]
            d5, d7 = cut[abi.__name__, seed]
            for offset, row in zip(D5_OFFSETS, d5, strict=True):
                start = image[4] + offset
                first_live = 2 if mode == "ancestor" else 0
                image[start + first_live : start + VLEN] = row[first_live:]
            machine = abi.Machine(image, instructions, abi.DebugInfo({}))
            sc = machine.cores[0].scratch
            sc[: builder.top] = [rng.randrange(1 << 32) for _ in range(builder.top)]
            sc[72:77] = [0, 1, MASK - 3, 2, 5]
            sc[96:102] = [values + col * VLEN for col in range(6)]
            wanted = list(image)
            for pack, row in enumerate(d7):
                sc[pack * VLEN : (pack + 1) * VLEN] = row
                sc[80 + pack] = d5[pack // 2][pack % 2]
                pos = slab + pack * VLEN
                wanted[pos : pos + VLEN] = row
                if mode == "ancestor":
                    wanted[pos] = sc[80 + pack]

            low_decisions = set()
            addresses = []
            for lane in range(VLEN):
                parent, high = (lane >> 2) & 1, (lane >> 1) & 1
                record = d5[parent]
                sc[32 + lane] = image[4] + D5_OFFSETS[parent]
                child = record[0 if high else 1]
                # Choose independent entry words whose exact R5/R6 hashes
                # visit each of the eight parent/high/low combinations.
                wanted_low = lane & 1
                for _ in range(4096):
                    mix5 = rng.randrange(1 << 32)
                    node5 = mix5 ^ record[2]
                    lazy5 = abi.myhash(node5) ^ PACK_MASK
                    lazy6 = abi.myhash(lazy5 ^ child) ^ PACK_MASK
                    if (lazy5 & 1, lazy6 & 1) == (high, wanted_low):
                        sc[48 + lane] = mix5
                        break
                else:
                    raise ValueError("missing independent entry value for branch combination")
                low = lazy6 & 1
                low_decisions.add((parent, high, low))
                anchor = record[4 if high else 3]
                p7 = anchor - 4 * low
                root, left, right = wanted[p7 + 5 : p7 + 8]
                lazy7 = abi.myhash(lazy6 ^ root) ^ PACK_MASK
                h7 = lazy7 & 1
                true8 = abi.myhash(lazy7 ^ (left if h7 else right))
                l8 = 1 ^ (true8 & 1)
                p9 = (p7 - 1536 - 2 * h7 - l8) & MASK
                true9 = abi.myhash(true8 ^ wanted[p9 + 7])
                p10 = (2 * p9 + 9 - image[4] - (1 ^ (true9 & 1))) & MASK
                addresses.append((p9, p10))
                mixed10 = true9 ^ wanted[p10 + 7]
                outputs = node5, lazy6, lazy7, true8, true9, mixed10
                for col, word in enumerate(outputs):
                    wanted[values + col * VLEN + lane] = word
            require(len(low_decisions) == VLEN, "missing a branch/parent combination")
            machine.run()
            require(machine.cycle == len(instructions), "changed counted makespan")
            require(machine.mem == wanted, f"wrong full memory on {abi.__name__} seed {seed}")
            for lane, expected in enumerate(addresses):
                require(tuple(sc[port + lane] for port in observer) == expected, "wrong exact R9/R10 observer")
            cases.append({"abi": abi.__name__, "seed": seed, "cycles": machine.cycle})
    return cases


def main():
    import ortools

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    args = parser.parse_args()
    data = args.source.read_bytes()
    parsed = json.loads(gzip.decompress(data) if data.startswith(b"\x1f\x8b") else data)
    source = parsed["instrs"] if isinstance(parsed, dict) else parsed
    require(sha256(wire(source)).hexdigest() == DUAL16_SHA, "unexpected ordered source")
    sites = source_sites(source)
    require(len(sites) == 32, "unexpected native R7 cover")
    source_reports, cut = source_check(source, sites)
    starts, producers = producer_audit(source)
    fixture, observers = program()
    arms = {}
    hint = None
    for mode in (*MODES, None):
        row, tape = solve(fixture, mode, MODES, hint=hint if mode is None else None, capture_hint=mode == "address")
        if mode == "address":
            hint = row.pop("hint", None)
        if tape:
            row["arithmetic_lanes"] = row["issues"]["alu"] + VLEN * row["issues"]["valu"]
            selected = row["selected"]
            row["replays"] = replay(fixture, tape, selected, cut, observers[selected])
        arms[mode or "open"] = row
    print(
        json.dumps(
            {
                "source_sha256": DUAL16_SHA,
                "geometry": geometry(starts),
                "source_replays": source_reports,
                "producer_provenance": producers,
                "physical_scratch_extent": fixture.top,
                "arms": arms,
                "solver": {
                    "ortools": ortools.__version__,
                    "workers": 1,
                    "random_seed": 0,
                    "requested_per_arm_dtime": DTIME,
                    "forced_pair_requested_dtime": len(MODES) * DTIME,
                    "forced_pair_consumed_dtime": sum(arms[mode]["consumed_dtime"] for mode in MODES),
                    "open_hint_from_forced_address": hint is not None,
                },
                "forced_union_bound": min(arms[mode]["bound"] for mode in MODES),
            },
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
