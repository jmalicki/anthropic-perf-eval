"""CONTROL vs VARIANT over one fixed neighbourhood of greedy settings (16-round evaluation).

    uv run python -m scripts.research.greedy_neighbourhood [--plan PLAN.json]
        [--variant-transform RULE ...] [--variant-set KEY=JSON ...] [--control-only]
        [--rounds 16] [--out DIR] [--json OUT.json]

The shaped greedy moves by about one cycle on any op-graph change, so one 16-round build
cannot resolve a gain below a cycle (WORKER_RULES.md, "16-round evaluation"). This script
builds the CONTROL (the plan as it is) and the VARIANT (the plan with extra transforms or
option overrides) over the **same** neighbourhood of greedy settings:

* the plan's own settings;
* ``greedy_stagger_cycles`` -1 and +1;
* ``greedy_groups_in_flight`` one step down (32 -> 24, 24 -> 20, ...; 28 builds the same kernel as 32 on the 895 plan);
* ``pressure_inflation_threshold`` 0.98 (the plan's 0.95 is the other point);
* each of ``greedy_flow_priority`` / ``greedy_alu_priority`` / ``greedy_load_priority``
  that the plan sets, back to ``key``;

each with and without ``greedy_justify 10``. Every kernel must be PROVED (symbolic dataflow
replay against its SSA program) and PASSED (both layouts, the seeds of
``solver.count_bounds.replay``); a failure is reported, never dropped. Per arm it prints
the list of cycles, the min, and per build the arithmetic lanes (ALU + 8 x VALU), idle
lanes (60 x cycles - lanes), peak scratch words, and the first bundle where the variant's
kernel differs from the control's under the same setting.

Every kernel and its scheduler JSON are kept under ``--out`` (default
``artifacts/neighbourhood/<json stem>``); the JSON report records argv, git SHA and each
build's options. ``artifacts/`` is not durable: copy results you keep elsewhere.

A variant "pays" only if its min beats the control's min. Equal mins with fewer lanes,
more idle lanes or fewer peak words are a banked, not-yet-end-to-end gain. Do not tune one
setting to recover a cycle.

Plans with address-form sites (the 902/895 plan) are materialised as the 895 witness was
(``scripts/verify_address_execution_contracts.py``): a baseline build, then the forms
``--address-encoding`` (default ``aa`` + 30 x ``b``) per site in group order, under the
graded execution contract.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# The 902 plan file: the 895 graded incumbent is this plan with the witness's address forms
# (`--address-encoding`, default aa + 30 b) under the graded contract.
PLAN = ROOT / "docs/studies/stage1-portable-address-902-plan.json"
# Transforms that rewrite the constant broadcasts `match_sites` keys on.
SITE_REWRITING = {"vector-constants"}
GROUP_STEPS = [32, 24, 20, 16, 12, 8]


def neighbourhood(options: dict, justified_only: bool = False) -> list[tuple[str, dict]]:
    """(label, overrides) of the fixed neighbourhood around the plan's own settings."""
    stagger = options.get("greedy_stagger_cycles", 12)
    gif = options.get("greedy_groups_in_flight", 16)
    lower = next((g for g in GROUP_STEPS if g < gif), max(1, gif - 4))
    justify = options.get("greedy_justify", 0) or 10
    points = [
        ("plan", {}),
        (f"stagger{stagger - 1}", {"greedy_stagger_cycles": stagger - 1}),
        (f"stagger{stagger + 1}", {"greedy_stagger_cycles": stagger + 1}),
        (f"gif{lower}", {"greedy_groups_in_flight": lower}),
        ("inflation0.98", {"pressure_inflation_threshold": 0.98}),
    ]
    # Priority knobs the plan sets away from their defaults: the default is the other point.
    for knob in ("greedy_flow_priority", "greedy_alu_priority", "greedy_load_priority"):
        if options.get(knob, "key") != "key":
            points.append((f"{knob.split('_')[1]}-key", {knob: "key"}))
    out = []
    for label, over in points:
        out.append((f"{label}/justify{justify}", {**over, "greedy_justify": justify}))
        if not justified_only:
            out.append((f"{label}/nojustify", {**over, "greedy_justify": 0}))
    return out


def lanes(instrs) -> int:
    return sum(len(b.get("alu", [])) + 8 * len(b.get("valu", [])) for b in instrs)


def first_divergence(a, b) -> int | None:
    for i, (x, y) in enumerate(zip(a, b)):
        if x != y:
            return i
    return None if len(a) == len(b) else min(len(a), len(b))


def build_one(plan: dict, options: dict, rounds: int, out: Path, tag: str, encoding: str | None) -> dict:
    import scheduler_rs
    from generate_ssa_kernel import save_kernel_to_json
    from kernel_build_args import build_kernel_with_args
    from scripts.address_forms_producer import match_sites, materialise
    from solver.count_bounds.replay import simulate_samples
    from solver.emission_plan import expand_plan

    # A plan without an `access` table (small shapes) builds from its options alone.
    emission = expand_plan(plan, rounds, 32, 10) if "access" in plan else None
    options = dict(options, rounds=rounds)
    t0 = time.time()
    try:
        expected_forms = None
        if encoding is not None:
            # Address sites are matched on a baseline WITHOUT the transforms that rewrite the
            # constant broadcasts the site matcher keys on (vector-constants turns the stride
            # and `2` broadcasts into VALU ops, and then no site matches). Those transforms add
            # vregs but keep existing ids, so the forms keyed by the baseline's ids carry over.
            base_opts = dict(options, transform=[t for t in (options.get("transform") or [])
                                                  if t not in SITE_REWRITING])
            base_path = out / f"{tag}.baseline.ssa.json"
            build_kernel_with_args(emission_plan=emission, output_json=str(base_path), verbose=False, **base_opts)
            baseline = json.loads(base_path.read_text())
            sites = sorted(match_sites(baseline), key=lambda s: s["region"]["group"])
            if sites:
                enc = (encoding * len(sites))[:len(sites)] if len(encoding) < len(sites) else encoding
                options.update(materialise({str(s["address"]): f for s, f in zip(sites, enc)}, baseline))
                expected_forms = sum(f != "a" for f in enc[:len(sites)])
            base_path.unlink()
        ssa = out / f"{tag}.ssa.json"
        instrs, stats = build_kernel_with_args(emission_plan=emission, output_json=str(ssa), verbose=False, **options)
    except (scheduler_rs.ScratchBudgetExceeded, ValueError, RuntimeError) as err:
        return {"error": f"build: {err}"}
    kernel = out / f"{tag}.kernel.json"
    save_kernel_to_json(instrs, str(kernel), 10, 256, rounds, 123)
    row = {"peak_scratch": stats.get("peak_live"), "lanes": lanes(instrs),
           "transform_sites": dict(stats.get("transform_sites") or {}), "build_s": round(time.time() - t0, 1)}
    if expected_forms is not None and row["transform_sites"].get("address-forms", 0) != expected_forms:
        # A plan-keyed choice that silently applied to fewer sites: not a measurement.
        row["invalid"] = (f"address-forms applied {row['transform_sites'].get('address-forms', 0)} "
                          f"of {expected_forms} sites")
    try:
        measured = simulate_samples({"instrs": instrs, "forest_height": 10, "batch_size": 256,
                                     "rounds": rounds, "values_only": True})
        row["cycles"] = measured["cycles"]
        row["passed"] = True
    except (AssertionError, IndexError, ValueError) as err:
        row.update(cycles=len(instrs), passed=False, error=f"validation: {err!r}")
    proof = subprocess.run([sys.executable, "-m", "verification.kernel_dataflow", "--kernel", str(kernel),
                            "--scheduler", str(ssa)], cwd=ROOT, capture_output=True, text=True)
    row["proved"] = "PROVED" in proof.stdout
    if not row["proved"]:
        row.setdefault("error", "dataflow: " + (proof.stdout + proof.stderr).strip()[-300:])
    row["idle_lanes"] = 60 * row["cycles"] - row["lanes"]
    row["instrs"] = instrs
    row["kernel"], row["scheduler_json"] = str(kernel), str(ssa)  # kept: results must stay analysable
    row["options"] = {k: v for k, v in options.items() if k != "address_forms"}
    return row


def run_arm(name, plan, options, rounds, out, encoding, points) -> dict:
    rows = {}
    for label, over in points:
        tag = f"{name}.{label.replace('/', '.')}"
        rows[label] = build_one(plan, {**options, **over}, rounds, out, tag, encoding)
        r = rows[label]
        status = ("INVALID " + r["invalid"]) if r.get("invalid") else (
            "ok" if r.get("proved") and r.get("passed") else "FAIL " + r.get("error", ""))
        print(f"  {name:8} {label:28} cycles {r.get('cycles', '-'):>5} lanes {r.get('lanes', '-'):>6} "
              f"idle {r.get('idle_lanes', '-'):>5} peak {r.get('peak_scratch', '-'):>5} {status}", flush=True)
    return rows


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--plan", type=Path, default=PLAN)
    ap.add_argument("--rounds", type=int, default=16)
    ap.add_argument("--variant-transform", nargs="*", default=[],
                    help="rules prepended to the plan's transform list in the VARIANT")
    ap.add_argument("--variant-append", nargs="*", default=[],
                    help="rules appended to the plan's transform list in the VARIANT")
    ap.add_argument("--variant-set", nargs="*", default=[], help="KEY=JSON option overrides for the VARIANT")
    ap.add_argument("--control-only", action="store_true")
    ap.add_argument("--address-encoding", default="aa" + "b" * 30,
                    help="address forms per site (plans with address sites); '' = none")
    ap.add_argument("--only", nargs="*", help="restrict to these neighbourhood labels")
    ap.add_argument("--justified-only", action="store_true",
                    help="only the justify-10 points (unjustified ones are 30-50 cycles worse on the 895 plan)")
    ap.add_argument("--out", type=Path,
                    help="kernel directory (default artifacts/neighbourhood/<json stem>; runs sharing a "
                         "directory overwrite each other's kernels)")
    ap.add_argument("--json", type=Path)
    args = ap.parse_args()

    if args.out is None:
        args.out = ROOT / "artifacts" / "neighbourhood" / (args.json.stem if args.json
                                                          else time.strftime("run-%Y%m%d-%H%M%S"))
    args.out.mkdir(parents=True, exist_ok=True)
    plan = json.loads(args.plan.read_text())
    control = dict(plan["build_options"])
    if args.address_encoding:
        # The 895 witness's materialisation (address forms by site order) is a graded build.
        control["execution_contract"] = "graded"
    variant = dict(control)
    if args.variant_transform or args.variant_append:
        variant["transform"] = (list(args.variant_transform) + list(control.get("transform") or [])
                                + list(args.variant_append))
    for item in args.variant_set:
        k, v = item.split("=", 1)
        variant[k] = json.loads(v)
    points = neighbourhood(control, args.justified_only)
    if args.only:
        points = [p for p in points if p[0] in args.only]
    encoding = args.address_encoding or None

    arms = {"control": run_arm("control", plan, control, args.rounds, args.out, encoding, points)}
    if not args.control_only:
        arms["variant"] = run_arm("variant", plan, variant, args.rounds, args.out, encoding, points)
        for label in arms["variant"]:
            c, v = arms["control"][label], arms["variant"][label]
            if "instrs" in c and "instrs" in v:
                v["first_divergence"] = first_divergence(c["instrs"], v["instrs"])

    summary = {}
    for name, rows in arms.items():
        good = {k: r for k, r in rows.items() if r.get("proved") and r.get("passed") and not r.get("invalid")}
        cyc = [r["cycles"] for r in good.values()]
        summary[name] = {"cycles": {k: r.get("cycles") for k, r in rows.items()},
                         "min": min(cyc) if cyc else None,
                         "failed": sorted(k for k in rows if k not in good)}
        print(f"{name}: min {summary[name]['min']}  list {sorted(cyc)}  failed {summary[name]['failed']}")
    if "variant" in arms:
        divs = {k: r.get("first_divergence") for k, r in arms["variant"].items()}
        print("first divergence (variant vs control, same setting):", divs)
        c, v = summary["control"]["min"], summary["variant"]["min"]
        if c is not None and v is not None:
            print("verdict:", "PAYS" if v < c else ("equal mins (bank lanes / idle / peak)" if v == c else "LOSES"))
    if args.json:
        for rows in arms.values():
            for r in rows.values():
                r.pop("instrs", None)
        sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
        args.json.write_text(json.dumps({"argv": sys.argv, "git_sha": sha, "plan": str(args.plan), "rounds": args.rounds,
                                         "variant_transform": args.variant_transform,
                                         "variant_append": args.variant_append,
                                         "variant_set": args.variant_set, "arms": arms,
                                         "summary": summary}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
