"""Export and replay matched shallow and late-first whole-kernel source models."""

import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path

from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import build_kernel_with_args
from solver.count_bounds.replay import replay
from solver.emission_plan import expand_plan

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("arm", choices=("shallow", "expanded"))
parser.add_argument("out", type=Path)
parser.add_argument("--replay", type=Path)
parser.add_argument("--pool-flow-weight", type=int)
parser.add_argument("--makespan-rows", choices=("floor", "engine_load"), default="floor")
args = parser.parse_args()
# Replay the original whole-calendar study through the scheduler's debug controls.
if args.pool_flow_weight is not None and args.pool_flow_weight < 0:
    parser.error("--pool-flow-weight must be nonnegative")
ablation = {None: "disable-pooled-issue", 0: "disable-issue-windows-and-flow"}.get(
    args.pool_flow_weight, "disable-issue-windows"
)
args.out = args.out.resolve()
args.out.mkdir()
plan = json.loads(Path("docs/studies/stage1-graded-883-plan.json").read_text())
forms = {f"r3.g{i}": f for i, f in enumerate(plan["incumbent"]["address_encoding"])}
options = plan["build_options"] | dict(
    rounds=16,
    batch_size=256,
    forest_height=10,
    use_greedy=False,
    enable_eliminate_vbroadcast=False,
    cpsat_split_shift_hint=True,
    cpsat_greedy_bounds="policy-only",
    cpsat_greedy_alap_slack="none",
    cpsat_symmetry_rows="none",
    cpsat_makespan_rows=args.makespan_rows,
    debug_ablation=ablation,
    cpsat_pooled_issue_flow_weight=args.pool_flow_weight or None,
    cpsat_objective="makespan",
    cpsat_deterministic_time=4,
    cpsat_time_limit=480,
    cpsat_workers=1,
    cpsat_interleave=True,
    cpsat_random_seed=0,
    address_forms=forms,
    cpsat_factored_shallow_addresses=True,
    cpsat_packet_full_bias_choices=args.arm == "expanded",
)
os.environ["CPSAT_EXPORT_MODEL"] = str(args.out / "model.pb")
if args.replay:
    os.environ["CPSAT_REPLAY_DIR"] = str(args.replay.resolve())
schedule, kernel = args.out / "schedule.json", args.out / "kernel.json"
instrs, stats = build_kernel_with_args(
    emission_plan=expand_plan(plan, 16, 32, 10),
    output_json=str(schedule),
    verbose=True,
    **options,
)
save_kernel_to_json(instrs, str(kernel), 10, 256, 16, 123, values_only=True)
ports = Counter()
for bundle in instrs:
    for engine, slots in bundle.items():
        ports[engine] += len(slots)
receipt = dict(
    mode=args.arm,
    pooled_issue_flow_weight=args.pool_flow_weight,
    model_sha256=hashlib.sha256((args.out / "model.pb").read_bytes()).hexdigest(),
    tape_sha256=hashlib.sha256(json.dumps(instrs, separators=(",", ":")).encode()).hexdigest(),
    cycles=stats["cycles"],
    bound=stats["lb_cycles"],
    peak_scratch=stats["peak_live"],
    transform_sites=stats["transform_sites"],
    ports=dict(ports),
    cpsat={k: v for k, v in stats.items() if k.startswith("cpsat_")},
    replay=replay(kernel, schedule),
)
(args.out / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
print(json.dumps(receipt))
