"""Compare projected CP-SAT domains under a common feasibility probe."""

import argparse
import json
import re
from pathlib import Path

from google.protobuf.message import DecodeError

from .profile import compare_models


def assignments(items):
    result = {}
    for item in items:
        name, sep, value = item.rpartition("=")
        if not sep or not name or name in result:
            raise ValueError("use distinct NAME=VALUE assignments for each option")
        result[name] = int(value)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument(
        "--project", action="append", required=True, help="full-match regex for a semantic variable family"
    )
    parser.add_argument("--fix", action="append", default=[], metavar="NAME=VALUE")
    parser.add_argument(
        "--upper",
        action="append",
        default=[],
        metavar="NAME=VALUE",
        help="inclusive upper bound for a decision horizon or probe",
    )
    parser.add_argument("--stage", choices=("presolve", "root"), default="presolve")
    parser.add_argument("--details", type=Path, help="write all named domain intervals to JSON or .json.gz")
    parser.add_argument("--dtime", type=float, default=8)
    args = parser.parse_args()
    try:
        measurement = compare_models(
            args.baseline,
            args.candidate,
            project=args.project,
            fix=assignments(args.fix),
            upper=assignments(args.upper),
            stage=args.stage,
            deterministic_budget=args.dtime,
            retain_domains=args.details is not None,
        )
        if args.details:
            measurement.write_details(args.details)
    except (OSError, ValueError, re.error, DecodeError) as exc:
        parser.error(str(exc))
    print(json.dumps(measurement.report, indent=2))
