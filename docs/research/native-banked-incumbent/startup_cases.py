"""Test which arithmetic mixtures attain the required startup at the native floor."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import sys

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "native-proof-strength"))
from choice_lags import add_choice_lags
from endpoint import CAPACITY, WEIGHT, WEIGHTED_CAPACITY, objective_cap, tighten
from prefix import project, task_list
from startup_choices import encoding_rows, launch_bounds


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("matched", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    raw = args.model.read_bytes()
    endpoint = json.loads(args.matched.read_bytes())["endpoint"]
    if endpoint["sha256"] != sha256(raw).hexdigest():
        raise ValueError("endpoint certificate belongs to another model")
    horizon = endpoint["unconditional_floor"]
    tail = endpoint["drain_upper_by_store_tick"]
    width = 5
    prefix_width = 3
    projections = list(launch_bounds(raw, horizon, width, 4))
    upper = {row["width"]: row["upper"] for row in projections}
    middle = horizon - prefix_width - (1 + len(tail))
    required = endpoint["core_mass"] - middle * WEIGHTED_CAPACITY - sum(tail)
    if endpoint["unowned_credit"] or required != upper[prefix_width]:
        raise ValueError("endpoints do not require an exactly saturated middle")

    source = cp_model_pb2.CpModelProto.FromString(raw)
    add_choice_lags(source, {i for i, v in enumerate(source.variables) if list(v.domain) == [0, 1]})
    objective_cap(source, horizon)
    _, _, bounds, ordinary, guarded, _ = tighten(source)
    tasks = task_list(source)
    symbols = {}
    model = project(
        source,
        bounds,
        ordinary,
        guarded,
        tasks,
        width,
        {k: value for k, value in upper.items() if k < width},
        artifacts=symbols,
    )
    encoding_rows(source, model, symbols["guards"])
    charge = Counter()
    for engine, _, guard in tasks:
        if guard is not None:
            charge[guard] += WEIGHT.get(engine, 0)
    core = defaultdict(list)
    for (index, tick), issue in symbols["issues"].items():
        engine, _, guard = tasks[index]
        if engine in WEIGHT and (guard is None or charge[guard] == charge[~guard]):
            core[engine, tick].append(issue)
    model.clear_objective()
    model.add(sum(term for tick in range(prefix_width) for term in symbols["work"][tick]) == required)
    for tick in range(prefix_width, width):
        for engine in WEIGHT:
            model.add(sum(core[engine, tick]) == CAPACITY[engine])

    cases = []
    scalar_max = min(required, prefix_width * CAPACITY["cumul_alu"])
    for scalar in range(required % WEIGHT["cumul_valu"], scalar_max + 1, WEIGHT["cumul_valu"]):
        case = model.clone()
        case.add(sum(x for tick in range(prefix_width) for x in core["cumul_alu", tick]) == scalar)
        solver = cp_model.CpSolver()
        solver.parameters.num_workers = 1
        solver.parameters.random_seed = 0
        solver.parameters.max_deterministic_time = 6
        solver.parameters.linearization_level = 2
        status = solver.solve(case)
        row = dict(
            scalar=scalar,
            status=solver.status_name(status),
            branches=solver.num_branches,
            deterministic_time=solver.response_proto.deterministic_time,
        )
        if status in (cp_model.FEASIBLE, cp_model.OPTIMAL):
            row["prefix_alu_valu"] = [
                [sum(solver.value(x) for x in core[e, t]) for e in ("cumul_alu", "cumul_valu")] for t in range(width)
            ]
        cases.append(row)
    args.output.write_text(
        json.dumps(
            dict(horizon=horizon, projections=projections, required_prefix=required, case_budget=6, cases=cases),
            indent=2,
        )
        + "\n"
    )


if __name__ == "__main__":
    main()
