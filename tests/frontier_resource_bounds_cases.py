"""Exhaustively check frontier capacity implications on small exported models."""

from google.protobuf import text_format
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from scripts.research.cpsat_proto_ops import to_solver_model
from scripts.research.frontier_resource_bounds import add_bounds


def difference(model, a, b, lag, *, if_present=None):
    row = model.proto.constraints.add()
    row.linear.vars.extend((a.index, b.index))
    row.linear.coeffs.extend((-1, 1))
    row.linear.domain.extend((lag, (1 << 63) - 1))
    if if_present is not None:
        row.enforcement_literal.append(if_present.index)


def assignments(proto):
    model = to_solver_model(proto)
    assert not model.validate()

    class Collect(cp_model.CpSolverSolutionCallback):
        def __init__(self):
            super().__init__()
            self.rows = set()

        def on_solution_callback(self):
            self.rows.add(tuple(self.value(model.get_int_var_from_proto_index(i)) for i in range(len(proto.variables))))

    solver = cp_model.CpSolver()
    solver.parameters.enumerate_all_solutions = True
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = 1
    callback = Collect()
    assert solver.solve(model, callback) == cp_model.OPTIMAL
    return callback.rows


def example(*, second_mandatory, guarded_tail):
    model = cp_model.CpModel()
    anchor = model.new_int_var(0, 1, "a")
    sources = [model.new_int_var(1, 4, f"s{i}") for i in range(2)]
    frontier = model.new_int_var(1, 4, "f")
    targets = [model.new_int_var(3, 8, f"t{i}") for i in range(2)]
    horizon = model.new_int_var(5, 10, "h")
    intermediate = model.new_int_var(4, 9, "tail")
    active = model.new_bool_var("active")
    model.add_max_equality(frontier, sources).with_name("frontier_max")
    for source in sources:
        difference(model, anchor, source, 1)
    for target in targets:
        difference(model, frontier, target, 2)
        difference(model, target, intermediate, 1, if_present=active if guarded_tail else None)
    difference(model, intermediate, horizon, 1)
    intervals = [model.new_fixed_size_interval_var(source + 1, 1, "") for source in sources]
    # This occupies no slot when inactive, and must not be included in the proof.
    intervals.append(model.new_optional_fixed_size_interval_var(sources[0] + 1, 1, active, ""))
    model.add_cumulative(intervals, [1, 1, 1], 1)
    target_intervals = [model.new_fixed_size_interval_var(targets[0], 1, "")]
    if second_mandatory:
        target_intervals.append(model.new_fixed_size_interval_var(targets[1], 1, ""))
    else:
        target_intervals.append(model.new_optional_fixed_size_interval_var(targets[1], 1, active, ""))
    model.add_cumulative(target_intervals, [1, 1], 1)
    return text_format.Parse(str(model.proto), cp_model_pb2.CpModelProto())


def test_absolute_relative_and_transitive_bounds_preserve_all_assignments():
    proto = example(second_mandatory=True, guarded_tail=False)
    before = assignments(proto)
    assert before
    observed = {(a, b): row for a, b, row in add_bounds(proto)}
    assert observed[None, 3].lag == 2
    assert observed[0, 3].lag == 2
    assert observed[3, 6].lag == 5
    assert (observed[0, 3].release, observed[0, 3].deadline, observed[0, 3].work) == (2, 1, 2)
    assert assignments(proto) == before


def test_optional_events_and_guarded_paths_are_never_charged():
    for optional, guard in ((True, False), (False, True), (True, True)):
        proto = example(second_mandatory=not optional, guarded_tail=guard)
        before = assignments(proto)
        bounds = {(a, b): row.lag for a, b, row in add_bounds(proto)}
        assert (3, 6) not in bounds
        assert assignments(proto) == before


def test_transitive_events_are_counted_when_requested():
    model = cp_model.CpModel()
    sources = [model.new_int_var(0, 1, f"s{i}") for i in range(2)]
    frontier = model.new_int_var(0, 1, "f")
    middle = model.new_int_var(1, 3, "middle")
    targets = [model.new_int_var(2, 5, f"t{i}") for i in range(2)]
    horizon = model.new_int_var(4, 7, "h")
    model.add_max_equality(frontier, sources).with_name("frontier_max")
    difference(model, frontier, middle, 1)
    for target in targets:
        difference(model, middle, target, 1)
        difference(model, target, horizon, 2)
    model.add_cumulative([model.new_fixed_size_interval_var(target, 1, "") for target in targets], [1, 1], 1)
    proto = text_format.Parse(str(model.proto), cp_model_pb2.CpModelProto())
    before = assignments(proto)
    assert before
    assert not add_bounds(proto)
    bounds = {(a, b): row.lag for a, b, row in add_bounds(proto, transitive=True)}
    assert bounds[frontier.index, horizon.index] == 5
    assert assignments(proto) == before


def test_repeated_max_terms_do_not_duplicate_work():
    proto = example(second_mandatory=True, guarded_tail=False)
    front = next(row.lin_max for row in proto.constraints if row.name == "frontier_max")
    duplicate = front.exprs.add()
    duplicate.CopyFrom(front.exprs[0])
    bounds = {(a, b): row.lag for a, b, row in add_bounds(proto)}
    assert bounds[0, 3] == 2
