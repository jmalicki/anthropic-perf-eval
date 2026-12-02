"""Does the first NW-A overlap site cost cycles? Judged by CP-SAT at a small shape.

At 8 rounds / batch 256 the greedy neighbourhood put the first overlap site (child-first layout
plus one demanded packet select at R4) a flat +4 cycles above the control. Under the small-references
rule a greedy difference is not a verdict. This script:

``screen``  greedy only, cheap: for each shape (rounds x batch) build the control and the one-site arm
            over the greedy neighbourhood and print min(one-site) - min(control). Picks the smallest
            shape at which the cost still shows.
``solve``   CP-SAT judge at one shape: control and one-site, open model (``--cpsat-greedy-alap-slack
            none``), symmetry rows ``checked`` or ``none``, ``capacity_valu`` and ``capacity_load``
            dropped (their fixes have not landed), 4 workers, a deterministic-time budget stated
            per shape before the run. Reports status, objective (makespan), bound, deterministic time
            (total, and an estimate to the final incumbent), model size, PROVED / PASSED. Objective
            ``makespan`` only: OPTIMAL then means the makespan is proved, not a tie-break.

Outcome classes (WORKER_RULES, "Small references first, solved by CP-SAT"):
  equal proved optima      -> the greedy's +4 is a Stage 2 (scheduling) issue; done.
  one-site optimum worse   -> class A: the site's form lacks a choice or carries a real cost (list the ops).
  no proof within budget   -> class B: hand the instance to cpsat-bounds / cpsat-search.

Every build runs in its own child process (OR-Tools and scheduler_rs never share a process).
The plan is the stage1-portable-address plan (the 895 plan; greedy_neighbourhood.PLAN) cut to the
shape: rounds by ``nwa_small.reduce_plan``, groups by ``reduce_groups`` (every group count clamped
to the shape's group count).
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

DROPPED = "capacity_valu,capacity_load"
# Deterministic-time targets, stated before running (WORKER_RULES budgets: 3r/b64 <= 30, 4r/b64 <= 100;
# the R4 site needs round index 4, so 5 rounds is the smallest; extrapolated, not measured).
BUDGET = {(5, 64): 150.0, (6, 64): 200.0, (5, 128): 300.0, (5, 32): 60.0, (5, 16): 20.0, (6, 32): 80.0}
GROUP_KEYS = (
    "packet_groups",
    "packet_third_level_groups",
    "raw_root_groups",
    "affine_packet_limit",
    "packet_grandchild_bank_limit",
    "greedy_groups_in_flight",
)
PREFIX_KEYS = (
    "shallow_packet_groups",
    "pack_xor_prefix",
    "two_bit_path_prefix",
    "deep_pointer_prefix",
    "packet_address_reuse_prefix",
)


def _expand_row(row, n: int) -> list[str]:
    """One access row as one name per group (a name for all, {name: count} prefixes in order, or a list)."""
    if isinstance(row, str):
        return [row] * n
    if isinstance(row, dict):
        names = [name for name, count in row.items() for _ in range(count)]
        assert len(names) == n, row
        return names
    return list(row)


def reduce_groups(plan: dict, groups: int) -> dict:
    """The plan cut to its first ``groups`` groups: per-round access lists truncated and every group
    count / per-round group prefix clamped to ``groups``."""
    out = json.loads(json.dumps(plan))
    out["groups"] = groups
    out["access"] = [_expand_row(row, plan["groups"])[:groups] for row in plan["access"]]
    for target in (out, out["build_options"]):
        for key in GROUP_KEYS:
            if isinstance(target.get(key), int):
                target[key] = min(target[key], groups)
        for key in PREFIX_KEYS:
            if isinstance(target.get(key), list):
                target[key] = [min(n, groups) for n in target[key]]
    out["build_options"]["batch_size"] = 8 * groups
    return out


def shape_plan(rounds: int, batch: int) -> dict:
    from scripts.research import greedy_neighbourhood as gn
    from scripts.research.nwa_small import reduce_plan

    return reduce_groups(reduce_plan(json.loads(gn.PLAN.read_text()), rounds), batch // 8)


def one_site(groups: int, group: int | None = None) -> dict:
    """The first-site arm: child-first layout plus one demanded packet select at R4. The site is the
    last group (the 16-round session's first sites were the last-wave groups 30 and 31)."""
    g = groups - 1 if group is None else group
    return {"packet_layout": "child-first", "packet_strided_selects": [[4, g, 2]]}


# ----------------------------------------------------------------------------------------------
# Child process: one build, its kernel, validation and dataflow proof. Prints one RESULT line.
# ----------------------------------------------------------------------------------------------


def child(spec: dict) -> None:
    from generate_ssa_kernel import save_kernel_to_json
    from kernel_build_args import build_kernel_with_args
    from solver.count_bounds.replay import simulate_samples
    from solver.emission_plan import expand_plan

    plan, rounds, batch, out = spec["plan"], spec["rounds"], spec["batch"], Path(spec["out"])
    emission = expand_plan(plan, rounds, batch // 8, 10)
    options = dict(spec["options"], rounds=rounds, batch_size=batch)
    ssa, kernel = out / f"{spec['tag']}.ssa.json", out / f"{spec['tag']}.kernel.json"
    row = {}
    try:
        instrs, stats = build_kernel_with_args(emission_plan=emission, output_json=str(ssa), verbose=True, **options)
    except Exception as err:  # noqa: BLE001 - reported, the parent classifies
        print("RESULT " + json.dumps({"error": f"build: {type(err).__name__}: {err}"}), flush=True)
        return
    save_kernel_to_json(instrs, str(kernel), 10, batch, rounds, 123)
    engines = {e: sum(len(b.get(e, ())) for b in instrs) for e in ("alu", "valu", "load", "store", "flow")}
    row.update(
        peak_scratch=stats.get("peak_live"), engines=engines, transform_sites=dict(stats.get("transform_sites") or {})
    )
    try:
        measured = simulate_samples(
            {"instrs": instrs, "forest_height": 10, "batch_size": batch, "rounds": rounds, "values_only": True}
        )
        row.update(cycles=measured["cycles"], passed=True)
    except (AssertionError, IndexError, ValueError) as err:
        row.update(cycles=len(instrs), passed=False, error=f"validation: {err!r}")
    proof = subprocess.run(
        [sys.executable, "-m", "verification.kernel_dataflow", "--kernel", str(kernel), "--scheduler", str(ssa)],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    row["proved"] = "PROVED" in proof.stdout
    row["kernel"], row["scheduler_json"] = str(kernel), str(ssa)
    row["ssa_counts"] = ssa_counts(str(ssa))
    row["kernel_slots_delta_note"] = "engines = issued kernel slots (after shifts); ssa_counts = emitted ops"
    print("RESULT " + json.dumps(row), flush=True)


def ssa_counts(scheduler_json: str) -> dict:
    """Emitted SSA ops by engine and by engine:opcode, before any scheduling choice (no shifts,
    select and const choices counted once under their own engine)."""
    ops = json.loads(Path(scheduler_json).read_text())["ssa_ops"]
    by_engine, by_opcode = {}, {}
    for op in ops:
        by_engine[op["engine"]] = by_engine.get(op["engine"], 0) + 1
        key = f"{op['engine']}:{op['opcode']}"
        by_opcode[key] = by_opcode.get(key, 0) + 1
    return {"engine": by_engine, "opcode": by_opcode}


def count_delta(site: dict, control: dict) -> dict:
    """site - control per engine and per engine:opcode, nonzero entries only."""
    out = {}
    for level in ("engine", "opcode"):
        keys = set(site[level]) | set(control[level])
        out[level] = {k: site[level].get(k, 0) - control[level].get(k, 0) for k in sorted(keys)}
        out[level] = {k: v for k, v in out[level].items() if v}
    return out


def run_child(spec: dict, log_path: Path, timeout: float) -> tuple[dict, str]:
    t0 = time.time()
    proc = subprocess.run(
        [sys.executable, "-m", "scripts.research.nwa_first_site_cpsat", "child", json.dumps(spec)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    log = proc.stdout + "\n" + proc.stderr
    log_path.write_text(log)
    lines = [ln for ln in proc.stdout.splitlines() if ln.startswith("RESULT ")]
    row = json.loads(lines[-1][7:]) if lines else {"error": f"child rc={proc.returncode}: {log.strip()[-400:]}"}
    row["elapsed_s"] = round(time.time() - t0, 1)
    return row, log


# ----------------------------------------------------------------------------------------------
# CP-SAT log parsing (the last solve is the full-kernel one)
# ----------------------------------------------------------------------------------------------


def solve_facts(log: str) -> dict:
    from scripts.run_cpsat_ablation import last_solve, parse_incumbents, parse_response

    solve = last_solve(log)
    response = parse_response(solve)
    scales = re.findall(r"Objective:\s*scale=(\d+)", solve)
    scale = int(scales[-1]) if scales else 1
    incumbents = parse_incumbents(solve, scale)
    facts = {
        "status": response.get("status"),
        "deterministic_time": response.get("deterministic_time"),
        "walltime": response.get("walltime"),
        "incumbents": incumbents,
        "objective_scale": scale,
        "objective_raw": response.get("objective"),
        "bound_raw": response.get("best_bound"),
        "wall_clock_limit_hit": "WARNING: CP-SAT stopped on the wall-clock limit" in log,
    }
    # Stop reason (cpsat_plain.py convention): a run that stopped on the wall clock is not reproducible.
    if facts["status"] in ("OPTIMAL", "INFEASIBLE"):
        facts["stopped_on"] = facts["status"].lower()
    elif facts["wall_clock_limit_hit"]:
        facts["stopped_on"] = "wall-clock (not reproducible)"
    else:
        facts["stopped_on"] = "dtime"
    # makespan bound: the objective is scale*makespan + tie-break, so floor(bound / scale)
    if response.get("best_bound") is not None:
        facts["makespan_bound"] = int(response["best_bound"] // scale)
    if incumbents:
        facts["makespan_incumbent"] = incumbents[-1][1]
        if response.get("walltime") and response.get("deterministic_time"):
            first_at_final = min(t for t, m in incumbents if m <= incumbents[-1][1])
            facts["dtime_to_final_incumbent_est"] = round(
                response["deterministic_time"] * min(1.0, first_at_final / response["walltime"]), 2
            )
    greedy = re.search(r"\(greedy was (\d+)\)", log)
    facts["greedy_cycles"] = int(greedy.group(1)) if greedy else None
    model = solve[solve.find("Initial optimization model") :]
    model = model[: model.find("\n\n")] if "\n\n" in model else model
    count = lambda text: int(text.replace("'", ""))  # noqa: E731
    variables = re.search(r"^#Variables: ([\d']+)", model, re.MULTILINE)
    kinds = {k: count(v) for k, v in re.findall(r"^#k(\w+): ([\d']+)", model, re.MULTILINE)}
    if variables:
        facts["model_variables"] = count(variables.group(1))
    facts["model_intervals"] = kinds.pop("Interval", None)
    facts["model_constraints"] = sum(kinds.values()) if kinds else None
    return facts


# ----------------------------------------------------------------------------------------------
# Commands
# ----------------------------------------------------------------------------------------------


def screen(args) -> None:
    from scripts.research import greedy_neighbourhood as gn

    results = {}
    for shape in args.shapes:
        rounds, batch = (int(x) for x in shape.split("x"))
        plan = shape_plan(rounds, batch)
        control = dict(plan["build_options"], execution_contract="graded", use_greedy=True)
        points = gn.neighbourhood(control, justified_only=args.justified_only)
        out = args.out / f"screen-r{rounds}-b{batch}"
        out.mkdir(parents=True, exist_ok=True)
        arms = {"control": control, "one-site": {**control, **one_site(batch // 8)}}
        mins, counts = {}, {}
        for arm, options in arms.items():
            cycles = []
            for label, over in points:
                tag = f"{arm}.{label.replace('/', '.')}"
                spec = {
                    "plan": plan,
                    "rounds": rounds,
                    "batch": batch,
                    "out": str(out),
                    "tag": tag,
                    "options": {**options, **over},
                }
                row, _ = run_child(spec, out / f"{tag}.log", timeout=600)
                ok = row.get("proved") and row.get("passed")
                print(
                    f"  r{rounds}/b{batch} {arm:8} {label:26} cycles {row.get('cycles', '-'):>5} "
                    f"{'ok' if ok else 'FAIL ' + str(row.get('error', ''))[:160]}",
                    flush=True,
                )
                if ok:
                    cycles.append(row["cycles"])
                    counts.setdefault(arm, row["ssa_counts"])  # emitted ops: the same at every greedy point
            mins[arm] = min(cycles) if cycles else None
        delta = None if None in mins.values() else mins["one-site"] - mins["control"]
        results[shape] = {**mins, "delta": delta}
        if len(counts) == 2:
            results[shape]["op_delta"] = count_delta(counts["one-site"], counts["control"])
        print(f"screen {shape}: {results[shape]}", flush=True)
    (args.out / "screen.json").write_text(json.dumps(results, indent=1))


def solve(args) -> None:
    rounds, batch = (int(x) for x in args.shape.split("x"))
    budget = args.budget or BUDGET.get((rounds, batch))
    if budget is None:
        raise SystemExit(f"state a deterministic-time budget for {args.shape} (--budget) before running")
    plan = shape_plan(rounds, batch)
    base = dict(
        plan["build_options"],
        execution_contract="graded",
        use_greedy=False,
        cpsat_greedy_alap_slack="none",
        cpsat_objective="makespan",
        cpsat_symmetry_rows=args.symmetry,
        disable_cpsat_constraints=DROPPED,
        cpsat_workers=4,
        cpsat_deterministic_time=budget,
        cpsat_time_limit=args.time_limit,
    )
    out = args.out / f"solve-r{rounds}-b{batch}-{args.symmetry}"
    out.mkdir(parents=True, exist_ok=True)
    arms = {"control": base, "one-site": {**base, **one_site(batch // 8, args.site_group)}}
    results = {
        "shape": args.shape,
        "budget_dtime": budget,
        "symmetry": args.symmetry,
        "workers": 4,
        "dropped": DROPPED,
        "arms": {},
    }
    for arm in args.arms:
        spec = {"plan": plan, "rounds": rounds, "batch": batch, "out": str(out), "tag": arm, "options": arms[arm]}
        row, log = run_child(spec, out / f"{arm}.log", timeout=args.time_limit + 900)
        row.update(solve_facts(log))
        results["arms"][arm] = row
        print(
            f"solve {args.shape} {arm}: " + json.dumps({k: v for k, v in row.items() if k != "incumbents"}), flush=True
        )
    a = results["arms"]
    if {"control", "one-site"} <= set(a):
        c, s = a["control"], a["one-site"]
        both = all(x.get("status") == "OPTIMAL" and x.get("proved") and x.get("passed") for x in (c, s))
        if both and s["cycles"] == c["cycles"]:
            verdict = "EQUAL OPTIMA: the greedy's cost is Stage 2 (scheduling)"
        elif both and s["cycles"] > c["cycles"]:
            verdict = f"CLASS A: one-site optimum {s['cycles']} > control {c['cycles']} (list the site's ops)"
        elif both:
            verdict = f"one-site optimum {s['cycles']} < control {c['cycles']} (the site pays at this shape)"
        else:
            verdict = "CLASS B: no proof within budget (hand to cpsat-bounds / cpsat-search)"
        results["verdict"] = verdict
        if c.get("ssa_counts") and s.get("ssa_counts"):
            results["op_delta"] = count_delta(s["ssa_counts"], c["ssa_counts"])
        if c.get("engines") and s.get("engines"):
            results["issued_slot_delta"] = {k: s["engines"][k] - c["engines"][k] for k in c["engines"]}
        print(f"verdict {args.shape} ({args.symmetry}): {verdict}", flush=True)
        print(f"  emitted op delta (one-site - control): {results.get('op_delta')}", flush=True)
        print(f"  issued slot delta: {results.get('issued_slot_delta')}", flush=True)
        for arm, x in a.items():
            print(
                f"  {arm}: status {x.get('status')} makespan {x.get('cycles')} bound {x.get('makespan_bound')} "
                f"dtime consumed {x.get('deterministic_time')} (budget {budget}) to-final-incumbent "
                f"{x.get('dtime_to_final_incumbent_est')} stopped on {x.get('stopped_on')} wall {x.get('walltime')}s model {x.get('model_variables')} vars / "
                f"{x.get('model_constraints')} constraints / {x.get('model_intervals')} intervals",
                flush=True,
            )
    (out / "results.json").write_text(json.dumps(results, indent=1))


def main() -> None:
    if len(sys.argv) > 2 and sys.argv[1] == "child":
        child(json.loads(sys.argv[2]))
        return
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s1 = sub.add_parser("screen", help="greedy neighbourhood, control vs one site, per shape")
    s1.add_argument("--shapes", nargs="+", default=["5x64", "6x64", "8x64", "5x256", "8x256"])
    s1.add_argument("--justified-only", action="store_true")
    s2 = sub.add_parser("solve", help="CP-SAT judge at one shape")
    s2.add_argument("--shape", required=True, help="ROUNDSxBATCH, e.g. 5x64")
    s2.add_argument("--symmetry", choices=("checked", "none"), default="checked")
    s2.add_argument("--budget", type=float, help="deterministic-time budget (default: BUDGET table)")
    s2.add_argument("--time-limit", type=float, default=1800.0, help="wall-clock backstop")
    s2.add_argument("--site-group", type=int, default=None)
    s2.add_argument("--arms", nargs="+", default=["control", "one-site"])
    for p in (s1, s2):
        p.add_argument("--out", type=Path, default=ROOT / "artifacts" / "nwa" / "first-site")
    args = ap.parse_args()
    {"screen": screen, "solve": solve}[args.cmd](args)


if __name__ == "__main__":
    main()
