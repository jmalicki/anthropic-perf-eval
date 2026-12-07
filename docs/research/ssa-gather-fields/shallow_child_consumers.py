"""Audit child fields outside the packed lookup grammar on the banked 888 tape."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
from itertools import product
import json
from pathlib import Path

import numpy as np

from discover import Index, OutsideGrammar, destination
from packed_lookup import Consumers
from packed_placement import Physical, WIDTH, require
from verification.kernel_dataflow import normalize_ssa_placement, ssa_values
from verification.ssa_equivalence import Layout, NormTerms, _TemporalMemory, recorded_shape

SSA_SHA = "223cdc2f2ba31b22ae06508f7117579a18b08062ff258d45afabf5d746bb4e10"
KERNEL_SHA = "60f8f2cc2f33750e479681a719ea42aba96dbcf7424dbde320a8732b5b2782de"


def finite_address(index, address):
    try:
        parents, bits = index.leaves(address)
        if parents or len(bits) != 3:
            return False
        arms = [index.arm(address, None, dict(zip(bits, mask, strict=True))) for mask in product((0, 1), repeat=3)]
    except OutsideGrammar:
        return False
    return len({arm.offset for arm in arms}) == WIDTH and len({arm.terms for arm in arms}) == 1


def xor_port(physical, ssa_xor, load, field):
    ref = physical.refs[ssa_xor["id"]]
    slot = physical.slot(ref)
    word = int(physical.slot(load)[1]) + field
    require(ref[1] == "alu" and slot[0] == "^", "expected a scalar XOR")
    dst, left, right = map(int, slot[1:])
    require((left == word) != (right == word) and physical.reaches(word, ref[0]) == load, "wrong XOR field input")
    bias = right if left == word else left
    bias_def = physical.reaches(bias, ref[0])
    require(bias_def is not None, "uninitialized XOR bias")
    return ref, dst, (bias, bias_def)


def match_group(index, consumers, physical, positions):
    require(len(positions) == WIDTH, "expected eight loads per packet group")
    selectors, roots, raw = set(), [], []
    known_lanes = 0
    for lane, pos in enumerate(positions):
        op = index.ops[pos]
        load = physical.refs[op["id"]]
        require(load[1] == "load" and physical.slot(load)[0] == "vload", "wrong physical load")
        out = destination(op)
        ports = [consumers.uses[out, k] for k in range(WIDTH)]
        require(all(len(p) == 1 for p in ports[:3]) and not any(ports[3:]), "unexpected field consumers")
        if all(index.ops[p[0][0]]["opcode"] == "demanded_packet_select" for p in ports[:2]):
            consumers.ports(pos)
            known_lanes += 1
            continue
        require([p[0][1] for p in ports[:3]] == [1, 1, 0], "unexpected XOR operand order")
        xors = [index.ops[p[0][0]] for p in ports[:3]]
        require(all(x["opcode"] == "^" for x in xors), "unexpected shallow use family")
        arms = [xor_port(physical, xors[k], load, k) for k in (0, 1)]
        require(arms[0][2] == arms[1][2], "child arms use different physical bias versions")
        root, _, _ = xor_port(physical, xors[2], load, 2)
        roots.append(root)
        sels = []
        for k, (xor, dst, _) in enumerate(arms):
            [(consumer_pos, port)] = consumers.uses[destination(xors[k]), 0]
            select = index.ops[consumer_pos]
            require(select["opcode"] == "select_choice" and port == k + 1, "child field permuted at mux input")
            mux = physical.refs[select["id"]]
            low = physical.slot(mux)
            require(mux[1] == "flow" and low[0] == "vselect", "unsupported mux encoding")
            require(int(low[k + 3]) + lane == dst and physical.reaches(dst, mux[0]) == xor, "wrong mux lane")
            sels.append(select)
        require(sels[0] == sels[1], "child arms terminate in different muxes")
        selects_at = physical.refs[sels[0]["id"]]
        selectors.add(selects_at)
        raw.append((load, xors[0]["id"], xors[1]["id"], xors[2]["id"], sels[0]["id"]))
    if known_lanes:
        require(known_lanes == WIDTH, "mixed child select patterns within group")
        return None
    require(len(selectors) == 1, "expected one full group mux")
    return raw, roots, next(iter(selectors))


def store_reach(physical, starts):
    """Conservative instruction-level reachability along physical scratch RAW edges."""
    pending = list(starts)
    visited = set()
    stores = set()
    while pending:
        ref = pending.pop()
        if ref in visited:
            continue
        visited.add(ref)
        if ref[1] == "store":
            stores.add(ref)
        for word in physical.effects[ref][0]:
            pending.extend(physical.users[word, ref])
    return stores


def audit(source, kernel):
    logical = normalize_ssa_placement(source)
    index = Index(logical)
    consumers = Consumers(index, logical)
    physical = Physical(source, kernel["instrs"])
    groups = defaultdict(list)
    known = Counter()
    seeds = []
    live_raw_fields = 0
    direct_mux_layouts = 0
    for address, positions in index.gathers.items():
        if not finite_address(index, address):
            continue
        annotation = index.ops[positions[0]]["source_info"]
        round_no, group = annotation["round"], annotation["group"]
        match = match_group(index, consumers, physical, positions)
        if match is None:
            known[round_no] += 1
            continue
        raw, roots, mux = match
        seeds.extend([*roots, mux])
        loads = [entry[0] for entry in raw]
        raw_bases = [int(physical.slot(ref)[1]) for ref in loads]
        live_raw_fields += sum(
            physical.reaches(base + field, mux[0]) == ref
            for base, ref in zip(raw_bases, loads, strict=True)
            for field in (0, 1)
        )
        direct_mux_layouts += raw_bases == list(range(raw_bases[0], raw_bases[0] + WIDTH))
        selector_id = raw[0][-1]
        groups[round_no].append(
            {
                "group": group,
                "mux": selector_id,
                "pairs": [row[1:-1] for row in raw],
                "loads": [index.ops[pos]["id"] for pos in positions],
            }
        )

    require(known == {3: 8, 14: 8}, "recognized parity-select groups differ")
    require({r: len(rows) for r, rows in groups.items()} == {3: 24, 14: 24}, "missing-family count differs")
    predicates = {
        row["mux"]: physical.ssa[row["mux"]]["srcs"][0]["VReg"]["id"] for rows in groups.values() for row in rows
    }
    stores = store_reach(physical, seeds)
    return (
        logical,
        groups,
        predicates,
        {
            "known_by_round": known,
            "pre_xor_mux_groups": {r: sorted(row["group"] for row in rows) for r, rows in groups.items()},
            "pre_xor_mux_counts": {"vload": 384, "root_xor": 384, "child_arm_xor": 768, "vselect": 48},
            "scratch_reachable_stores": dict(sorted(Counter(physical.slot(ref)[0] for ref in stores).items())),
            "original_store_slots": sum(ref[1] == "store" for ref in physical.effects),
            "raw_child_fields_live_at_mux": live_raw_fields,
            "raw_arm_pairs_packed_for_one_mux": direct_mux_layouts,
            "example_groups": {r: min(rows, key=lambda row: row["group"]) for r, rows in groups.items()},
        },
    )


def check_predicates_and_inputs(logical, groups, predicates):
    shape = recorded_shape(logical)
    require(shape is not None, "missing compiler input shape")
    # Only the actual common-bias and arm inputs are needed here. Full temporal
    # memory equality is checked separately on the compiler-produced control.
    by_id = {op["id"]: op for op in logical["ssa_ops"]}
    result = []
    for upstream in (False, True):
        layout = Layout.from_params(*shape, upstream=upstream)
        terms = NormTerms(layout, np.empty((0, layout.mem_size), dtype=np.uint64), temporal_memory=True)
        values = ssa_values(logical, terms, _TemporalMemory(terms))
        require(not terms.traps, "invalid ordered memory source")
        boolean_lanes = 0
        for rows in groups.values():
            for row in rows:
                for lane, (true_id, false_id, _) in enumerate(row["pairs"]):
                    a, b = [by_id[i]["srcs"] for i in (true_id, false_id)]
                    (left, raw_true), (right, raw_false) = [
                        [values.values[arg["VReg"]["id"]][0] for arg in operands] for operands in (a, b)
                    ]
                    require(left == right, "unshared logical bias at mux")
                    pred = values.values[predicates[row["mux"]]][lane]
                    require(terms.is_bool(pred), "mux predicate is not Boolean")
                    mux = destination(by_id[row["mux"]])[0]
                    original = values.values[mux][lane]
                    # Compare each Boolean arm separately. This keeps the proof
                    # valid even if equivalent memory-select terms use different
                    # normal forms in the full mux and in the factored term.
                    true = values.values[destination(by_id[true_id])[0]][0]
                    false = values.values[destination(by_id[false_id])[0]][0]
                    require(terms.select(pred, true, false) == original, "wrong original mux inputs")
                    for arm in (0, 1):
                        control = terms.const(arm)
                        before = terms.select(control, true, false)
                        after = terms.binop("^", left, terms.select(control, raw_true, raw_false))
                        require(before == after, "XOR factoring changed an active arm")
                    boolean_lanes += 1
        result.append({"header_words": layout.forest_p, "both_factored_arms_verified": boolean_lanes})
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ssa", type=Path)
    parser.add_argument("kernel", type=Path)
    args = parser.parse_args()
    high, low = args.ssa.read_bytes(), args.kernel.read_bytes()
    require(sha256(high).hexdigest() == SSA_SHA and sha256(low).hexdigest() == KERNEL_SHA, "source hash differs")
    logical, groups, predicates, result = audit(json.loads(high), json.loads(low))
    result["header_checks"] = check_predicates_and_inputs(logical, groups, predicates)
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
