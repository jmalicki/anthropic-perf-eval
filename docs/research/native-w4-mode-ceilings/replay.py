#!/usr/bin/env python3
"""Replay every archived single-arm vector-ceiling projection witness."""

import argparse
import gzip
import hashlib
import json
from pathlib import Path
import runpy

M = runpy.run_path(str(Path(__file__).with_name("study.py")))


def replay(raw, receipt):
    if hashlib.sha256(raw).hexdigest() != M["SHA"] or receipt.get("source_sha256") != M["SHA"]:
        raise ValueError("source digest mismatch")
    if (receipt.get("horizon"), receipt.get("width")) != (882, 4):
        raise ValueError("unexpected receipt geometry")
    sites = M["sites"](raw)
    lookup = {site["site"]: site for site in sites}
    rows = receipt.get("arms")
    expected = {(site, arm) for site in lookup for arm in ("load", "flow", "alu")}
    if (
        not isinstance(rows, list)
        or len(rows) != len(expected)
        or {(r.get("site"), r.get("arm")) for r in rows} != expected
    ):
        raise ValueError("unexpected or incomplete arm set")
    for row in rows:
        site = lookup[row["site"]]
        arm = ("load", "flow", "alu").index(row["arm"])
        if row.get("source_choice_index") != site["indices"][arm] or row.get("source_exact_one") != site["source_row"]:
            raise ValueError("source arm identity mismatch")
        witness = row.get("witness")
        if row.get("status") != "OPTIMAL" or row.get("upper") != 14 or not isinstance(witness, dict):
            raise ValueError("missing optimal fourteen-VALU witness")
        model, source, symbols, terms, _, _ = M["build_arm"](raw, site, arm)
        values = list(bytes.fromhex(witness["assignment_hex"]))
        M["check_assignment"](model, values)
        alu = sum(values[v.index] for v in terms["cumul_alu"])
        valu = sum(values[v.index] for v in terms["cumul_valu"])
        if valu != 14:
            raise ValueError("witness does not have fourteen VALU starts")
        modes = []
        for other in sites:
            present = [k for k, i in other["indices"].items() if values[symbols["guards"][i].index]]
            if len(present) != 1:
                raise ValueError("invalid source mode choice")
            modes.append(("load", "flow", "alu")[present[0]])
        site_position = next(i for i, item in enumerate(sites) if item["site"] == row["site"])
        if modes[site_position] != row["arm"]:
            raise ValueError("witness does not select the requested arm")
        engines, lanes = M["calendar"](source, symbols, 4, values)
        if (alu, valu, modes, engines, lanes) != (
            witness.get("alu"),
            witness.get("valu"),
            witness.get("mode_triple"),
            witness.get("engine_counts"),
            witness.get("core_lanes"),
        ):
            raise ValueError("witness counts, modes or calendar mismatch")
        print(f"{row['site']} {row['arm']}: checked A={alu}, V={valu}, modes={modes}", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("source", type=Path)
    ap.add_argument("receipt", type=Path)
    args = ap.parse_args()
    replay(gzip.decompress(args.source.read_bytes()), json.loads(args.receipt.read_text()))


if __name__ == "__main__":
    main()
