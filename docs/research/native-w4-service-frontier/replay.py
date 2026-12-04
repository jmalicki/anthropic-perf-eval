#!/usr/bin/env python3
"""Rebuild the four-tick projections and check all archived feasible assignments."""

import argparse
import gzip
import hashlib
import json
import runpy
from pathlib import Path

M = runpy.run_path(str(Path(__file__).with_name("study.py")))
SHA, build, check_assignment = M["SHA"], M["build"], M["check_assignment"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("source", type=Path)
    ap.add_argument("receipt", type=Path)
    args = ap.parse_args()
    raw = gzip.decompress(args.source.read_bytes())
    receipt = json.loads(args.receipt.read_text())
    if hashlib.sha256(raw).hexdigest() != SHA or receipt["source_sha256"] != SHA:
        raise ValueError("source digest mismatch")
    for row in receipt["frontier"]:
        witness = row["witnessed"]
        if witness is None:
            continue
        model, _, _, terms, _, _ = build(raw, row["threshold"])
        values = list(bytes.fromhex(witness["assignment_hex"]))
        check_assignment(model, values)
        counts = {name: sum(values[var.index] for var in vs) for name, vs in terms.items()}
        if (counts["cumul_alu"], counts["cumul_valu"]) != (witness["alu"], witness["valu"]):
            raise ValueError("witness issue counts mismatch")
        print(f"V >= {row['threshold']}: checked A={witness['alu']}, V={witness['valu']}")


if __name__ == "__main__":
    main()
