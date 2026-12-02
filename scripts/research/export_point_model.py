"""Export the whole-program CP-SAT model of one greedy point of the 891 arm (model build only).

Follows scripts/research/greedy_neighbourhood.py `build_one` (branch study/integration2,
bb443fde) so the op graph is the one the 891 / 932 kernels were built from: the address-form
sites are matched on a baseline built without the site-rewriting transforms, the forms
"aa" + "b" * 30 are materialised, then the point is built. Differences from build_one:

- the baseline is built greedy-only (build_one would send it through CP-SAT too, which at the
  0.01 export budget fails and returns before the real build);
- the real build runs the CP-SAT pipeline with policy-only greedy bounds and the split-shift
  hint (CP-SAT's hint is then exactly the point's greedy schedule), the makespan-only objective,
  a 0.01 deterministic budget and 1 worker: the model is exported (CPSAT_EXPORT_MODEL) and the
  solve ends UNKNOWN, which is expected.

Run from a checkout at bb443fde (read-only use), with an interpreter and the extension built
from it, e.g.

  cd ~/src/ape-wt/w9-tail && CPSAT_EXPORT_MODEL=OUT/m.pb PYTHONPATH=<pinned scheduler_rs dir> \
      ~/src/ape-wt/w2-int2/.venv/bin/python /path/export_point_model.py \
      --options ~/.cache/anthropic-perf-eval/frontier/891/options.json --set greedy_stagger_cycles=10 \
      --set 'cpsat_greedy_alap_slack="none"' --out OUT --tag s10_open

The string "none" switches a CP-SAT option off; JSON null leaves the default. The point's greedy
schedule is kept as OUT/TAG.greedy.ssa.json, to check the export's hint against
(scripts/research/cpsat_fix_check.py, mapping 100 %).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

PLAN = "docs/studies/stage1-portable-address-902-plan.json"
SITE_REWRITING = {"vector-constants"}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--options", required=True)
    ap.add_argument("--plan", default=PLAN)
    ap.add_argument("--set", nargs="*", default=[], help="KEY=JSON overrides")
    ap.add_argument("--encoding", default="aa" + "b" * 30, help='address-form encoding; "" = none (no baseline build)')
    ap.add_argument("--out", required=True)
    ap.add_argument("--tag", required=True)
    ap.add_argument("--greedy-only", action="store_true", help="build the greedy point only, no export")
    a = ap.parse_args()
    export = os.environ.pop("CPSAT_EXPORT_MODEL", None)  # the greedy builds must not export
    if export is None and not a.greedy_only:
        raise SystemExit("set CPSAT_EXPORT_MODEL=path.pb")
    sys.path.insert(0, os.getcwd())
    from kernel_build_args import build_kernel_with_args
    from scripts.address_forms_producer import match_sites, materialise
    from solver.emission_plan import expand_plan

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    with open(a.options) as f:
        options = json.load(f)
    for kv in a.set:
        k, v = kv.split("=", 1)
        options[k] = json.loads(v)
    options["rounds"] = 16
    with open(os.path.expanduser(a.plan)) as f:
        plan = json.load(f)
    emission = expand_plan(plan, 16, 32, 10) if "access" in plan else None

    t0 = time.time()
    if not a.encoding:
        sites = []
    else:
        base_opts = dict(
            options, use_greedy=True, transform=[t for t in (options.get("transform") or []) if t not in SITE_REWRITING]
        )
        base_path = out / f"{a.tag}.baseline.ssa.json"
        build_kernel_with_args(emission_plan=emission, output_json=str(base_path), verbose=False, **base_opts)
        baseline = json.loads(base_path.read_text())
        sites = sorted(match_sites(baseline), key=lambda s: s["region"]["group"])
        options.update(materialise({str(s["address"]): f for s, f in zip(sites, a.encoding)}, baseline))
        base_path.unlink()
    print(f"address sites: {len(sites)}", flush=True)

    greedy_path = out / f"{a.tag}.greedy.ssa.json"
    _, gstats = build_kernel_with_args(
        emission_plan=emission, output_json=str(greedy_path), verbose=False, **dict(options, use_greedy=True)
    )
    print(f"greedy point: {gstats.get('cycles')} cycles, sites {dict(gstats.get('transform_sites') or {})}", flush=True)
    if a.greedy_only:
        return 0

    os.environ["CPSAT_EXPORT_MODEL"] = export
    cp = dict(
        options,
        use_greedy=False,
        cpsat_greedy_bounds="policy-only",
        cpsat_split_shift_hint=True,
        cpsat_objective=options.get("cpsat_objective", "makespan"),
        cpsat_deterministic_time=0.01,
        cpsat_time_limit=900.0,
        cpsat_workers=1,
    )
    try:
        build_kernel_with_args(emission_plan=emission, output_json=None, verbose=True, **cp)
    except Exception as err:  # expected: UNKNOWN at budget 0.01
        print(f"build ended (expected): {type(err).__name__}: {str(err)[:200]}")
    print(f"exported {export}: {os.path.exists(export)}; {time.time() - t0:.0f}s total", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
