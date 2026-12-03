"""Build matched full native reserve and two-hop ordinary-rank continuation tapes."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path

from scripts.memory_contract_report import report as memory_frame_report
from scripts.research.greedy_neighbourhood import ROOT, build_one


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--address-encoding", default="aa" + "b" * 30, help="'' omits site-specific address forms")
    args = parser.parse_args()
    args.out.mkdir(parents=True)
    plan = json.loads((ROOT / "docs/studies/stage1-graded-883-plan.json").read_bytes())
    base = plan["build_options"]
    records = [
        {**record, "offset": 0, "lease_values": True, "terminal_two_hop": True} for record in base["packet_records"]
    ]
    success = True
    address_evidence = []
    second_visit = []
    for name, options in (
        ("native", base),
        (
            "two-hop",
            {
                **base,
                "packet_records": records,
                "packet_address_reuse_prefix": None,
                "packet_address_full_bias_sites": [],
                "packet_address_flow_bias": False,
            },
        ),
    ):
        row = build_one(plan, options, 16, args.out, name, args.address_encoding or None)
        instructions = row.pop("instrs", None)
        row.pop("build_s", None)
        row.pop("options", None)
        if instructions is not None:
            row["issues"] = dict(
                Counter(engine for bundle in instructions for engine, slots in bundle.items() for _ in slots)
            )
            evidence = json.loads(Path(row["scheduler_json"]).read_bytes())
            forms = evidence["run_options"]["address_forms"]
            applied_forms = row["transform_sites"].get("address-forms", 0)
            address_evidence.append((forms, applied_forms))
            row["configured_address_form_rounds"] = dict(Counter(site.split(".")[0] for site in forms))
            lanes_by_round = Counter()
            visit_ops = Counter()
            for op in evidence["ssa_ops"]:
                source = op["source_info"]
                engine = op["engine"]
                round_number = source["round"]
                if engine in ("alu", "valu"):
                    stage = "setup" if round_number is None else f"R{round_number}"
                    lanes_by_round[stage] += 8 if engine == "valu" else 1
                if round_number in (14, 15) and source["phase"] == "tree_access":
                    visit_ops[f"R{round_number}.{engine}.{op['opcode']}"] += 1
            if sum(lanes_by_round.values()) != row["lanes"]:
                raise ValueError("Per-round arithmetic lanes disagree with the physical issues")
            second_visit.append(visit_ops)
            row["lanes_by_round"] = dict(lanes_by_round)
            row["arithmetic_floor"] = (row["lanes"] + 59) // 60
            row["second_visit_tree_access_ops"] = dict(visit_ops)
            row["kernel_sha256"] = hashlib.sha256(Path(row["kernel"]).read_bytes()).hexdigest()
            row["frames_preserved"] = memory_frame_report(Path(row["kernel"]), spec="frame-preserving", layouts="all")[
                "ok"
            ]
        print(json.dumps({"variant": name, **row}), flush=True)
        success &= bool(row.get("passed") and row.get("proved") and row.get("frames_preserved"))
    matched_forms = len(address_evidence) == 2 and address_evidence[0] == address_evidence[1]
    matched_visit = len(second_visit) == 2 and second_visit[0] == second_visit[1]
    print(
        json.dumps({"matched_address_form_sites": matched_forms, "matched_second_visit_ops": matched_visit}), flush=True
    )
    return 0 if success and matched_forms and matched_visit else 1


if __name__ == "__main__":
    raise SystemExit(main())
