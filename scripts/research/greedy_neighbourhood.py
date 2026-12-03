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


# Plan-keyed transform sites: a variant whose count differs from the control's at the same
# setting did not build what it claims (e.g. vector-constants once hid every address site).
PLAN_KEYED = ("address-forms", "packet-grandchild-bank", "pure-cse", "packet-address-reuse",
              "affine-packet-address", "two-bit-path")


def check_site_count(matched: int, encoding: str, expected_sites: int | None = None) -> None:
    """Raise unless `matched` address sites is what the encoding asks for. Never build
    silently with fewer (or other) forms than requested: a transform that renumbers or
    rewrites the address cone can hide some or all sites. An all-'a' encoding asks for nothing."""
    want = expected_sites if expected_sites is not None else len(encoding)
    if set(encoding) != {"a"} and matched != want:
        raise ValueError(f"address forms {encoding!r}: {matched} three-bit address sites matched, {want} expected")


def resolve_address_encoding(emission, options, base_path, encoding, expected_sites=None):
    """Turn a recorded address encoding into the compiler's stable site map."""
    from kernel_build_args import build_kernel_with_args
    from scripts.address_forms_producer import match_sites, materialise

    build_kernel_with_args(emission_plan=emission, output_json=str(base_path), verbose=False, **options)
    baseline = json.loads(base_path.read_text())
    sites = sorted(match_sites(baseline), key=lambda s: s["region"]["group"])
    check_site_count(len(sites), encoding, expected_sites)
    enc = (encoding * len(sites))[:len(sites)] if len(encoding) < len(sites) else encoding
    forms = materialise({str(s["address"]): f for s, f in zip(sites, enc)}, baseline) if sites else {}
    base_path.unlink()
    return forms, sum(f != "a" for f in enc[:len(sites)])


def build_one(plan: dict, options: dict, rounds: int, out: Path, tag: str, encoding: str | None,
              expected_sites: int | None = None) -> dict:
    """Build one setting. With an address `encoding`, the number of matched address sites must
    equal `expected_sites` (default: len(encoding)); a partial match is an error, never a
    silent truncation. Pass `expected_sites` explicitly to accept a different count."""
    import scheduler_rs
    from generate_ssa_kernel import save_kernel_to_json
    from kernel_build_args import build_kernel_with_args
    from solver.count_bounds.replay import simulate_samples
    from solver.emission_plan import expand_plan

    batch = options.get("batch_size", 8 * plan.get("groups", 32))
    height = options.get("forest_height", plan.get("forest_height", 10))
    emission = expand_plan(plan, rounds, batch // 8, height)
    options = dict(options, rounds=rounds, batch_size=batch, forest_height=height)
    t0 = time.time()
    requested_forms = None
    try:
        if encoding is not None:
            forms, requested_forms = resolve_address_encoding(
                emission, options, out / f"{tag}.baseline.ssa.json", encoding, expected_sites
            )
            options.update(forms)
        ssa = out / f"{tag}.ssa.json"
        instrs, stats = build_kernel_with_args(emission_plan=emission, output_json=str(ssa), verbose=False, **options)
    except (scheduler_rs.ScratchBudgetExceeded, ValueError, RuntimeError) as err:
        return {"error": f"build: {err}"}
    kernel = out / f"{tag}.kernel.json"
    save_kernel_to_json(instrs, str(kernel), height, batch, rounds, 123)
    row = {"peak_scratch": stats.get("peak_live"), "lanes": lanes(instrs),
           "transform_sites": dict(stats.get("transform_sites") or {}), "build_s": round(time.time() - t0, 1)}
    applied = row["transform_sites"].get("address-forms", 0)
    if requested_forms and applied != requested_forms:
        row["invalid"] = f"address-forms applied {applied} of {requested_forms} requested"
    try:
        measured = simulate_samples({"instrs": instrs, "forest_height": height, "batch_size": batch,
                                     "rounds": rounds, "values_only": options.get("values_only", True)})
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


def mark_invalid(control: dict, variant: dict, allowed: set[str] = frozenset()) -> None:
    """Mark VARIANT rows INVALID where a plan-keyed site count differs from the CONTROL's at
    the same setting (keys in `allowed` may differ, e.g. pack-xor when overlap sites replace
    its consumers, or the counts of rules the variant itself adds)."""
    for label, v in variant.items():
        c = control.get(label)
        if not c or "transform_sites" not in c or "transform_sites" not in v or v.get("invalid"):
            continue
        diff = {k: (c["transform_sites"].get(k, 0), v["transform_sites"].get(k, 0)) for k in PLAN_KEYED
                if k not in allowed and c["transform_sites"].get(k, 0) != v["transform_sites"].get(k, 0)}
        if diff:
            v["invalid"] = "plan-keyed sites differ from control: " + ", ".join(
                f"{k} {a} -> {b}" for k, (a, b) in sorted(diff.items()))


def valid(r: dict) -> bool:
    return bool(r.get("proved") and r.get("passed") and not r.get("invalid"))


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
    ap.add_argument("--allow-site-change", nargs="*", default=[], metavar="KEY",
                    help=f"plan-keyed site counts the VARIANT may change (checked: {', '.join(PLAN_KEYED)})")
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
        mark_invalid(arms["control"], arms["variant"], set(args.allow_site_change))
        for label, r in arms["variant"].items():
            if r.get("invalid"):
                print(f"  variant  {label:28} INVALID {r['invalid']}", flush=True)
        for label in arms["variant"]:
            c, v = arms["control"][label], arms["variant"][label]
            if "instrs" in c and "instrs" in v:
                v["first_divergence"] = first_divergence(c["instrs"], v["instrs"])

    summary = {}
    for name, rows in arms.items():
        good = {k: r for k, r in rows.items() if valid(r)}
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
