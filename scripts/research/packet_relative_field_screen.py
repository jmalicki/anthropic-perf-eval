"""Check the relative D5-to-D7 address alternatives on the pinned native affine tape."""

import argparse
from collections import Counter
from functools import partial
from hashlib import sha256
import json
import random
from pathlib import Path

MASK = (1 << 32) - 1
TAPE_SHA = "4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b"


def source(op, position):
    return op["srcs"][position]["VReg"]["id"]


def constant(defs, register):
    op = defs.get(register)
    if op is None:
        return None
    opcode = op["opcode"]
    if opcode in ("const", "const_choice"):
        return op["srcs"][0]["Imm"] & MASK
    if opcode == "vbroadcast":
        return constant(defs, source(op, 0))
    if opcode == "==" and op["srcs"][0] == op["srcs"][1]:
        return 1
    if opcode not in ("+", "-", "<<"):
        return None
    left, right = (constant(defs, source(op, i)) for i in range(2))
    if left is None or right is None:
        return None
    return {"+": lambda: left + right, "-": lambda: left - right, "<<": lambda: left << (right & 31)}[opcode]() & MASK


def bias_parts(defs, register):
    broadcast = defs[register]
    assert broadcast["opcode"] == "vbroadcast"
    subtract = defs[source(broadcast, 0)]
    assert subtract["opcode"] == "-"
    header_product = defs[source(subtract, 1)]
    assert header_product["opcode"] == "*" and constant(defs, source(header_product, 1)) == 3
    return constant(defs, source(subtract, 0)), source(header_product, 0)


def verify_carry(ssa):
    ops = ssa["ssa_ops"]
    defs = {int(op["dest"][1:].split("_")[0]): op for op in ops if op.get("dest")}
    header = next(op for op in ops if op["source_info"]["phase"] == "init" and op["opcode"] == "vload")
    assert source(header, 0) == 0
    indices = ssa["vector_group_lanes"][header["dest"][1:].split("_")[0]][5]
    groups = set()
    rank_fmas = set()
    for op in ops:
        loc = op["source_info"]
        if loc["round"] != 7 or loc["phase"] != "tree_access" or op["opcode"] != "multiply_add":
            continue
        if constant(defs, source(op, 1)) != MASK - 2:
            continue
        middle = defs[source(op, 2)]
        assert middle["opcode"] == "multiply_add" and constant(defs, source(middle, 1)) == 4
        bias = defs[source(middle, 2)]
        assert bias["opcode"] == "vselect"
        assert bias_parts(defs, source(bias, 1)) == (27, indices)
        assert bias_parts(defs, source(bias, 2)) == (33, indices)
        high, low = source(bias, 0), source(op, 0)
        for bit in (high, low):
            definition = defs[bit]
            assert definition["opcode"] == "&"
            assert any(constant(defs, source(definition, side)) == 1 for side in range(2))
        for prior in ops:
            if prior["cycle"] > op["cycle"] or prior["opcode"] != "multiply_add" or source(prior, 2) != low:
                continue
            left, right = source(prior, 0), source(prior, 1)
            if (left == high and constant(defs, right) == 2) or (right == high and constant(defs, left) == 2):
                rank_fmas.add(loc["group"])
        assert loc["group"] not in groups
        groups.add(loc["group"])
    assert groups == set(range(32))
    return len(rank_fmas), sorted(
        op["cycle"]
        for op in ops
        if op["source_info"]["round"] == 7 and op["source_info"]["phase"] == "tree_access" and op["opcode"] == "vselect"
    )


def geometry(ssa, options):
    records = options["packet_records"]
    assert all(set(record) == {"depth", "offset", "fields", "lease_values"} for record in records)
    assert [(x["depth"], x["offset"], x["fields"]) for x in records] == [
        (3, 0, [2, 0, 1]),
        (5, 24, [2, 0, 1]),
        (7, 120, [2, 0, 1]),
    ]
    starts = {x["depth"]: [x["offset"] + 3 * r for r in range(1 << x["depth"])] for x in records}
    live = {start + word for roots in starts.values() for start in roots for word in range(3)}
    fetched = {start + word for roots in starts.values() for start in roots for word in range(8)}
    slab = set(range(512))
    assert live == set(range(504)) and fetched == set(range(509))
    fetch_cycles = {}
    for rnd in (3, 5, 7, 14):
        dates = [
            op["cycle"]
            for op in ssa["ssa_ops"]
            if op["opcode"] == "vload"
            and op["source_info"]["phase"] == "tree_access"
            and op["source_info"]["round"] == rnd
        ]
        assert len(dates) == 256
        fetch_cycles[rnd] = [min(dates), max(dates)]
    staging = [
        op["cycle"] for op in ssa["ssa_ops"] if op["opcode"] == "vstore" and op["source_info"]["phase"] == "load_data"
    ]
    assert len(staging) == 63 and max(staging) == 103
    tail = sorted(slab - live)
    rank_bits = 5
    packed = sum(rank << (rank_bits * rank) for rank in range(32))
    assert all(((packed >> (rank_bits * r)) & 31) == r for r in range(32))
    assert all(max(starts[5]) + 8 <= at for at in tail)
    return {
        "table_payload_words": len(live),
        "within_slab_never_fetched": sorted(slab - fetched),
        "unused_payload_offsets": tail,
        "one_word_per_d5_record_overage": len(starts[5]) - len(tail),
        "packed_ordinal_words": (32 * rank_bits + 31) // 32,
        "d5_read_end_exclusive": max(starts[5]) + 8,
        "fetch_cycles": fetch_cycles,
        "staging_last_cycle": max(staging),
    }


def check_representations():
    cases = 0
    packed_bias = sum((3 * digit) << (4 * digit) for digit in range(4))
    for indices in (2054, 2055):
        for rank in range(32):
            parent = indices + 24 + 3 * rank
            for hi in (0, 1):
                for lo in (0, 1):
                    digit = 2 * hi + lo
                    old = (4 * parent + (27 if hi else 33) - 3 * indices - 3 * lo) & MASK
                    shared = (4 * parent + 33 - 3 * indices - 3 * digit) & MASK
                    decoded = (packed_bias >> (4 * digit)) & 15
                    assert old == shared == (4 * parent + 33 - 3 * indices - decoded) & MASK
                    assert old == indices + 120 + 3 * (4 * rank + 3 - digit)
                    assert indices <= old < old + 8 <= indices + 512
                    cases += 1
    return cases


def port_screen(issues, ready_ranks):
    assert ready_ranks == 0 and issues["flow"] == 861 and issues["load"] == 1655
    assert issues["alu"] + 8 * issues["valu"] == 52655
    # full selects: one fewer VALU, two more FLOWs, and two adjusted scalar-bias
    # vectors derived from the existing bias scalars and stored scalar 3.
    # rank path: form the two-bit rank, apply the bias, and issue the carry FMA.
    rows = []
    for full in range(33):
        for rank in range(33 - full):
            flow = issues["flow"] + 2 * full - rank
            delta = -8 * full + 8 * rank + (18 if full else 0)
            rows.append((flow, delta, full, rank))
    return {
        "full_bias_shared_arithmetic_lanes": 18,
        "least_arithmetic_change_at_860": min((d, f, r) for flow, d, f, r in rows if flow <= 860),
        "least_arithmetic_change_at_883": min((d, f, r) for flow, d, f, r in rows if flow <= 883),
        "all_full_bias_flow_issues": issues["flow"] + 64,
        "standalone_rank_load_overage_at_860": issues["load"] + 256 - 2 * 860,
    }


def descriptor_lease(tape, ssa, bias_dates):
    # The final three Values words are outside every packet read window.
    # Release the entire initial-input phase before borrowing one.
    ops = ssa["ssa_ops"]
    first = 1 + max(
        op["cycle"]
        for op in ops
        if op["opcode"] in ("vload", "load") and op["source_info"]["phase"] in ("init", "load_data")
    )
    end = min(op["cycle"] for op in ops if op["opcode"] == "vstore" and op["source_info"]["phase"] == "store_data")
    assert (first, end) == (104, 770)

    def free(engine, cap, release):
        return next(tick for tick in range(release, end) if len(tape[tick].get(engine, ())) < cap)

    late_flow = free("flow", 1, first)
    assert all(len(tape[tick].get("load", ())) == 2 for tick in range(late_flow + 2, end))
    # Pay for two literals and a real scalar add instead of granting free
    # address setup. Constructing constants can precede the lease.
    offset = free("load", 2, 1)
    literal = free("load", 2, offset + 1)
    address = free("alu", 12, offset + 1)
    store = free("store", 2, max(first, address + 1, literal + 1))
    reload = free("load", 2, store + 1)
    assert all(len(tape[tick].get("valu", ())) == 6 for tick in range(reload + 1, end))
    header = next(op for op in ops if op["source_info"]["phase"] == "init" and op["opcode"] == "vload")
    values_id = ssa["vector_group_lanes"][header["dest"][1:].split("_")[0]][6]
    values_address = ssa["vreg_to_addr"][f"VReg {{ id: {values_id}, width: Scalar }}"]
    physical = ssa["ops"]

    def key(tick, engine, slot):
        return (tick, engine, slot[0], tuple(map(int, slot[1:])))

    assert Counter(key(op["cycle"], op["engine"], op["slot"]) for op in physical) == Counter(
        key(tick, engine, slot)
        for tick, bundle in enumerate(tape)
        for engine, slots in bundle.items()
        for slot in slots
    )
    assert [(op["cycle"], op["id"]) for op in physical if op["cycle"] < address and values_address in op["writes"]] == [
        (0, header["id"])
    ]
    high = max(word for op in physical for word in op["reads"] + op["writes"])
    assert high == ssa["max_addr"] and high + 4 < ssa["scratch_size"]
    offset_reg, literal_reg, pointer_reg, loaded_reg = range(high + 1, high + 5)
    packed = sum((3 * digit) << (4 * digit) for digit in range(4))
    patched = [{e: list(slots) for e, slots in bundle.items()} for bundle in tape]
    for tick, engine, slot in (
        (offset, "load", ["const", offset_reg, 253]),
        (literal, "load", ["const", literal_reg, packed]),
        (address, "alu", ["+", pointer_reg, values_address, offset_reg]),
        (store, "store", ["store", pointer_reg, literal_reg]),
        (reload, "load", ["load", loaded_reg, pointer_reg]),
    ):
        patched[tick].setdefault(engine, []).append(slot)
    return {
        "values_offset": 253,
        "borrow_window": [first, end],
        "added_scalar_issues": {"alu": 1, "load": 3, "store": 1},
        "ticks": {
            "offset_literal": offset,
            "packed_literal": literal,
            "address": address,
            "store": store,
            "reload": reload,
        },
        "earliest_late_flow_address": late_flow,
        "late_flow_address_has_no_reload_slot": True,
        "no_spare_valu_after_scalar_reload_through_lease": True,
        "original_bias_sites_after_scalar_ready": sum(t > reload for t in bias_dates),
        "full_memory_replays": replay_lease(tape, patched, loaded_reg, packed),
    }


def replay_lease(tape, patched, loaded, packed):
    import problem
    from upstream.tests import frozen_problem

    simulators = (
        (
            frozen_problem,
            partial(frozen_problem.Machine, debug_info=frozen_problem.DebugInfo(scratch_map={}), n_cores=1),
        ),
        (problem, partial(problem.Machine, debug_info=problem.DebugInfo(scratch_map={}), n_cores=1)),
    )
    replays = []
    for simulator, machine in simulators:
        for seed in (123, 9241):
            random.seed(seed)
            tree = simulator.Tree.generate(10)
            memory = simulator.build_mem_image(tree, simulator.Input.generate(tree, 256, 16))
            runs = []
            for program in (tape, patched):
                m = machine(list(memory), program)
                m.enable_pause = m.enable_debug = False
                m.run()
                assert m.cycle == 883
                runs.append(m)
            baseline, changed = runs
            assert baseline.mem == changed.mem
            assert changed.cores[0].scratch[loaded] == packed
            replays.append({"header_words": memory[4], "seed": seed, "cycles": changed.cycle})
    return replays


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    archive = args.archive
    tape = json.loads((archive / "native.kernel.json").read_bytes())["instrs"]
    result = json.loads((archive / "result.json").read_bytes())
    assert sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest() == result["tape_sha256"] == TAPE_SHA
    issues = Counter(engine for bundle in tape for engine, slots in bundle.items() for _ in slots)
    assert dict(issues) == result["issues"]
    ssa = json.loads((archive / "native.ssa.json").read_bytes())
    ready, bias_dates = verify_carry(ssa)
    assert len(bias_dates) == 32
    out = {
        "tape_sha256": TAPE_SHA,
        "geometry": geometry(ssa, result["options"]),
        "equal_address_cases_both_headers": check_representations(),
        "existing_matching_rank_fmas": ready,
        "shared_descriptor_lease": descriptor_lease(tape, ssa, bias_dates),
        "port_screen": port_screen(issues, ready),
    }
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
