"""`emission_structure solve --judge valid`: choose a plan by the Stage 1 valid-bound model.

    uv run python -m scripts.emission_structure solve --judge valid --stage1-table table.json \\
        --base-plan docs/studies/stage1-portable-address-902-plan.json --out plan.json \\
        [--memory-contract graded] [--execution-contract graded] [--offer NAME,SSA[,KERNEL]] [--top 4] [--measure [--lp-filter K]]

Promotion step (c), opt-in: the default `solve` judge is unchanged. Stage 1
(scripts/research/stage1_features.py) minimises the joint valid bound over the feature
literals in a child process (OR-Tools cannot share a process with scheduler_rs). The best
assignment is written as a plan by solver.stage1_plan.plan_from_literals, with a `stage1`
block: the PREDICTED joint and rows bounds (additive calibration), the restrictions (H) the
result depends on, and the table it came from. Access encodings come from the base plan
(they become literals in step e).

Calibrated bank changes write an explicit native R7 site mask. Record coefficients need
matching native descriptors under the table's `record_templates` key, for example
`{"record:d3": {"depth": 3, "offset": ..., "fields": [...]}}`. The descriptor gives the
calibrated physical placement and the selected literals supply its user mask. The base must
keep other layout settings required by that calibration. If a record probe replaced a group's
packet-family visits, its descriptor must list them in `replace_family_rounds`. The writer
checks the full set of displaced visits and emits the native per-group family exclusion.

Both judges are reported. `--measure` builds the plan at its own greedy settings (needs a
build slot), proves and validates it, and reports the greedy cycles and the MEASURED joint
bound of the built graph next to the prediction. Without --measure the greedy judge is
reported as "not run". An explicit `--address-encoding` override applies to measurements
and LP ranking and is recorded in the report.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from solver.stage1_plan import OFFERS as PLAN_OFFERS
from solver.stage1_plan import plan_from_literals

ROOT = Path(__file__).resolve().parents[1]
# Restrictions of this judge itself, on top of the model's own (stage1_features.RESTRICTIONS).
# Every entry is labelled D (dominated, with the argument) or H (heuristic, a debt).
JUDGE_RESTRICTIONS = [
    "H: tree-access encodings (gather/bits/bits-flow/mobius per group and round) are fixed to the base "
    "plan's, not chosen by Stage 1 (they become literals in promotion step e)",
]


def stage1_results(
    table: str, top: int, memory_contract: str, offers: list[str], deterministic_time: float = 10.0
) -> list[dict]:
    """Stage 1 solve in a child process; its result lines."""
    cmd = [sys.executable, "-m", "scripts.research.stage1_features", "solve", table, "--top", str(top)]
    cmd += ["--memory-contract", memory_contract, "--deterministic-time", str(deterministic_time)]
    for o in offers:
        cmd += ["--offer", o]
    r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"stage1 solve failed: {r.stderr[-2000:]}")
    rows = [json.loads(line) for line in r.stdout.splitlines() if line.startswith("{")]
    return [row for row in rows if "globals" in row]


def literals_of(result: dict, execution_contract: str | None, record_templates=None) -> dict:
    """Stage 1 result -> solver.stage1_plan literals."""
    from scripts.research.stage1_features import GLOBALS

    return {
        "globals": {g: g in result["globals"] for g in GLOBALS},
        "sites": [[r, g, 2] for r, g in result["sites"]],
        "banks_off": result["banks_off"],
        "records": result["records"],
        "record_templates": {} if record_templates is None else record_templates,
        "execution_contract": execution_contract,
        "memory_contract": result["memory_contract"],
        "offers": sorted(set(result["globals"]) - set(GLOBALS)),
    }


def measured_joint(ssa_path: str) -> dict:
    r = subprocess.run(
        [sys.executable, "-m", "scripts.research.stage1_features", "joint", ssa_path],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(r.stdout.strip().splitlines()[-1])


LP_MODULE = "scripts.research.time_indexed_bound"  # cpsat-bounds' time-indexed LP (study/cpsat-bounds)


def lp_bound(ssa_path: str, fine: int, start: int) -> dict:
    """cpsat-bounds' time-indexed LP bound of a built graph (child process: pip OR-Tools).
    Shifts and selects are alternatives in it, so it is comparable with the joint bound."""
    import importlib.util

    if importlib.util.find_spec(LP_MODULE) is None:
        raise RuntimeError(f"{LP_MODULE} is not on this branch (study/cpsat-bounds)")
    with tempfile.TemporaryDirectory() as d:
        cmd = [sys.executable, "-m", LP_MODULE, ssa_path, "--no-check", "--fine", str(fine), "--mid", "100000"]
        cmd += ["--start", str(start), "--certify", "--json", str(Path(d) / "lp.json")]
        r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(f"LP failed on {ssa_path}: {r.stderr[-2000:]}")
        return json.loads(r.stdout.strip().splitlines()[-1])


def build_candidate(plan: dict, workdir: Path, tag: str, encoding: str | None) -> dict:
    from kernel_build_args import EMISSION_DEFAULTS
    from scripts.research.greedy_neighbourhood import build_one

    options = {"use_greedy": True} | (plan.get("build_options") or {})
    replay_keys = EMISSION_DEFAULTS.keys() | {"execution_contract", "memory_contract", "use_greedy"}
    options.update({key: plan[key] for key in replay_keys if key in plan})
    options.pop("emission_plan", None)  # build_one reads access rows from plan
    row = build_one(plan, options, plan.get("rounds", options.get("rounds", 16)), workdir, tag, encoding)
    ok = bool(row.get("proved") and row.get("passed") and not row.get("invalid"))
    out = {"cycles": row.get("cycles"), "proved_and_passed": ok, "error": row.get("error")}
    if row.get("scheduler_json"):
        out["scheduler_json"] = row["scheduler_json"]
        out["measured_joint"] = measured_joint(row["scheduler_json"])
    return out


def lp_rank(candidates: list[dict], fine_top: int) -> list[dict]:
    """Second-stage filter: fine-12 LP on every built candidate (start at its measured joint
    bound), fine-24 on the best `fine_top`; returns candidates ordered by (LP bound, joint)."""
    for c in candidates:
        c["lp12"] = lp_bound(c["scheduler_json"], 12, c["measured_joint"]["joint"][0])
    candidates.sort(key=lambda c: (c["lp12"]["lp_bound"], c["measured_joint"]["joint"][0]))
    for c in candidates[:fine_top]:
        c["lp24"] = lp_bound(c["scheduler_json"], 24, c["lp12"]["lp_bound"])
    head = sorted(candidates[:fine_top], key=lambda c: (c["lp24"]["lp_bound"], c["measured_joint"]["joint"][0]))
    return head + candidates[fine_top:]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="emission_structure solve --judge valid", description=__doc__.split("\n\n")[0])
    ap.add_argument("--judge", choices=["valid"], required=True)
    ap.add_argument("--stage1-table", required=True, help="stage1_features coefficient table (table.json)")
    ap.add_argument("--base-plan", required=True, help="plan the literals are applied to (its access encodings)")
    ap.add_argument("--out", required=True, help="plan file to write")
    ap.add_argument("--memory-contract", default="graded", help="memory-contract preset the plan must satisfy")
    ap.add_argument("--execution-contract", default="graded", help="written to the plan's build options")
    ap.add_argument("--offer", action="append", default=[], help="NAME,SSA[,KERNEL] (stage1_features --offer)")
    ap.add_argument("--top", type=int, default=1, help="Stage 1 candidates to list (the first is written)")
    ap.add_argument("--deterministic-time", type=float, default=10.0, help="Stage 1 deterministic work per solve")
    ap.add_argument("--measure", action="store_true", help="build the plan (greedy judge; needs a build slot)")
    ap.add_argument("--address-encoding", help="diagnostic measurement override for the plan's saved address forms")
    ap.add_argument(
        "--lp-filter",
        type=int,
        default=0,
        help="build the top K candidates and rank them by the time-indexed LP (fine 12, then fine 24 "
        "on the best --lp-fine-top); needs --measure and a build slot",
    )
    ap.add_argument("--lp-fine-top", type=int, default=2)
    args = ap.parse_args(argv)

    if args.lp_filter and not args.measure:
        ap.error("--lp-filter builds candidates: it needs --measure")
    # An offer the solver may pick must be writable as a plan: refuse unregistered ones up front
    # (before solving or building candidates), not after.
    unregistered = sorted({o.split(",", 1)[0] for o in args.offer} - set(PLAN_OFFERS))
    if unregistered:
        ap.error(f"--offer {unregistered}: no plan registration in solver.stage1_plan.OFFERS")
    base = json.loads(Path(args.base_plan).read_text())
    table_bytes = Path(args.stage1_table).read_bytes()
    record_templates = json.loads(table_bytes).get("record_templates")

    def candidate_plan(result):
        try:
            return plan_from_literals(base, literals_of(result, args.execution_contract, record_templates))
        except ValueError as err:
            ap.error(f"cannot materialize the Stage 1 assignment: {err}")

    with tempfile.TemporaryDirectory(prefix="ape-stage1-calibration-") as snapshot_dir:
        snapshot = Path(snapshot_dir) / "table.json"
        snapshot.write_bytes(table_bytes)
        results = stage1_results(
            str(snapshot), max(args.top, args.lp_filter), args.memory_contract, args.offer, args.deterministic_time
        )
    if not results:
        print("stage1: no feasible assignment", file=sys.stderr)
        return 1
    for i, res in enumerate(results):
        print(
            json.dumps({"candidate": i, **{k: v for k, v in res.items() if k != "sites"}, "n_sites": len(res["sites"])})
        )
    keep = tempfile.TemporaryDirectory()
    ranked = None
    if args.lp_filter:
        cands = []
        for i, res in enumerate(results[: args.lp_filter]):
            cplan = candidate_plan(res)
            built = build_candidate(cplan, Path(keep.name), f"cand{i}", args.address_encoding or None)
            if built["proved_and_passed"] and "measured_joint" in built:
                cands.append({"index": i, **built})
        if not cands:
            print("stage1: no candidate built PROVED and PASSED", file=sys.stderr)
            return 1
        ranked = lp_rank(cands, args.lp_fine_top)
        for c in ranked:
            print(json.dumps({"lp_ranked": {k: v for k, v in c.items() if k != "scheduler_json"}}))
    best = results[ranked[0]["index"]] if ranked else results[0]
    plan = candidate_plan(best)
    table_sha = hashlib.sha256(table_bytes).hexdigest()
    plan["stage1"] = {
        "judge": "valid",
        "table_sha256": table_sha,
        "base_plan": args.base_plan,
        "memory_contract": args.memory_contract,
        "execution_contract": args.execution_contract,
        "predicted_joint_bound": best["predicted_joint_bound"],
        "predicted_rows_bound": best["predicted_rows_bound"],
        "predicted_valu_form_selects": best["predicted_valu_form_selects"],
        "optimal_for_restricted_model": best["optimal_for_restricted_model"],
        "solver_cost": best["solver_cost"],
        "restrictions": best["uncalibrated_fixed"] + JUDGE_RESTRICTIONS,
    }
    if "enumeration_stop" in results[-1]:
        plan["stage1"]["enumeration_stop"] = results[-1]["enumeration_stop"]
    report = {"valid_judge": {"predicted_joint_bound": best["predicted_joint_bound"]}, "greedy_judge": "not run"}
    if args.measure and args.address_encoding:
        report["address_encoding_override"] = args.address_encoding
    if ranked:
        top = ranked[0]
        report["greedy_judge"] = {k: top[k] for k in ("cycles", "proved_and_passed", "error")}
        report["valid_judge"]["measured"] = top["measured_joint"]
        report["lp_judge"] = {k: top[k] for k in ("lp12", "lp24") if k in top}
    elif args.measure:
        built = build_candidate(plan, Path(keep.name), "judge", args.address_encoding or None)
        report["greedy_judge"] = {k: built[k] for k in ("cycles", "proved_and_passed", "error")}
        if "measured_joint" in built:
            report["valid_judge"]["measured"] = built["measured_joint"]
    keep.cleanup()
    plan["stage1"]["report"] = report
    Path(args.out).write_text(json.dumps(plan, indent=1) + "\n")
    print(json.dumps({"written": args.out, **report}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
