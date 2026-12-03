"""CP-SAT retiming with the input tape's exact instructions and addresses."""

from collections import Counter

from scripts.kernel_lift import check_schedule
from scripts.reschedule_kernel import cpsat, emit


def check_identity(original_bundles, bundles):
    """Check executable engine, opcode, operands and multiplicity."""

    def instructions(program):
        return Counter(
            (engine, tuple(slot))
            for bundle in program
            for engine, slots in bundle.items()
            if engine != "debug"
            for slot in slots
        )

    expected = instructions(original_bundles)
    actual = instructions(bundles)
    if actual != expected:
        raise ValueError(
            f"fixed-instruction retiming changed the tape: "
            f"{sum((expected - actual).values())} missing and {sum((actual - expected).values())} extra slots"
        )


def solve_fixed(graph, hint, original_bundles, deterministic_time, *, workers=4, seed=0, time_limit=600.0):
    """Check the original dependence graph and issue widths before returning an emitted tape."""
    schedule, shifted, info = cpsat(
        graph, hint, deterministic_time, time_limit, workers=workers, valu_shift=False, log=False, seed=seed
    )
    if info["status"] in ("OPTIMAL", "INFEASIBLE"):
        stop = "proof"
    elif info["hit_wall_clock"]:
        stop = "wall-clock backstop"
    elif info["deterministic_time"] >= deterministic_time:
        stop = "deterministic budget"
    else:
        stop = "other"
    result = info | dict(budget=deterministic_time, workers=workers, seed=seed, stop=stop, valu_shift=False)
    if schedule is None:
        return result
    if shifted:
        raise ValueError("fixed-instruction solver returned a changed instruction encoding")
    errors = check_schedule(graph, schedule)
    if errors:
        raise ValueError(f"fixed-instruction schedule violates the lifted graph: {errors[:4]}")
    bundles = emit(graph, schedule)
    check_identity(original_bundles, bundles)
    return result | dict(bundles=bundles, instruction_identity=True, graph_checked=True)
