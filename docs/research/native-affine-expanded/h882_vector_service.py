"""Check unconditional-in-modes VALU service at a makespan of at most 882."""

from argparse import ArgumentParser
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

from choice_lags import add_choice_lags
from conditional_launch import check_clipped_assignment
from cpsat_lab._model import snapshot
from endpoint import objective_cap, read_model, require, tighten
from expanded_floor import SOURCE
from h882_open_drain import TARGET, prove
from prefix import CAPACITY, project, task_list
from startup_choices import encoding_rows

HERE = Path(__file__).resolve().parent
WIDTH = 4


def add_joint_lags(source, model, symbols, bounds):
    """Transfer an enforced difference to existing clock-threshold literals.

    If x >= y + k under G, then G and x <= t entail y <= t-k. Missing
    thresholds are omitted, so this construction can only relax the source.
    """
    n = len(source.variables)
    thresholds = symbols["thresholds"]
    guards = symbols["guards"]

    def presence(lit):
        index = max(lit, ~lit)
        require(list(source.variables[index].domain) == [0, 1], "unexpected source guard")
        if index not in guards:
            guards[index] = model.new_bool_var("")
        return guards[index] if lit >= 0 else ~guards[index]

    count = 0
    for row in source.constraints:
        if len(row.enforcement_literal) < 2 or not row.HasField("linear"):
            continue
        r = row.linear
        if len(r.vars) != 2 or set(r.coeffs) != {-1, 1} or len(r.domain) != 2:
            continue
        plus, minus = r.vars if r.coeffs[0] == 1 else reversed(r.vars)
        for x, y, lag in ((plus, minus, r.domain[0]), (minus, plus, -r.domain[1])):
            if lag <= -(1 << 50):
                continue
            for tick in range(WIDTH):
                if (x, tick) not in thresholds:
                    continue
                latest = tick - lag
                if latest >= WIDTH or latest >= -bounds[n + y]:
                    continue
                consequent = False if latest < bounds[y] else thresholds.get((y, latest))
                if consequent is None:
                    continue
                clause = [~thresholds[x, tick], *(~presence(lit) for lit in row.enforcement_literal)]
                if consequent is not False:
                    clause.append(consequent)
                model.add_bool_or(clause)
                count += 1
    return count


def launch_model(raw, transfer_joint_lags):
    source = cp_model_pb2.CpModelProto.FromString(raw)
    bits = {i for i, var in enumerate(source.variables) if list(var.domain) == [0, 1]}
    add_choice_lags(source, bits)
    objective_cap(source, TARGET)
    _, _, bounds, edges, conditional, _ = tighten(source)
    tasks = task_list(source)
    symbols = {}
    model = project(source, bounds, edges, conditional, tasks, WIDTH, {}, artifacts=symbols)
    encoding_rows(source, model, symbols["guards"])
    groups = 0
    for row in source.constraints:
        if row.HasField("exactly_one"):
            require(not row.enforcement_literal, "unexpected conditional exactly-one")
            choices = []
            for i in row.exactly_one.literals:
                require(i in bits, "expected positive Boolean choice")
                if i not in symbols["guards"]:
                    symbols["guards"][i] = model.new_bool_var("")
                choices.append(symbols["guards"][i])
            model.add_exactly_one(choices)
            groups += 1
    require(groups == 124, "incomplete new choice groups")
    count = add_joint_lags(source, model, symbols, bounds) if transfer_joint_lags else 0
    events = [(i, tick, v) for (i, tick), v in symbols["issues"].items() if tasks[i][0] == "cumul_valu"]
    model.maximize(sum(v for _, _, v in events))
    issue_names = [(tick, source.variables[tasks[i][1]].name, v.index) for i, tick, v in events]
    return model, issue_names, count, groups


def launch(raw, transfer_joint_lags):
    model, issues, count, groups = launch_model(raw, transfer_joint_lags)
    solver = cp_model.CpSolver()
    params = solver.parameters
    params.num_workers = 1
    params.random_seed = 0
    params.linearization_level = 2
    params.max_deterministic_time = 2
    status = solver.solve(model)
    require(
        status == cp_model.OPTIMAL and solver.best_objective_bound == solver.objective_value, "prefix proof incomplete"
    )
    values = list(solver.response_proto.solution)
    check_clipped_assignment(model, values)
    active = [(tick, name) for tick, name, index in issues if values[index]]
    require(len(active) == solver.objective_value, "prefix witness differs")
    return dict(
        model_sha256=sha256(snapshot(model)).hexdigest(),
        upper=len(active),
        optimum=sorted(active),
        status=solver.status_name(status),
        deterministic=solver.response_proto.deterministic_time,
        joint_threshold_clauses=count,
        exactly_one_groups=groups,
    )


def vector_count(source):
    offset = 0
    coefficients = Counter()
    for engine, _, guard in task_list(source):
        if engine != "cumul_valu":
            continue
        if guard is None or guard < 0:
            offset += 1
        if guard is not None:
            coefficients[max(guard, ~guard)] += 1 if guard >= 0 else -1
    return offset, {i: value for i, value in sorted(coefficients.items()) if value}


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    raw = read_model(HERE / "model.pb.gz")
    require(sha256(raw).hexdigest() == SOURCE, "wrong source")
    drain = prove(raw, (HERE / "proof.json").read_bytes(), (HERE / "combined-proof.json").read_bytes())
    source = cp_model_pb2.CpModelProto.FromString(raw)
    offset, coefficients = vector_count(source)
    control, exact = (launch(raw, enabled) for enabled in (False, True))
    middle = (TARGET - WIDTH - 3) * CAPACITY["cumul_valu"]
    ceiling = exact["upper"] + middle + drain["drain_valu_upper"]
    require(control["upper"] == 17 and exact["upper"] == 14 and ceiling == 5272, "vector accounting changed")
    report = dict(
        source_sha256=SOURCE,
        maximum_makespan=TARGET,
        relaxed_launch=control,
        strengthened_launch=exact,
        middle_capacity=middle,
        drain_capacity=drain["drain_valu_upper"],
        vector_ceiling=ceiling,
        vector_offset=offset,
        vector_guard_terms=len(coefficients),
    )
    payload = json.dumps(report, indent=2) + "\n"
    if args.output:
        with args.output.open("x") as f:
            f.write(payload)
    else:
        print(payload, end="")


if __name__ == "__main__":
    main()
