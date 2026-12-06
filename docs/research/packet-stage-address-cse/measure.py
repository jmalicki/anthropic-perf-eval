"""Compile the protected one-FMA anchor geometry with the native reserve driver."""

from argparse import ArgumentParser
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from scripts.memory_contract_report import report
from scripts.research.greedy_neighbourhood import build_one


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--without-cse", action="store_true")
    args = parser.parse_args()
    plan = json.loads(Path("docs/studies/stage1-graded-883-plan.json").read_bytes())
    options = dict(plan["build_options"], batch_size=256, forest_height=10)
    options["address_forms"] = {f"r3.g{g}": form for g, form in enumerate(plan["incumbent"]["address_encoding"])}
    d3, d5, d7 = options["packet_records"]
    options["packet_records"] = [
        dict(d3, tree_resident=7, tree_resident_restore=True),
        dict(d5, offset=0, stride=4, anchor=dict(field=3, target_depth=7, chain_setup_offsets=True)),
        dict(d7, offset=128, lookbehind=True, fields=[0, 1, 2], lookup="anchor", digit_flow=False),
    ]
    if not args.without_cse:
        options["transform"] = [*options["transform"], "address-cse"]
    args.output.mkdir()
    row = build_one(plan, options, 16, args.output, "result", None)
    instrs = row.pop("instrs", None)
    row.pop("build_s", None)
    row["options"] = options
    if instrs is not None:
        kernel = Path(row["kernel"])
        row["physical_issues"] = dict(Counter(e for b in instrs for e, sequence in b.items() for _ in sequence))
        row["kernel_sha256"] = sha256(kernel.read_bytes()).hexdigest()
        row["both_frames"] = report(kernel, spec="frame-preserving", layouts="all")["ok"]
    (args.output / "receipt.json").write_text(json.dumps(row, indent=2) + "\n")
    return int(not (row.get("passed") and row.get("proved") and row.get("both_frames")))


if __name__ == "__main__":
    raise SystemExit(main())
