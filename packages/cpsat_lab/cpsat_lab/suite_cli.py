"""Run a named suite of paired CP-SAT probes from a JSON manifest."""

import argparse
import json
import re
from pathlib import Path

from google.protobuf.message import DecodeError

from .suites import Probe, run_suite


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--details", type=Path, help="write all named domain intervals to JSON or .json.gz")
    args = parser.parse_args()
    try:
        manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict):
            raise ValueError("suite manifest must be a JSON object")
        probes = manifest.pop("probes", None)
        if not isinstance(probes, list) or any(not isinstance(probe, dict) for probe in probes):
            raise ValueError("suite manifest requires a 'probes' array of objects")
        unexpected = manifest.keys() - {"name", "deterministic_budget"}
        if unexpected:
            raise ValueError(f"unknown suite manifest fields: {', '.join(sorted(unexpected))}")
        result = run_suite(
            args.baseline,
            args.candidate,
            probes=[Probe(**probe) for probe in probes],
            retain_domains=args.details is not None,
            **manifest,
        )
        if args.details is not None:
            result.write_details(args.details)
    except (OSError, TypeError, ValueError, re.error, DecodeError) as exc:
        parser.error(str(exc))
    print(json.dumps(result.report, indent=2))


if __name__ == "__main__":
    main()
