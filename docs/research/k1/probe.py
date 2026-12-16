"""Diagnostic only. Can root propagation refute a single violated K1 row?

Run under S with PYTHONPATH=. and pass checked reduction_stage output directories.
"""

import argparse
import csv
from hashlib import sha256
import json
from pathlib import Path
import sys

from packages.cpsat_lab.cpsat_lab.profile import _profile
from scripts.research.cpsat_proto_ops import load_model


def probe(directory):
    receipt = json.loads((directory / "receipt.json").read_bytes())
    for name in ("base", "joint"):
        if sha256((directory / f"{name}.pb").read_bytes()).hexdigest() != receipt["arms"][name]:
            raise ValueError("model digest mismatch")
    base = load_model(directory / "base.pb")
    augmented = load_model(directory / "joint.pb")
    for constraint in augmented.constraints[len(base.constraints) :]:
        # x integer, so the complement of x <= b is x >= b+1.
        row = base.constraints.add().linear
        row.CopyFrom(constraint.linear)
        row.domain[:] = [row.domain[-1] + 1, (1 << 63) - 1]
        summary, _, _ = _profile(base.SerializeToString(), [], {}, {}, "root", 1.0)
        if summary["status"] in ("FEASIBLE", "OPTIMAL"):
            raise ValueError("counterexample to K1")
        yield [directory.name, constraint.name, summary["status"], summary["deterministic_time"], summary["branches"]]
        del base.constraints[-1]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directories", nargs="+", type=Path)
    args = parser.parse_args()
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(["case", "negated", "status", "deterministic_time", "branches"])
    for directory in args.directories:
        writer.writerows(probe(directory))
