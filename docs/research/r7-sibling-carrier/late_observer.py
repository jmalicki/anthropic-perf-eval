"""Carry anchor and low bit across the R7 pair read and substitute into R9."""

import argparse
from collections import Counter, defaultdict
import gzip
from hashlib import sha256
from itertools import product
import json
from pathlib import Path
import random

from problem import HASH_STAGES
from scripts.inspect_schedule import slot_effects
from study import (
    D5_OFFSETS,
    DUAL16_SHA,
    MASK,
    PACK_MASK,
    SEEDS,
    STAGED_PACKS,
    VLEN,
    fixture_prefix,
    load_demand,
    require,
    solve,
    source_check,
    source_sites,
    wire,
)

MODES = ("address", "late-fma", "late-palette", "late-window")
LEAVES = (-1539, -1537, -1538, -1536)


def affine_sum(*pairs):
    """Canonical coefficient and intercept for an affine map over Z/2^32."""
    return tuple(sum(part) & MASK for part in zip(*pairs, strict=True))


def prove_substitution():
    """Check both proposed observers for an arbitrary anchor and all branch arms."""
    for b6, h7, l8 in product((0, 1), repeat=3):
        old_palette = LEAVES[(0 if l8 else 2) + (0 if h7 else 1)]
        old = affine_sum((1, 0), (0, -4 * b6), (0, old_palette))
        late_fma = affine_sum((1, old_palette), (0, -4 * b6))
        folded_palette = affine_sum((1, -1536 - l8), (0, -2 * h7), (0, -4 * b6))
        require(old == late_fma == folded_palette, "R9 affine substitution fails")
        shifted_read = affine_sum((1, old_palette), (0, 7 - 4 * b6))
        require(shifted_read == affine_sum(old, (0, 7)), "R9 lane substitution fails")
        for tree_base, b9 in product((7, 8), (0, 1)):
            bias10 = 9 - tree_base - b9
            p10 = ((2 * old[0]) & MASK, (2 * old[1] + bias10) & MASK)
            sink_into_bias10 = (2, (2 * old_palette + bias10 - 8 * b6) & MASK)
            require(p10 == sink_into_bias10, "R10 affine substitution fails")
    # Either legal pair of R10 payloads differs by eight words. A width-eight
    # packet covers at most seven words of displacement before wrap.
    require(2 * 4 > VLEN - 1, "the unadjusted R10 window is wide enough")
    return 8


def palette_observers(tape, sites, cut_data):
    """Trace exact physical palette producers and the immediate R9 users."""
    import problem
    from upstream.tests import frozen_problem

    refs = {}
    written = {}
    incoming = {}
    users = defaultdict(set)
    for tick, bundle in enumerate(tape):
        writes = {}
        for engine, slots in bundle.items():
            for ordinal, slot in enumerate(slots):
                ref = tick, engine, ordinal
                refs[ref] = slot
                destinations, reads = slot_effects(engine, slot)
                for base, width in reads:
                    for word in range(base, base + width):
                        incoming[ref, word] = written.get(word)
                        users[word, written.get(word)].add(ref)
                for base, width in destinations:
                    for word in range(base, base + width):
                        require(word not in writes, "ambiguous source scratch version")
                        writes[word] = ref
        written.update(writes)

    def producer(consumer, base):
        sources = {incoming[consumer, base + lane] for lane in range(VLEN)}
        require(len(sources) == 1 and None not in sources, "expected an intact vector producer")
        return next(iter(sources))

    checks_at = defaultdict(list)
    terminal_at = defaultdict(list)
    data_at = defaultdict(list)
    demand = load_demand(tape)
    pressure = Counter()
    r10_pressure = Counter()
    palette_sites = set()
    for site, (slot, taps, observer) in sites.items():
        _, dest, a, b = refs[observer]
        pointer = slot[1]
        require((a == pointer) != (b == pointer) and producer(observer, pointer) == site, "ambiguous P7 operand")
        palette = b if a == pointer else a
        top = producer(observer, palette)
        sel, _, low, when_true, when_false = refs[top]
        require(sel == "vselect", "unrecognized R9 palette root")
        yes, no = producer(top, when_true), producer(top, when_false)
        require(refs[yes][0] == refs[no][0] == "vselect", "missing R9 inner selects")
        _, _, high_true, a0, a1 = refs[yes]
        _, _, high_false, a2, a3 = refs[no]
        require(
            high_true == high_false
            and all(incoming[yes, high_true + lane] == incoming[no, high_false + lane] for lane in range(VLEN)),
            "palette does not share the same high predicate",
        )
        checks_at[top[0]].append((low, ()))
        checks_at[yes[0]].append((high_true, ((a0, LEAVES[0]), (a1, LEAVES[1]))))
        checks_at[no[0]].append((high_false, ((a2, LEAVES[2]), (a3, LEAVES[3]))))
        palette_sites.add((top, yes, no))
        observed = {ref for lane in range(VLEN) for ref in users[dest + lane, observer]}
        pressure.update(refs[ref][0] for ref in observed)
        (r10,) = [ref for ref in observed if refs[ref][0] == "multiply_add"]
        r9_loads = {ref for ref in observed if refs[ref][0] == "vload"}
        require(len(r9_loads) == VLEN and len(observed) == VLEN + 1, "unexpected R9 result users")
        _, addr10, p9_arg, scale, bias10 = refs[r10]
        require(p9_arg == dest and producer(r10, p9_arg) == observer, "wrong terminal affine input")
        terminal_select = producer(r10, bias10)
        op, _, pred9, one9, zero9 = refs[terminal_select]
        require(op == "vselect", "unexpected terminal bias producer")
        terminal_at[r10[0]].append((None, ((scale, 2),)))
        terminal_at[terminal_select[0]].append((pred9, ((one9, 8), (zero9, 9))))
        r10_loads = {ref for lane in range(VLEN) for ref in users[addr10 + lane, r10]}
        require(
            len(r10_loads) == VLEN and all(refs[ref][0] == "vload" for ref in r10_loads), "unexpected R10 result users"
        )
        require(all(demand[ref[0], refs[ref][1]] == 128 for ref in r9_loads | r10_loads), "unexpected node lane")
        r10_pressure.update(refs[ref][0] for ref in r10_loads)
        for lane, ref7 in enumerate(taps):
            index = site, lane
            _, dst7, location7 = refs[ref7]
            node7 = dst7 + 5
            xor_users = [ref for ref in users[node7, ref7] if refs[ref][0] == "^"]
            (xor7,) = xor_users
            _, read7 = slot_effects(xor7[1], refs[xor7])
            assert_shape = [base <= node7 < base + width for base, width in read7]
            require(len(read7) == 2 and assert_shape.count(True) == 1, "wrong R7 root XOR data port")
            root_port = assert_shape.index(True)
            state7 = read7[1 - root_port][0] + node7 - read7[root_port][0]
            data_at[ref7[0]].append(("row7", index, location7))
            data_at[xor7[0]].append(("root7", index, state7))
            (ref9,) = [ref for ref in r9_loads if refs[ref][2] == dest + lane]
            (ref10,) = [ref for ref in r10_loads if refs[ref][2] == addr10 + lane]
            data_at[ref9[0]].append(("node9", index, refs[ref9][2]))
            data_at[ref10[0]].append(("node10", index, refs[ref10][2]))
    require(len(palette_sites) == len(sites), "missing distinct palette site")

    scans = 0
    verified_windows = Counter()
    for abi in (problem, frozen_problem):
        for seed in SEEDS:
            require((abi.__name__, seed) in cut_data, "uncaptured payload input")
            rng = random.Random(seed)
            tree = abi.Tree(10, [rng.randrange(1 << 30) for _ in range(2047)])
            inp = abi.Input([0] * 256, [rng.randrange(1 << 30) for _ in range(256)], 16)
            image = abi.build_mem_image(tree, inp)

            paths = {}

            class Trace(abi.Machine):
                def step(self, bundle, core):
                    for kind, key, word in data_at[self.cycle]:
                        value = core.scratch[word]
                        if kind == "row7":
                            paths[key] = value, tuple(self.mem[value + 5 : value + 8])
                        elif kind == "root7":
                            p7, (root, left, right) = paths[key]
                            true7 = abi.myhash(value ^ root)
                            lazy7 = true7 ^ PACK_MASK
                            high = lazy7 & 1
                            true8 = abi.myhash(lazy7 ^ (left if high else right))
                            low = (true8 & 1) ^ 1
                            paths[key] = p7 - 1536 - 2 * high - low, true8
                        elif kind == "node9":
                            p9, true8 = paths[key]
                            require(value == p9, "source-seeded R9 address differs from independently traced hashes")
                            node = tree.values[value + 7 - image[4]]
                            require(self.mem[value + 7] == node, "R9 load is not backed by the raw tree word")
                            true9 = abi.myhash(true8 ^ node)
                            paths[key] = 2 * p9 + 9 - image[4] - ((true9 & 1) ^ 1)
                            verified_windows["R9"] += 1
                        else:
                            require(
                                value == paths.pop(key),
                                "source-seeded R10 address differs from independently traced hashes",
                            )
                            require(
                                self.mem[value + 7] == tree.values[value + 7 - image[4]],
                                "R10 load is not backed by the raw tree word",
                            )
                            verified_windows["R10"] += 1
                    for pred, arms in checks_at[self.cycle]:
                        require(all(bit in (0, 1) for bit in core.scratch[pred : pred + VLEN]), "non-Boolean palette")
                        for base, expected in arms:
                            require(
                                core.scratch[base : base + VLEN] == [expected & MASK] * VLEN,
                                "native palette constant disagrees",
                            )
                    for pred, arms in terminal_at[self.cycle]:
                        if pred is not None:
                            require(
                                all(bit in (0, 1) for bit in core.scratch[pred : pred + VLEN]),
                                "non-Boolean terminal bit",
                            )
                        for base, offset in arms:
                            expected = offset if pred is None else offset - image[4]
                            require(
                                core.scratch[base : base + VLEN] == [expected & MASK] * VLEN,
                                "native terminal affine coefficient or bias disagrees",
                            )
                    super().step(bundle, core)

            Trace(image, tape, abi.DebugInfo({})).run()
            require(not paths, "native path did not reach every terminal observer")
            scans += 1
    return {
        "groups": len(palette_sites),
        "direct_r9_result_user_slots": dict(pressure),
        "direct_r10_result_user_slots": dict(r10_pressure),
        "native_palette_replays": scans,
        "source_seeded_exact_read_addresses": dict(verified_windows),
        "r9_affine_assignments": prove_substitution(),
        "r10_affine_assignments": 32,
        "r10_unadjusted_sibling_address_span": 8,
    }


def fixture():
    """Stage the captured producer packs and use real R7/R8 hash feedback."""
    b, stores, ports = fixture_prefix(plain_only=True)
    h5, raw6, mix7, _, _, _, _, zero, one, negative_four, two, high0, high1 = ports
    anchor = b.select(h5, high1, high0)
    one_vec = b.vec("vbroadcast", one)
    low6 = b.vec("&", raw6, one_vec)
    stride4 = b.vec("vbroadcast", negative_four, mode=("address", "late-fma", "late-palette"))
    two_vec = b.vec("vbroadcast", two)
    vectors = {}

    def literal(value, mode=None):
        if value not in vectors:
            scalar = b.fresh()
            b.add("load", ("const", scalar, value & MASK), mode=mode)
            vectors[value] = b.vec("vbroadcast", scalar, mode=mode)
        return vectors[value]

    for a, k, op, d, shift in HASH_STAGES:
        if a == op == "+" and d == "<<":
            literal((1 << shift) + 1)
            literal(k)
        else:
            literal(k)
            literal(shift)
    for leaf in LEAVES:
        literal(leaf, mode=("address", "late-fma", "late-window") if leaf in (-1539, -1538) else None)
    tree_header = b.fresh()
    b.add("load", ("const", tree_header, 4))
    tree_base = b.fresh()
    b.add("load", ("load", tree_base, tree_header))
    nine = b.fresh()
    b.add("load", ("const", nine, 9))
    base_bias = b.scalar("-", nine, tree_base)
    base_bias_low = b.scalar("-", base_bias, one)
    bias10_zero = b.vec("vbroadcast", base_bias)
    bias10_one = b.vec("vbroadcast", base_bias_low)
    negative_eight = b.scalar("+", negative_four, negative_four, "late-window")
    bias10_zero_shift = b.vec("vbroadcast", b.scalar("+", base_bias, negative_eight, "late-window"), mode="late-window")
    bias10_one_shift = b.vec(
        "vbroadcast", b.scalar("+", base_bias_low, negative_eight, "late-window"), mode="late-window"
    )

    # The regular palette uses three selects. The folded arm's -2 vector
    # is a private charge; other constants and issue parents are common.
    private_minus2 = b.fresh()
    b.add("load", ("const", private_minus2, MASK - 1), mode="late-palette")
    neg2 = b.vec("vbroadcast", private_minus2, mode="late-palette")

    def hash_vec(value, mode, *, lazy=False):
        for a, k, op, d, shift in HASH_STAGES:
            if lazy and (a, k, op, d, shift) == ("^", PACK_MASK, "^", ">>", 16):
                shifted = b.vec(d, value, vectors[shift], mode=mode)
                value = b.vec("^", value, shifted, mode=mode)
            elif a == op == "+" and d == "<<":
                value = b.vec("multiply_add", value, vectors[(1 << shift) + 1], vectors[k], mode=mode)
            else:
                first = b.vec(a, value, vectors[k], mode=mode)
                shifted = b.vec(d, value, vectors[shift], mode=mode)
                value = b.vec(op, first, shifted, mode=mode)
        return value

    shared_top, shared_writers = b.top, dict(b.writer)
    extent = shared_top
    address_ports = {}
    for mode in MODES:
        # The guarded programs are exclusive. Their private physical banks
        # may reuse addresses and each branch receives the same proven live-ins.
        b.top = shared_top
        b.writer = dict(shared_writers)
        paired = mode != "address"
        address = anchor if paired else b.vec("multiply_add", low6, stride4, anchor, mode=mode)
        node7, node8 = b.fresh(VLEN), b.fresh(VLEN)
        children = []
        for lane in range(VLEN):
            packet = b.fresh(VLEN, dead_padding=5 if paired else 0)
            b.add("load", ("vload", packet, address + lane), mode=mode, after=stores["address"])
            if paired:
                predicates = b.fresh(3, dead_padding=5)
                for port in range(3):
                    b.scalar("+", low6 + lane, zero, mode, dest=predicates + port)
                picked = b.select(predicates, packet + 1, packet + 5, mode=mode)
                root, left, right = range(picked, picked + 3)
            else:
                root, left, right = range(packet + 5, packet + 8)
            b.scalar("^", root, mix7 + lane, mode, dest=node7 + lane)
            children.append((left, right))
        hash7 = hash_vec(node7, mode, lazy=True)
        h7 = b.vec("&", hash7, one_vec, mode=mode)
        for lane, (left, right) in enumerate(children):
            child = b.fresh()
            b.add("flow", ("select", child, h7 + lane, left, right), mode=mode)
            b.scalar("^", child, hash7 + lane, mode, dest=node8 + lane)
        hash8 = hash_vec(node8, mode)
        l8 = b.vec("^", b.vec("&", hash8, one_vec, mode=mode), one_vec, mode=mode)

        if mode == "late-palette":
            base = b.select(l8, vectors[-1537], vectors[-1536], mode=mode)
            partial = b.vec("multiply_add", h7, neg2, base, mode=mode)
            bias = b.vec("multiply_add", low6, stride4, partial, mode=mode)
            addr9 = b.vec("+", anchor, bias, mode=mode)
        else:
            yes = b.select(h7, vectors[-1539], vectors[-1537], mode=mode)
            no = b.select(h7, vectors[-1538], vectors[-1536], mode=mode)
            bias = b.select(l8, yes, no, mode=mode)
            if mode == "late-fma":
                partial = b.vec("+", anchor, bias, mode=mode)
                addr9 = b.vec("multiply_add", low6, stride4, partial, mode=mode)
            else:
                addr9 = b.vec("+", address, bias, mode=mode)

        def read_node(address, state, *, switched=False):
            mixed = b.fresh(VLEN)
            for lane in range(VLEN):
                packet = b.fresh(VLEN)
                b.add("load", ("vload", packet, address + lane), mode=mode)
                node = packet + 7
                if switched:
                    node = b.fresh()
                    b.add("flow", ("select", node, low6 + lane, packet + 3, packet + 7), mode=mode)
                b.scalar("^", node, state + lane, mode, dest=mixed + lane)
            return mixed

        hash9 = hash_vec(read_node(addr9, hash8, switched=mode == "late-window"), mode)
        bit9 = b.vec("^", b.vec("&", hash9, one_vec, mode=mode), one_vec, mode=mode)
        bias10 = b.select(bit9, bias10_one, bias10_zero, mode=mode)
        if mode == "late-window":
            corrected = b.select(bit9, bias10_one_shift, bias10_zero_shift, mode=mode)
            bias10 = b.select(low6, corrected, bias10, mode=mode)
        addr10 = b.vec("multiply_add", addr9, two_vec, bias10, mode=mode)
        node10 = read_node(addr10, hash9)
        address_ports[mode] = addr9, addr10
        for column, word in enumerate((hash7, hash8, hash9, node10)):
            b.add("store", ("vstore", 112 + column, word), mode=mode)
        extent = max(extent, b.top)
    b.top = extent
    return b, address_ports


def replay(builder, tape, cut_data, address_ports, mode):
    import problem
    from upstream.tests import frozen_problem

    replays = 0
    for abi in (problem, frozen_problem):
        for seed in SEEDS:
            rng = random.Random(seed)
            tree = abi.Tree(10, [rng.randrange(1 << 30) for _ in range(2047)])
            inp = abi.Input([0] * 256, [rng.randrange(1 << 30) for _ in range(256)], 16)
            image = abi.build_mem_image(tree, inp)
            slab, values = image[5:7]
            d5, d7 = cut_data[abi.__name__, seed]
            for offset, packet in zip(D5_OFFSETS, d5, strict=True):
                start = image[4] + offset
                image[start : start + VLEN] = packet
            machine = abi.Machine(image, tape, abi.DebugInfo({}))
            scratch = machine.cores[0].scratch
            scratch[: builder.top] = [rng.randrange(1 << 32) for _ in range(builder.top)]
            scratch[104:109] = [0, 1, MASK - 3, 2, 5]
            scratch[112:118] = [values + 8 * field for field in range(6)]
            for pack, payload in enumerate(d7):
                scratch[pack * VLEN : (pack + 1) * VLEN] = payload
            wanted = list(image)
            expected_addresses = []
            wanted[slab : slab + VLEN * STAGED_PACKS] = scratch[: VLEN * STAGED_PACKS]
            for lane in range(VLEN):
                parent, h5, b6 = (lane >> 2) & 1, (lane >> 1) & 1, lane & 1
                scratch[32 + lane] = image[4] + D5_OFFSETS[parent]
                scratch[48 + lane] = h5
                scratch[56 + lane] = (rng.randrange(1 << 31) << 1) | b6
                anchor = d5[parent][4 if h5 else 3]
                p7 = anchor - 4 * b6
                words = wanted[p7 + 5 : p7 + 8]
                root, left, right = words
                v7 = abi.myhash(scratch[64 + lane] ^ root) ^ PACK_MASK
                h7 = v7 & 1
                v8 = abi.myhash(v7 ^ (left if h7 else right))
                l8 = (v8 & 1) ^ 1
                p9 = (p7 - 1536 - 2 * h7 - l8) & MASK
                v9 = abi.myhash(v8 ^ wanted[p9 + 7])
                b9 = (v9 & 1) ^ 1
                p10 = (2 * p9 + 9 - image[4] - b9) & MASK
                node10 = v9 ^ wanted[p10 + 7]
                expected_addresses.append((p9 + 4 * b6 if mode == "late-window" else p9, p10))
                data5 = d5[parent]
                live = v7, v8, v9, node10, scratch[40 + lane] ^ data5[2], scratch[120 + lane] ^ data5[0 if h5 else 1]
                for column, expected in enumerate(live):
                    wanted[values + 8 * column + lane] = expected
            machine.run()
            require(machine.cycle == len(tape), "lowered makespan differs")
            for lane, expected in enumerate(expected_addresses):
                require(tuple(scratch[base + lane] for base in address_ports) == expected, "internal pointer differs")
            require(machine.mem == wanted, f"wrong result or protected frame on ABI {image[4]} seed {seed}")
            replays += 1
    return replays


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    args = parser.parse_args()
    raw = args.source.read_bytes()
    decoded = json.loads(gzip.decompress(raw) if raw.startswith(b"\x1f\x8b") else raw)
    tape = decoded["instrs"] if isinstance(decoded, dict) else decoded
    require(sha256(wire(tape)).hexdigest() == DUAL16_SHA, "unexpected ordered dual16 tape")
    sites = source_sites(tape)
    require(len(sites) == 32, "unexpected address cohort")
    source_receipts, cut_data = source_check(tape, sites)
    palette = palette_observers(tape, sites, cut_data)
    b, address_ports = fixture()
    arms = {}
    control = None
    for mode in (*MODES, None):
        result, lowered = solve(b, mode, MODES, capture_hint=mode == "address")
        if "hint" in result:
            control = result.pop("hint")
        if lowered is not None:
            result["replays"] = replay(b, lowered, cut_data, address_ports[result["selected"]], result["selected"])
        arms[mode or "open"] = result
    require(control is not None, "original arm did not supply the completion hint")
    seeded, lowered = solve(b, None, MODES, hint=control)
    if lowered is not None:
        seeded["replays"] = replay(b, lowered, cut_data, address_ports[seeded["selected"]], seeded["selected"])
    arms["open-with-control-hint"] = seeded
    fixed_union_bound = min(arms[name]["bound"] for name in MODES)
    witness_counts = [row["objective"] for row in arms.values() if row.get("replays", 0) > 0]
    require(witness_counts and fixed_union_bound <= min(witness_counts), "inconsistent matched arm bounds")
    print(
        json.dumps(
            {
                "source_sha256": DUAL16_SHA,
                "source_payloads": source_receipts,
                "palette": palette,
                "physical_scratch_extent": b.top,
                "arms": arms,
                "union_bound_from_fixed_arms": fixed_union_bound,
                "union_best_replayed_witness": min(witness_counts),
            },
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
