"""Emit a full 16-round H10/B256 reserve control or a typed split-lease experiment."""

import argparse
import copy
import json
from collections import Counter
from pathlib import Path

from kernel_build_args import build_kernel_with_args
from scripts.address_forms_producer import match_sites, materialise
from scripts.reduced_ladder import tape_sha
from scripts.research.graded_root_prefixes import check_frame
from scripts.research.greedy_neighbourhood import build_one
from solver.emission_plan import expand_plan


def options(plan, layout, promoted, carry):
    opts = copy.deepcopy(plan["build_options"])
    if layout == "original":
        return opts
    d3, d5, d7 = opts["packet_records"]
    d3.update(offset=360, lease_values=True)
    d7.update(offset=0, tree_lease={"offset": 2023, "first_parent": 8, "tree_first": True})
    d5.update(offset=384, lease_values=True, lookbehind=True, fields=[0, 1, 2])
    if layout == "relocated":
        return opts
    d5.update(
        stride=4, fields=[0, 2, 3], anchor={"field": 1, "target_depth": 7, "raw_tree": True, "direct_words": True}
    )
    retained = 32 - promoted
    d7["users"] = list(range(retained))
    for round_id in (7, 9):
        opts["packet_address_reuse_prefix"][round_id] = retained
    opts["packet_strided_selects"] = [
        site for site in opts["packet_strided_selects"] if site[0] != 8 or site[1] < retained
    ]
    if carry:
        opts["deep_pointer_prefix"][7] = promoted
    return opts


def main():
    arg = argparse.ArgumentParser(description=__doc__)
    arg.add_argument("out", type=Path)
    arg.add_argument("--layout", choices=["original", "relocated", "anchored"], required=True)
    arg.add_argument("--promoted", type=int, choices=range(32), default=0)
    arg.add_argument("--carry", action="store_true")
    args = arg.parse_args()
    if args.layout != "anchored" and (args.promoted or args.carry):
        arg.error("promoted groups and carry require an anchored layout")
    args.out.mkdir(exist_ok=False, parents=True)
    plan = json.loads(Path("docs/studies/stage1-graded-883-plan.json").read_bytes())
    opts = options(plan, args.layout, args.promoted, args.carry)
    rows = expand_plan(plan, 16, 32, 10)
    baseline = args.out / "baseline.ssa.json"
    build_kernel_with_args(
        emission_plan=rows, output_json=str(baseline), verbose=False, **(opts | dict(batch_size=256, forest_height=10))
    )
    emitted = json.loads(baseline.read_bytes())
    baseline.unlink()
    encoding = plan["incumbent"]["address_encoding"]
    choices = {
        str(site["address"]): encoding[site["region"]["group"]]
        for site in match_sites(emitted)
        if site["region"]["round"] == 3
    }
    opts.update(materialise(choices, emitted))
    result = build_one(plan, opts, 16, args.out, "result", None)
    if not result.get("passed"):
        raise ValueError(result)
    tape = json.loads((args.out / "result.kernel.json").read_bytes())
    counts = Counter()
    for bundle in tape["instrs"]:
        counts.update({e: len(slots) for e, slots in bundle.items()})
    print(
        json.dumps(
            {
                "cycles": result["cycles"],
                "arithmetic_lanes": result["lanes"],
                "peak_live": result["peak_scratch"],
                "instructions": counts,
                "instruction_sha256": tape_sha(tape),
                "replays": check_frame(tape["instrs"], 16),
            }
        )
    )


if __name__ == "__main__":
    main()
