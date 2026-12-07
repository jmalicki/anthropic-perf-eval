"""Use the normal build entry to return native optimization statistics and physical instructions."""

import argparse
import json
from pathlib import Path

from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import build_kernel_with_args
from solver.count_bounds.replay import replay


def compare(output):
    output.mkdir()
    options = dict(
        forest_height=4,
        batch_size=16,
        rounds=3,
        execution_contract="graded",
        values_only=True,
        use_greedy=False,
        enable_valu_shift=False,
        enable_eliminate_vbroadcast=False,
        const_choice="load",
        select_choice="vselect",
        emit_pauses=False,
        force_zero_gap=True,
        cpsat_makespan_rows="none",
        cpsat_greedy_alap_slack="none",
        cpsat_symmetry_rows="none",
        cpsat_objective="makespan",
        cpsat_workers=1,
        cpsat_random_seed=0,
        cpsat_deterministic_time=2,
        cpsat_time_limit=90,
    )
    receipt = []
    for target in (None, "auto", 55, 54):
        name = str(target) if target is not None else "direct"
        schedule, kernel = output / f"{name}.schedule.json", output / f"{name}.kernel.json"
        instructions, stats = build_kernel_with_args(
            **options, cpsat_issue_hint_target=target, output_json=str(schedule), verbose=True
        )
        save_kernel_to_json(instructions, str(kernel), 4, 16, 3, 123, values_only=True)
        machine = replay(kernel, schedule)
        measured = {
            key: stats[key]
            for key in (
                "cpsat_status",
                "lb_cycles",
                "cpsat_deterministic_time",
                "cpsat_stop",
                "cpsat_variables",
                "cpsat_constraints",
            )
        }
        if target is not None:
            phases = stats["cpsat_issue_hint"]
            measured["cpsat_issue_hint"] = phases
            if (
                not phases["final_started"]
                or abs(
                    sum(phases[k] for k in ("projection_dtime", "completion_dtime", "final_dtime"))
                    - measured["cpsat_deterministic_time"]
                )
                > 1e-10
            ):
                raise ValueError(f"invalid native stage budget report: {measured}")
        if not (
            machine["cycles"] == len(instructions) == measured["lb_cycles"] == 55
            and measured["cpsat_status"] == "Optimal"
        ):
            raise ValueError(f"unexpected native proof and tape: {measured}, {machine}")
        receipt.append(dict(target=target, optimizer=measured, machine=machine))
        print(json.dumps(receipt[-1]), flush=True)
    (output / "report.json").write_text(json.dumps(receipt, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    compare(parser.parse_args().output)
