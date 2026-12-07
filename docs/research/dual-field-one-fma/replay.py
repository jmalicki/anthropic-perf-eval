"""Rebuild the D7/D9 source experiment in a new output directory."""

import argparse
from collections import Counter
import gzip
import json
import os
import subprocess
import sys
from pathlib import Path

from kernel_build_args import build_kernel_with_args
from scripts.address_forms_producer import match_sites, materialise
from scripts.reduced_ladder import tape_sha
from scripts.research.graded_root_prefixes import check_frame
from solver.emission_plan import expand_plan
from verification.kernel_dataflow import check, format_report

STUDY = Path(__file__).resolve().parent
FIXED = "e6e3153cc510bcab74c1f1dea7dcc8fffb0b8b3396badfd751ffecba5a9b4859"
PADDED = "59944aeebf1304837365cda3436046ff89b333600fce573cf47c3e890c4a3c49"


def configure(plan):
    options = plan["build_options"].copy()
    shallow, middle, distal = (dict(record) for record in options["packet_records"])
    shallow.update(tree_resident=7, tree_resident_restore=True)
    middle.update(
        offset=0,
        tree_resident=39,
        tree_resident_restore=True,
        anchor={"field": 3, "target_depth": 7, "half_anchors": True},
        joint_child_anchor=True,
        serial_field_bank=True,
        anchor_banks=[{"offset": 224 + 16 * i, "users": list(range(i, 32, 2))} for i in range(2)],
    )
    distal.update(
        offset=0,
        lease_values=True,
        stride=4,
        lookbehind=True,
        fields=[0, 2, 3],
        tree_lease={"offset": 2015, "first_parent": 8, "tree_first": True},
        lookup="anchor",
    )
    prefix = list(options["packet_address_reuse_prefix"])
    prefix[7] = 0
    options.update(
        forest_height=10,
        batch_size=256,
        emission_plan=expand_plan(plan, 16, 32, 10),
        verbose=False,
        packet_records=[shallow, distal, middle],
        packet_address_reuse_prefix=prefix,
        packet_address_full_bias_sites=[*options["packet_address_full_bias_sites"], *([9, g] for g in range(32))],
        packet_strided_selects=[site for site in options["packet_strided_selects"] if site[0] != 6],
    )
    return options


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--project", type=Path, default=Path.cwd(), help="patched native source checkout")
    args = parser.parse_args()
    plan = json.loads((args.project / "docs/studies/stage1-graded-883-plan.json").read_bytes())
    options = configure(plan)
    if any(os.environ.get(name) for name in ("PACKET_ORDER_FILE", "PACKET_ORDER_WINDOW", "PACKET_ORDER_WATCH")):
        raise ValueError("replay requires a clean initial rank environment")
    args.output.mkdir()
    os.chdir(args.output)
    try:
        build_kernel_with_args(output_json="initial.json", **options)
        source = Path("initial.json")
    except RuntimeError as error:
        source = Path("scheduler_output_error.json")
        if "scratch" not in str(error) or not source.is_file():
            raise
    graph = json.loads(source.read_bytes())
    encoding = plan["incumbent"]["address_encoding"]
    forms = {
        str(site["address"]): encoding[site["region"]["group"]]
        for site in match_sites(graph)
        if site["region"]["round"] == 3
    }
    if len(forms) != 32:
        raise ValueError(f"R3 address match count {len(forms)}")
    options.update(materialise(forms, graph))
    rank = Path("rank.json").resolve()
    rank.write_bytes(gzip.decompress((STUDY / "rank.json.gz").read_bytes()))
    os.environ.update(PACKET_ORDER_FILE=str(rank), PACKET_ORDER_WINDOW="16")
    options.update(
        greedy_priority="fifo",
        greedy_flow_priority="key",
        greedy_load_priority="key",
        greedy_alu_priority="key",
        greedy_justify=0,
    )
    for key in ("greedy_stagger_cycles", "greedy_groups_in_flight"):
        options.pop(key)
    code, stats = build_kernel_with_args(output_json="physical.json", **options)
    if stats.get("budget_exceeded") or stats.get("relaxed_scratch"):
        raise ValueError("native allocation exceeded scratch")
    tape = dict(instrs=code, values_only=True, forest_height=10, batch_size=256, rounds=16)
    ssa = json.loads(Path("physical.json").read_bytes())
    dataflow = check(tape, ssa)
    if not dataflow.ok:
        raise ValueError(format_report(dataflow))
    if tape_sha(tape) != FIXED:
        raise ValueError("full native instruction digest differs")
    Path("original.kernel.json").write_text(json.dumps(tape, separators=(",", ":")))
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.research.dead_packet_store_lanes",
            "original.kernel.json",
            "result.kernel.json",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    proof = json.loads(proc.stdout)
    result = json.loads(Path("result.kernel.json").read_bytes())
    if tape_sha(result) != PADDED or proof["retired"] != 128:
        raise ValueError("padding proof differs")
    counts = Counter(engine for bundle in result["instrs"] for engine, slots in bundle.items() for _ in slots)
    report = dict(
        cycles=stats["cycles"],
        before=FIXED,
        after=PADDED,
        issues=dict(counts),
        arithmetic=counts["alu"] + 8 * counts["valu"],
        scratch=ssa["scratch_words_used"],
        peak=ssa["peak_live_words"],
        proof=proof,
        frames=check_frame(result["instrs"], 16),
    )
    Path("receipt.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report))


if __name__ == "__main__":
    main()
