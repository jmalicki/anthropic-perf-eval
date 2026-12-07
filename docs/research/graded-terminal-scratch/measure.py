"""Build and replay partial terminal scratch selection in the ordinary graded plan."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from kernel_build_args import args_to_build_kwargs
from scheduler_rs import ScratchBudgetExceeded, build_tick_tock_kernel_ssa
from scripts.research.constant_issue_repair import instruction_digest
from scripts.research.shallow_scratch_packets import replay
from solver.emission_plan import expand_plan
from verification.kernel_dataflow import check


def counts(tape):
    work = Counter(engine for bundle in tape for engine, ops in bundle.items() for _ in ops)
    work["arithmetic"] = work["alu"] + 8 * work["valu"]
    return dict(work)


def terminal_loads(schedule, rnd):
    loads = Counter()
    for op in schedule["ssa_ops"]:
        region = op.get("region", {})
        if op["opcode"] == "vload" and region.get("round") == rnd and region.get("kind", "").startswith("tree_access:"):
            loads[region["group"]] += 1
    return loads


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--max-fma", action="store_true", help="measure all-FMA leaves at sizes three and four")
    args = parser.parse_args()
    plan_path = Path("docs/studies/stage1-graded-883-plan.json")
    plan = json.loads(plan_path.read_bytes())
    opts = plan["build_options"] | {
        "forest_height": 10,
        "batch_size": 256,
        "rounds": 16,
        "address_forms": {f"r3.g{i}": v for i, v in enumerate(plan["incumbent"]["address_encoding"])},
    }
    rows = expand_plan(plan, opts["rounds"], opts["batch_size"] // 8, opts["forest_height"])
    trials = [
        ((), 0, None),
        ((0, 1), 0, None),
        ((0, 1), 12, None),
        ((30, 31), 0, None),
        ((0, 1, 2), 3, None),
        ((0, 1, 2, 3), 8, None),
        ((28, 29, 30, 31), 8, None),
    ]
    if args.max_fma:
        trials = [((), 0, None), ((0, 1, 2), 12, None), ((0, 1, 2, 3), 12, None), ((28, 29, 30, 31), 12, None)]
    reports = []
    baseline_loads = None
    with TemporaryDirectory(prefix="ape-r14-build-") as temp:
        path = Path(temp) / "schedule.json"
        pinned = {}
        for groups, leaves, in_flight in trials:
            trial = opts | {
                "packet_strided_selects": [
                    site
                    for site in opts["packet_strided_selects"]
                    if not (site[0] == opts["rounds"] - 1 and site[1] in groups)
                ],
            }
            if in_flight is not None:
                trial["greedy_groups_in_flight"] = in_flight
            kwargs = args_to_build_kwargs(
                **trial,
                emission_plan=rows,
                output_json=str(path),
                use_git_sha=False,
            )
            label = {"groups": groups, "fma_leaves": leaves, "groups_in_flight": trial["greedy_groups_in_flight"]}
            try:
                tape, stats = build_tick_tock_kernel_ssa(
                    **(kwargs | {"verbose": False}),
                    _shallow_scratch_groups=groups,
                    _shallow_scratch_fma_leaves=leaves,
                )
            except (ScratchBudgetExceeded, RuntimeError) as exc:
                if not isinstance(exc, ScratchBudgetExceeded) and "scratch window" not in str(exc):
                    raise
                print(label | {"rejected": str(exc)}, flush=True)
                reports.append(label | {"rejected": str(exc)})
                if in_flight is None:
                    if not any(not g and f == 24 for g, _, f in trials):
                        trials.append(((), 0, 24))
                    trials.append((groups, leaves, 24))
                continue
            graph = json.loads(path.read_bytes())
            if stats.get("budget_exceeded"):
                raise RuntimeError("over-budget tape returned")
            proof = check(tape, graph)
            if not proof.ok:
                raise RuntimeError(proof.findings[0].message)
            work = counts(tape)
            opcode_counts = Counter(slot[0] for bundle in tape for slot in bundle.get("load", ()))
            actual = terminal_loads(graph, opts["rounds"] - 2)
            digest = instruction_digest(tape)
            physical = [
                {"header": row["header"], "cases": row["cases"], "covered_d3_d4_edges": len(row["d3_d4_edges"])}
                for row in replay(tape, None, groups, 16)
            ]
            if not groups:
                if in_flight is None:
                    if digest != plan["incumbent"]["instr_sha256"]:
                        raise RuntimeError("pinned original compiler tape changed")
                    if sum(actual.values()) != opts["batch_size"]:
                        raise RuntimeError("unexpected original terminal packet load census")
                    baseline_loads = actual
                pinned[in_flight] = work
            expected = {g: n for g, n in baseline_loads.items() if g not in groups}
            if actual != expected:
                raise RuntimeError(f"terminal gathers changed unexpectedly: {dict(actual)} vs {expected}")
            delta = {e: work[e] - pinned[in_flight][e] for e in work}
            row = label | {
                "cycles": len(tape),
                "digest": digest,
                "work": work,
                "delta": delta,
                "loads_by_opcode": dict(opcode_counts),
                "peak_scratch": graph["peak_live_words"],
                "r14_retired": sum(baseline_loads.values()) - sum(actual.values()),
                "replay": physical,
            }
            print({k: v for k, v in row.items() if k != "replay"}, flush=True)
            reports.append(row)
    print(json.dumps({"plan_sha256": sha256(plan_path.read_bytes()).hexdigest(), "arms": reports}, indent=2))


if __name__ == "__main__":
    main()
