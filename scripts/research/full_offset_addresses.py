"""Replay measured three-bit address cohorts from the graded 883 recipe."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path

from scripts.research.connected_address_selection import resolve_seed
from scripts.research.greedy_neighbourhood import build_one


def measure(plan, out, round_, first, count):
    options = dict(plan["build_options"])
    forms = dict(options["address_forms"])
    if round_ == 14:
        # Re-express the existing affine-packet transform through address_forms.
        # This preserves the control's counts and exposes its three original bits.
        options["affine_packet_limit"] = 0
        forms.update({f"r14.g{group}": "b" for group in range(plan["groups"])})
    forms.update({f"r{round_}.g{group}": "d" for group in range(first, first + count)})
    tag = f"r{round_}-g{first}-count{count}"
    result = build_one(plan, options | {"address_forms": forms}, plan["rounds"], out, tag, None)
    if not result.get("passed") or not result.get("proved"):
        raise ValueError(f"{tag}: {result.get('error', 'validation failed')}")
    issues = Counter()
    for bundle in result["instrs"]:
        issues.update({engine: len(ops) for engine, ops in bundle.items()})
    return {
        "round": round_,
        "first_group": first,
        "count": count,
        "cycles": result["cycles"],
        "scratch": result["peak_scratch"],
        "lanes": result["lanes"],
        "issues": dict(issues),
        "kernel_sha256": hashlib.sha256(Path(result["kernel"]).read_bytes()).hexdigest(),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--plan", type=Path, default=Path("docs/studies/stage1-graded-883-plan.json"))
    parser.add_argument("--round", type=int, choices=(3, 14), required=True)
    parser.add_argument("--first-group", type=int, default=0)
    parser.add_argument("--count", type=int, default=0)
    args = parser.parse_args()
    args.output.mkdir(exist_ok=True, parents=True)
    plan = resolve_seed(json.loads(args.plan.read_text()), args.output)
    if args.first_group < 0 or args.count < 0 or args.first_group + args.count > plan["groups"]:
        parser.error("cohort must fit the source plan")
    print(json.dumps(measure(plan, args.output, args.round, args.first_group, args.count), indent=2))


if __name__ == "__main__":
    main()
