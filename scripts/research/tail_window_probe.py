"""Re-optimise the tail of an integration-run kernel with one CP-SAT window (see
docs/research/tail-window-cpsat.md).

Rebuilds one point of W2's integration run (scripts/research/integration_run.py,
greedy_neighbourhood.build_one: same plan, options and address encoding) with CP-SAT on and
CPSAT_WINDOW_PROBE set to one window [start, end of schedule):

- warm start = the greedy-only schedule (cpsat_greedy_bounds="policy-only");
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


def parse_set(items):
    out = {}
    for item in items:
        key, _, value = item.partition("=")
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
        "output": str(args.out / "window_report.json"),
    }
    spec_path = args.out / "window_spec.json"
    spec_path.write_text(json.dumps(spec, indent=1))

    # build_one first builds an address-matching baseline (without vector-constants), then the
    # kernel. Only the kernel's build gets the window: set the probe for that call alone.
    import kernel_build_args

    real_build = kernel_build_args.build_kernel_with_args

    def build(*a, **kw):
        probe = "baseline" not in str(kw.get("output_json", ""))
        if probe:
            os.environ["CPSAT_WINDOW_PROBE"] = str(spec_path)
        try:
            return real_build(*a, **kw)
        finally:
            os.environ.pop("CPSAT_WINDOW_PROBE", None)

    kernel_build_args.build_kernel_with_args = build

    options = json.loads(args.options.read_text())
    options.update(parse_set(args.set))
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
    t0 = time.time()
    row = build_one(plan, options, 16, args.out, f"tail{args.start}", args.encoding)
    row = {k: v for k, v in row.items() if k != "instrs"}
    row["seconds"] = round(time.time() - t0)
    report = json.loads(Path(spec["output"]).read_text()) if Path(spec["output"]).exists() else {}
    row["window"] = {
        k: report.get(k) for k in ("base_makespan", "base_check_status", "rolling_final", "rolling_checks")
    }
    row["window"]["entries"] = report.get("entries")
    (args.out / "result.json").write_text(json.dumps(row, indent=1, default=str))
    print(json.dumps({k: row.get(k) for k in ("cycles", "proved", "passed", "error", "seconds")}))
    print(json.dumps(row["window"], default=str)[:2000])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
