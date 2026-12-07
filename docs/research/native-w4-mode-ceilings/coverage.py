#!/usr/bin/env python3
"""Check and enumerate joint mode triples demonstrated by archived witnesses."""

import argparse
import gzip
import hashlib
import itertools
import json
from pathlib import Path
import runpy

from ortools.sat import cp_model_pb2

M = runpy.run_path(str(Path(__file__).with_name("study.py")))
ARMS = ("load", "flow", "alu")


def run(raw, receipt, frontier):
    if hashlib.sha256(raw).hexdigest() != M["SHA"] or any(
        x.get("source_sha256") != M["SHA"] for x in (receipt, frontier)
    ):
        raise ValueError("source digest mismatch")
    if any((x.get("horizon"), x.get("width")) != (882, 4) for x in (receipt, frontier)):
        raise ValueError("unexpected geometry")
    sites = M["sites"](raw)
    names = [site["site"] for site in sites]
    expected = {(name, arm) for name in names for arm in ARMS}
    arms = receipt.get("arms", [])
    if len(arms) != 9 or {(r.get("site"), r.get("arm")) for r in arms} != expected:
        raise ValueError("incomplete arm receipt")
    model, source, symbols, terms, _, _ = M["build"](raw, 0)

    def check(witness):
        values = list(bytes.fromhex(witness["assignment_hex"]))
        M["check_assignment"](model, values)
        alu = sum(values[x.index] for x in terms["cumul_alu"])
        valu = sum(values[x.index] for x in terms["cumul_valu"])
        modes = []
        for site in sites:
            chosen = [i for i, source_index in site["indices"].items() if values[symbols["guards"][source_index].index]]
            if len(chosen) != 1:
                raise ValueError("invalid ternary mode assignment")
            modes.append(ARMS[chosen[0]])
        engines, lanes = M["calendar"](source, symbols, 4, values)
        if (alu, valu, engines, lanes) != (
            witness["alu"],
            witness["valu"],
            witness["engine_counts"],
            witness["core_lanes"],
        ) or valu != 14:
            raise ValueError("wrong service or calendar")
        return tuple(modes)

    patterns = set()
    for row in arms:
        if row.get("status") != "OPTIMAL" or row.get("upper") != 14:
            raise ValueError("missing proved single-arm optimum")
        pattern = check(row["witness"])
        if list(pattern) != row["witness"]["mode_triple"] or pattern[names.index(row["site"])] != row["arm"]:
            raise ValueError("recorded mode mismatch")
        patterns.add(pattern)
    single = sorted(patterns)
    frontier_rows = [r for r in frontier.get("frontier", []) if r.get("threshold") == 14]
    if len(frontier_rows) != 1 or frontier_rows[0].get("status") != "OPTIMAL":
        raise ValueError("missing prior 14-VALU frontier witness")
    donor_pattern = check(frontier_rows[0]["witnessed"])
    p = cp_model_pb2.CpModelProto.FromString(raw)
    hint = dict(zip(p.solution_hint.vars, p.solution_hint.values, strict=True))
    incumbent = []
    for site in sites:
        chosen = [i for i, index in site["indices"].items() if hint.get(index) == 1]
        if len(chosen) != 1:
            raise ValueError("incomplete incumbent ternary mode hint")
        incumbent.append(ARMS[chosen[0]])
    if tuple(incumbent) != donor_pattern:
        raise ValueError("frontier witness does not match incumbent ternary modes")
    patterns.add(donor_pattern)
    pair_coverage = {}
    for i, j in itertools.combinations(range(3), 2):
        observed = {(p[i], p[j]) for p in patterns}
        all_pairs = set(itertools.product(ARMS, repeat=2))
        pair_coverage[f"{names[i]},{names[j]}"] = {
            "observed": sorted(observed),
            "unobserved": sorted(all_pairs - observed),
        }
    return {
        "source_sha256": M["SHA"],
        "horizon": 882,
        "width": 4,
        "site_order": names,
        "single_arm_witness_triples": single,
        "incumbent_mode_triple": incumbent,
        "observed_triples": sorted(patterns),
        "unobserved_triples": sorted(set(itertools.product(ARMS, repeat=3)) - patterns),
        "pair_coverage": pair_coverage,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("source", type=Path)
    ap.add_argument("receipt", type=Path)
    ap.add_argument("frontier", type=Path)
    args = ap.parse_args()
    result = run(
        gzip.decompress(args.source.read_bytes()),
        json.loads(args.receipt.read_text()),
        json.loads(args.frontier.read_text()),
    )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
