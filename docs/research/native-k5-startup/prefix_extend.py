#!/usr/bin/env python3
"""Compare unrestricted W8 search with and without a soft W7 witness hint."""

import argparse
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path

from ortools import __version__ as ortools_version

from prefix_core import solve, study


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--budget", type=float, default=4)
    args = parser.parse_args()
    if not isfinite(args.budget) or args.budget <= 0:
        parser.error("--budget must be finite and positive")

    width = 8
    archive = Path(__file__).with_name("w7-witness.json.gz").read_bytes()
    past, prior = study.read_hint_bytes(archive, width)
    original, _, symbols, *_ = study.build(width, True, True)
    hints = {}
    for family in ("thresholds", "guards", "issues"):
        for key, symbol in symbols[family].items():
            if key in past[family]:
                hints[symbol.index] = prior[past[family][key].index]
    print(
        json.dumps(
            {
                "source_sha256": study.SHA,
                "archive_sha256": sha256(archive).hexdigest(),
                "ortools_version": ortools_version,
                "width": width,
                "floors": True,
                "split": True,
            }
        ),
        flush=True,
    )
    for label, values in (("unrestricted", {}), ("unrestricted with soft W7 hint", hints)):
        _, _, witness, stats = solve(original, [], args.budget, hints=values)
        row = {"arm": label, "hinted_variables": len(values), **stats}
        if witness is not None:
            row["assignment_hex"] = bytes(witness).hex()
            row["witness_sha256"] = sha256(bytes(witness)).hexdigest()
        print(json.dumps(row), flush=True)


if __name__ == "__main__":
    main()
