"""Generate an optional complete hint from mandatory unit issues in one scheduling model."""

from dataclasses import dataclass

from ._model import load_model, snapshot, validate_budget


@dataclass(frozen=True)
class HintPreparation:
    model: bytes
    clocks: int
    projection: str
    completion: str | None
    deterministic_time: float


def _calendar(source):
    from ortools.sat import cp_model_pb2

    projected = cp_model_pb2.CpModelProto()
    projected.variables.extend(source.variables)
    clocks = set()
    intervals = {}
    for row in source.constraints:
        if row.enforcement_literal:
            continue
        if row.HasField("linear") and sorted(row.linear.coeffs) in ([-1, 1], [-1], [1]):
            projected.constraints.add().CopyFrom(row)
        if not row.HasField("cumulative") or row.cumulative.capacity.vars:
            continue
        kept = []
        for idx, demand in zip(row.cumulative.intervals, row.cumulative.demands, strict=True):
            event = source.constraints[idx]
            i = event.interval
            if (
                event.enforcement_literal
                or demand.vars
                or demand.offset != 1
                or i.size.vars
                or i.size.offset != 1
                or len(i.start.vars) != 1
                or list(i.start.coeffs) != [1]
                or i.start.offset != 0
                or i.end.vars != i.start.vars
                or i.end.coeffs != i.start.coeffs
                or i.end.offset != 1
            ):
                continue
            if idx not in intervals:
                intervals[idx] = len(projected.constraints)
                projected.constraints.add().CopyFrom(event)
            kept.append(intervals[idx])
            clocks.add(i.start.vars[0])
        if kept:
            cumulative = projected.constraints.add().cumulative
            cumulative.capacity.CopyFrom(row.cumulative.capacity)
            cumulative.intervals.extend(kept)
            for _ in kept:
                cumulative.demands.add(offset=1)
    return projected, sorted(clocks)


def prepare_issue_hint(source, *, objective_limit: int, projection_budget: float, completion_budget: float):
    """Try a cutoff on a disposable calendar. Return the original optimization model with a checked hint on success.

    Accepts a single unit-coefficient makespan minimization. Bounds, guards and objective on the
    returned model stay intact. On either stage's search failure the input bytes, including the
    old hint, are returned. Charge actual deterministic work before any subsequent optimization.
    """
    from ortools.sat import cp_model_pb2
    from ortools.sat.python import cp_model

    validate_budget(projection_budget)
    validate_budget(completion_budget)
    if type(objective_limit) is not int or not -(1 << 63) < objective_limit < (1 << 63) - 1:
        raise ValueError("objective_limit must be a finite int64 makespan")
    raw = snapshot(source)
    proto = cp_model_pb2.CpModelProto.FromString(raw)
    load_model(proto)
    obj = proto.objective
    if (
        not proto.HasField("objective")
        or len(obj.vars) != 1
        or list(obj.coeffs) != [1]
        or obj.offset != 0
        or obj.scaling_factor not in (0, 1)
        or obj.domain
    ):
        raise ValueError("requires a single makespan minimization with unit coefficient")
    goal = obj.vars[0]
    projected, clocks = _calendar(proto)
    if not clocks:
        return HintPreparation(raw, 0, "SKIPPED", None, 0.0)
    completion = cp_model_pb2.CpModelProto()
    completion.CopyFrom(proto)
    completion.ClearField("objective")
    completion.ClearField("solution_hint")
    elapsed = 0.0
    projected_status = None
    for stage, budget in ((projected, projection_budget), (completion, completion_budget)):
        row = stage.constraints.add().linear
        row.vars.append(goal)
        row.coeffs.append(1)
        row.domain.extend([-(1 << 63), objective_limit])
        solver = cp_model.CpSolver()
        solver.parameters.num_workers = 1
        solver.parameters.random_seed = 0
        solver.parameters.max_deterministic_time = budget
        solver.parameters.linearization_level = 2
        status = solver.solve(load_model(stage))
        name = solver.status_name(status)
        elapsed += solver.response_proto.deterministic_time
        if status == cp_model.MODEL_INVALID:
            raise ValueError(solver.response_proto.solution_info)
        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            return HintPreparation(
                raw, len(clocks), projected_status or name, name if projected_status else None, elapsed
            )
        values = solver.response_proto.solution
        if stage is projected:
            projected_status = name
            for clock in clocks:
                row = completion.constraints.add().linear
                row.vars.append(clock)
                row.coeffs.append(1)
                row.domain.extend([values[clock], values[clock]])
    proto.ClearField("solution_hint")
    proto.solution_hint.vars.extend(range(len(values)))
    proto.solution_hint.values.extend(values)
    return HintPreparation(proto.SerializeToString(deterministic=True), len(clocks), projected_status, name, elapsed)
