"""Replay the no-sidecar D7 routing choices with the original 883 issue policy."""

import argparse
from collections import Counter
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from kernel_build_args import build_kernel_with_args
from scripts.address_forms_producer import match_sites, materialise
from scripts.reduced_ladder import tape_sha
from scripts.research.graded_root_prefixes import check_frame
from solver.emission_plan import expand_plan


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--variant", required=True, choices=("reserve", "affine", "index-carry", "index-r9"))
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    plan = json.loads(Path("docs/studies/stage1-graded-883-plan.json").read_bytes())
    options = plan["build_options"]
    if args.variant != "reserve":
        options["packet_records"] = options["packet_records"][:2]
        options["packet_strided_selects"] = [s for s in options["packet_strided_selects"] if s[0] != 8]
        options["packet_address_reuse_prefix"][9] = 0
        if args.variant != "affine":
            options["packet_address_reuse_prefix"][7] = 0
        if args.variant != "index-r9":
            options["deep_pointer_prefix"][7] = 32
            options["deep_pointer_prefix"][9] = 0
    options.update(forest_height=10, batch_size=256, emission_plan=expand_plan(plan, 16, 32, 10), verbose=False)
    with TemporaryDirectory(dir=args.out) as scratch:
        source = Path(scratch) / "baseline.json"
        build_kernel_with_args(output_json=str(source), **options)
        base = json.loads(source.read_bytes())
    encoding = plan["incumbent"]["address_encoding"]
    forms = {
        str(site["address"]): encoding[site["region"]["group"]]
        for site in match_sites(base)
        if site["region"]["round"] == 3
    }
    options.update(materialise(forms, base))
    code, stats = build_kernel_with_args(**options)
    if stats.get("budget_exceeded") or stats.get("relaxed_scratch"):
        raise ValueError("native allocation exceeded the physical scratch budget")
    tape = dict(instrs=code, values_only=True, forest_height=10, batch_size=256, rounds=16)
    replays = check_frame(code, 16)
    issues = Counter()
    for b in code:
        issues.update({engine: len(slots) for engine, slots in b.items()})
    (args.out / "result.kernel.json").write_text(json.dumps(tape, separators=(",", ":")))
    print(json.dumps(dict(digest=tape_sha(tape), issues=issues, replays=replays)))


if __name__ == "__main__":
    main()
