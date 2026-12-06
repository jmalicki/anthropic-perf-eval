"""Bound core plus shared optional setup work in first three ticks."""

import gzip, hashlib, json, sys
from pathlib import Path
from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model
from cpsat_lab._model import snapshot
from endpoint import require, objective_cap, tighten
from choice_lags import add_choice_lags
from prefix import task_list, project
from startup_choices import encoding_rows

HERE = Path(__file__).resolve().parent


def main():
    raw = gzip.decompress((HERE / "model.pb.gz").read_bytes())
    require(
        hashlib.sha256(raw).hexdigest() == "befbf7937d193dfe39320970f157440fdcd6308e884c62c48e2da91e6a7574e0",
        "source mismatch",
    )
    p = cp_model_pb2.CpModelProto.FromString(raw)
    booleans = {i for i, v in enumerate(p.variables) if list(v.domain) == [0, 1]}
    add_choice_lags(p, booleans)
    objective_cap(p, 12153)
    _, _, bounds, ordinary, guarded, _ = tighten(p)
    tasks = task_list(p)
    setup = next(i for i, v in enumerate(p.variables) if v.name == "alt_present_12028")
    indices = [i for i, (e, _, g) in enumerate(tasks) if e == "cumul_valu" and g == setup]
    require(len(indices) == 1, "setup interval not unique")
    task = indices[0]
    symbols = {}
    m = project(p, bounds, ordinary, guarded, tasks, 3, {1: 8, 2: 40}, artifacts=symbols)
    encoding = encoding_rows(p, m, symbols["guards"])
    core = sum(x for vals in symbols["work"].values() for x in vals)
    setup_terms = [v for (i, t), v in symbols["issues"].items() if i == task and t < 3]
    require(len(setup_terms) > 0, "setup has no retained early event")
    producer = next(i for i, v in enumerate(p.variables) if v.name == "alt_present_12027")
    c4 = next(i for i, v in enumerate(p.variables) if v.name == "c4")
    sub = next(i for i, v in enumerate(p.variables) if v.name == "c12027")
    broadcast = next(i for i, v in enumerate(p.variables) if v.name == "c12028")
    require(p.variables[c4].domain[0] >= 0, "negative parent start")
    require(
        any(
            r.HasField("bool_or") and not r.enforcement_literal and set(r.bool_or.literals) == {~setup, producer}
            for r in p.constraints
        ),
        "setup does not imply producer",
    )

    def edge(target, source, guards):
        return any(
            r.HasField("linear")
            and set(r.enforcement_literal) == set(guards)
            and list(r.linear.vars) == [target, source]
            and list(r.linear.coeffs) == [1, -1]
            and list(r.linear.domain) == [1, 2**63 - 1]
            for r in p.constraints
        )

    require(edge(sub, c4, [producer]) and edge(broadcast, sub, [setup, producer]), "setup early chain missing")
    m.add(symbols["guards"][setup] == 1)
    for (i, t), v in symbols["issues"].items():
        if i == task and t < 2:
            m.add(v == 0)
    m.maximize(core + 8 * sum(setup_terms))
    receipt = json.loads((HERE / "setup-conditional-launch.json").read_bytes())
    require(hashlib.sha256(snapshot(m)).hexdigest() == receipt["model_sha256"], "setup projection changed")
    require(
        receipt["status"] == "OPTIMAL" and receipt["maximum"] == 82 and receipt["best_bound"] == 82,
        "setup receipt changed",
    )
    if "--rerun" in sys.argv:
        solver = cp_model.CpSolver()
        solver.parameters.num_workers = 1
        solver.parameters.random_seed = 0
        solver.parameters.linearization_level = 2
        solver.parameters.max_deterministic_time = 2
        status = solver.solve(m)
        require(
            status == cp_model.OPTIMAL and solver.objective_value == 82 and solver.best_objective_bound == 82,
            "setup solve differs",
        )
    print("Conditional setup projection checked; recorded maximum 82")


if __name__ == "__main__":
    main()
