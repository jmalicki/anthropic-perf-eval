"""Compare a fixed-instruction reduced benchmark with the native affine offers."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path

from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import build_kernel_with_args
from solver.count_bounds.replay import replay


def build_options(forms, budget):
    options = dict(
        forest_height=4,
        batch_size=32,
        rounds=5,
        execution_contract="graded",
        values_only=True,
        merge_hash_stages=True,
        index_form="mirrored",
        index_early_terms="final",
        select_bit_source="path",
        packet_records=[dict(depth=3, offset=0, fields=[2, 0, 1])],
        emission_plan=[[kind] * 4 for kind in ("bits", "bits-flow", "bits-flow", "gather", "gather")],
        transform=["pure-cse"],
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
        cpsat_deterministic_time=budget,
        cpsat_time_limit=90,
    )
    if forms != "default":
        options["address_forms"] = {f"r3.g{group}": form for group, form in enumerate(forms)}
    return options


def selected_offers(fixed, resolved):
    """Identify equivalent FMA operations by the original result register."""
    original = {op["dest"]: op for op in fixed["ssa_ops"] if op["opcode"] == "vselect"}
    return [
        {"vselect_op": original[op["dest"]]["id"], "fma_op": op["id"], "dest": op["dest"]}
        for op in resolved["ssa_ops"]
        if op["opcode"] == "multiply_add" and op.get("dest") in original
    ]


def compare(output, forms, budget, export_only):
    output.mkdir()
    if export_only:
        os.environ["CPSAT_EXPORT_ONLY"] = "1"
    options = build_options(forms, budget)
    fixed = None
    with (output / "receipt.jsonl").open("x") as receipt:
        for enabled in (False, True):
            arm = "open" if enabled else "fixed"
            model, schedule, kernel = (output / (arm + suffix) for suffix in (".pb", ".ssa.json", ".kernel.json"))
            os.environ["CPSAT_EXPORT_MODEL"] = str(model.resolve())
            settings = dict(cpsat_boolean_select_fma=enabled, output_json=str(schedule), verbose=True)
            result = dict(arm=arm, address_forms=forms, deterministic_budget=budget)
            if export_only:
                try:
                    build_kernel_with_args(**options, **settings)
                except (RuntimeError, ValueError) as error:
                    if "CP-SAT export-only" not in str(error):
                        raise
                else:
                    raise RuntimeError("native export unexpectedly ran a solver")
            else:
                instructions, stats = build_kernel_with_args(**options, **settings)
                save_kernel_to_json(instructions, str(kernel), 4, 32, 5, 123, values_only=True)
                measured = replay(kernel, schedule)
                scheduled = json.loads(schedule.read_text())
                selected = selected_offers(fixed, scheduled) if enabled else []
                if not enabled:
                    fixed = scheduled
                if len(instructions) != measured["cycles"] or len(instructions) != scheduled["total_cycles"]:
                    raise ValueError("physical replay differs from the scheduled makespan")
                result.update(
                    replay=measured,
                    schedule_cycles=scheduled["total_cycles"],
                    instructions=len(instructions),
                    stats={key: stats[key] for key in stats if key.startswith("cpsat_") and key != "cpsat_wall_secs"},
                    lb_cycles=stats["lb_cycles"],
                    transform_sites=dict(stats.get("transform_sites") or {}),
                    selected=selected,
                )
            result["model_sha256"] = sha256(model.read_bytes()).hexdigest()
            line = json.dumps(result, sort_keys=True)
            receipt.write(line + "\n")
            receipt.flush()
            print(line, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--forms", choices=("default", "aabb", "bbbb", "cccc"), default="aabb")
    parser.add_argument("--budget", type=float, default=12)
    parser.add_argument("--export-only", action="store_true")
    args = parser.parse_args()
    compare(args.output, args.forms, args.budget, args.export_only)


if __name__ == "__main__":
    main()
