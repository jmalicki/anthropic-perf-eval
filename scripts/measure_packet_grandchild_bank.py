"""Calibrate, propose, and measure packet coverage and grandchild bank lowering."""

import argparse
import hashlib
import json
from pathlib import Path

from solver.emission_plan import expand_plan, plan_document

SEED = Path("docs/studies/stage1-packet-935-plan.json")
RULE = "packet-grandchild-bank"
LIMIT = "packet_grandchild_bank_limit"
WIDTHS = (0, 4, 8, 16, 24, 32)
ENGINES = ("alu", "valu", "load", "store", "flow")


def write(path, result):
    path.write_text(json.dumps(result, indent=2) + "\n")


def measure(out, width, coverage, save=None):
    import scheduler_rs
    from generate_ssa_kernel import scored_cycle_counts, save_kernel_to_json, validate_kernel
    from kernel_build_args import build_kernel_with_args

    seed = json.loads(SEED.read_text())
    access = expand_plan(seed, 16, 32, 10)
    opts = seed["build_options"].copy()
    opts["transform"] = list(opts["transform"])
    if width:
        # Wider tables have a different graph, so the two-level signed CSE mask does not apply.
        opts.update(packet_levels=3, packet_third_level_groups=width, pure_cse_classes=None, pure_cse_signature=None)
    if coverage:
        opts["transform"].append(RULE)
        opts[LIMIT] = coverage
    row = {"width": width, "coverage": coverage}
    try:
        ops, stats = build_kernel_with_args(
            emission_plan=access,
            verbose=False,
            **opts,
            output_json=str(out / f"{save}.ssa.json") if save else None,
        )
    except scheduler_rs.ScratchBudgetExceeded as err:
        return {**row, "refused": str(err)}
    if stats["budget_exceeded"]:
        return {**row, "refused": "scratch budget exceeded"}
    if not validate_kernel(ops, 10, 256, 16, 123, values_only=True):
        raise ValueError(f"simulator validation failed for {row}")
    digest = hashlib.sha256(json.dumps(ops, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    accounted = scored_cycle_counts(ops, stats, values_only=True)
    row.update(
        cycles=accounted["cycles"],
        scheduled_cycles=accounted["scheduled_cycles"],
        cycle_format=accounted["cycle_format"],
        peak=stats["peak_live"],
        slots={e: sum(len(bundle.get(e, ())) for bundle in ops) for e in ENGINES},
        applied=dict(stats["transform_sites"]),
        digest=digest,
    )
    if save:
        save_kernel_to_json(ops, out / f"{save}.kernel.json", 10, 256, 16, 123)
        plan = plan_document(access, 10, build_options=opts)
        # plan_document records compiler options under build_options. The CLI
        # additionally consumes these explicit transform options during replay.
        for key in (
            "transform",
            "affine_packet_limit",
            "pack_xor_prefix",
            "pure_cse_classes",
            "pure_cse_signature",
            "packet_groups",
            "packet_levels",
            "packet_layout",
            "packet_third_level_groups",
            "raw_root_groups",
            "shallow_packet_groups",
            LIMIT,
        ):
            if key in opts:
                plan[key] = opts[key]
        write(out / f"{save}.plan.json", plan)
    return row


def calibrate(out):
    rows = []
    for width in WIDTHS:
        for coverage in sorted({0, 1, min(4, width), width} if width else {0}):
            row = measure(out, width, coverage)
            rows.append(row)
            print(row, flush=True)
            write(out / "calibration.json", rows)


def propose(out):
    from ortools.sat.python import cp_model

    # Use actual issued counts to compare an unmodified two-level graph, wider
    # scratch controls, and measured bank alternatives. Interpolate per-engine
    # demand from one rewired site to the full applied prefix for each layout.
    rows = json.loads((out / "calibration.json").read_text())
    cases = []
    for width in WIDTHS:
        by_count = {r["coverage"]: r for r in rows if r["width"] == width and "slots" in r}
        if 0 not in by_count:
            continue
        cases.append((width, 0, by_count[0]["slots"]))
        if 1 not in by_count or by_count[1]["applied"].get(RULE, 0) != 1:
            continue
        first = by_count[1]
        full = max(by_count.values(), key=lambda r: r["applied"].get(RULE, 0))
        cap = full["applied"].get(RULE, 0)
        for count in range(1, width + 1):
            if cap > 1:
                counts = {
                    e: round(first["slots"][e] + (count - 1) * (full["slots"][e] - first["slots"][e]) / (cap - 1))
                    for e in ENGINES
                }
            else:
                # Fallback when larger calibration builds overrun scratch. A
                # matched site removes four lane packs and adds 4x8 stores
                # and one reload. Carry the first-site arithmetic setup charge.
                delta = {"alu": -32, "valu": 0, "load": 1, "store": 32, "flow": 0}
                counts = {e: first["slots"][e] + (count - 1) * delta[e] for e in ENGINES}
            cases.append((width, count, counts))

    def capacity(slots):
        pooled = (8 * slots["valu"] + slots["alu"] + 59) // 60
        return max(pooled, (slots["load"] + 1) // 2, (slots["store"] + 1) // 2, slots["flow"])

    candidates = [(width, coverage, capacity(slots)) for width, coverage, slots in cases]
    proposals = []

    def choose(only_width=None, active=False):
        model = cp_model.CpModel()
        width = model.NewIntVar(0, max(WIDTHS), "wider packet groups")
        coverage = model.NewIntVar(0, max(WIDTHS), "bank rewrites")
        floor = model.NewIntVar(0, 3000, "pooled engine estimate")
        model.AddAllowedAssignments((width, coverage, floor), candidates)
        if proposals:
            model.AddForbiddenAssignments((width, coverage, floor), proposals)
        if only_width is not None:
            model.Add(width == only_width)
        if active:
            model.Add(coverage > 0)
        model.Minimize(10000 * floor - 100 * coverage + width)
        solver = cp_model.CpSolver()
        solver.parameters.num_workers = 1
        status = solver.Solve(model)
        if status == cp_model.OPTIMAL:
            proposals.append(tuple(solver.Value(v) for v in (width, coverage, floor)))
        elif status != cp_model.INFEASIBLE:
            raise RuntimeError(solver.StatusName(status))

    for width in WIDTHS:
        if width:
            choose(width, active=True)
    for _ in range(12):
        choose()
    write(out / "proposals.json", [{"width": w, "coverage": c, "estimate": cost} for w, c, cost in proposals])


def trial(out):
    rows = json.loads((out / "calibration.json").read_text())
    for proposal in json.loads((out / "proposals.json").read_text()):
        measured = next((r for r in rows if all(r[k] == proposal[k] for k in ("width", "coverage"))), None)
        if measured is None:
            measured = measure(out, proposal["width"], proposal["coverage"])
        rows.append(proposal | measured)
        print(rows[-1], flush=True)
        write(out / "trials.json", rows)
    active = [r for r in rows if r.get("applied", {}).get(RULE, 0)]
    if not active:
        raise ValueError("no measured proposal applied the packet bank rule within scratch budget")
    best = min(active, key=lambda r: (r["cycles"], r["peak"], -r["applied"][RULE]))
    replay = measure(out, best["width"], best["coverage"], save="active")
    if replay.get("digest") != best["digest"]:
        raise ValueError("best active trial did not replay")
    for width, name in ((best["width"], "matched"), (0, "incumbent")):
        control = measure(out, width, 0, save=name)
        expected = next(row for row in rows if row["width"] == width and row["coverage"] == 0)
        if control.get("digest") != expected["digest"]:
            raise ValueError(f"{name} control did not replay")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("calibrate", "propose", "trial"))
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    args.out.mkdir(exist_ok=True, parents=True)
    {"calibrate": calibrate, "propose": propose, "trial": trial}[args.phase](args.out)
