"""Compare the stored word roles and retained issue cohorts in the fast banks."""

import argparse
import gzip
import json
import sys
from collections import Counter, defaultdict
from functools import cache
from itertools import product
from hashlib import sha256
from pathlib import Path

import numpy as np

from solver.count_bounds.affine_gather_sources import Affine, Index, destination, register
from verification.kernel_dataflow import check, format_report, normalize_ssa_placement, ssa_values
from verification.ssa_equivalence import Layout, NormTerms, _TemporalMemory

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "target860-resource"))
from continuation_capacity import operands, origin_tracker, read_trace  # noqa: E402

FAST = {
    887: (
        "570fc444bdcb4525f70d55f2a1eeab62ce66e75ceae71f0536091045a1afe93a",
        "772aca7cc1426869aa4c49f37277aeca5dcbe6d212abb94c0d0c5dcce2ee589a",
    ),
    886: (
        "0f5fc70426b2880b0385e1ef33e1eadfd146e5437dd9f88726fe7e58220df3cf",
        "de3c98880720f31de60a3457affb16b4d2e3efcfa38d977d4dc3d6aec0951b80",
    ),
}
VIEW = "bba2a0e8021c20823c267ad3ae0172b9a299e089d0f139b005ee528f9aeecd36"
GATHER_ROUNDS = (3, 5, 8, 9, 10, 14)


def pinned(path, digest):
    data = path.read_bytes()
    if path.suffix == ".gz":
        data = gzip.decompress(data)
    if sha256(data).hexdigest() != digest:
        raise ValueError(f"{path} differs from pinned export {digest}")
    return json.loads(data)


def location(op):
    region = op.get("region") or {}
    return region.get("round"), region.get("group")


def live_ops(source):
    return [op for op in source["ssa_ops"] if op["cycle"] >= 0]


def packet_storage(source, index, abi, holds_pointers):
    """Authenticate the D5 supplier words and count the specific setup issues."""
    layout = Layout.from_params(16, 256, 10, upstream=abi == 7)
    terms = NormTerms(layout, np.empty((0, layout.mem_size), dtype=np.uint64), temporal_memory=True)
    prefix = source["ssa_ops"]
    # Setup producers appear before runtime in SSA order. The prefix also
    # keeps the source view's opaque padding outside this independent audit.
    cut = next(i for i, op in enumerate(prefix) if op.get("vstore_view") is not None) if holds_pointers else len(prefix)
    values = ssa_values(source | {"ssa_ops": prefix[:cut]}, terms, _TemporalMemory(terms)).values
    assert not terms.traps
    words = {}
    for op in live_ops(source):
        if op["opcode"] != "vstore" or (op.get("source_info") or {}).get("phase") != "load_data":
            continue
        base = terms.const_value(values[register(op["srcs"][0])[0]][0])
        if base is None or not layout.indices_p <= base < layout.indices_p + 224:
            continue
        vector = register(op["srcs"][1])[0]
        lanes = source["vector_group_lanes"][str(vector)]
        assert len(lanes) == 8
        for lane, reg in enumerate(lanes):
            assert base + lane not in words
            words[base + lane] = reg, "scalar"
    assert len(words) == 224
    makers = Counter()
    raw_loads, displacement_literals = set(), set()
    field_nodes = ((2, 0), (3, 2), (4, 1), (5, 3)) if holds_pointers else ((6, 3), (4, 1), (5, 2), (3, 0))
    for row in range(32):
        for field, node in field_nodes:
            word = words[layout.indices_p + 7 * row + field]
            op = index.op(word)
            makers[f"{op['engine']} {op['opcode']}"] += 1
            expected = layout.forest_p + 127 + 4 * row + node
            args = [register(arg) for arg in op["srcs"] if "VReg" in arg]
            if holds_pointers:
                assert terms.const_value(values[word[0]][0]) == expected
                if op["engine"] == "alu":
                    for reg in args:
                        if reg in index.defs and index.op(reg)["opcode"] == "const_choice":
                            displacement_literals.add(index.op(reg)["id"])
            else:
                assert (op["engine"], op["opcode"]) == ("alu", "^")
                raw, mask = args
                assert index.constant(mask) == 0xB55A4F09
                owner, lane = index.owners[raw[0]]
                original = index.op(owner)
                assert original["opcode"] == "vload"
                base = terms.const_value(values[register(original["srcs"][0])[0]][0])
                assert base + lane == expected
                raw_loads.add(original["id"])
    physical_literal_loads = sum(op["id"] in displacement_literals and op["engine"] == "load" for op in source["ops"])
    return {
        "D5_vstores": len(words) // 8,
        "R7_field_makers": dict(makers),
        "R7_raw_static_VLOADs": len(raw_loads),
        "direct_pointer_displacement_literal_LOADs": physical_literal_loads,
    }


def route_shapes(source, view):
    groups = defaultdict(list)
    for op in live_ops(source):
        r, g = location(op)
        if g is not None and r in (5, 6, 7):
            groups[g].append(op)
    r6, r7, timing, flow = Counter(), Counter(), Counter(), Counter()
    r6_mixes, r7_mixes = Counter(), Counter()
    for ops in groups.values():
        child = [o for o in ops if location(o)[0] == 6]
        continuation = [o for o in ops if location(o)[0] == 7]
        for target, cohort in ((r6, child), (r7, continuation)):
            target.update(o["opcode"] for o in cohort if o["engine"] == "store" or o["opcode"] in ("load", "vload"))
        for r, cohort, mixes in ((6, child, r6_mixes), (7, continuation, r7_mixes)):
            flow[r] += sum(o["engine"] == "flow" for o in cohort)
            mixes.update(o["engine"] for o in cohort if o["opcode"] == "^" and o["region"]["kind"] != "hash")
        (bit,) = [op for op in child if op["opcode"] == "&" and op["region"]["kind"] == "index_step"]
        reachable = {bit["id"]: 0}
        for op in ops:
            pred = [(dep, 1) for dep in op.get("dep_ids", ())]
            pred.extend((edge["source"], edge["latency"]) for edge in op.get("mem_deps", ()))
            incoming = [reachable[op_id] + lag for op_id, lag in pred if op_id in reachable]
            if incoming:
                reachable[op["id"]] = max(incoming)
        (pointer,) = [op for op in continuation if op["opcode"] == "vload"]
        raw = [reachable[op["id"]] for op in continuation if op["opcode"] == "load"]
        timing[reachable[pointer["id"]], min(raw) if raw else 0] += 1
    assert len(groups) == 32
    expected = {(24, 25): 32} if view else {(4, 0): 32}
    assert timing == expected
    return {
        "R6_issues": dict(r6),
        "R7_issues": dict(r7),
        "R6_and_R7_flow": dict(flow),
        "R6_node_mix_XOR": dict(r6_mixes),
        "R7_node_mix_XOR": dict(r7_mixes),
        "local_minimum_lag_from_R6_bit": [[*pair, count] for pair, count in sorted(timing.items())],
    }


def d8_exit(source, index, trace_samples):
    """Prove the old raw addresses and count words with real D9 demand."""
    gather = {location(index.ops[sites[0]]): (address, sites) for address, sites in index.gathers.items()}
    consumers = defaultdict(list)
    for op in live_ops(source):
        for arg in op["srcs"]:
            if "VReg" in arg:
                consumers[register(arg)].append(op)
    normalize_calls = 0
    address_counts = Counter()
    for group in range(32):
        p5, _ = gather[5, group]
        p8, loads = gather[8, group]
        p9, r9_loads = gather[9, group]
        for site in r9_loads:
            output = destination(index.ops[site])
            assert output[1] == "vector" and not consumers[output]
            aliases = source["vector_group_lanes"][str(output[0])]
            assert len(aliases) == 8
            assert [lane for lane, alias in enumerate(aliases) if consumers[alias, "scalar"]] == [7]
        owners, bits = index.leaves(p8)
        assert owners == {p5} and len(bits) == 3
        owners, b8 = index.leaves(p9)
        assert owners == {p8} and len(b8) == 1
        p8_users = consumers[p8]
        assert len(p8_users) == 1
        p9_head = p8_users[0]
        assert p9_head["opcode"] == "multiply_add"
        direct_inputs = [register(index.ops[i]["srcs"][0]) for i in loads]
        for operand, i in zip(direct_inputs, loads, strict=True):
            assert {op["id"] for op in consumers[operand]} == {index.ops[i]["id"]}
        p8_op = index.op(p8)
        assert p8_op["opcode"] == "-"
        first_fma = index.op(register(p8_op["srcs"][0]))
        second_fma = index.op(register(first_fma["srcs"][2]))
        assert first_fma["opcode"] == second_fma["opcode"] == "multiply_add"
        assert index.op(register(second_fma["srcs"][2]))["opcode"] == "vselect"
        assert index.op(p9)["opcode"] == "multiply_add"
        assert index.op(register(index.op(p9)["srcs"][2]))["opcode"] == "vselect"
        address_counts.update({"VALU": 4, "FLOW": 2})

        (xor_source,) = [
            op
            for op in index.ops
            if location(op) == (8, group)
            and op["opcode"] == "^"
            and op["engine"] == "valu"
            and op["region"]["kind"].startswith("tree_access")
        ]
        assert index.constant(register(xor_source["srcs"][1])) == 0xB55A4F09
        encoded = tuple([int(xor_source["dest"][1:-2]), "vector"])
        assert not consumers[encoded]
        fields = source["vector_group_lanes"][str(encoded[0])]
        assert all(
            len(consumers[lane, "scalar"]) == 1 and consumers[lane, "scalar"][0]["opcode"] == "^" for lane in fields
        )
        normalize_calls += 1

        first = index.arm(p8, p5, dict.fromkeys(bits, 0))
        symbols = {name: scale for name, scale in first.terms}
        multiplier = symbols.pop("previous_address")
        assert (multiplier * 7) & 0xFFFFFFFF == 8
        (tree,) = [name for name, scale in symbols.items() if scale == 1]
        (indices,) = [name for name, scale in symbols.items() if (scale + multiplier) & 0xFFFFFFFF == 0]
        p5_parents, p5_bits = index.leaves(p5)
        (p3,) = p5_parents
        p3_parents, p3_bits = index.leaves(p3)
        assert not p3_parents and len(p3_bits) == 3 and len(p5_bits) == 2
        p3_arms = [index.arm(p3, None, dict(zip(p3_bits, bits, strict=True))) for bits in product(range(2), repeat=3)]
        assert p3_arms == [Affine(245 - 3 * rank, ((indices, 1),)) for rank in range(8)]
        for high_rank, parent in enumerate(p3_arms):
            for suffix in product(range(2), repeat=2):
                parent_read = index.arm(p5, p3, dict(zip(p5_bits, suffix, strict=True)))
                scale = dict(parent_read.terms)["previous_address"]
                rest = tuple((name, c) for name, c in parent_read.terms if name != "previous_address")
                actual = Affine(parent_read.offset, rest).plus(parent.scaled(scale))
                q5 = 4 * high_rank + 2 * suffix[0] + suffix[1]
                assert actual == Affine(217 - 7 * q5, ((indices, 1),))
        for suffix, triple in enumerate(product(range(2), repeat=3)):
            row = index.arm(p8, p5, dict(zip(bits, triple, strict=True)))
            assert row == Affine(255 - suffix, first.terms)
        for b in range(2):
            assert index.arm(p9, p8, {b8[0]: b}) == Affine(9 - b, (("previous_address", 2), (tree, 0xFFFFFFFF)))
    assert normalize_calls == 32
    layout = [(4 * rank + field) for rank in range(128) for field in range(3)]
    assert max(layout) == 510 and len(set(layout)) == 384
    r9_starts = set()
    for q5, b5, b6, b7, b8 in product(range(32), *(range(2) for _ in range(4))):
        rank7 = 127 - (4 * q5 + 2 * b5 + b6)
        r8 = 503 - 8 * q5 - 4 * b5 - 2 * b6 - b7
        r9 = 2 * r8 + 9 - b8
        assert r9 == 4 * rank7 + 507 - 2 * b7 - b8
        r9_starts.add(r9)
    assert r9_starts == set(range(504, 1016))
    assert all(sample["R9_vload_demanded_lanes"] == [7] for sample in trace_samples)
    return {
        "groups": 32,
        "raw_R8_address_and_raw_R9_address_issues": dict(address_counts),
        "exclusive_raw_R8_XOR_normalizations": normalize_calls,
        "D7_payload_words": len(layout),
        "D7_record_prefix_words": max(layout) + 1,
        "ideal_R9_replica_per_group": {"VALU": 2, "FLOW": 1},
        "steady_load_delta_per_group": {"already_R6_bank": 0, "formerly_register_R6": 1},
        "full_retained_load_cohort_with_D8_eliminated": 1600,
        "full_retained_cohort_plus_32_Values_and_48_D7_D8_setup_before_use": 1680,
        "setup_load_minimum_including_existing_R7_providers": 48,
        "setup_load_delta_after_credit_for_existing_R7_providers": 32,
        "retained_tail_load_floor_with_complete_staging": 861,
        "retained_tail_load_floor_without_setup_fence": 821,
    }


def longest_chain(observations, start, end, selectors=False):
    @cache
    def path(token):
        if token == start:
            return (start,)
        if token is None or token[0] <= start[0]:
            return ()
        _, opcode, values, sources, _ = observations[token]
        if selectors and opcode in ("select", "vselect"):
            sources = (sources[0], sources[1 if values[0] else 2])
        elif token[1] not in ("alu", "valu"):
            return ()
        longest = max((path(parent) for parent in sources), key=len, default=())
        return longest + (token,) if longest else ()

    result = path(end)
    assert result and all(a[0] < b[0] for a, b in zip(result, result[1:]))
    return result


def deadlines(tape, abi, seed):
    ledger, details = read_trace(tape, len(tape), seed, abi)
    obs = details["observations"]
    tails = Counter()
    cohorts = defaultdict(set)
    r9_demand = set()
    values = set()
    loads = ledger["load_address"]
    memory = ledger["memory"]
    data_origins = origin_tracker(loads, obs)
    for lane in range(256):
        rounds = [operands(details, rnd, lane) for rnd in range(16)]
        for rnd in range(14):
            longest_chain(obs, rounds[rnd][0], rounds[rnd + 1][2])
        (entry,) = [key for key in data_origins(rounds[0][2]) if loads[key][0] == memory[6] + lane]
        assert loads[entry][2] == "vload"
        values.add(entry[:3])
        for round_number in GATHER_ROUNDS:
            _, provider, _ = rounds[round_number]
            assert provider in ledger["load_address"] and obs[provider][1] == "vload"
            cohorts[round_number].add(provider[:3])
            if round_number == 9:
                r9_demand.add(provider[3])
            if round_number == 14:
                assert memory[5] <= loads[provider][0] < memory[5] + 256
        end = ledger["memory_versions"][ledger["memory"][6] + lane]
        payload = ledger["stores"][end][1]
        root14, _, _ = operands(details, 14, lane)
        root15, _, value15 = operands(details, 15, lane)
        drain = longest_chain(obs, root15, payload)
        value = longest_chain(obs, root14, value15)
        selector = longest_chain(obs, root14, root15, selectors=True)
        tails[1 + len(value) + len(drain), len(selector) + len(drain)] += 1
    assert all(len(ops) == 256 for ops in cohorts.values())
    assert len(set().union(*cohorts.values())) == 1536
    assert len(values) == 32 and values.isdisjoint(set().union(*cohorts.values()))
    assert tails == {(19, 21): 256}
    return {
        "abi": abi,
        "seed": seed,
        "local_gathers": {r: 256 for r in GATHER_ROUNDS},
        "value_tail": 19,
        "selector_tail": 21,
        "R9_vload_demanded_lanes": sorted(r9_demand),
        "Values_distinct_initial_VLOADs": len(values),
        "physical_issues": dict(Counter(issue[1] for issue in ledger["slots"])),
    }


def budget():
    # Fast R7 payload banks are retained at untouched sites unless the
    # optional register escape is granted. Give the new representation and
    # every other LOAD for free.
    original_gathers = 1536
    full = original_gathers + 256 + 64
    cap = 2 * (860 - 21)
    same_fallback = lambda g: original_gathers + 32 + 12 + 9 * g - min(g, 12)
    register_fallback = lambda g: same_fallback(g) - (32 - g)
    return {
        "full_route_issues": full,
        "full_route_raw_capacity_floor": (full + 1) // 2,
        "full_route_value_tail_floor": (full + 1) // 2 + 19,
        "full_route_selector_tail_floor": (full + 1) // 2 + 21,
        "full_route_excess_with_selector_at_860": full - cap,
        "max_partial_unchanged_fallback": max(g for g in range(33) if same_fallback(g) <= cap),
        "max_partial_with_free_register_fallback": max(g for g in range(33) if register_fallback(g) <= cap),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--banked-887", type=Path, required=True)
    parser.add_argument("--banked-886", type=Path, required=True)
    parser.add_argument("--paired-view-ssa", type=Path, required=True)
    args = parser.parse_args()
    report = {"load_relaxation": budget(), "fast": {}}
    for count, directory in [(887, args.banked_887), (886, args.banked_886)]:
        ssa_hash, tape_hash = FAST[count]
        source = normalize_ssa_placement(pinned(directory / "ssa.json", ssa_hash))
        kernel = pinned(directory / "kernel.json", tape_hash)
        physical = check(kernel, source)
        assert physical.ok, format_report(physical)
        index = Index(source)
        paths = [deadlines(kernel["instrs"], abi, seed) for abi in (7, 8) for seed in (123, 9241)]
        report["fast"][count] = {
            "kernel_sha256": tape_hash,
            "ssa_sha256": ssa_hash,
            "route": route_shapes(source, False),
            "D5": {abi: packet_storage(source, index, abi, False) for abi in (7, 8)},
            "retained_paths": paths,
            "D8_exit": d8_exit(source, index, paths),
        }
    source = normalize_ssa_placement(pinned(args.paired_view_ssa, VIEW))
    index = Index(source)
    report["paired_view"] = {
        "ssa_sha256": VIEW,
        "route": route_shapes(source, True),
        "D5": {abi: packet_storage(source, index, abi, True) for abi in (7, 8)},
    }
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
