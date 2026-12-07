"""Compare projected CP-SAT domains under a common feasibility probe."""

import argparse
import json
import re
import sys
from pathlib import Path

from google.protobuf.message import DecodeError

from .profile import compare_models


def endpoint_main(argv):
    from .endpoint_windows import diagnose_endpoint_windows, replay_endpoint_certificate

    parser = argparse.ArgumentParser(description="Diagnose endpoint windows on a declared unit-issue DAG")
    parser.add_argument("dag", type=Path)
    parser.add_argument("--verify", type=Path, help="replay the certificate field from an earlier JSON report")
    parser.add_argument("--max-probes", type=int, default=4096)
    parser.add_argument("--max-probe-jobs", type=int, default=1_000_000)
    parser.add_argument("--max-relaxations", type=int, default=250_000)
    args = parser.parse_args(argv)
    try:
        spec = json.loads(args.dag.read_text(encoding="utf-8"))
        if args.verify is None:
            result = diagnose_endpoint_windows(
                spec,
                max_probes=args.max_probes,
                max_probe_jobs=args.max_probe_jobs,
                max_relaxations=args.max_relaxations,
            )
        else:
            report = json.loads(args.verify.read_text(encoding="utf-8"))
            result = replay_endpoint_certificate(spec, report["certificate"])
    except (OSError, TypeError, ValueError, KeyError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2))


def assignments(items):
    result = {}
    for item in items:
        name, sep, value = item.rpartition("=")
        if not sep or not name or name in result:
            raise ValueError("use distinct NAME=VALUE assignments for each option")
        result[name] = int(value)
    return result


def main():
    if sys.argv[1:2] == ["endpoints"]:
        endpoint_main(sys.argv[2:])
        return
    parser = argparse.ArgumentParser(
        description=__doc__, epilog="Use cpsat-lab endpoints --help for declared scheduling DAG diagnostics."
    )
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
