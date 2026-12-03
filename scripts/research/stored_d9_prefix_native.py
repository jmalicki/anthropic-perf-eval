"""Build and verify the full native stored-D9-prefix transfer profiles."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path

from scripts.memory_contract_report import report as memory_frame_report
from scripts.research.greedy_neighbourhood import ROOT, build_one

PROFILES = {
    "bank": list(range(32)),
    "copy": [],
    "mixed": [15, 16, 17, 18, 19, 20, 21, 30, 31],
}


def build_options(base, banked):
    copy_groups = [group for group in range(32) if group not in banked]
    records = []
    for record in base["packet_records"]:
        item = {
            **record,
            "offset": 0,
            "fields": [4, 6, 7],
            "lease_values": True,
            "terminal_two_hop": True,
            "two_hop_stored_prefix": True,
        }
        if item["depth"] == 7:
            item["two_hop_prefix_copy_groups"] = copy_groups
        records.append(item)
    return {
        **base,
        "packet_records": records,
        "packet_address_reuse_prefix": None,
        "packet_address_full_bias_sites": [],
        "packet_address_flow_bias": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--profile", choices=PROFILES, action="append")
    parser.add_argument("--stagger", type=int)
    args = parser.parse_args()
    args.out.mkdir(parents=True)
    plan = json.loads((ROOT / "docs/studies/stage1-graded-883-plan.json").read_bytes())
    success = True
    for profile in args.profile or PROFILES:
        banked = PROFILES[profile]
        options = build_options(plan["build_options"], banked)
        if args.stagger is not None:
            options["greedy_stagger_cycles"] = args.stagger
        row = build_one(plan, options, 16, args.out, profile, None)
        tape = row.pop("instrs", None)
        row.pop("build_s", None)
        row.pop("options", None)
        if tape is not None:
            row["issues"] = dict(Counter(engine for bundle in tape for engine, ops in bundle.items() for _ in ops))
            row["arith_floor"] = (row["lanes"] + 59) // 60
            kernel = Path(row["kernel"])
            row["instruction_sha256"] = hashlib.sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest()
            row["frames_preserved"] = memory_frame_report(kernel, spec="frame-preserving", layouts="all")["ok"]
            evidence = json.loads(Path(row["scheduler_json"]).read_bytes())
            tail_reads = Counter(
                (op["source_info"]["round"], op["opcode"])
                for op in evidence["ssa_ops"]
                if op["source_info"]["round"] in (14, 15) and op["source_info"]["phase"] == "tree_access"
            )
            row["last_packet_visits"] = {f"{round}.{op}": count for (round, op), count in sorted(tail_reads.items())}
        success &= bool(row.get("passed") and row.get("proved") and row.get("frames_preserved"))
        print(json.dumps({"profile": profile, "banked": banked, **row}), flush=True)
    return 0 if success else 1


if __name__ == "__main__":
    raise SystemExit(main())
