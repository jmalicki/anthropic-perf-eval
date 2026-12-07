"""Check which R7 bank operands could also supply the next address."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
from itertools import product
import json
from pathlib import Path

import numpy as np

import problem
from problem import myhash
from upstream.tests import frozen_problem
from solver.count_bounds.affine_gather_sources import Affine, Index, destination, register
from verification.kernel_dataflow import check, format_report, normalize_ssa_placement, ssa_values
from verification.ssa_equivalence import Layout, NormTerms, _ConcreteTemporalMemory, _TemporalMemory

WIDTH = 8
COMPILER_COMMIT = "ae79f39fc32f9b5822d0f84e465d6028797af898"
PLAN_SHA256 = "1427d4601aa2dcbdc7402e5b2015b4fa6ae981a1bbec1887511d9a3f65f2a191"
SSA_SHA256 = "570fc444bdcb4525f70d55f2a1eeab62ce66e75ceae71f0536091045a1afe93a"
KERNEL_SHA256 = "772aca7cc1426869aa4c49f37277aeca5dcbe6d212abb94c0d0c5dcce2ee589a"


def band(op):
    region = op.get("region") or {}
    return region.get("round"), region.get("group")


def input_reg(op, number):
    return register(op["srcs"][number])


def predecessor(index, reg):
    if reg not in index.defs and reg[1] == "scalar":
        group, _ = index.owners[reg[0]]
        return group
    return reg


def ancestors(index, packed, reg):
    todo = [reg]
    done = set()
    while todo:
        reg = predecessor(index, todo.pop())
        if reg in done:
            continue
        done.add(reg)
        if reg in index.defs:
            todo.extend(register(arg) for arg in index.op(reg)["srcs"] if "VReg" in arg and arg["VReg"]["id"])
        else:
            todo.extend(packed[reg])
    return done


def cases(index):
    gathers = {band(index.ops[loads[0]]): (address, loads) for address, loads in index.gathers.items()}
    output = []
    packed = defaultdict(list)
    for lane, (vector, _) in index.owners.items():
        if (lane, "scalar") in index.defs:
            packed[vector].append((lane, "scalar"))
    for group in range(32):
        p5, loads = gathers[5, group]
        p8, _ = gathers[8, group]
        last = index.op(p8)
        assert last["opcode"] == "-"
        early, late = (input_reg(last, i) for i in range(2))
        parents, bits = index.leaves(p8)
        assert parents == {p5}
        assert bits[-1] == late
        assert [band(index.op(pred)) for pred in bits] == [(r, group) for r in (5, 6, 7)]
        assert ancestors(index, packed, early).isdisjoint({late})
        rows = [index.arm(p8, p5, dict(zip(bits, choice, strict=True))) for choice in product(range(2), repeat=3)]
        pivot, tree, indices = rows[0].terms
        assert pivot == ("previous_address", 3067833784) and tree[1] == 1 and indices[1] == 1227133512
        assert rows == [Affine(255 - i, rows[0].terms) for i in range(8)]
        assert index.leaves(early) == ({p5}, bits[:2])
        bank = [op for op in index.ops if band(op) == (7, group) and op.get("cycle", -1) >= 0]
        stores = [op for op in bank if op["opcode"] == "store"]
        reloads = [op for op in bank if op["opcode"] == "vload"]
        assert len(stores) == 32 and len(reloads) == 1
        reload = destination(reloads[0])
        assert reload in ancestors(index, packed, late)
        assert reload not in ancestors(index, packed, early)
        expected_slots = [6, 4, 5, 3]
        packets = [destination(index.ops[load]) for load in loads]
        for pos, store in enumerate(stores):
            value = input_reg(store, 1)
            owner, offset = index.owners[value[0]]
            assert (owner, offset) == (packets[pos % WIDTH], expected_slots[pos // WIDTH])
        routes = [predecessor(index, input_reg(op, 0)) for op in stores[::WIDTH]]
        first, second = bits[:2]
        assert input_reg(index.op(routes[1]), 0) == first
        assert input_reg(index.op(routes[2]), 0) == second
        assert input_reg(index.op(routes[3]), 0) == second
        assert input_reg(index.op(routes[3]), 1) == routes[1]
        assert first not in ancestors(index, packed, late) or index.op(first)["cycle"] < index.op(late)["cycle"]
        output.append((group, packets, stores, early, bits, reload, tree[0], indices[0]))
    return output


def replay_field_controls(source, index, sites, upstream):
    layout = Layout.from_params(16, 256, 10, upstream=upstream)
    survivors = None
    homes = set()
    old_pairs = set()
    top_bits = set()
    for image in layout.sample_images(8, 123):
        memory = _ConcreteTemporalMemory(image)
        values = ssa_values(source, memory.terms, memory).values
        matching = set()
        for group, packets, stores, early, (first, second, _), reload, tree, indices in sites:
            base = values[int(tree[1:])][0][0]
            assert base == layout.forest_p and values[int(indices[1:])][0][0] == layout.indices_p
            starts = [values[input_reg(op, 0)[0]][0][0] for op in stores[:WIDTH]]
            assert starts == list(range(starts[0], starts[0] + WIDTH))
            homes.add(starts[0] - layout.indices_p)
            for lane, packet in enumerate(packets):
                early_word = values[early[0]][lane][0]
                rank = (2 * values[first[0]][lane][0]) + values[second[0]][lane][0]
                top_bits.add(values[reload[0]][lane][0] >> 30)
                for offset, (word, _) in enumerate(values[packet[0]]):
                    for kind, expected in (("R8_base", early_word), ("digit", rank)):
                        if word == expected:
                            matching.add((kind, group, lane, offset))
                for offset in (-1, 1):
                    address = starts[lane] + offset
                    if address in starts:
                        old_pairs.add((group, lane, offset))
        survivors = matching if survivors is None else survivors & matching
    return {
        "samples": 8,
        "loaded_fields": len(sites) * WIDTH * WIDTH,
        "not_refuted_fields": dict(Counter(kind for kind, *_ in survivors)),
        "active_bank_offsets": sorted(homes),
        "adjacent_conflicts": len(old_pairs),
        "observed_payload_top_two": sorted(top_bits),
    }


def source_staging(source, index, upstream):
    """The exact 128 R7 payload fields are already XOR-encoded once at setup."""
    layout = Layout.from_params(16, 256, 10, upstream=upstream)
    terms = NormTerms(layout, np.empty((0, layout.mem_size), dtype=np.uint64), temporal_memory=True)
    values = ssa_values(source, terms, _TemporalMemory(terms)).values
    assert not terms.traps
    writes = {}
    for op in index.ops:
        if op["opcode"] != "vstore" or op["cycle"] < 0 or (op.get("source_info") or {}).get("phase") != "load_data":
            continue
        base = terms.const_value(values[input_reg(op, 0)[0]][0])
        if base is None or not layout.indices_p <= base < layout.indices_p + 224:
            continue
        packed = source["vector_group_lanes"][str(input_reg(op, 1)[0])]
        for lane, reg in enumerate(packed):
            assert base + lane not in writes
            writes[base + lane] = (reg, "scalar")
    assert len(writes) == 224
    for row in range(32):
        for field, digit in zip((6, 4, 5, 3), (0, 2, 1, 3), strict=True):
            op = index.op(writes[layout.indices_p + row * 7 + field])
            assert (op["engine"], op["opcode"]) == ("alu", "^")
            raw, mask = (input_reg(op, i) for i in range(2))
            assert index.constant(mask) == 0xB55A4F09
            owner, lane = index.owners[raw[0]]
            load = index.op(owner)
            assert (load["engine"], load["opcode"]) == ("load", "vload")
            base = terms.const_value(values[input_reg(load, 0)[0]][0])
            assert base + lane == layout.forest_p + 127 + 4 * row + 3 - digit
    return {"existing_scalar_xors": 128, "rows": 32, "stage_vstores": len(writes) // 8}


def path_witnesses():
    """Earlier zero tree levels can reach every R7 node with a legal input."""
    reached = {}
    for seed in range(650):
        word = seed
        rank = 0
        for _ in range(7):
            word = myhash(word)
            rank = 2 * rank + (word & 1)
        reached.setdefault(rank, seed)
    assert reached.keys() == set(range(128))
    # Holding those seven earlier levels fixed leaves the R7 node's word
    # arbitrary under the 30-bit input precondition.
    return {
        "reachable_paths": len(reached),
        "largest_witness_value": max(reached.values()),
        "payload_values_per_path": 1 << 30,
        "pair_states": len(reached) << 30,
        "minimum_bits_without_side_information": 37,
        "example_witnesses": {path: reached[path] for path in (0, 1, 126, 127)},
    }


def full_word_counterexample(source, sites, tape):
    """Changing one high bit changes the needed successor while keeping the tag."""
    result = {}
    for model in (problem, frozen_problem):
        abi = model.__name__
        traces = []
        for high_word in (0, 1 << 31):
            # With zero earlier levels and initial value 0, the R7 node is 236.
            tree = model.Tree(10, [0] * 2047)
            tree.values[236] = high_word
            inputs = model.Input([0] * 256, [0] * 256, 16)
            image = model.build_mem_image(tree, inputs)
            _, _, _, early, (first, second, late), reload, _, _ = sites[0]
            memory = _ConcreteTemporalMemory(image)
            vals = ssa_values(source, memory.terms, memory).values
            actual_payload = vals[reload[0]][0][0]
            digit = 2 * vals[first[0]][0][0] + vals[second[0]][0][0]
            assert actual_payload == high_word ^ 0xB55A4F09
            machine = model.Machine(image, tape, model.DebugInfo(scratch_map={}))
            machine.enable_pause = False
            machine.enable_debug = False
            machine.run()
            assert machine.cycle == 887
            model.reference_kernel(tree, inputs)
            first_value = image[6]
            assert machine.mem[first_value : first_value + 256] == inputs.values
            assert machine.mem[: image[5]] == image[: image[5]]
            assert machine.mem[first_value + 256 :] == image[first_value + 256 :]
            traces.append(
                {
                    "tree_node_236": high_word,
                    "routed_payload": actual_payload,
                    "packed_payload_and_digit": (actual_payload & ((1 << 30) - 1)) | (digit << 30),
                    "even_R8_address": vals[early[0]][0][0],
                    "R8_address": vals[early[0]][0][0] - vals[late[0]][0][0],
                    "final_value": machine.mem[first_value],
                }
            )
        a, b = traces
        assert a["packed_payload_and_digit"] == b["packed_payload_and_digit"]
        assert a["even_R8_address"] == b["even_R8_address"]
        assert a["R8_address"] != b["R8_address"]
        assert a["final_value"] != b["final_value"]
        result[abi] = traces
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ssa", type=Path)
    parser.add_argument("--kernel", required=True, type=Path)
    args = parser.parse_args()
    raw = args.ssa.read_bytes()
    kernel_raw = args.kernel.read_bytes()
    if sha256(raw).hexdigest() != SSA_SHA256 or sha256(kernel_raw).hexdigest() != KERNEL_SHA256:
        parser.error("SSA and kernel must match the pinned banked 887 export")
    source = normalize_ssa_placement(json.loads(raw))
    index = Index(source)
    sites = cases(index)
    kernel = json.loads(kernel_raw)
    physical = check(kernel, source)
    assert physical.ok, format_report(physical)
    tape = kernel["instrs"]
    print(
        json.dumps(
            {
                "compiler_commit": COMPILER_COMMIT,
                "plan_sha256": PLAN_SHA256,
                "source_sha256": SSA_SHA256,
                "kernel_sha256": KERNEL_SHA256,
                "groups": len(sites),
                "R7_store_pairs_tested": 32 * len(sites),
                "full_address_has_reload_dependency": len(sites),
                "abis": {
                    abi: replay_field_controls(source, index, sites, abi == "frozen") for abi in ("local", "frozen")
                },
                "source_staging": {abi: source_staging(source, index, abi == "frozen") for abi in ("local", "frozen")},
                "rank_support": path_witnesses(),
                "full_word_counterexample": full_word_counterexample(source, sites, tape),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
