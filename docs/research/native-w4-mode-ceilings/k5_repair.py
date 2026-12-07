#!/usr/bin/env python3
"""Repair K=6 projection witnesses to K=5 by source-proved Boolean changes."""

import argparse
from collections import Counter, defaultdict
import gzip
from hashlib import sha256
import json
from itertools import product
from pathlib import Path
import runpy

from ortools.sat import cp_model_pb2

M = runpy.run_path(str(Path(__file__).with_name("k5_signatures.py")))
from choice_groups import choice_groups  # noqa: E402


def equal_classes(p):
    booleans = {i for i, var in enumerate(p.variables) if list(var.domain) == [0, 1]}
    parent = {i: i for i in booleans}

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for row in p.constraints:
        if row.enforcement_literal or not row.HasField("linear"):
            continue
        a = row.linear
        if len(a.vars) == 2 and set(a.vars) <= booleans and sorted(a.coeffs) == [-1, 1] and list(a.domain) == [0, 0]:
            x, y = map(root, a.vars)
            parent[x] = y
    result = defaultdict(set)
    for i in booleans:
        result[root(i)].add(i)
    return {i: result[root(i)] for i in booleans}


def prepare(raw):
    if sha256(raw).hexdigest() != M["SHA"]:
        raise ValueError("unexpected source digest")
    original = cp_model_pb2.CpModelProto.FromString(raw)
    optional = {
        i: 8 for i, v in enumerate(original.variables) if v.name.startswith(("select_choice_", "cse_sub_active_"))
    }
    if len(optional) != 323:
        raise ValueError("unexpected K source bits")
    groups = choice_groups(original, optional)
    if Counter(map(len, groups.values())) != {1: 64, 64: 3}:
        raise ValueError("unexpected OR group partition")
    base, source, symbols, terms, mode_groups = M["build_base"](raw)
    if any(i not in symbols["guards"] for i in optional):
        raise ValueError("missing K projection bits")
    return original, optional, groups, equal_classes(original), base, source, symbols, terms, mode_groups


def repair_one(state, row):
    original, optional, groups, aliases, base, source, symbols, terms, mode_groups = state
    values = list(bytes.fromhex(row["assignment_hex"]))
    model = M["case_model"](base, symbols, terms, mode_groups, row["v4"], row["modes"])
    M["check_assignment"](model, values)

    def get(i):
        return values[symbols["guards"][i].index]

    if sum(get(i) for i in optional) != 6:
        raise ValueError("expected a K=6 source witness")
    active = [(owner, members) for owner, members in groups.items() if len(members) > 1 and get(owner)]
    if len(active) != 3 or any(sum(get(i) for i in members) != 1 for _, members in active):
        raise ValueError("expected one consumer in each shared group")
    k_model = model.clone()
    k_model.add(sum(symbols["guards"][i] for i in optional) == 5)
    for off_owner, off_members in active:
        off_child = next(i for i in off_members if get(i))
        for on_owner, on_members in active:
            if on_owner == off_owner:
                continue
            for on_child in sorted(on_members):
                if get(on_child):
                    continue
                changes = {off_owner: 0, off_child: 0, on_child: 1}
                trial = values.copy()
                for source_bit, value in changes.items():
                    for alias in aliases[source_bit]:
                        if alias in symbols["guards"]:
                            trial[symbols["guards"][alias].index] = value
                try:
                    M["check_assignment"](k_model, trial)
                except ValueError:
                    continue
                alu = sum(trial[x.index] for x in terms["cumul_alu"])
                valu = sum(trial[x.index] for x in terms["cumul_valu"])
                if (alu, valu) != (row["alu"], row["v4"]):
                    raise ValueError("repair changed four-tick counts")
                return {
                    "v4": valu,
                    "modes": row["modes"],
                    "alu": alu,
                    "projected_k": 5,
                    "assignment_hex": bytes(trial).hex(),
                    "changed_source_bits": [
                        {"index": i, "name": original.variables[i].name, "value": v} for i, v in sorted(changes.items())
                    ],
                }
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("source", type=Path)
    ap.add_argument("receipt", type=Path)
    ap.add_argument("output", type=Path)
    args = ap.parse_args()
    raw = gzip.decompress(args.source.read_bytes())
    rows = [json.loads(line) for line in gzip.open(args.receipt, "rt") if line.strip()]
    if not rows or rows[0].get("source_sha256") != M["SHA"] or len(rows) != 82:
        raise ValueError("unexpected K6 receipt")
    if (rows[0].get("horizon"), rows[0].get("width"), rows[0].get("minimum_compulsory_lanes")) != (882, 4, 131):
        raise ValueError("unexpected K6 geometry")
    expected = {(v, modes) for v, modes in product((12, 13, 14), product(range(3), repeat=3))}
    if {(row.get("v4"), tuple(row.get("modes", ()))) for row in rows[1:]} != expected:
        raise ValueError("incomplete or duplicated source cases")
    if any(row.get("status") not in ("OPTIMAL", "FEASIBLE") for row in rows[1:]):
        raise ValueError("source case lacks a solver witness")
    state = prepare(raw)
    if rows[0].get("sites") != [28, 50, 2167] or rows[0].get("source_mode_indices") != state[-1]:
        raise ValueError("source ternary identity mismatch")
    args.output.mkdir()
    with (args.output / "repaired.jsonl").open("x") as f:
        print(
            json.dumps(
                {
                    "source_sha256": M["SHA"],
                    "horizon": 882,
                    "width": 4,
                    "minimum_compulsory_lanes": 131,
                    "projected_k": 5,
                }
            ),
            file=f,
        )
        for row in rows[1:]:
            repaired = repair_one(state, row)
            if repaired is None:
                raise ValueError(f"no checked K5 repair for {row['v4']} {row['modes']}")
            print(json.dumps(repaired), file=f, flush=True)
    print("checked K5 repairs:", len(rows) - 1, flush=True)


if __name__ == "__main__":
    main()
