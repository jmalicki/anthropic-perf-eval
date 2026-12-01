"""Build the graded 895 plan with demanded packet selects (NW-A overlap form) at chosen sites.

One session gives a dose-response curve. The variants are:

- ``control``: the graded 895 plan as archived (expected 895 cycles, peak scratch 1,533);
- ``child-first``: the same plan with ``packet_layout: child-first`` and no sites. The overlap
  form requires this record order, and it alone measured 896 in child-first-half-select.md;
- ``least-contended-N``: child-first plus N demanded packet selects ``[round, group, 2]`` in order
  of least FLOW contention around the site in the control's calendar (on the 895 these are R15
  groups 23-31, i.e. the drain);
- ``r4-N``: the N least contended R4 sites only;
- ``budget-34``: the joint-budget count at 880 cycles with no other change
  (choose_child_select_sites.py), R4 first and then R15;
- ``route6-N``: the packed control plus the bit-addressed memory route at R6 for the last N groups
  (``child_arm_banks`` rows ``[6, group, 4]``; the pack_xor route lowering on this branch). This is
  the FLOW-free form; the loaded rung puts it ahead of native-today at the kernel's FLOW share.

Only rounds 4 and 15 are eligible: the compiler accepts a demanded select only at a two-level
child-first packet (config.rs), and the 895 plan's R5-R7 packets have three levels.

Each variant rematerialises the archived address forms on its own graph (``aa`` + 30 x ``b`` by
group, as scripts/verify_address_execution_contracts.py does). It then records:
- cycles on both simulator layouts;
- strict upstream (`check_upstream.sh --strict`);
- PROVED (`verification.kernel_dataflow`);
- temporal SSA equivalence against the control (`verification.ssa_equivalence --values-only
  --temporal-memory`);
- issue counts and peak scratch;
- the first bundle at which the calendar diverges from the control's (``first_divergence``).

Every variant should be frame-preserving: the route writes only leased index/value words. When
scripts/memory_contract_report.py (#262) is present, each kernel is checked with
``--contract frame-preserving --enforce`` (``frame_preserving`` in the results).

W3's lesson applies: a local change perturbs the greedy from its first touched cycle, so treat
+-1 cycle as noise and read the curve, not one point.

Needs the release extension of this checkout (a build slot). Writes into ``--out``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PLAN = ROOT / "docs/studies/stage1-graded-address-895-plan.json"
ELIGIBLE_ROUNDS = (4, 15)


def flow_contention(kernel_path: Path, ssa_path: Path, rounds=ELIGIBLE_ROUNDS, window=8):
    """Per (round, group) site: FLOW slots busy within +-window bundles of its child select."""
    from scripts.research.child_select_consumer import Trace

    trace = Trace(kernel_path)
    busy = [1 if bundle.get("flow") else 0 for bundle in trace.program]
    out = {}
    for rnd in rounds:
        for group in range(32):
            slots = trace.slice_instances(rnd, group)
            selects = [cyc for eng, cyc, _ in slots if eng == "flow"]
            if not selects:
                continue
            c = max(selects)
            out[(rnd, group)] = sum(busy[max(0, c - window) : c + window + 1])
    return out


def build(out: Path, label: str, plan: dict, options: dict):
    from generate_ssa_kernel import save_kernel_to_json
    from kernel_build_args import build_kernel_with_args
    from scripts.address_forms_producer import match_sites, materialise
    from scripts.study_bank_pointer import simulator_check
    from solver.emission_plan import expand_plan

    emission = expand_plan(plan, 16, 32, 10)
    options = {k: v for k, v in options.items() if k != "address_forms"}
    baseline_path = out / f"{label}.baseline.ssa.json"
    build_kernel_with_args(emission_plan=emission, output_json=str(baseline_path), verbose=False, **options)
    baseline = json.loads(baseline_path.read_text())
    sites = sorted(match_sites(baseline), key=lambda site: site["region"]["group"])
    encoding = {str(site["address"]): form for site, form in zip(sites, "aa" + "b" * 30, strict=True)}
    options.update(materialise(encoding, baseline))
    ssa_path = out / f"{label}.ssa.json"
    instrs, stats = build_kernel_with_args(emission_plan=emission, output_json=str(ssa_path), verbose=False, **options)
    kernel_path = out / f"{label}.kernel.json"
    save_kernel_to_json(instrs, str(kernel_path), 10, 256, 16, 123)
    measured = simulator_check(instrs)
    strict = subprocess.run(
        ["sh", "scripts/check_upstream.sh", "--strict", "--kernel", str(kernel_path)],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    proof = subprocess.run(
        [
            sys.executable,
            "-m",
            "verification.kernel_dataflow",
            "--kernel",
            str(kernel_path),
            "--scheduler",
            str(ssa_path),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    counts = Counter(engine for bundle in instrs for engine, slots in bundle.items() for _ in slots)
    contract = memory_contract(kernel_path)
    return {
        "label": label,
        "cycles": measured["cycles"],
        "samples": measured["samples"],
        "peak_scratch": stats["peak_live"],
        "issues": dict(counts),
        "lanes": counts["alu"] + 8 * counts["valu"],
        "strict": strict.returncode == 0,
        "proved": "PROVED" in proof.stdout,
        "frame_preserving": contract,
        "kernel": str(kernel_path),
        "ssa": str(ssa_path),
        "sha256": hashlib.sha256(kernel_path.read_bytes()).hexdigest(),
        "demanded_selects": sum(
            op["opcode"] == "demanded_packet_select" for op in json.loads(ssa_path.read_text())["ssa_ops"]
        ),
    }


def memory_contract(kernel_path: Path):
    """Whether the kernel keeps the frame-preserving contract (header and tree intact), on both
    layouts, via scripts/memory_contract_report.py (PR #262). None if that tool is absent."""
    if not (ROOT / "scripts" / "memory_contract_report.py").exists():
        return None
    run = subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.memory_contract_report",
            "--kernel",
            str(kernel_path),
            "--contract",
            "frame-preserving",
            "--enforce",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    return run.returncode == 0


def first_divergence(a: Path, b: Path):
    x = json.loads(a.read_text())["instrs"]
    y = json.loads(b.read_text())["instrs"]
    for i, (p, q) in enumerate(zip(x, y)):
        if p != q:
            return i
    return None if len(x) == len(y) else min(len(x), len(y))


def equivalent(control_ssa: str, variant_ssa: str):
    run = subprocess.run(
        [
            sys.executable,
            "-m",
            "verification.ssa_equivalence",
            control_ssa,
            variant_ssa,
            "--values-only",
            "--temporal-memory",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    return run.returncode == 0, (run.stdout.strip().splitlines() or [""])[-1]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--doses", type=int, nargs="+", default=[8, 16])
    parser.add_argument(
        "--route-doses",
        type=int,
        nargs="*",
        default=[8, 16, 32],
        help="bit-addressed route at R6 for the last N groups (needs the pack_xor route "
        "lowering, child_arm_banks mask 4)",
    )
    parser.add_argument(
        "--budget-sites",
        type=int,
        default=34,
        help="the joint-budget variant: R4 first, then R15, least contended first in each",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="print the variants' site lists from an existing control build in --out"
    )
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    plan = json.loads(PLAN.read_text())
    base = dict(plan["build_options"])
    results = []
    if not args.dry_run:
        results.append(build(out, "control", plan, base))
    contention = flow_contention(out / "control.kernel.json", out / "control.ssa.json")
    order = sorted(contention, key=lambda site: (contention[site], site))
    r4 = [site for site in order if site[0] == 4]
    budget = r4 + [site for site in order if site[0] == 15]
    # least contended overall lands in the R15 drain, where one more operation of latency is
    # most likely to cost a cycle; R4-only doses separate that from the FLOW effect
    variants = (
        [("child-first", [])]
        + [(f"least-contended-{n}", order[:n]) for n in args.doses]
        + [(f"r4-{n}", r4[:n]) for n in args.doses]
        + [(f"budget-{args.budget_sites}", budget[: args.budget_sites])]
    )
    if args.dry_run:
        print(json.dumps({label: [[r, g, 2] for r, g in sites] for label, sites in variants}, indent=1))
        return
    plans = [
        (label, sites, dict(base, packet_layout="child-first", packet_strided_selects=[[r, g, 2] for r, g in sites]))
        for label, sites in variants
    ]
    # the route keeps the packed layout: it rewrites the pack-XOR site itself (any of R4, R6, R15)
    plans += [
        (
            f"route6-{n}",
            [(6, g) for g in range(32 - n, 32)],
            dict(base, child_arm_banks=[[6, g, 4] for g in range(32 - n, 32)]),
        )
        for n in args.route_doses
    ]
    for label, sites, options in plans:
        try:
            row = build(out, label, plan, options)
        except Exception as exc:  # report a refused variant rather than lose the curve
            results.append({"label": label, "sites": sites, "error": f"{type(exc).__name__}: {exc}"})
            continue
        row["sites"] = [[r, g] for r, g in sites]
        row["flow_contention"] = [contention.get(s) for s in sites]
        row["first_divergence"] = first_divergence(out / "control.kernel.json", Path(row["kernel"]))
        row["ssa_equivalent"], row["ssa_equivalence"] = equivalent(results[0]["ssa"], row["ssa"])
        results.append(row)
        print(
            json.dumps(
                {
                    k: row.get(k)
                    for k in (
                        "label",
                        "cycles",
                        "lanes",
                        "issues",
                        "strict",
                        "proved",
                        "ssa_equivalent",
                        "first_divergence",
                        "demanded_selects",
                        "error",
                    )
                }
            ),
            flush=True,
        )
    (out / "results.json").write_text(json.dumps(results, indent=1, default=str))
    print(json.dumps(results, indent=1, default=str))


if __name__ == "__main__":
    main()
