"""Apply the existing R6 child-bank option to all groups on a rank-carry source."""

import argparse
import json
from pathlib import Path

# Set PYTHONPATH to include the native rank-carry study and its compiler.
from measure import measure


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("out", type=Path)
    p.add_argument("arm", choices=("a-carry", "original", "mixed-carry"))
    p.add_argument(
        "--share-r7-banks", action="store_true", help="Reuse the group’s selected R7 bank for the earlier child"
    )
    args = p.parse_args()
    plan = json.loads(Path("docs/studies/stage1-graded-888-plan.json").read_bytes())
    plan["build_options"]["packet_child_shared_bank_sites"] = [(6, g) for g in range(plan["groups"])]
    plan["build_options"]["packet_child_dedicated_bank"] = not args.share_r7_banks
    result = measure(plan, args.arm, args.out)
    (args.out / args.arm / "receipt.json").write_text(json.dumps(result, indent=2) + "\n")
