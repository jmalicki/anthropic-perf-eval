"""Export the whole-program CP-SAT model of one greedy point, rebuilt from its scheduler JSON.

Model build only: the solve gets a 0.01 deterministic budget and is expected to end UNKNOWN
("CP-SAT scheduling failed" after the export). Run it with the interpreter of a checkout whose
scheduler_rs extension built the point (the op graph must be the same), from that checkout's
root, e.g.

  cd ~/src/ape-wt/w9-tail && CPSAT_EXPORT_MODEL=/path/m.pb .venv/bin/python \
      /path/to/export_point_model.py POINT.ssa.json --rows rows.json --key plan/justify10 \
      --set 'cpsat_greedy_alap_slack="none"'   # the string "none" switches the cap off; null = default

The options are the point's recorded build options (rows.json "options", which omit
address_forms) plus `address_forms` and the expanded `emission_plan` from the scheduler JSON's
run_options, with use_greedy=False, policy-only greedy bounds and the split-shift hint, so that
CP-SAT's hint is exactly the point's greedy schedule. Check that with
scripts/research/cpsat_fix_check.py MODEL POINT.ssa.json POINT.ssa.json (mapping 100 %).
"""

from __future__ import annotations

import argparse
import json
import os
import sys


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("ssa_json")
    ap.add_argument("--rows", required=True)
    ap.add_argument("--key", required=True, help="row key in rows.json, e.g. plan/justify10")
    ap.add_argument("--set", nargs="*", default=[], help='KEY=JSON overrides (the string "none" switches an option off; JSON null leaves the default)')
    ap.add_argument("--output-json", help="scheduler JSON of the export run (optional)")
    a = ap.parse_args()
    if "CPSAT_EXPORT_MODEL" not in os.environ:
        raise SystemExit("set CPSAT_EXPORT_MODEL=path.pb")
    sys.path.insert(0, os.getcwd())
    from kernel_build_args import build_kernel_with_args

    with open(a.rows) as f:
        opts = dict(json.load(f)[a.key]["options"])
    with open(a.ssa_json) as f:
        ro = json.load(f)["run_options"]
    opts["address_forms"] = ro["address_forms"]
    emission = ro["emission_plan"]
    opts.update(use_greedy=False, cpsat_greedy_bounds="policy-only", cpsat_split_shift_hint=True,
                cpsat_deterministic_time=0.01, cpsat_time_limit=600.0, cpsat_objective="makespan")
    for kv in a.set:
        k, v = kv.split("=", 1)
        opts[k] = json.loads(v)
    print("export options (overrides):", {k: opts[k] for k in ("use_greedy", "cpsat_greedy_bounds",
          "cpsat_split_shift_hint", "cpsat_objective", "greedy_stagger_cycles")}, a.set, flush=True)
    try:
        build_kernel_with_args(emission_plan=emission, output_json=a.output_json, verbose=True, **opts)
    except Exception as err:  # expected: UNKNOWN at budget 0.01
        print(f"build ended: {type(err).__name__}: {str(err)[:200]}")
    print("exported to", os.environ["CPSAT_EXPORT_MODEL"], os.path.exists(os.environ["CPSAT_EXPORT_MODEL"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
