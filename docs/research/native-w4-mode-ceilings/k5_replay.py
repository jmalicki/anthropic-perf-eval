#!/usr/bin/env python3
"""Replay all 81 necessary-service projection witnesses without a solver."""

import argparse
from collections import Counter
import gzip
from hashlib import sha256
from itertools import product
import json
from pathlib import Path
import runpy
import re

from ortools.sat import cp_model_pb2

M = runpy.run_path(str(Path(__file__).with_name("k5_signatures.py")))
from choice_groups import choice_groups  # noqa: E402


def replay(raw, lines, original_lines=None):
    rows = [json.loads(line) for line in lines if line.strip()]
    if not rows:
        raise ValueError("empty receipt")
    header, cases = rows[0], rows[1:]
    if sha256(raw).hexdigest() != M["SHA"] or header.get("source_sha256") != M["SHA"]:
        raise ValueError("source digest mismatch")
    if (header.get("horizon"), header.get("width"), header.get("minimum_compulsory_lanes")) != (882, 4, 131):
        raise ValueError("unexpected receipt geometry")
    repaired = header.get("projected_k") == 5
    expected = {(v, modes) for v, modes in product((12, 13, 14), product(range(3), repeat=3))}
    actual = {(r.get("v4"), tuple(r.get("modes", ()))) for r in cases}
    if len(cases) != len(expected) or actual != expected:
        raise ValueError("incomplete or duplicated cases")
    originals = None
    if original_lines is not None:
        if not repaired:
            raise ValueError("original comparison requires repaired cases")
        prior = [json.loads(line) for line in original_lines if line.strip()]
        if not prior or prior[0].get("source_sha256") != M["SHA"]:
            raise ValueError("original receipt source mismatch")
        original_header = prior[0]
        if (
            original_header.get("horizon"),
            original_header.get("width"),
            original_header.get("minimum_compulsory_lanes"),
        ) != (882, 4, 131):
            raise ValueError("original receipt geometry mismatch")
        if original_header.get("sites") != [28, 50, 2167]:
            raise ValueError("original receipt ternary identity mismatch")
        if any(row.get("status") not in ("FEASIBLE", "OPTIMAL") for row in prior[1:]):
            raise ValueError("original receipt contains a non-feasible status")
        originals = {(r.get("v4"), tuple(r.get("modes", ()))): r for r in prior[1:]}
        if len(prior) != 82 or set(originals) != expected:
            raise ValueError("incomplete original comparison")
    base, source, symbols, terms, groups = M["build_base"](raw)
    if originals is not None and original_header.get("source_mode_indices") != groups:
        raise ValueError("original receipt ternary identity mismatch")
    if not repaired and (header.get("sites") != [28, 50, 2167] or header.get("source_mode_indices") != groups):
        raise ValueError("source ternary identity mismatch")
    original = cp_model_pb2.CpModelProto.FromString(raw)
    optional = {
        i: 8
        for i, var in enumerate(original.variables)
        if re.fullmatch(r"(?:select_choice|cse_sub_active)_\d+", var.name)
    }
    or_groups = choice_groups(original, optional)
    if len(optional) != 323 or Counter(map(len, or_groups.values())) != {1: 64, 64: 3}:
        raise ValueError("unexpected source K partition")
    ks = sorted(optional)
    if any(i not in symbols["guards"] for i in ks):
        raise ValueError("unexpected K guard coverage")
    k_values = []
    alu_counts = Counter()
    for row in cases:
        if not repaired and row.get("status") not in ("FEASIBLE", "OPTIMAL"):
            raise ValueError("missing feasible case witness")
        if repaired and row.get("projected_k") != 5:
            raise ValueError("unexpected repaired K")
        model = M["case_model"](base, symbols, terms, groups, row["v4"], row["modes"])
        if repaired:
            model.add(sum(symbols["guards"][i] for i in ks) == 5)
        values = list(bytes.fromhex(row["assignment_hex"]))
        M["check_assignment"](model, values)
        alu = sum(values[x.index] for x in terms["cumul_alu"])
        valu = sum(values[x.index] for x in terms["cumul_valu"])
        if (alu, valu) != (row["alu"], row["v4"]) or alu + 8 * valu < 131:
            raise ValueError("service count or threshold mismatch")
        alu_counts[valu, alu] += 1
        k_value = sum(values[symbols["guards"][i].index] for i in ks)
        k_values.append(k_value)
        if originals is not None:
            old_row = originals[(row["v4"], tuple(row["modes"]))]
            old = list(bytes.fromhex(old_row["assignment_hex"]))
            M["check_assignment"](M["case_model"](base, symbols, terms, groups, row["v4"], row["modes"]), old)
            old_alu = sum(old[x.index] for x in terms["cumul_alu"])
            old_valu = sum(old[x.index] for x in terms["cumul_valu"])
            if (old_alu, old_valu) != (old_row.get("alu"), old_row.get("v4")) or (old_alu, old_valu) != (alu, valu):
                raise ValueError("original receipt service count or repair preservation mismatch")
            diff = {i for i in ks if values[symbols["guards"][i].index] != old[symbols["guards"][i].index]}
            changes = row.get("changed_source_bits")
            if not isinstance(changes, list) or len(changes) != 3 or {x.get("index") for x in changes} != diff:
                raise ValueError("changed K source bits mismatch")
            for change in changes:
                i = change["index"]
                if (
                    change.get("name") != original.variables[i].name
                    or change.get("value") != values[symbols["guards"][i].index]
                ):
                    raise ValueError("changed source bit details mismatch")
            if sum(old[symbols["guards"][i].index] for i in ks) != 6 or k_value != 5:
                raise ValueError("unexpected K repair")
    return {
        "source_sha256": M["SHA"],
        "horizon": 882,
        "width": 4,
        "minimum_compulsory_lanes": 131,
        "cases_checked": len(cases),
        "alu_counts_by_v": {
            str(v): dict(sorted((a, c) for (v0, a), c in alu_counts.items() if v0 == v)) for v in (12, 13, 14)
        },
        "projected_k_min": min(k_values),
        "projected_k_max": max(k_values),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("source", type=Path)
    ap.add_argument("receipt", type=Path)
    ap.add_argument("--original", type=Path, help="also check each repaired K-bit change against the K6 receipt")
    args = ap.parse_args()
    original = gzip.open(args.original, "rt") if args.original else None
    try:
        with gzip.open(args.receipt, "rt") as lines:
            print(json.dumps(replay(gzip.decompress(args.source.read_bytes()), lines, original), indent=2))
    finally:
        if original is not None:
            original.close()


if __name__ == "__main__":
    main()
