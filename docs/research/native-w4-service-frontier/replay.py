#!/usr/bin/env python3
"""Rebuild the four-tick projections and check all archived feasible assignments."""

import argparse
import gzip
import hashlib
import json
import runpy
from pathlib import Path

M = runpy.run_path(str(Path(__file__).with_name("study.py")))
SHA, build, check_assignment, calendar = M["SHA"], M["build"], M["check_assignment"], M["calendar"]


def replay(raw, receipt):
    if hashlib.sha256(raw).hexdigest() != SHA or receipt.get("source_sha256") != SHA:
        raise ValueError("source digest mismatch")
    if (receipt.get("horizon"), receipt.get("width")) != (882, 4):
        raise ValueError("unexpected receipt geometry")
    rows = receipt.get("frontier")
    if not isinstance(rows, list) or [row.get("threshold") for row in rows] != [11, 12, 13, 14, 15]:
        raise ValueError("unexpected frontier thresholds")
    for row in rows:
        witness = row.get("witnessed")
        if row["threshold"] == 15:
            if witness is not None or row.get("status") != "INFEASIBLE" or row.get("upper") is not None:
                raise ValueError("unexpected infeasible frontier entry")
            continue
        if not isinstance(witness, dict) or row.get("status") != "OPTIMAL" or row.get("upper") != witness.get("alu"):
            raise ValueError("missing or inconsistent optimal witness")
        model, source, symbols, terms, _, _ = build(raw, row["threshold"])
        values = list(bytes.fromhex(witness["assignment_hex"]))
        check_assignment(model, values)
        counts = {name: sum(values[var.index] for var in vs) for name, vs in terms.items()}
        if (counts["cumul_alu"], counts["cumul_valu"]) != (witness["alu"], witness["valu"]):
            raise ValueError("witness issue counts mismatch")
        engines, lanes = calendar(source, symbols, 4, values)
        if engines != witness.get("engine_counts") or lanes != witness.get("core_lanes"):
            raise ValueError("witness calendar mismatch")
        print(f"V >= {row['threshold']}: checked A={witness['alu']}, V={witness['valu']}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("source", type=Path)
    ap.add_argument("receipt", type=Path)
    args = ap.parse_args()
    replay(gzip.decompress(args.source.read_bytes()), json.loads(args.receipt.read_text()))


if __name__ == "__main__":
    main()
