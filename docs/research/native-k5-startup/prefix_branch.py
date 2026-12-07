#!/usr/bin/env python3
"""Try bounded W8 issue branches from the checked W7 startup calendar."""

import argparse
from hashlib import sha256
from itertools import combinations
import json
from math import isfinite
from pathlib import Path

from prefix_core import issue_record, solve, study

FLOW_TARGETS = (("c25", 3), ("c20", 4), ("c7126", 5))


def run(budget, limit, relax_receipt, target_pairs):
    archive = Path(__file__).with_name("w7-witness.json.gz").read_bytes()
    old, values = study.read_hint_bytes(archive, 8)
    model, source, symbols, *_ = study.build(8, True, True)
    hints = {
        symbol.index: values[old[family][key].index]
        for family in ("thresholds", "guards", "issues")
        for key, symbol in symbols[family].items()
        if key in old[family]
    }
    events = {}
    for key, symbol in symbols["issues"].items():
        if hints.get(symbol.index):
            events[symbol.index] = issue_record(source, key)
    ordered = sorted(events, key=lambda i: (events[i]["tick"], i))
    flow = {(row["clock"], row["tick"]): i for i, row in events.items() if row["resource"] == "cumul_flow"}
    targets = [flow[event] for event in FLOW_TARGETS]
    print(
        json.dumps(
            {
                "source_sha256": study.SHA,
                "archive_sha256": sha256(archive).hexdigest(),
                "width": 8,
                "floors": True,
                "split": True,
                "probe_budget": budget,
                "probe_limit": limit,
                "events": [{"index": i, **events[i]} for i in ordered],
            }
        ),
        flush=True,
    )

    probes = 0
    witness_found = False

    def probe(label, pins, *, hinted=False, excluded=()):
        nonlocal probes, witness_found
        if probes == limit:
            return None
        probes += 1
        status, _, witness, stats = solve(model, pins, budget, hints=hints if hinted else None, clause=excluded)
        row = {"arm": label, "pins": pins, "excluded": list(excluded), "hinted": hinted, **stats}
        if witness is not None:
            witness_found = True
            row["assignment_hex"] = bytes(witness).hex()
            row["witness_sha256"] = sha256(bytes(witness)).hexdigest()
        print(json.dumps(row), flush=True)
        return status

    if relax_receipt is not None:
        receipt = [json.loads(line) for line in relax_receipt.read_text().splitlines()]
        study.require(
            receipt[0]["source_sha256"] == study.SHA and receipt[0]["archive_sha256"] == sha256(archive).hexdigest(),
            "the prior core is for a different source or witness",
        )
        (recorded,) = (row["no_good"] for row in receipt if "no_good" in row)
        core = [row["index"] for row in recorded]
        study.require(
            all(
                events[i] == {k: v for k, v in row.items() if k != "index"}
                for i, row in zip(core, recorded, strict=True)
            ),
            "the prior core issue identities changed",
        )
        groups = [
            *(
                [i for i in core if events[i]["clock"] == clock and events[i]["tick"] == 4]
                for clock in ("c26", "c16", "c2164", "c15", "c39", "c46")
            ),
            [i for i in core if events[i]["clock"].startswith("alu_c876_")],
            [i for i in core if events[i]["clock"] in ("c28", "c29") and events[i]["tick"] == 0],
            [i for i in core if events[i]["resource"] == "cumul_valu" and events[i]["tick"] == 4],
        ]
        if target_pairs:
            four = [i for i in core if events[i]["tick"] == 4 and events[i]["clock"] in ("c16", "c26", "c39", "c15")]
            study.require(len(four) == 4, "missing targeted tick-4 VALUs")
            groups = list(combinations(four, 2))
        for released in groups:
            if released:
                probe("targeted release", [i for i in core if i not in released], excluded=released)
            if witness_found:
                return
        return

    core = None
    for width in (5, 4, 6):
        pins = [i for i in ordered if events[i]["tick"] < width]
        status = probe(f"first {width} ticks", pins, hinted=True)
        if witness_found:
            return
        if status == "INFEASIBLE":
            core = pins
            break
    if core is None:
        anchor = [i for i in ordered if events[i]["tick"] < 3 and events[i]["resource"] in ("cumul_load", "cumul_flow")]
        for target in targets:
            for present in (True, False):
                pins = [*anchor, target] if present else anchor
                status = probe("early LOAD/FLOW with target branch", pins, excluded=() if present else (target,))
                if witness_found:
                    return
                if status == "INFEASIBLE" and present:
                    core = pins
                    break
            if core is not None:
                break
    if core is None:
        return

    for target in targets:
        if target in core:
            trial = [i for i in core if i != target]
            if probe("drop FLOW target", trial) == "INFEASIBLE":
                core = trial
            if witness_found:
                break
    for size in (8, 4, 2, 1):
        # Try removing late blocks first while preserving source-date order.
        for offset in range(len(core) - 1, -1, -size):
            removed = set(core[max(0, offset + 1 - size) : offset + 1])
            trial = [i for i in core if i not in removed]
            if trial and probe("delete group", trial) == "INFEASIBLE":
                core = trial
            if probes >= limit - 1 or (witness_found and len(core) <= 18):
                break
        if probes >= limit - 1 or (witness_found and len(core) <= 18):
            break
    if probe("audit hard-pin core", core) == "INFEASIBLE":
        print(json.dumps({"no_good": [{"index": i, **events[i]} for i in core]}), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--budget", type=float, default=1)
    parser.add_argument("--limit", type=int, default=24)
    parser.add_argument("--relax-receipt", type=Path)
    parser.add_argument("--target-pairs", action="store_true")
    args = parser.parse_args()
    if not isfinite(args.budget) or args.budget <= 0:
        parser.error("--budget must be finite and positive")
    if args.limit < 3:
        parser.error("--limit must be at least three")
    if args.target_pairs and args.relax_receipt is None:
        parser.error("--target-pairs requires --relax-receipt")
    run(args.budget, args.limit, args.relax_receipt, args.target_pairs)


if __name__ == "__main__":
    main()
