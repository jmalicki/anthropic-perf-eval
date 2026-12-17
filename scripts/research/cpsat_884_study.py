"""Regenerate and measure the pinned full-size native 884 CP-SAT study."""

from argparse import ArgumentParser
from hashlib import sha256
import json
import os
from pathlib import Path
import re

HINT_DELTA = Path(__file__).resolve().parents[2] / "docs/studies/native-884-cpsat-hint-delta.json"
RAW_DIGEST = {
    "none": "d61bc5aba11cc53610cdcef88b6453957065fc3776d503d9fb7b0d8ca889042a",
    "static": "47c6e2350c021ad4f1bcc3b149b41b0a269f4a22df67fbfd90d508cdcec913dc",
}
STUDY_DIGEST = {
    "none": "84ccfa096ef9faa35328caea1be6b9198a14e8c4015d8bff2f9b845ae265e671",
    "static": "84c16069832efd2e34dfc0c8e56b6665492ff102740574e724b9f8911061b3a9",
}
LP_WORKERS = "default_lp fixed max_lp max_lp_sym pseudo_costs quick_restart reduced_costs".split()
SEARCH_FILTERS = {
    "production": [],
    "no-lp": LP_WORKERS,
    "scheduling-lns": LP_WORKERS + "core no_lp quick_restart_no_lp graph_* rnd_*".split(),
}


def checked_blob(path, expected):
    blob = path.read_bytes()
    if sha256(blob).hexdigest() != expected:
        raise ValueError(f"unexpected SHA-256 for {path}; expected {expected}")
    return blob


def export(folder):
    # Keep this code path in a separate process from the Python OR-Tools import.
    from kernel_build_args import build_kernel_with_args
    from solver.emission_plan import expand_plan

    plan = json.loads(Path("docs/studies/stage1-graded-884-plan.json").read_text())
    options = plan["build_options"] | dict(
        rounds=16,
        address_forms={f"r3.g{i}": form for i, form in enumerate(plan["incumbent"]["address_encoding"])},
        use_greedy=False,
        cpsat_greedy_bounds="policy-only",
        cpsat_split_shift_hint=True,
        cpsat_greedy_alap_slack="none",
        cpsat_symmetry_rows="none",
        cpsat_lane_model="free",
        asap_alap_tightening="energetic",
        cpsat_objective="makespan",
        cpsat_compact_precedence=False,
        cpsat_deterministic_time=0.01,
        cpsat_time_limit=180,
        cpsat_workers=1,
    )
    for rows, digest in RAW_DIGEST.items():
        dest = folder / f"native-{rows}.pb"
        if dest.exists():
            raise FileExistsError(dest)
        os.environ["CPSAT_EXPORT_MODEL"] = str(dest)
        os.environ["SCHEDULER_EXPORT_ON_ERROR_PATH"] = str(folder / f"native-{rows}.error.json")
        try:
            build_kernel_with_args(
                emission_plan=expand_plan(plan, 16, 32, 10),
                verbose=True,
                debug_ablation="disable-makespan-bounds" if rows == "none" else "disable-pooled-issue",
                cpsat_makespan_rows="static" if rows == "static" else None,
                **options,
            )
        except RuntimeError as exc:
            # The export comes before search, and this budget can end in presolve.
            if "CP-SAT scheduling failed" not in str(exc):
                raise
        checked_blob(dest, digest)


def prepare(folder):
    from ortools.sat import cp_model_pb2

    hint_delta = json.loads(HINT_DELTA.read_text())
    models = {}
    for rows, digest in RAW_DIGEST.items():
        model = cp_model_pb2.CpModelProto.FromString(checked_blob(folder / f"native-{rows}.pb", digest))
        hint = dict(zip(model.solution_hint.vars, model.solution_hint.values, strict=True))
        hint.update(hint_delta)
        model.ClearField("solution_hint")
        model.solution_hint.vars.extend(range(len(model.variables)))
        model.solution_hint.values.extend(hint[i] for i in range(len(model.variables)))
        dest = folder / f"{rows}.pb"
        raw = model.SerializeToString()
        if sha256(raw).hexdigest() != STUDY_DIGEST[rows]:
            raise ValueError(f"normalized {rows} model has an unexpected digest")
        models[rows] = model
        dest.write_bytes(raw)

    baseline, static = models["none"], models["static"]
    rows = [row for row in static.constraints if row.name.startswith(("makespan_ge_static_headtail", "makespan_rows_"))]
    common = [
        row for row in static.constraints if not row.name.startswith(("makespan_ge_static_headtail", "makespan_rows_"))
    ]
    assert len(rows) == 57
    for row in rows:
        value = sum(c * static.solution_hint.values[i] for c, i in zip(row.linear.coeffs, row.linear.vars, strict=True))
        assert any(lo <= value <= hi for lo, hi in zip(row.linear.domain[::2], row.linear.domain[1::2], strict=True))
    del static.constraints[:]
    static.constraints.extend(common)
    assert static == baseline


def solve(folder, args):
    from ortools import __version__
    from ortools.sat import cp_model_pb2
    from ortools.sat.python import cp_model

    if __version__ != "9.15.6755":
        raise ValueError(f"expected OR-Tools 9.15.6755, got {__version__}")
    path = folder / f"{args.rows}.pb"
    model = cp_model_pb2.CpModelProto.FromString(checked_blob(path, STUDY_DIGEST[args.rows]))
    makespan = next(i for i, var in enumerate(model.variables) if var.name == "makespan")
    name = f"{args.rows}-{args.profile}-w{args.workers}-batch{args.batch}-d{args.dtime:g}"
    cp = cp_model.CpModel()
    assert cp.proto.parse_text_format(str(model))
    check = folder / f"{name}.roundtrip.pb"
    assert cp.export_to_file(str(check))
    assert cp_model_pb2.CpModelProto.FromString(check.read_bytes()) == model
    check.unlink()

    solver = cp_model.CpSolver()
    params = solver.parameters
    params.max_deterministic_time = args.dtime
    params.max_time_in_seconds = 180
    params.num_workers = args.workers
    params.interleave_search = True
    params.interleave_batch_size = args.batch
    params.random_seed = 1
    params.log_search_progress = True
    params.log_to_stdout = False
    params.ignore_subsolvers.extend(SEARCH_FILTERS[args.profile])
    incumbents = []

    class Incumbent(cp_model.CpSolverSolutionCallback):
        def on_solution_callback(self):
            incumbents.append(dict(makespan=int(self.objective_value), dtime=self.deterministic_time))

    with (folder / f"{name}.log").open("w") as log:

        def record(line):
            print(line, file=log)

        solver.log_callback = record
        status = solver.status_name(solver.solve(cp, Incumbent()))

    response = solver.response_proto
    found = status in ("OPTIMAL", "FEASIBLE")
    if status in ("OPTIMAL", "INFEASIBLE"):
        stop = "proof"
    elif status == "MODEL_INVALID":
        stop = "invalid model"
    elif response.wall_time >= params.max_time_in_seconds:
        stop = "wall-clock backstop"
    elif response.deterministic_time >= args.dtime:
        stop = "dtime"
    else:
        stop = "early stop"
    trace = (folder / f"{name}.log").read_text()
    origins = re.findall(r"^#\d+\s+\S+\s+best:\d+\s+.*\s{2,}(\S.*)$", trace, re.M)
    report = dict(
        status=status,
        best=response.solution[makespan] if found else None,
        bound=response.best_objective_bound if found else None,
        dtime_used=response.deterministic_time,
        complete=stop in ("proof", "dtime"),
        stopped_on=stop,
        branches=response.num_branches,
        first_origin=origins[0] if origins else None,
        final_origin=response.solution_info,
        incumbents=incumbents,
    )
    result = json.dumps(report, indent=2)
    (folder / f"{name}.json").write_text(result + "\n")
    print(result)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("export", "prepare", "solve"))
    parser.add_argument("directory", type=Path)
    parser.add_argument("--rows", choices=("none", "static"), default="none")
    parser.add_argument("--profile", choices=SEARCH_FILTERS, default="production")
    parser.add_argument("--workers", type=int, choices=(1, 4), default=1)
    parser.add_argument("--batch", type=int, choices=(0, 1), default=0)
    parser.add_argument("--dtime", type=float, default=2)
    args = parser.parse_args()
    folder = args.directory.resolve()
    folder.mkdir(parents=True, exist_ok=True)
    if args.phase == "export":
        export(folder)
    elif args.phase == "prepare":
        prepare(folder)
    else:
        solve(folder, args)


if __name__ == "__main__":
    main()
