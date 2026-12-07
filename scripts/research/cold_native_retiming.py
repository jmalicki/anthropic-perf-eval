"""Discover and verify an 881-cycle kernel from the native 883 reserve tape."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

from problem import SCRATCH_SIZE
from scripts.kernel_lift import simulator_cycles
from scripts.output_paths import require_distinct_outputs
from scripts.research import calendar_unit_fma, discover_affine_startup, physical_operand_sharing, reuse_store_pointers
from scripts.research.affine_select_repack import read_json, repack
from scripts.research.constant_issue_repair import checked_layouts, instruction_digest, lift_source, verify_reference
from scripts.research.constant_issue_search import discover, find_flow_calendar
from scripts.research.constant_splat_calendar import compact_earlier_broadcasts
from scripts.research.scratch_version_layout import ScratchLayout, allocate, verify_versions
from verification.packet_layout_frame import compare, validate_straight_line_tape


def calendar_counts(instructions):
    cycles = simulator_cycles(instructions)
    issued_rows = sum(any(slots for engine, slots in row.items() if engine != "debug") for row in instructions)
    return {
        "cycles": cycles,
        "calendar_rows": len(instructions),
        "counted_empty_rows": cycles - issued_rows,
        "inactive_rows": len(instructions) - cycles,
    }


def cold_retime(source, *, flow_budget=12.0, startup_budget=5.0, sharing_budget=1.0, contraction_budget=95.0):
    """Apply the verified physical passes with only the original tape as input."""
    budgets = (flow_budget, startup_budget, sharing_budget, contraction_budget)
    if not all(math.isfinite(budget) and budget > 0 for budget in budgets):
        raise ValueError("all deterministic budgets must be finite and positive")
    if not isinstance(source, dict) or not isinstance(source.get("instrs"), list):
        raise ValueError("expected a native kernel JSON with instruction bundles")
    if "relaxed_scratch" in source:
        raise ValueError("expected a kernel with the machine's scratch limit")
    frozen, _ = checked_layouts(source)
    if (frozen.forest_height, frozen.batch_size, frozen.rounds) != (10, 256, 16):
        raise ValueError("the native 883 route expects height 10, batch 256 and 16 rounds")
    validate_straight_line_tape(source["instrs"])
    native_counts = calendar_counts(source["instrs"])
    if native_counts["cycles"] != 883 or native_counts["counted_empty_rows"] == 883:
        raise ValueError("the source must contain physical instructions and execute in 883 cycles")
    stages = {}

    def record(name, tape, **details):
        stages[name] = {
            **details,
            **calendar_counts(tape["instrs"]),
            "instruction_sha256": instruction_digest(tape["instrs"]),
        }

    def finish(status, result=None):
        work = (
            stages.get("flow_calendar", {}).get("calendar_deterministic_time", 0.0)
            + stages.get("affine_startup", {}).get("dtime", 0.0)
            + stages.get("operand_sharing", {}).get("deterministic_time", 0.0)
            + stages.get("contraction", {}).get("deterministic_time", 0.0)
        )
        return result, {"status": status, "deterministic_time": work, "stages": stages}

    record("native", source)
    pointer_tape, pointers = reuse_store_pointers.rewrite(source)
    record("store_pointer_reuse", pointer_tape, **pointers)
    instructions, units = calendar_unit_fma.rewrite(pointer_tape["instrs"])
    if compare(pointer_tape["instrs"], instructions) != "PROVED":
        raise ValueError("unit-FMA lowering failed its physical memory check")
    units_tape = pointer_tape | {"instrs": instructions}
    record("unit_fma", units_tape, **units)

    layout = ScratchLayout(instructions, SCRATCH_SIZE)
    recolored = layout.lower(allocate(layout, SCRATCH_SIZE, reuse_gap=4, repack_one=True))
    checked = verify_versions(instructions, recolored, SCRATCH_SIZE, SCRATCH_SIZE)
    guarded = units_tape | {"instrs": recolored}
    record("guarded_scratch", guarded, checked_word_reads=checked)

    _, graph = lift_source(guarded)
    clocks, stages["flow_calendar"] = find_flow_calendar(graph, flow_budget)
    if clocks is None:
        return finish("flow_calendar_unresolved")
    plan, stages["affine_startup"] = discover_affine_startup.discover(
        guarded, graph, clocks, startup_budget, prefer_slack=True
    )
    if plan is None:
        return finish("affine_startup_unresolved")
    physical = repack(guarded, graph, clocks, plan)
    if physical is None:
        return finish("affine_startup_not_emittable")
    affine, flow_moves, vector_shifts = physical
    record("affine_tape", affine, flow_moves=flow_moves, vector_shifts=len(vector_shifts))

    early, changes = compact_earlier_broadcasts(affine, include_arithmetic=True)
    record("earlier_uniform_setup", early, changes=changes)
    prepared, sharing = physical_operand_sharing.share(early, deterministic_time=sharing_budget, wall_backstop=300)
    record("operand_sharing", prepared, **sharing)
    if sharing["stop"] == "wall-clock backstop":
        return finish("operand_sharing_incomplete")

    result, stages["contraction"] = discover(prepared, contraction_budget)
    if result is None:
        return finish("contraction_unresolved")
    verify_reference(result, affine)
    record("output", result, verified_headers=[7, 8])
    if stages["output"]["cycles"] > 881:
        return finish("target_unresolved")
    return finish("recovered", result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="native reserve kernel JSON, optionally gzipped")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--flow-deterministic-time", type=float, default=12.0)
    parser.add_argument("--startup-deterministic-time", type=float, default=5.0)
    parser.add_argument("--sharing-deterministic-time", type=float, default=1.0)
    parser.add_argument("--contraction-deterministic-time", type=float, default=95.0)
    args = parser.parse_args()
    outputs = (args.out,) if args.report is None else (args.out, args.report)
    try:
        require_distinct_outputs(outputs, inputs=(args.source,))
        if any(path.exists() or path.is_symlink() for path in outputs):
            raise ValueError("choose fresh output and report paths")
        result, report = cold_retime(
            read_json(args.source),
            flow_budget=args.flow_deterministic_time,
            startup_budget=args.startup_deterministic_time,
            sharing_budget=args.sharing_deterministic_time,
            contraction_budget=args.contraction_deterministic_time,
        )
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    encoded = json.dumps(report, indent=2) + "\n"
    if args.report:
        with args.report.open("x") as stream:
            stream.write(encoded)
    if result is not None:
        with args.out.open("x") as stream:
            stream.write(json.dumps(result, separators=(",", ":")) + "\n")
    print(encoded, end="")
    return 0 if result is not None else 1


if __name__ == "__main__":
    raise SystemExit(main())
