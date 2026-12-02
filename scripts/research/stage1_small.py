"""Stage 1 at small shapes: calibrate, check and solve the feature-literal model at a reduced
shape, then hand its pick to CP-SAT for comparison with the reference rungs.

    uv run python -m scripts.research.stage1_small plan  --shape r16-b32 --out DIR   # reduced base plan only
    uv run python -m scripts.research.stage1_small calibrate --shape r16-b32 --out DIR  (builds: needs a slot)
    uv run python -m scripts.research.stage1_small solve --shape r16-b32 --out DIR [--memory-contract graded]
    uv run python -m scripts.research.stage1_small cpsat --shape r16-b32 --out DIR [--dtime D] [--workers 4]  (slot)

Shapes (forest height 10): r4-b64 (4 rounds, 8 groups) and r16-b32 (16 rounds, 4 groups).

The base plan is the 902 plan (docs/studies/stage1-portable-address-902-plan.json) reduced:
rounds by scripts.research.nwa_small.reduce_plan (only when fewer than 16), groups by
`reduce_groups` (per-group lists truncated, group counts and per-round prefixes clamped to the
group count, a mixed round's counts assigned in order, overlap sites kept only for existing
groups). Probes are the 16-round probe set restricted to what exists at the shape: overlap sites
need round r < rounds (R4 at >= 5 rounds, R15 at 16), and they use group 0. Every probe is a
greedy-only build (seconds), PROVED by dataflow replay and PASSED on both layouts; the
coefficient table is priced in a child process (OR-Tools and the extension must not share one).

`solve` minimises the joint valid bound at the shape (sites limited to the shape's groups and
rounds) and writes the pick as a plan (solver.stage1_plan). `cpsat` builds that plan with the
greedy and with CP-SAT on the open model (makespan objective, no ALAP cap, no declared symmetry
rows, all capacity constraints enabled), both PROVED/PASSED. It also solves the
exported model again in Python for the cost record WORKER_RULES asks for: budget (floored at 10
and stated per shape in BUDGETS), consumed deterministic time, wall time, workers, stop reason,
status, objective, bound and model size. Results are greedy or CP-SAT measurements at a
development shape, not benchmark results.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASE_PLAN = ROOT / "docs/studies/stage1-portable-address-902-plan.json"
SHAPES = {
    "r4-b64": {"rounds": 4, "batch": 64, "height": 10},
    "r16-b32": {"rounds": 16, "batch": 32, "height": 10},
    # The cpsat-bench instance shape (cpsat-bounds' levels table).
    "r3-b64": {"rounds": 3, "batch": 64, "height": 10},
    # Round prefixes at the benchmark batch, for the round-prefix rungs (w1b / w1-ladder).
    "r3-b256": {"rounds": 3, "batch": 256, "height": 10},
    "r4-b256": {"rounds": 4, "batch": 256, "height": 10},
}
# Plan keys holding a group count (clamped to the shape's groups).
GROUP_COUNTS = (
    "packet_groups",
    "packet_third_level_groups",
    "raw_root_groups",
    "affine_packet_limit",
    "packet_grandchild_bank_limit",
)
# Plan keys holding one group count per round or per visit (each clamped).
GROUP_PREFIXES = (
    "shallow_packet_groups",
    "pack_xor_prefix",
    "two_bit_path_prefix",
    "deep_pointer_prefix",
    "packet_address_reuse_prefix",
)


def reduce_access_round(spec, groups: int):
    if isinstance(spec, str):
        return spec
    if isinstance(spec, list):
        return spec[:groups]
    out, left = {}, groups
    for enc, n in spec.items():
        take = min(n, left)
        if take:
            out[enc] = take
        left -= take
    return out


def reduce_groups(plan: dict, groups: int) -> dict:
    """The plan cut to its first `groups` vector groups."""
    out = json.loads(json.dumps(plan))
    out["groups"] = groups
    out["access"] = [reduce_access_round(r, groups) for r in plan["access"]]
    for target in (out, out.get("build_options", {})):
        for key in GROUP_COUNTS:
            if isinstance(target.get(key), int):
                target[key] = min(target[key], groups)
        for key in GROUP_PREFIXES:
            if isinstance(target.get(key), list):
                target[key] = [min(v, groups) for v in target[key]]
        if isinstance(target.get("packet_strided_selects"), list):
            target["packet_strided_selects"] = [s for s in target["packet_strided_selects"] if s[1] < groups]
        if "greedy_groups_in_flight" in target:
            target["greedy_groups_in_flight"] = min(target["greedy_groups_in_flight"], groups)
    return out


# The 902 base plan keeps its packet node tables in the index region (scheduler_rs config.rs:
# "packet_groups requires at least 232 index words", "shallow packets require ... 256 index
# words"). That is a benchmark-shape assumption baked into the plan: packets exist only at
# batch >= 256. Below it the base is the 902 plan with every packet feature removed
# (packet_free); Stage 1 then chooses among the features that exist at the shape.
PACKET_MIN_BATCH = 256
PACKET_TRANSFORMS = ("affine-packet-address", "pack-xor", "packet-grandchild-bank")


def packets_exist(shape: str) -> bool:
    return SHAPES[shape]["batch"] >= PACKET_MIN_BATCH


def packet_free(plan: dict) -> dict:
    """The plan without packets: no deep or shallow packets, no packet transforms or packet
    address reuse. Access rows, deep pointers and the other transforms are unchanged."""
    plan = json.loads(json.dumps(plan))
    rounds = plan["rounds"]
    changes = {
        "packet_groups": 0,
        "packet_third_level_groups": 0,
        "shallow_packet_groups": [0] * len(plan.get("shallow_packet_groups") or []),
        "transform": [t for t in plan.get("transform", []) if t not in PACKET_TRANSFORMS],
        "pack_xor_prefix": None,
        "affine_packet_limit": None,
        "packet_grandchild_bank_limit": None,
        "packet_address_reuse_prefix": None,
        "packet_address_flow_bias": False,
    }
    for key, value in changes.items():
        if key in plan:
            plan[key] = value
        if key in plan["build_options"]:
            plan["build_options"][key] = value
    assert all(len(v) == rounds for k, v in plan.items() if k.endswith("_prefix") and isinstance(v, list))
    plan["stage1_base"] = f"packet-free 902 (batch < {PACKET_MIN_BATCH}: packet tables need 232/256 index words)"
    return plan


def shape_plan(shape: str) -> dict:
    from scripts.research.nwa_small import reduce_plan

    s = SHAPES[shape]
    plan = json.loads(BASE_PLAN.read_text())
    if s["rounds"] < plan["rounds"]:
        plan = reduce_plan(plan, s["rounds"])
    plan = reduce_groups(plan, s["batch"] // 8)
    plan["build_options"].update(rounds=s["rounds"], batch_size=s["batch"], forest_height=s["height"])
    plan = plan if packets_exist(shape) else packet_free(plan)
    return drop_inapplicable(plan)


def _has_gather(row) -> bool:
    if row == "gather":
        return True
    if isinstance(row, dict):
        return row.get("gather", 0) > 0
    return isinstance(row, list) and "gather" in row


def drop_inapplicable(plan: dict) -> dict:
    """Options that would do nothing at the shape are refused by the build (strict options):
    reassociate_gather_xor needs a gather round (none at 3 rounds, all cached levels).
    Dropping an option without effect removes no alternative."""
    if not any(_has_gather(row) for row in plan["access"]) and plan["build_options"].get("reassociate_gather_xor"):
        plan["build_options"]["reassociate_gather_xor"] = False
        plan.setdefault("shape_dropped_options", []).append("reassociate_gather_xor (no gather round)")
    return plan


def shape_sites(shape: str) -> list[tuple[int, int]]:
    """Overlap sites that exist at the shape: R4 needs >= 5 rounds, R15 needs 16."""
    s = SHAPES[shape]
    if not packets_exist(shape):
        return []  # every overlap site is fed by a shallow packet visit
    need = {4: 5, 15: 16}  # rounds needed for the shallow packet visit that feeds the site
    return [(r, g) for r in (4, 15) if s["rounds"] >= need[r] for g in range(s["batch"] // 8)]


def probe_set(shape: str) -> dict:
    from scripts.research.stage1_features import GLOBALS, PAIRS

    sites = shape_sites(shape)
    probes = {"base": ([], [])}
    probes.update({g: ([g], []) for g in GLOBALS})
    for r in sorted({r for r, _ in sites}):
        probes[f"site:{r}"] = (["CF"], [(r, 0)])
    probes.update({f"{a}+{b}": ([a, b], []) for a, b in PAIRS})
    # Checks at the shape (the 16r/b256 checks do not exist here): the 891 recipe's globals with
    # every existing site, and the sites alone.
    probes["check:891-recipe"] = (["CP", "FOLD", "HR", "PI", "VC"], list(sites))
    if sites:
        probes["check:all-sites"] = (["CF"], list(sites))
    return probes


def build_shape(plan: dict, options: dict, shape: str, out: Path, tag: str, encoding: str | None) -> dict:
    """One build at the shape (greedy_neighbourhood.build_one with the shape's batch and height)."""
    import scheduler_rs
    from generate_ssa_kernel import save_kernel_to_json
    from kernel_build_args import build_kernel_with_args
    from scripts.address_forms_producer import match_sites, materialise
    from solver.count_bounds.replay import simulate_samples
    from solver.emission_plan import expand_plan

    s = SHAPES[shape]
    groups = s["batch"] // 8
    emission = expand_plan(plan, s["rounds"], groups, s["height"])
    options = dict(
        options,
        rounds=s["rounds"],
        batch_size=s["batch"],
        forest_height=s["height"],
        n_nodes=(1 << (s["height"] + 1)) - 1,
    )
    t0 = time.monotonic()
    requested_forms = 0
    try:
        if encoding:
            base_path = out / f"{tag}.baseline.ssa.json"
            baseline_options = dict(options, use_greedy=True)
            baseline_options["transform"] = [
                transform for transform in options.get("transform", []) if transform != "vector-constants"
            ]
            build_kernel_with_args(
                emission_plan=emission, output_json=str(base_path), verbose=False, **baseline_options
            )
            baseline = json.loads(base_path.read_text())
            sites = sorted(match_sites(baseline), key=lambda x: x["region"]["group"])
            enc = encoding[: len(sites)]
            requested_forms = sum(form != "a" for form in enc)
            if sites:
                options.update(materialise({str(x["address"]): f for x, f in zip(sites, enc)}, baseline))
            base_path.unlink()
        ssa = out / f"{tag}.ssa.json"
        instrs, stats = build_kernel_with_args(emission_plan=emission, output_json=str(ssa), verbose=False, **options)
    except (scheduler_rs.ScratchBudgetExceeded, ValueError, RuntimeError) as err:
        return {"error": f"build: {err}"}
    kernel = out / f"{tag}.kernel.json"
    save_kernel_to_json(instrs, str(kernel), s["height"], s["batch"], s["rounds"], 123)
    row = {"build_s": round(time.monotonic() - t0, 1), "transform_sites": dict(stats.get("transform_sites") or {})}
    applied_forms = row["transform_sites"].get("address-forms", 0)
    if requested_forms and applied_forms != requested_forms:
        row["error"] = f"address-forms applied {applied_forms} of {requested_forms} requested"
    try:
        k = {"instrs": instrs, "forest_height": s["height"], "batch_size": s["batch"], "rounds": s["rounds"]}
        row.update(cycles=simulate_samples({**k, "values_only": True})["cycles"], passed=True)
    except (AssertionError, IndexError, ValueError) as err:
        row.update(cycles=len(instrs), passed=False, error=f"validation: {err!r}")
    proof = subprocess.run(
        [sys.executable, "-m", "verification.kernel_dataflow", "--kernel", str(kernel), "--scheduler", str(ssa)],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    row["proved"] = "PROVED" in proof.stdout
    if not row["proved"]:
        row.setdefault("error", "dataflow: " + (proof.stdout + proof.stderr).strip()[-300:])
    row.update(kernel=str(kernel), ssa=str(ssa))
    return row


def calibrate(shape: str, out: Path, encoding: str = "aa" + "b" * 30) -> dict:
    from scripts.research.stage1_features import CALIBRATION_EXECUTION_CONTRACT, probe_options

    out.mkdir(parents=True, exist_ok=True)
    plan = shape_plan(shape)
    (out / "base_plan.json").write_text(json.dumps(plan, indent=1))
    base = dict(plan["build_options"], execution_contract=CALIBRATION_EXECUTION_CONTRACT)
    spec, report = {}, {}
    for name, (gl, sites) in probe_set(shape).items():
        tag = name.replace(":", "_").replace("+", "_")
        r = build_shape(plan, probe_options(base, gl, sites), shape, out, tag, encoding)
        ok = r.get("proved") and r.get("passed") and not r.get("error")
        report[name] = {k: r.get(k) for k in ("cycles", "proved", "passed", "error", "build_s", "transform_sites")}
        print(name, r.get("cycles") if ok else f"ERROR {r.get('error')}", flush=True)
        if name == "base" and not ok:
            (out / "builds.json").write_text(json.dumps(report, indent=1))
            raise SystemExit(f"{shape}: the base plan does not build: {r.get('error')}")
        if ok:
            spec[name] = {"ssa": r["ssa"], "kernel": r["kernel"], "literals": [gl, sites]}
    (out / "probes.json").write_text(json.dumps(spec, indent=1))
    (out / "builds.json").write_text(json.dumps(report, indent=1))
    subprocess.run([sys.executable, "-m", "scripts.research.stage1_small", "price", "--out", str(out)], check=True)
    return json.loads((out / "calibration.json").read_text())


def price(out: Path) -> dict:
    """Rows of the built probes -> table; checks predicted vs measured (rows and joint)."""
    from scripts.research.stage1_features import graph_rows, joint_bound, load_json, predict, row_bound
    from scripts.research.stage1_features import table_from_probes

    spec = json.loads((out / "probes.json").read_text())
    rows = {name: graph_rows(load_json(v["ssa"])) for name, v in spec.items()}
    table = table_from_probes({k: v for k, v in rows.items() if not k.startswith("check:")})
    report = {}
    for name, v in spec.items():
        if not name.startswith("check:"):
            continue
        gl, sites = v["literals"]
        pred, got = predict(table, set(gl), [tuple(s) for s in sites]), rows[name]
        report[name] = {
            "predicted": {"rows": row_bound(pred)[0], "joint": joint_bound(pred)[0]},
            "measured": {"rows": row_bound(got)[0], "joint": joint_bound(got)[0]},
            "rows_off": sum(pred.get(k, 0) != got.get(k, 0) for k in set(pred) | set(got)),
        }
        print(name, json.dumps(report[name]), flush=True)
    (out / "table.json").write_text(json.dumps(table))
    (out / "calibration.json").write_text(json.dumps(report, indent=1))
    return report


def solve(shape: str, out: Path, memory_contract: str, top: int) -> list[dict]:
    """Stage 1 at the shape (child process: OR-Tools), sites limited to those that exist."""
    sites = shape_sites(shape)
    table = json.loads((out / "table.json").read_text())
    table["allowed_sites"] = [list(s) for s in sites]
    (out / "table.shape.json").write_text(json.dumps(table))
    r = subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.research.stage1_features",
            "solve",
            str(out / "table.shape.json"),
            "--top",
            str(top),
            "--memory-contract",
            memory_contract,
            "--deterministic-time",
            str(MIN_BUDGET),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    results = [json.loads(line) for line in r.stdout.splitlines() if line.startswith("{")]
    results = [x for x in results if "globals" in x]
    if not results:
        raise RuntimeError("stage1 solve: no assignment")
    from scripts.research.stage1_features import GLOBALS
    from solver.stage1_plan import plan_from_literals

    best = results[0]
    if best["solver_cost"]["stop"] == "wall-clock backstop":
        consumed = best["solver_cost"]["deterministic_time"]
        raise RuntimeError(f"Stage 1 pick incomplete after {consumed:.3f} deterministic time")
    plan = shape_plan(shape)
    lits = {
        "globals": {g: g in best["globals"] for g in GLOBALS},
        "sites": [[r, g, 2] for r, g in best["sites"]],
        "execution_contract": "graded",
    }
    pick = plan_from_literals(plan, lits)
    pick["stage1"] = {
        "shape": shape,
        "memory_contract": memory_contract,
        "execution_contract": "graded",
        **{k: best[k] for k in best if k.startswith("predicted_")},
        "restrictions": best["uncalibrated_fixed"],
        "solver_cost": best["solver_cost"],
    }
    (out / "pick_plan.json").write_text(json.dumps(pick, indent=1))
    for x in results:
        print(json.dumps({k: v for k, v in x.items() if k != "sites"} | {"n_sites": len(x["sites"])}))
    return results


# CP-SAT settings for small-shape rungs (WORKER_RULES "Small references first", 2026-12-02):
# the open model (no ALAP cap, no declared symmetry rows), objective makespan, greedy hint,
# all capacity constraints enabled; budgets floored at 10 deterministic time.
CPSAT_OPEN = {
    "use_greedy": False,
    "cpsat_objective": "makespan",
    "cpsat_greedy_alap_slack": "none",
    "cpsat_symmetry_rows": "none",
    "cpsat_split_shift_hint": True,
    "cpsat_greedy_bounds": "policy-only",
}
# Stated per-shape budgets (deterministic time) before running; over budget = class B-cost.
BUDGETS = {"r3-b64": 30.0, "r4-b64": 100.0, "r16-b32": 300.0, "r3-b256": 100.0, "r4-b256": 200.0}
MIN_BUDGET = 10.0


def solve_exported(pb: Path, dtime: float, workers: int) -> dict:
    """Solve an exported model in a child process (Python OR-Tools), returning the cost record:
    status, objective, bound, consumed deterministic time, wall time, stop reason, model size."""
    code = (
        "import json,sys\n"
        "from ortools.sat.python import cp_model\n"
        "from ortools.sat import cp_model_pb2\n"
        "p=cp_model_pb2.CpModelProto(); p.ParseFromString(open(sys.argv[1],'rb').read())\n"
        # pip OR-Tools 9.15 wraps the C++ proto (no binary CopyFrom): go through text format.
        "from google.protobuf import text_format\n"
        "m=cp_model.CpModel(); m.proto.parse_text_format(text_format.MessageToString(p))\n"
        "s=cp_model.CpSolver(); s.parameters.max_deterministic_time=float(sys.argv[2])\n"
        "s.parameters.num_workers=int(sys.argv[3]); s.parameters.interleave_search=True\n"
        "s.parameters.max_time_in_seconds=float(sys.argv[4])\n"
        "st=s.Solve(m)\n"
        "iv=sum(1 for c in p.constraints if c.WhichOneof('constraint')=='interval')\n"
        "print(json.dumps({'status':s.StatusName(st),'objective':s.ObjectiveValue() if st in (2,4) else None,"
        "'bound':s.BestObjectiveBound(),'dtime_budget':float(sys.argv[2]),'dtime_consumed':s.response_proto.deterministic_time,"
        "'wall_s':s.WallTime(),'workers':int(sys.argv[3]),'vars':len(p.variables),'constraints':len(p.constraints),"
        "'intervals':iv}))\n"
    )
    wall = max(600.0, 30 * dtime)
    r = subprocess.run(
        [sys.executable, "-c", code, str(pb), str(dtime), str(workers), str(wall)],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    if r.returncode != 0:
        raise RuntimeError(f"re-solve of {pb} failed: {r.stderr.strip()[-800:]}")
    rec = json.loads(r.stdout.strip().splitlines()[-1])
    if rec["status"] == "OPTIMAL":
        rec["stop"] = "proved"
    elif rec["status"] == "INFEASIBLE":
        rec["stop"] = "proved infeasible"
    elif rec["dtime_consumed"] >= dtime:
        rec["stop"] = "deterministic budget"
    elif rec["wall_s"] >= wall:
        rec["stop"] = "wall-clock backstop"
    else:
        rec["stop"] = "other"
    rec["within_stated_budget"] = rec["status"] == "OPTIMAL" and rec["dtime_consumed"] <= rec["dtime_budget"]
    return rec


def cpsat(
    shape: str, out: Path, dtime: float | None, workers: int = 4, encoding: str = "aa" + "b" * 30, arm: str = "pick"
) -> dict:
    """The pick (arm "pick") or the control (arm "base": the reduced base plan, no Stage 1
    choice) built with the greedy and with CP-SAT (open model, makespan; the kernel is
    PROVED/PASSED), and the exported model solved again in Python for the cost record."""
    import os

    dtime = max(MIN_BUDGET, dtime if dtime is not None else BUDGETS[shape])
    pick = json.loads((out / f"{arm}_plan.json").read_text())
    opts = dict(pick["build_options"])
    res = {"arm": arm, "budget": {"dtime": dtime, "workers": workers, "stated": BUDGETS[shape]}}
    res["greedy"] = build_shape(pick, opts, shape, out, f"{arm}.greedy", encoding)
    pb = out / f"{arm}.cpsat.pb"
    pb.unlink(missing_ok=True)
    previous_export = os.environ.get("CPSAT_EXPORT_MODEL")
    os.environ["CPSAT_EXPORT_MODEL"] = str(pb)
    try:
        cp = dict(
            opts,
            **CPSAT_OPEN,
            cpsat_deterministic_time=dtime,
            cpsat_time_limit=max(600.0, 30 * dtime),
            cpsat_workers=workers,
        )
        res["cpsat_kernel"] = build_shape(pick, cp, shape, out, f"{arm}.cpsat", encoding)
    finally:
        if previous_export is None:
            del os.environ["CPSAT_EXPORT_MODEL"]
        else:
            os.environ["CPSAT_EXPORT_MODEL"] = previous_export
    if pb.exists() and res["cpsat_kernel"].get("proved") and res["cpsat_kernel"].get("passed"):
        res["cost"] = solve_exported(pb, dtime, workers)
    if res["greedy"].get("ssa"):
        joint = subprocess.run(
            [sys.executable, "-m", "scripts.research.stage1_features", "joint", res["greedy"]["ssa"]],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        res["joint_bound_of_built_graph"] = joint.stdout.strip().splitlines()[-1] if joint.returncode == 0 else None
    (out / ("cpsat.json" if arm == "pick" else f"cpsat.{arm}.json")).write_text(json.dumps(res, indent=1))
    keep = ("cycles", "proved", "passed", "error")
    summary = dict(res)
    for key in ("greedy", "cpsat_kernel"):
        row = res[key]
        if isinstance(row, dict):
            summary[key] = {field: row.get(field) for field in keep}
    print(json.dumps(summary))
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("cmd", choices=["plan", "calibrate", "price", "solve", "cpsat"])
    ap.add_argument("--shape", choices=sorted(SHAPES))
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--memory-contract", default="graded")
    ap.add_argument("--top", type=int, default=4)
    ap.add_argument("--dtime", type=float, default=None, help="CP-SAT deterministic time (default: BUDGETS; floor 10)")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--arm", choices=["pick", "base"], default="pick", help="cpsat: the Stage 1 pick or the control")
    args = ap.parse_args(argv)
    if args.cmd != "price" and not args.shape:
        ap.error("--shape is required")
    args.out.mkdir(parents=True, exist_ok=True)
    if args.cmd == "plan":
        (args.out / "base_plan.json").write_text(json.dumps(shape_plan(args.shape), indent=1))
        print(
            json.dumps(
                {"shape": args.shape, "sites": len(shape_sites(args.shape)), "probes": sorted(probe_set(args.shape))}
            )
        )
    elif args.cmd == "calibrate":
        calibrate(args.shape, args.out)
    elif args.cmd == "price":
        price(args.out)
    elif args.cmd == "solve":
        solve(args.shape, args.out, args.memory_contract, args.top)
    else:
        result = cpsat(args.shape, args.out, args.dtime, args.workers, arm=args.arm)
        for key in ("greedy", "cpsat_kernel"):
            row = result[key]
            if row.get("error") or not row.get("proved") or not row.get("passed"):
                return 1
        if result.get("cost", {}).get("stop") not in ("proved", "deterministic budget"):
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
