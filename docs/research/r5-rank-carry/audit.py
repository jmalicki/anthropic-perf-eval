"""Prove the R3-to-R5 identity on every banked packet address."""

import argparse
from collections import Counter
from hashlib import sha256
from itertools import product
import json
from pathlib import Path

import numpy as np

from solver.count_bounds.affine_gather_sources import Affine, Index, OutsideGrammar, register
from verification.kernel_dataflow import normalize_ssa_placement, ssa_values
from verification.ssa_equivalence import Layout, NormTerms, _ConcreteTemporalMemory, _TemporalMemory


def packet_sites(index, round_number):
    result = {}
    for address, loads in index.gathers.items():
        source = index.ops[loads[0]]["source_info"]
        if source["round"] == round_number:
            group = source["group"]
            assert group not in result
            result[group] = address, loads
    return result


def table(index, address, parent, bits):
    return [
        index.arm(address, parent, dict(zip(bits, row, strict=True))) for row in product(range(2), repeat=len(bits))
    ]


def rank_terms(terms, values, bits):
    def fma(a, scale, b):
        return terms.fma(a, terms.const(scale), b)

    return [fma(fma(b0, 2, b1), 2, b2) for b0, b1, b2 in zip(*(values[r[0]] for r in bits), strict=True)]


def validate_abi(source, index, groups, anchors, upstream):
    layout = Layout.from_params(16, 256, 10, upstream=upstream)
    symbolic = NormTerms(layout, np.empty((0, layout.mem_size), dtype=np.uint64), temporal_memory=True)
    bindings = ssa_values(source, symbolic, _TemporalMemory(symbolic)).values
    assert all(symbolic.const_value(bindings[anchor][0]) == layout.indices_p for anchor in anchors)
    assert not symbolic.traps
    available = None
    size = 0
    for image in layout.sample_images(8, 123):
        memory = _ConcreteTemporalMemory(image)
        terms = memory.terms
        values = ssa_values(source, terms, memory).values
        assert all(terms.const_value(values[anchor][0]) == layout.indices_p for anchor in anchors)
        matches = set()
        size = 0
        for _, loads, first_bits, last_bits, current_address in groups:
            ranks = rank_terms(terms, values, first_bits)
            later_bits = [values[reg[0]] for reg in last_bits]
            for lane, load in enumerate(loads):
                rank = ranks[lane]
                early_address = terms.fma(rank, terms.const(-28), terms.const(layout.indices_p + 217))
                high = terms.fma(later_bits[0][lane], terms.const(-14), early_address)
                expected = terms.fma(later_bits[1][lane], terms.const(-7), high)
                assert expected[0] == values[current_address[0]][lane][0]
                payload = values[int(index.ops[load]["dest"][1:-2])]
                for field, value in enumerate(payload):
                    size += 1
                    for kind, candidate in (("rank", rank), ("R5_base", early_address)):
                        if value[0] == candidate[0]:
                            matches.add((kind, load, field))
        available = matches if available is None else available & matches
    return {
        "indices_base": layout.indices_p,
        "samples": 8,
        "loaded_fields_checked": size,
        "fields_not_refuted_by_samples": dict(Counter(kind for kind, _, _ in available)),
    }


def proof(path, expected_folded=0):
    raw = path.read_bytes()
    source = normalize_ssa_placement(json.loads(raw))
    index = Index(source)
    earlier, later = packet_sites(index, 3), packet_sites(index, 5)
    assert earlier.keys() == later.keys() == set(range(32))
    anchors = set()
    groups = []
    rank_inputs = 0
    old_cursor_gap = []
    folded = 0
    for group, (old_address, loads) in sorted(earlier.items()):
        address, _ = later[group]
        parents, early = index.leaves(old_address)
        assert not parents and len(early) == 3
        parents, late = index.leaves(address)
        uses_old_cursor = parents == {old_address}
        if uses_old_cursor:
            assert len(late) == 2
        else:
            assert not parents and late[:3] == early and len(late) == 5
            late = late[3:]
            folded += 1
        for bit, round_number in zip([*early, *late], range(5), strict=True):
            instruction = index.op(bit)
            assert instruction["source_info"]["round"] == round_number
            assert instruction["region"]["group"] == group
            assert instruction["opcode"] == "&"
            assert any(index.constant(register(arg)) == 1 for arg in instruction["srcs"])
        old = table(index, old_address, None, early)
        assert len(old[0].terms) == 1
        anchor, coefficient = old[0].terms[0]
        assert anchor.startswith("s") and coefficient == 1
        anchors.add(int(anchor[1:]))
        assert old == [Affine(245 - 3 * rank, ((anchor, 1),)) for rank in range(8)]
        next_rows = table(
            index, address, old_address if uses_old_cursor else None, late if uses_old_cursor else early + late
        )
        assert index.op(address)["opcode"] == "multiply_add"
        middle = register(index.op(address)["srcs"][2])
        assert index.op(middle)["opcode"] == "multiply_add"
        if uses_old_cursor:
            assert register(index.op(middle)["srcs"][0]) == old_address
            old_cursor_gap.append(index.op(middle)["cycle"] - index.op(old_address)["cycle"])
        else:
            assert register(index.op(middle)["srcs"][0]) == register(index.op(old_address)["srcs"][0])

        for rank, prior in enumerate(old):
            for suffix in range(4):
                expected = Affine(217 - 28 * rank - 7 * suffix, ((anchor, 1),))
                if uses_old_cursor:
                    row = next_rows[suffix]
                    partial = Affine(
                        row.offset, tuple((key, coeff) for key, coeff in row.terms if key != "previous_address")
                    )
                    scale = dict(row.terms)["previous_address"]
                    assert prior.scaled(scale).plus(partial) == expected
                else:
                    assert next_rows[4 * rank + suffix] == expected
                # A representation with the reversed rank is falsified away from midpoint.
                reverse = Affine(217 - 28 * (7 - rank) - 7 * suffix, ((anchor, 1),))
                assert expected != reverse

        # An existing R3 FMA can already expose a dimensionless rank. In the
        # offset-select form no input satisfies this truth table.
        assert index.op(old_address)["opcode"] == "multiply_add"
        for operand in index.op(old_address)["srcs"]:
            try:
                rank_input = register(operand)
                if table(index, rank_input, None, early) == list(map(Affine, range(8))):
                    assert index.op(rank_input)["cycle"] >= 0
                    rank_inputs += 1
            except OutsideGrammar:
                pass
        groups.append((old_address, loads, early, late, address))

    assert folded == expected_folded
    return {
        "ssa_sha256": sha256(raw).hexdigest(),
        "groups": len(groups),
        "universal_modular_cases": len(groups) * 32,
        "existing_r3_fma_rank_inputs": rank_inputs,
        "rank_folded": folded,
        "old_cursor_cycle_distance": [min(old_cursor_gap), max(old_cursor_gap)] if old_cursor_gap else [],
        "abis": {abi: validate_abi(source, index, groups, anchors, abi == "frozen") for abi in ("local", "frozen")},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ssa", type=Path)
    parser.add_argument("--rank-folded", type=int, default=0)
    args = parser.parse_args()
    print(json.dumps(proof(args.ssa, args.rank_folded), indent=2))


if __name__ == "__main__":
    main()
