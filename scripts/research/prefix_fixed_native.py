"""Greedy and CP-SAT retiming of one exact round-prefix native instruction stream."""

import argparse
import json
import math
from pathlib import Path


def replay(tape, bundles):
    from solver.count_bounds.replay import simulate_samples

    return simulate_samples({"values_only": True} | tape | {"instrs": bundles})["cycles"]


def verify_cached(tape, controls):
    from scripts.research.fixed_instruction_control import check_identity

    for kind in ("greedy", "fixed_cpsat"):
        checked = controls[kind]
        if "bundles" in checked:
            check_identity(tape["instrs"], checked["bundles"])
            if replay(tape, checked["bundles"]) != checked["cycles"]:
                raise ValueError(f"cached native {kind} control has inconsistent cycle counts")


def measure(tape, deterministic_time=10.0, workers=4, seed=0):
    from scripts.kernel_lift import asap, check_schedule
    from scripts.reduced_ladder import tape_sha
    from scripts.research.core_guided_retiming import ExtendedHeader, lift_tape
    from scripts.research.fixed_instruction_control import check_identity, solve_fixed
    from scripts.reschedule_kernel import emit, greedy
    from verification.memory_alias import MemLayout

    if not math.isfinite(deterministic_time) or deterministic_time <= 0 or workers < 1:
        raise ValueError("fixed native control requires a positive deterministic budget and worker count")
    if "relaxed_scratch" in tape:
        raise ValueError("expected a machine-legal native tape")
    layout = MemLayout.from_metadata(tape, require_complete=True)
    original = tape["instrs"]
    graph = lift_tape(original, [layout, ExtendedHeader(layout.forest_height, layout.batch_size, layout.rounds)])
    source = [op.cycle for op in graph.ops]
    list_schedule = greedy(graph, "height")
    if errors := check_schedule(graph, list_schedule):
        raise ValueError(f"native greedy calendar violates the lifted graph: {errors[0]}")
    rescheduled = emit(graph, list_schedule)
    check_identity(original, rescheduled)

    original_cycles, greedy_cycles = replay(tape, original), replay(tape, rescheduled)
    hint, hint_kind = min(((source, "original"), (list_schedule, "greedy")), key=lambda pair: max(pair[0]))
    try:
        fixed = solve_fixed(graph, hint, original, deterministic_time, workers=workers, seed=seed)
    except IndexError as error:
        if str(error) != "absl::btree_map::at":
            raise
        # The 9.15 backend can throw before returning a response, even with a
        # valid model and hint. Report the independent bound and keep the replays.
        lower = max(asap(graph)) + 1
        fixed = dict(
            status="ERROR",
            stop="backend error",
            error=str(error),
            bound=lower,
            bound_method="critical path",
            critical_path=lower,
            bound_matches_verified_schedule=lower == min(original_cycles, greedy_cycles),
            budget=deterministic_time,
            deterministic_time=None,
            hit_wall_clock=False,
            seed=seed,
            workers=workers,
            valu_shift=False,
        )
    else:
        if fixed["status"] not in ("OPTIMAL", "FEASIBLE", "UNKNOWN"):
            raise ValueError(f"fixed-instruction CP-SAT rejected a checked native tape: {fixed['status']}")
    if "bundles" in fixed:
        cycles = replay(tape, fixed["bundles"])
        if fixed["bound"] > cycles or (fixed["status"] == "OPTIMAL" and fixed["bound"] != cycles):
            raise ValueError("fixed-instruction CP-SAT bound disagrees with replayed native cycles")
        fixed["cycles"] = cycles
        fixed["replay_checked"] = True
    return {
        "source_sha256": tape_sha(tape),
        "layouts": ["frozen7", "local8"],
        "original": {"cycles": original_cycles},
        "greedy": {
            "cycles": greedy_cycles,
            "bundles": rescheduled,
            "instruction_identity": True,
            "graph_checked": True,
            "replay_checked": True,
        },
        "fixed_cpsat": fixed | {"hint": hint_kind},
    }


def measure_path(path, deterministic_time=10.0, workers=4, seed=0):
    return measure(json.loads(Path(path).read_text()), deterministic_time, workers, seed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tape", type=Path)
    parser.add_argument("--dtime", type=float, default=10.0)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args()
    print(json.dumps(measure_path(args.tape, args.dtime, args.workers, args.seed)))


if __name__ == "__main__":
    main()
