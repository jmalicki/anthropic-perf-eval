"""Compare native terminal polynomial readout against the pinned graded plan."""

import argparse
from collections import Counter
import gzip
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


def selector_clock(graph, round_number, groups):
    definitions = {op["dest"]: op for op in graph["ssa_ops"] if op["dest"]}
    readouts = {group: [] for group in groups}
    for op in graph["ssa_ops"]:
        region = op.get("region", {})
        group = region.get("group")
        if (
            group in readouts
            and region.get("round") == round_number
            and region.get("kind", "").startswith("tree_access:")
            and op["opcode"] in ("multiply_add", "vselect")
        ):
            readouts[group].append(op)
    clocks = []
    for group, ops in readouts.items():
        if len(ops) != 21:
            raise RuntimeError("polynomial readout did not emit three full seven-operation trees")
        predicate_dates = {}
        for op in ops:
            predicate = op["srcs"][0]["VReg"]["id"]
            producer = definitions[f"v{predicate}_v"]
            source_round = producer["source_info"]["round"]
            predicate_dates[source_round] = producer["cycle"]
        if set(predicate_dates) != set(range(round_number - 3, round_number)):
            raise RuntimeError("readout does not use the three preceding path predicates")
        latest = predicate_dates[round_number - 1]
        clocks.append(
            {
                "group": group,
                "predicate_cycles": [predicate_dates[r] for r in range(round_number - 3, round_number)],
                "readout_issued_before_latest_predicate_ready": sum(op["cycle"] <= latest for op in ops),
                "first_readout_cycle": min(op["cycle"] for op in ops),
                "last_readout_cycle": max(op["cycle"] for op in ops),
            }
        )
    return clocks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--order", choices=("both", "early", "late"), default="both")
    parser.add_argument("--tapes", type=Path)
    parser.add_argument("--groups", type=int, nargs="+", help="replace the default 2- and 4-group cohorts")
    args = parser.parse_args()
    plan_path = Path("docs/studies/stage1-graded-883-plan.json")
    plan = json.loads(plan_path.read_bytes())
    opts = plan["build_options"] | {
        "forest_height": 10,
        "batch_size": 256,
        "rounds": 16,
        "address_forms": {f"r3.g{i}": form for i, form in enumerate(plan["incumbent"]["address_encoding"])},
    }
    rows = expand_plan(plan, opts["rounds"], opts["batch_size"] // 8, opts["forest_height"])
    last_child = opts["rounds"] - 1
    orders = ("early", "late") if args.order == "both" else (args.order,)
    if args.tapes:
        args.tapes.mkdir(parents=True, exist_ok=True)
    results = []
    with TemporaryDirectory(prefix="ape-polynomial-packet-") as temp:
        schedule = Path(temp) / "schedule.json"
        cohorts = (tuple(args.groups),) if args.groups else ((0, 1), (28, 29, 30, 31))
        for groups in ((), *cohorts):
            trials = [(0, None), *((bits, order) for order in orders for bits in (2, 3))] if groups else [(0, None)]
            for bits, order in trials:
                trial = opts | {
                    "packet_strided_selects": [
                        site
                        for site in opts["packet_strided_selects"]
                        if not (site[0] == last_child and site[1] in groups)
                    ],
                }
                kwargs = args_to_build_kwargs(
                    **trial,
                    emission_plan=rows,
                    output_json=str(schedule),
                    use_git_sha=False,
                )
                label = {"groups": groups, "polynomial_bits": bits, "oldest_leaf_first": order == "early"}
                try:
                    tape, stats = build_tick_tock_kernel_ssa(
                        **(kwargs | {"verbose": False}),
                        _shallow_scratch_groups=groups,
                        _shallow_scratch_fma_leaves=12 if groups and not bits else 0,
                        _shallow_scratch_polynomial_bits=bits,
                        _shallow_scratch_polynomial_early=order == "early",
                    )
                except (ScratchBudgetExceeded, RuntimeError) as error:
                    if not isinstance(error, ScratchBudgetExceeded) and "scratch window" not in str(error):
                        raise
                    results.append(label | {"rejected": str(error)})
                    continue
                if stats.get("budget_exceeded"):
                    raise RuntimeError("over-budget tape returned")
                materialized = json.loads(schedule.read_bytes())
                proof = check(tape, materialized)
                if not proof.ok:
                    raise RuntimeError(proof.findings[0].message)
                remaining = Counter(
                    op["region"]["group"]
                    for op in materialized["ssa_ops"]
                    if op["opcode"] == "vload"
                    and op.get("region", {}).get("round") == last_child - 1
                    and op["region"]["kind"].startswith("tree_access:")
                )
                expected = {group: 8 for group in range(opts["batch_size"] // 8) if group not in groups}
                if remaining != expected:
                    raise RuntimeError("terminal lookup ownership differs from the chosen group list")
                replayed = replay(tape, None, groups, 16)
                digest = instruction_digest(tape)
                if not groups and digest != plan["incumbent"]["instr_sha256"]:
                    raise RuntimeError("original compiler path missed the pinned digest")
                work = Counter(engine for bundle in tape for engine, slots in bundle.items() for _ in slots)
                work["arithmetic"] = work["alu"] + 8 * work["valu"]
                loads = Counter(slot[0] for bundle in tape for slot in bundle.get("load", ()))
                item = label | {
                    "cycles": len(tape),
                    "peak_scratch": materialized["peak_live_words"],
                    "digest": digest,
                    "issues": dict(work),
                    "load_opcodes": dict(loads),
                    "removed_terminal_vloads": 8 * len(groups),
                    "replay": [
                        {"header": x["header"], "cases": x["cases"], "covered_d3_d4_edges": len(x["d3_d4_edges"])}
                        for x in replayed
                    ],
                }
                if bits:
                    item["selector_clock"] = selector_clock(materialized, last_child - 1, groups)
                print(item, flush=True)
                results.append(item)
                if args.tapes and bits:
                    name = f"g{groups[0]}-g{groups[-1]}-degree{bits}-{order}"
                    artifact = {k: opts[k] for k in ("forest_height", "batch_size", "rounds", "values_only")}
                    artifact |= {"instrs": tape, "instruction_sha256": digest}
                    (args.tapes / (name + ".json.gz")).write_bytes(
                        gzip.compress(json.dumps(artifact, separators=(",", ":")).encode(), mtime=0)
                    )
                    (args.tapes / (name + ".ssa.json.gz")).write_bytes(
                        gzip.compress(schedule.read_bytes(), compresslevel=3, mtime=0)
                    )
    print(json.dumps({"plan_sha256": sha256(plan_path.read_bytes()).hexdigest(), "arms": results}, indent=2))


if __name__ == "__main__":
    main()
