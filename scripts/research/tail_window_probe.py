"""Re-optimise the tail of an integration-run kernel with one CP-SAT window (see
docs/research/tail-window-cpsat.md).

Rebuilds one point of W2's integration run (scripts/research/integration_run.py,
greedy_neighbourhood.build_one: same plan, options and address encoding) with CP-SAT on and
CPSAT_WINDOW_PROBE set to one window [start, end of schedule):

- warm start = the CP-SAT pipeline's own greedy with policy-only bounds;
- the greedy-cycle + 15 ALAP cap is lifted (cpsat_greedy_alap_slack="none");
- no declared symmetry rows (cpsat_symmetry_rows="none"): they are not proven symmetries;
- encodings free inside the window; everything before `start` pinned;
- the rolling pass adopts an improvement, re-checks it on the full model, and the build
  lowers, proves (dataflow) and validates it as usual.

Run from the root of the code that built the kernel (W2's worktree), with its environment:

    cd ~/src/ape-wt/w2-int2 && .venv/bin/python /path/to/tail_window_probe.py \
        --options artifacts/integration/r16/ARM/options.json --set greedy_stagger_cycles=8 \
        --start 700 --deterministic-time 60 --out /tmp/tail

It needs a build slot (it builds a 16-round kernel and solves a CP-SAT window).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


def parse_set(items):
    out = {}
    for item in items:
        key, separator, value = item.partition("=")
        if not key or not separator:
            raise ValueError(f"expected KEY=VALUE in --set, got {item!r}")
        try:
            out[key] = json.loads(value)
        except json.JSONDecodeError:
            out[key] = value
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--options", type=Path, required=True, help="the arm's options.json")
    ap.add_argument("--set", nargs="*", default=[], help="KEY=VALUE overrides (the neighbourhood point)")
    ap.add_argument("--plan", type=Path, default=Path("docs/studies/stage1-portable-address-902-plan.json"))
    ap.add_argument("--encoding", default="aa" + "b" * 30, help="address-form encoding (integration_run's)")
    ap.add_argument("--start", type=int, required=True, help="window start cycle")
    ap.add_argument("--window", type=int, default=400, help="window length (anything past the end is fine)")
    ap.add_argument("--deterministic-time", type=float, default=60.0)
    ap.add_argument("--time-limit", type=float, default=3600.0)
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--no-prune", action="store_true", help="solve the full window model (re-check a gain)")
    ap.add_argument("--keep-alap-cap", action="store_true", help="keep greedy + 15 (to measure its effect)")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    try:
        overrides = parse_set(args.set)
    except ValueError as exc:
        ap.error(str(exc))
    if args.start < 0 or args.window < 1 or args.workers < 1:
        ap.error("--start must be nonnegative and --window and --workers must be positive")
    if args.deterministic_time <= 0 or args.time_limit <= 0:
        ap.error("the deterministic-time budget and wall-clock backstop must be positive")

    sys.path.insert(0, os.getcwd())
    from scripts.research.greedy_neighbourhood import build_one

    args.out.mkdir(parents=True, exist_ok=True)
    spec = {
        "window_sizes": [args.window],
        "cycle_range": [args.start, args.start + 1],
        "sweep": False,
        "rolling": True,
        "encodings": ["free"],
        "deterministic_time": args.deterministic_time,
        "time_limit_secs": args.time_limit,
        "workers": args.workers,
        "prune": not args.no_prune,
    }
    import kernel_build_args

    real_build = kernel_build_args.build_kernel_with_args
    options = json.loads(args.options.read_text())
    options.update(overrides)
    options.update(
        use_greedy=False,
        cpsat_greedy_bounds="policy-only",
        cpsat_symmetry_rows="none",
        cpsat_deterministic_time=args.deterministic_time,
        cpsat_time_limit=args.time_limit,
    )
    if not args.keep_alap_cap:
        options["cpsat_greedy_alap_slack"] = "none"
    plan = json.loads(args.plan.read_text())
    report_path = args.out / "window_report.json"
    report_path.unlink(missing_ok=True)
    t0 = time.monotonic()
    # A scratch report path ensures a rerun cannot consume a previous run's results.
    with TemporaryDirectory(dir=args.out) as tmp:
        tmp_report = Path(tmp) / "window_report.json"
        spec_path = Path(tmp) / "window_spec.json"
        spec_path.write_text(json.dumps({**spec, "output": str(tmp_report)}, indent=1))

        def build(*a, **kw):
            output_json = str(kw.get("output_json", ""))
            with patch.dict(os.environ):
                os.environ.pop("CPSAT_WINDOW_PROBE", None)
                if not output_json.endswith(".baseline.ssa.json"):
                    os.environ["CPSAT_WINDOW_PROBE"] = str(spec_path)
                return real_build(*a, **kw)

        with patch.object(kernel_build_args, "build_kernel_with_args", build):
            row = build_one(plan, options, 16, args.out, f"tail{args.start}", args.encoding or None)
        report = json.loads(tmp_report.read_text()) if tmp_report.exists() else {}

    (args.out / "window_spec.json").write_text(json.dumps({**spec, "output": str(report_path)}, indent=1))
    if report:
        report["spec"]["output"] = str(report_path)
        report_path.write_text(json.dumps(report, indent=1) + "\n")
    row = {k: v for k, v in row.items() if k != "instrs"}
    row["seconds"] = round(time.monotonic() - t0)
    row["window"] = {
        k: report.get(k) for k in ("base_makespan", "base_check_status", "rolling_final", "rolling_checks", "entries")
    }
    entries = report.get("entries", [])
    if not entries or any(entry["status"].startswith("error:") for entry in entries):
        row.setdefault("error", "the window solve did not produce a result")
    for entry in entries:
        solve = entry.get("solve") or {}
        if solve.get("stop") in ("wall-clock backstop", "early stop"):
            row.setdefault(
                "error", f"window solve incomplete after {solve['deterministic_time']:.3f} deterministic time"
            )
        elif entry.get("makespan") is None:
            row.setdefault("error", f"window solve has no incumbent: {entry['status']}")
    (args.out / "result.json").write_text(json.dumps(row, indent=1, default=str))
    print(json.dumps({k: row.get(k) for k in ("cycles", "proved", "passed", "invalid", "error", "seconds")}))
    print(json.dumps(row["window"], default=str)[:2000])
    return 0 if row.get("proved") and row.get("passed") and not (row.get("error") or row.get("invalid")) else 1


if __name__ == "__main__":
    raise SystemExit(main())
