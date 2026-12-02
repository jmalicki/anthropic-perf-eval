#!/usr/bin/env python3
"""Measure the size of the CP-SAT models the pipeline builds, from exported models.

The table in docs/CPSAT_MODEL_SIZES.md comes from this script. It never solves a model:
it builds or captures each model, then counts what the model proto contains and, with
``--presolve``, runs CP-SAT presolve only (``stop_after_presolve``) and reads the
presolved size from the solver log.

Subcommands
-----------
``stats PB...``
    Count variables (Boolean = domain within [0, 1], integer otherwise), constraints by
    type and intervals of exported ``CpModelProto`` files (binary, as written by
    ``CPSAT_EXPORT_MODEL`` / ``CPSAT_EXPORT_MODEL_DIR`` or by ``capture``).
    ``--presolve`` adds the presolved counts, ``--markdown`` prints a table, ``--json``
    writes the rows.

``stage2 --plan PLAN --out DIR [--window W --window-start C]``
    Build the plan's kernel with CP-SAT after the shaped greedy (the plan's
    ``build_options`` with ``use_greedy`` off) under ``CPSAT_EXPORT_MODEL_DIR=DIR``, with a
    tiny deterministic-time budget: the solve stops right after the model is built and
    presolved, so the run measures the model, not a schedule. With ``--window``, the
    window optimality probe replaces the whole-program solve (``CPSAT_WINDOW_PROBE``): one
    window of W cycles starting at C, encodings free, no rolling pass; its all-fixed check
    model is exported too.

``capture --out DIR -- MODULE ARGS...``
    Call ``MODULE.main(ARGS)`` with every ``spawn`` worker process exporting each model
    handed to ``CpSolver.solve`` to DIR before solving, named by the calling function
    (workers import this module as ``__mp_main__``, which installs the patch). Only workers
    export: pip OR-Tools and scheduler_rs cannot share a process, so the pipeline already
    solves every Python model in a spawned worker. Used for the Stage 1 models
    (``scripts.emission_structure refine ...``).

``count-model --out DIR``
    Build Stage 1's access-count model (``emission_structure.solve_plan``, the ``global``
    proposal of ``refine``) for the path-bit values-only context with refine's calibrated cost
    table, and export it. Its size depends on the context and table, not on a seed.

Run as a module from the project root::

    uv run python -m scripts.cpsat_model_sizes stats --presolve --markdown models/*.pb
"""

from __future__ import annotations

import argparse
import hashlib
import inspect
import json
import os
import re
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

CAPTURE_ENV = "CPSAT_PY_EXPORT_DIR"


# ----------------------------------------------------------------------------
# Python capture: patch CpSolver.solve (and the deprecated Solve) when the env var is set
# ----------------------------------------------------------------------------
def _caller_label() -> str:
    for frame in inspect.stack()[2:]:
        mod = frame.frame.f_globals.get("__name__", "")
        if mod.startswith("ortools") or mod == __name__:
            continue
        return f"{mod}.{frame.function}".replace("<", "").replace(">", "")
    return "unknown"


def install_capture(out_dir: str) -> None:
    from ortools.sat.python import cp_model

    if getattr(cp_model.CpSolver, "_size_capture", False):
        return
    original_solve = cp_model.CpSolver.solve
    counter = [0]

    def solve(self, model, *args, **kwargs):
        os.makedirs(out_dir, exist_ok=True)
        label = _caller_label()
        counter[0] += 1
        path = Path(out_dir) / f"py_{os.getpid()}_{counter[0]:03d}_{label}.pb"
        model.export_to_file(str(path))  # binary CpModelProto for a .pb path
        return original_solve(self, model, *args, **kwargs)

    def Solve(self, model, *args, **kwargs):  # noqa: N802 (OR-Tools' deprecated name)
        return solve(self, model, *args, **kwargs)

    cp_model.CpSolver.solve = solve
    cp_model.CpSolver.Solve = Solve
    cp_model.CpSolver._size_capture = True


if os.environ.get(CAPTURE_ENV) and __name__ == "__mp_main__":  # spawned workers only
    install_capture(os.environ[CAPTURE_ENV])


# ----------------------------------------------------------------------------
# Counting
# ----------------------------------------------------------------------------
PRESOLVE_PATTERNS = {
    "variables": re.compile(r"^#Variables:\s*([\d']+)"),
    "bools": re.compile(r"^- ([\d']+) Booleans in \[0,1\]"),
    "total": re.compile(r"^(PresolvedNum\w+): ([\d']+)"),
    "constraint": re.compile(r"^#(k\w+):\s*([\d']+)"),
}


def _int(text: str) -> int:
    return int(text.replace("'", "").replace(",", ""))


def load_model(path: str):
    from ortools.sat import cp_model_pb2

    proto = cp_model_pb2.CpModelProto()
    proto.ParseFromString(Path(path).read_bytes())
    return proto


def count(proto) -> dict:
    bools = 0
    for v in proto.variables:
        dom = list(v.domain)
        if dom and dom[0] >= 0 and dom[-1] <= 1:
            bools += 1
    kinds = Counter(c.WhichOneof("constraint") or "empty" for c in proto.constraints)
    enforced = sum(1 for c in proto.constraints if len(c.enforcement_literal))
    cumul_intervals = sum(
        len(c.cumulative.intervals) for c in proto.constraints if c.WhichOneof("constraint") == "cumulative"
    )
    nooverlap_intervals = sum(
        len(c.no_overlap.intervals) for c in proto.constraints if c.WhichOneof("constraint") == "no_overlap"
    )
    return {
        "variables": len(proto.variables),
        "bool_vars": bools,
        "int_vars": len(proto.variables) - bools,
        "constraints": len(proto.constraints),
        "intervals": kinds.get("interval", 0),
        "constraints_without_intervals": len(proto.constraints) - kinds.get("interval", 0),
        "enforced_constraints": enforced,
        "by_type": dict(sorted(kinds.items())),
        "cumulative_interval_refs": cumul_intervals,
        "no_overlap_interval_refs": nooverlap_intervals,
        "hint_vars": len(proto.solution_hint.vars),
        "has_objective": proto.HasField("objective") or proto.HasField("floating_point_objective"),
    }


def presolve(proto, max_seconds: float = 300.0) -> dict:
    """Run CP-SAT presolve only and parse the presolved model summary from its log."""
    from ortools.sat.python import cp_model

    from google.protobuf import text_format

    model = cp_model.CpModel()
    # OR-Tools 9.15's Python model holds its own proto type; load through text format.
    model.proto.parse_text_format(text_format.MessageToString(proto))
    solver = cp_model.CpSolver()
    solver.parameters.stop_after_presolve = True
    solver.parameters.log_search_progress = True
    solver.parameters.num_workers = 1
    solver.parameters.log_to_stdout = False
    solver.parameters.max_time_in_seconds = max_seconds
    lines: list[str] = []
    solver.log_callback = lines.append
    t0 = time.perf_counter()
    status = solver.solve(model)
    wall = time.perf_counter() - t0
    # The log prints "Initial ... model" then "Presolved ... model" summaries; keep the latter.
    start = None
    for i, line in enumerate(lines):
        if line.lstrip().startswith("Presolved ") and " model " in line:
            start = i
    out = {"status": solver.status_name(status), "wall_seconds": round(wall, 2)}
    if start is None:
        out["error"] = "no 'Presolved' summary in the log"
        return out
    by_type: dict[str, int] = {}
    bools = 0
    for line in "\n".join(lines[start:]).splitlines()[1:]:
        line = line.strip()
        if m := PRESOLVE_PATTERNS["variables"].match(line):
            out["variables"] = _int(m.group(1))
        elif m := PRESOLVE_PATTERNS["bools"].match(line):
            bools += _int(m.group(1))
        elif m := PRESOLVE_PATTERNS["constraint"].match(line):
            by_type[m.group(1)] = _int(m.group(2))
        elif m := PRESOLVE_PATTERNS["total"].match(line):
            out[m.group(1)] = _int(m.group(2))
    out["bool_vars"] = bools
    out["by_type"] = by_type
    # CP-SAT's own totals (PresolvedNumConstraints counts intervals too).
    out["constraints"] = out.get("PresolvedNumConstraints", sum(by_type.values()))
    out["intervals"] = by_type.get("kInterval", 0)
    out["summary_line"] = lines[start].strip().splitlines()[0]
    return out


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def stats_rows(paths, do_presolve: bool, max_presolve_seconds: float) -> list[dict]:
    rows = []
    for p in paths:
        proto = load_model(p)
        row = {"model": os.path.basename(p), "bytes": os.path.getsize(p), "sha256": sha256(p), **count(proto)}
        if do_presolve:
            row["presolved"] = presolve(proto, max_presolve_seconds)
        rows.append(row)
        print(f"  counted {p}", file=sys.stderr, flush=True)
    return rows


def _fmt(n) -> str:
    return "" if n is None else f"{n:,}"


def markdown(rows: list[dict]) -> str:
    types = sorted({t for r in rows for t in r["by_type"] if t != "interval"})
    head = [
        "Model",
        "Variables",
        "Bool",
        "Int",
        "Constraints (excl. intervals)",
        "Intervals",
        *types,
        "Presolved vars",
        "Presolved bools",
        "Presolved constraints",
        "sha256 (12)",
    ]
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for r in rows:
        pre = r.get("presolved") or {}
        cells = [
            r["model"],
            _fmt(r["variables"]),
            _fmt(r["bool_vars"]),
            _fmt(r["int_vars"]),
            _fmt(r["constraints_without_intervals"]),
            _fmt(r["intervals"]),
            *[_fmt(r["by_type"].get(t, 0)) for t in types],
            _fmt(pre.get("variables")),
            _fmt(pre.get("bool_vars")),
            _fmt(pre.get("constraints")),
            r["sha256"][:12],
        ]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


# ----------------------------------------------------------------------------
# Drivers
# ----------------------------------------------------------------------------
def cmd_stage2(args) -> int:
    from kernel_build_args import build_kernel_with_args

    plan_path = str(Path(args.plan).resolve())
    plan = json.loads(Path(plan_path).read_text())
    opts = dict(plan["build_options"])
    opts.update(
        use_greedy=False,
        emission_plan=plan_path,
        cpsat_deterministic_time=args.deterministic_time,
        cpsat_time_limit=args.time_limit,
        cpsat_workers=args.workers,
    )
    for item in args.set or ():
        key, _, value = item.partition("=")
        opts[key] = json.loads(value)
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    os.environ["CPSAT_EXPORT_MODEL_DIR"] = str(out)
    if args.window:
        spec = {
            "window_sizes": [args.window],
            "stride_fraction": 1.0,
            "encodings": ["free"],
            "sweep": True,
            "rolling": False,
            "cycle_range": [args.window_start, args.window_start + 1],
            "deterministic_time": args.deterministic_time,
            "time_limit_secs": args.time_limit,
            "workers": args.workers,
            "output": str(out / "window_report.json"),
        }
        (out / "window_spec.json").write_text(json.dumps(spec))
        os.environ["CPSAT_WINDOW_PROBE"] = str(out / "window_spec.json")
    os.environ.setdefault("SCHEDULER_EXPORT_ON_ERROR_PATH", str(out / "scheduler_output_error.json"))
    # The SSA program and warm start: the same build with the shaped greedy only (seconds).
    greedy_json = out / "greedy_schedule.json"
    greedy_opts = dict(opts, use_greedy=True)
    _, gstats = build_kernel_with_args(
        verbose=False, output_json=str(greedy_json), liveness_detail="summary", **greedy_opts
    )
    greedy = json.loads(greedy_json.read_text())
    record = {
        "plan": os.path.relpath(plan_path, ROOT),
        "options": opts,
        "ssa_ops": len(greedy["ssa_ops"]),
        "lowered_ops": greedy.get("total_ops"),
        "greedy_scheduled_cycles": gstats.get("cycles"),
        "greedy_peak_live": greedy.get("peak_live_words"),
        "git_sha": greedy.get("git_sha"),
    }
    # Then the CP-SAT build. With a tiny deterministic budget the solve usually ends before a
    # solution is reported, and the pipeline then raises; the models are already exported.
    t0 = time.perf_counter()
    try:
        _, stats = build_kernel_with_args(
            verbose=True, output_json=str(out / "scheduler_output.json"), liveness_detail="summary", **opts
        )
        record["cpsat_build"] = {"cycles": stats.get("cycles"), "budget_exceeded": stats.get("budget_exceeded")}
    except RuntimeError as exc:
        record["cpsat_build"] = {"error": str(exc)}
    record["wall_seconds"] = round(time.perf_counter() - t0, 1)
    record["exported_models"] = sorted(p.name for p in out.glob("model_*.pb"))
    (out / "run.json").write_text(json.dumps(record, indent=1, default=str))
    print(json.dumps({k: v for k, v in record.items() if k != "options"}, default=str))
    return 0


def cmd_count_model(args) -> int:
    from scripts import emission_structure as es

    # scheduler_rs (which derives the table) and the pip OR-Tools cannot share a process:
    # the solve runs in a spawned child, which imports this module and installs the capture.
    os.environ[CAPTURE_ENV] = str(Path(args.out).resolve())
    ctx = es.Context(select_bit_source="path", values_only=True)
    # Values-only tables are calibrated (derive_table does not cover them), as in refine.
    with tempfile.TemporaryDirectory() as tmp:
        table = es.load_or_calibrate(ctx, args.table, tmp)
    # The refine driver's default proposal parameters (scripts/emission_refine.py, solve()).
    result = es.solve_plan_isolated(
        table, max_util={"flow": 0.9}, time_limit=30, deterministic_time=args.deterministic_time
    )
    print(json.dumps({"status": result.get("status"), "context": ctx.key()}))
    return 0


def cmd_capture(args) -> int:
    import importlib

    # Only spawned workers install the capture (they import this module as __mp_main__):
    # the entry points keep pip OR-Tools out of the process that loads scheduler_rs.
    os.environ[CAPTURE_ENV] = str(Path(args.out).resolve())
    argv = list(args.argv)
    if argv and argv[0] == "--":
        argv = argv[1:]
    if not argv:
        raise SystemExit("capture needs a module to run")
    module = importlib.import_module(argv[0])
    sys.argv = [argv[0], *argv[1:]]
    takes_argv = bool(inspect.signature(module.main).parameters)
    return (module.main(argv[1:]) if takes_argv else module.main()) or 0


def cmd_stats(args) -> int:
    paths = []
    for p in args.models:
        paths.extend(sorted(str(q) for q in Path(p).glob("*.pb")) if os.path.isdir(p) else [p])
    rows = stats_rows(paths, args.presolve, args.max_presolve_seconds)
    if args.json:
        Path(args.json).write_text(json.dumps(rows, indent=1))
    if args.markdown:
        print(markdown(rows))
    else:
        print(json.dumps(rows, indent=1))
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("stats", help="count exported models")
    s.add_argument("models", nargs="+", help=".pb files or directories of them")
    s.add_argument("--presolve", action="store_true", help="also run CP-SAT presolve only and report its size")
    s.add_argument("--max-presolve-seconds", type=float, default=300.0)
    s.add_argument("--markdown", action="store_true")
    s.add_argument("--json", help="write the rows to this file")

    s = sub.add_parser("stage2", help="export Stage 2 models of a plan without solving")
    s.add_argument("--plan", required=True)
    s.add_argument("--out", required=True)
    s.add_argument("--deterministic-time", type=float, default=0.01)
    s.add_argument("--time-limit", type=float, default=120.0)
    s.add_argument("--workers", type=int, default=1)
    s.add_argument("--window", type=int, default=0, help="window probe of W cycles instead of the whole-program solve")
    s.add_argument("--window-start", type=int, default=400)
    s.add_argument(
        "--set",
        action="append",
        metavar="KEY=JSON",
        help="override a build option, e.g. cpsat_greedy_bounds='\"policy-only\"'",
    )

    s = sub.add_parser("count-model", help="export Stage 1's access-count model")
    s.add_argument("--out", required=True)
    s.add_argument("--table", help="cost table (default: refine's cached calibration, calibrated if missing)")
    s.add_argument("--deterministic-time", type=float, default=0.01)

    s = sub.add_parser("capture", help="run a Python module, exporting every CP-SAT model it solves")
    s.add_argument("--out", required=True)
    s.add_argument("argv", nargs=argparse.REMAINDER)

    args = parser.parse_args(argv)
    return {"stats": cmd_stats, "stage2": cmd_stage2, "count-model": cmd_count_model, "capture": cmd_capture}[args.cmd](
        args
    )


if __name__ == "__main__":
    sys.exit(main())
