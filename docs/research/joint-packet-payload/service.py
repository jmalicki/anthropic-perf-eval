"""Read the exact unit issues, Boolean choices and clock bounds from a native model."""

from collections import Counter, defaultdict
from pathlib import Path
import sys

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "native-proof-strength"))
from choice_lags import add_choice_lags, consumer_disjunctions
from cpsat_lab.choice_windows import _arcs
from endpoint import WEIGHT, objective_cap, read_model, tighten
from prefix import CAPACITY, task_list
from startup_choices import encoding_rows


def clause(model, terms):
    if not any(term is True for term in terms):
        model.add_bool_or([term for term in terms if term is not False])


def boolean_projection(source):
    """Retain the original Boolean encodings, including the complete arm group."""
    model = cp_model.CpModel()
    guards = {}
    encoding_rows(source, model, guards)

    def literal(g):
        index = max(g, ~g)
        if index not in guards:
            var = source.variables[index]
            if list(var.domain) != [0, 1]:
                raise ValueError("expected original Boolean guard")
            guards[index] = model.new_bool_var(var.name)
        return guards[index] if g >= 0 else ~guards[index]

    for row in source.constraints:
        for kind in ("bool_and", "exactly_one", "at_most_one"):
            if row.HasField(kind):
                # Use clauses for an enforced exact/at-most-one, which the
                # CP-SAT public proto does not allow to be enforced directly.
                flags = [literal(g) for g in getattr(row, kind).literals]
                if not row.enforcement_literal:
                    getattr(model, f"add_{kind}")(flags)
                else:
                    guards_off = [~literal(g) for g in row.enforcement_literal]
                    if kind == "bool_and":
                        for flag in flags:
                            clause(model, [*guards_off, flag])
                    else:
                        if kind == "exactly_one":
                            clause(model, [*guards_off, *flags])
                        for j, flag in enumerate(flags):
                            for other in flags[j + 1 :]:
                                clause(model, [*guards_off, ~flag, ~other])
    return model, guards, literal


def prepare(raw, horizon):
    source = cp_model_pb2.CpModelProto.FromString(raw)
    model, guards, literal = boolean_projection(source)
    tasks = task_list(source)
    totals = defaultdict(Counter)
    for engine, _, guard in tasks:
        totals[engine][guard] += 1
    exact = {
        engine: sum(count if g is None else count * literal(g) for g, count in prices.items())
        for engine, prices in totals.items()
    }
    for engine in exact:
        model.add(exact[engine] <= horizon * CAPACITY[engine])
    work = sum(WEIGHT[e] * exact[e] for e in WEIGHT)
    objective_cap(source, horizon)
    bits = {i for i, v in enumerate(source.variables) if list(v.domain) == [0, 1]}
    add_choice_lags(source, bits)
    _, _, bounds, _, _, conditional = tighten(source)
    consumers = consumer_disjunctions(source, bits)
    n = len(source.variables)
    present_bounds = []
    for _, clock, guard in tasks:
        guarded = conditional.get(guard, {})
        begin, end = (
            max(bounds[clock], guarded.get(clock, bounds[clock])),
            -max(bounds[n + clock], guarded.get(n + clock, bounds[n + clock])),
        )
        for options in consumers.get(guard, ()):
            latest = max(
                -max(bounds[n + clock], conditional.get(option, {}).get(n + clock, bounds[n + clock]))
                for option in options
            )
            end = min(end, latest)
        if begin < 0 or end >= horizon:
            raise ValueError(f"active issue {source.variables[clock].name} can leave the counted calendar")
        if begin > end:
            if guard is None:
                model.add_bool_or([])
            else:
                model.add(literal(guard) == 0)
        present_bounds.append((begin, end))
    return source, model, guards, literal, work, tasks, bounds, present_bounds


def _solver(budget):
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.linearization_level = 2
    solver.parameters.max_deterministic_time = budget
    return solver
