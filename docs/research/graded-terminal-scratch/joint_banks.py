"""Cross the early bank routing and terminal scratch choices on one full compiler input."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import args_to_build_kwargs
from measure import counts, terminal_loads
from scheduler_rs import ScratchBudgetExceeded, build_tick_tock_kernel_ssa
from scripts.research.constant_issue_repair import instruction_digest
from scripts.research.shallow_scratch_packets import replay
from solver.emission_plan import expand_plan
from verification.kernel_dataflow import check


def run(plan, banks, groups, path, out):
    opts = plan["build_options"].copy()
    if not banks:
        opts.update(
            packet_grandchild_bank_limit=0, packet_child_shared_bank_sites=[], packet_child_dedicated_bank=False
        )
    opts.update(
        forest_height=plan["forest_height"],
        batch_size=8 * plan["groups"],
        address_forms={f"r3.g{i}": form for i, form in enumerate(plan["incumbent"]["address_encoding"])},
        packet_strided_selects=[
            site for site in opts["packet_strided_selects"] if site[0] != plan["rounds"] - 1 or site[1] not in groups
        ],
    )
    rows = expand_plan(plan, plan["rounds"], plan["groups"], plan["forest_height"])
    kwargs = args_to_build_kwargs(emission_plan=rows, output_json=str(path), use_git_sha=False, **opts)
    label = {"early_banks": banks, "terminal_groups": list(groups)}
    try:
        tape, stats = build_tick_tock_kernel_ssa(
            **(kwargs | {"verbose": False}),
            _shallow_scratch_groups=groups,
            _shallow_scratch_fma_leaves=12 if groups else 0,
        )
    except ScratchBudgetExceeded as exc:
        return label | {"scratch_rejection": str(exc)}
    if stats["budget_exceeded"]:
        raise ValueError("compiler returned an over-budget tape")
    graph = json.loads(path.read_bytes())
    result = check(tape, graph)
    if not result.ok:
        raise ValueError(result.findings[0].message)
    digest = instruction_digest(tape)
    if banks and not groups and digest != plan["incumbent"]["instr_sha256"]:
        raise ValueError(f"original banked tape digest changed: {digest}")
    gathers = terminal_loads(graph, plan["rounds"] - 2)
    expected = {g: 8 for g in range(plan["groups"]) if g not in groups}
    if gathers != expected:
        raise ValueError(f"unexpected terminal packet reads: {gathers}")
    name = f"banks-{int(banks)}-terminal-{len(groups)}.json"
    save_kernel_to_json(
        tape, out / name, plan["forest_height"], opts["batch_size"], plan["rounds"], 123, memory_contract="graded"
    )
    physical = replay(tape, None, groups, 16)
    return label | {
        "cycles": len(tape),
        "work": counts(tape),
        "terminal_gathers": sum(gathers.values()),
        "peak_scratch": graph["peak_live_words"],
        "digest": digest,
        "replay": [{"header": r["header"], "cases": r["cases"], "edges": len(r["d3_d4_edges"])} for r in physical],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    plan = json.loads(Path("docs/studies/stage1-graded-888-plan.json").read_bytes())
    groups = tuple(range(plan["groups"] - 4, plan["groups"]))
    args.output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as tmp:
        rows = []
        for banks, terminal in ((True, ()), (True, groups), (False, ()), (False, groups)):
            row = run(plan, banks, terminal, Path(tmp) / "graph.json", args.output)
            rows.append(row)
            print(json.dumps(row), flush=True)
    (args.output / "comparison.json").write_text(json.dumps(rows, indent=2) + "\n")


if __name__ == "__main__":
    main()
