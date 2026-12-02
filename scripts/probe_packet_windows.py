"""Bounded stage-one experiment on two packet-consumer windows of the 950 plan.

Run 'parents', 'propose', then 'measure' in separate processes. The proposal
process uses Python CP-SAT, while kernel builds use the native extension.
"""

import argparse
import hashlib
import json
from pathlib import Path

from solver.emission_plan import expand_plan, plan_document

SEED = Path("docs/studies/stage1-cse-950-plan.json")
WINDOWS = (6, 15)


def parents():
    """Perturb one structural feature at a time, plus one paired access change."""
    seed = json.loads(SEED.read_text())
    rows = expand_plan(seed, 16, 32, 10)
    candidates = [
        ("incumbent", {}),
        ("all-cse", {}),
        ("deep-28", {"packet_groups": 28}),
        ("late-28", {"shallow_packet_groups": [2, 28]}),
        ("late-28-cached-tail", {"shallow_packet_groups": [2, 28]}),
        ("third-8", {"packet_levels": 3, "packet_third_level_groups": 8}),
        ("third-32", {"packet_levels": 3, "packet_third_level_groups": 32}),
        ("early-address", {"index_early_terms": "first-gather"}),
        ("ordinary-index", {"index_form": "zero-based", "index_early_terms": "none"}),
    ]
    configs = {}
    for name, changes in candidates:
        access = [r.copy() for r in rows]
        if name == "late-28-cached-tail":
            for r in (14, 15):
                access[r][28:] = ["bits-flow"] * 4
        options = seed["build_options"] | changes
        if name != "incumbent":
            options["pure_cse_classes"] = options["pure_cse_signature"] = None
        configs[name] = access, options
    return configs


def build(access, opts, out, name):
    import scheduler_rs
    from generate_ssa_kernel import scored_cycle_counts, validate_kernel
    from kernel_build_args import build_kernel_with_args

    try:
        instrs, stats = build_kernel_with_args(
            emission_plan=access, verbose=False, output_json=str(out / "last.ssa.json"), **opts
        )
    except (ValueError, scheduler_rs.ScratchBudgetExceeded) as error:
        return {"refused": str(error)}
    if stats["budget_exceeded"]:
        return {"refused": "scratch budget exceeded"}
    if not validate_kernel(instrs, 10, 256, 16, 123, values_only=True):
        raise ValueError(f"incorrect kernel: {name}")
    accounted = scored_cycle_counts(instrs, stats, values_only=True)
    stream = json.dumps(instrs, separators=(",", ":"), sort_keys=True)
    counts = {e: sum(len(b.get(e, ())) for b in instrs) for e in ("alu", "valu", "flow", "load", "store")}
    return {
        "cycles": accounted["cycles"],
        "scheduled_cycles": accounted["scheduled_cycles"],
        "cycle_format": accounted["cycle_format"],
        "peak": stats["peak_live"],
        "slots": counts,
        "digest": hashlib.sha256(stream.encode()).hexdigest(),
    }


def calibrate(out):
    from scripts.attribute_kernel_gap import packet_copy_consumers

    result = {}
    for name, (rows, options) in parents().items():
        row = build(rows, options, out, name)
        if "cycles" in row:
            sched = json.loads((out / "last.ssa.json").read_text())
            pairs = packet_copy_consumers(sched)["paired_selects_by_consumer_round"]
            row["group_counts"] = [pairs.get(r, 0) for r in WINDOWS]
        result[name] = row
        print(name, row, flush=True)
    (out / "parents.json").write_text(json.dumps(result, indent=2))


def propose(out):
    from ortools.sat.python import cp_model

    data = json.loads((out / "parents.json").read_text())
    eligible = [(name, row) for name, row in data.items() if "cycles" in row]
    plans = []

    # Calibrate onset and allow single-window and balanced choices across the two
    # strongest parent shapes. The global search can select every eligible parent.
    def solve(only=None, scope="both", low=1, high=64):
        model = cp_model.CpModel()
        shape = model.NewIntVar(0, len(eligible) - 1, "parent")
        a = model.NewIntVar(0, 32, "round_6_groups")
        b = model.NewIntVar(0, 32, "round_15_groups")
        bound = model.NewIntVar(0, 2500, "estimated_issue_cycles")
        for idx, (name, row) in enumerate(eligible):
            here = model.NewBoolVar(name)
            model.Add(shape == idx).OnlyEnforceIf(here)
            model.Add(shape != idx).OnlyEnforceIf(here.Not())
            slots = row["slots"]
            m, n = row["group_counts"]
            model.Add(a <= m).OnlyEnforceIf(here)
            model.Add(b <= n).OnlyEnforceIf(here)
            count = a + b
            # A direct scalar select per lane replaces 16 scalar copies and one
            # vector select at each site. Re-encoding elsewhere is left to greedy.
            for cap, demand in (
                (60, 8 * slots["valu"] + slots["alu"] - 16 * count),
                (1, slots["flow"] + 7 * count),
                (2, slots["load"]),
                (2, slots["store"]),
            ):
                model.Add(cap * bound >= demand).OnlyEnforceIf(here)
        if only is not None:
            model.Add(shape == only)
        if scope == "early":
            model.Add(b == 0)
        if scope == "late":
            model.Add(a == 0)
        if scope == "balanced":
            model.Add(a == b)
        model.Add(a + b >= low)
        model.Add(a + b <= high)
        if plans:
            model.AddForbiddenAssignments([shape, a, b], [(p["idx"], *p["counts"]) for p in plans])
        model.Minimize(1000000 * bound + 1000 * (a + b) + 40 * shape + a)
        solver = cp_model.CpSolver()
        solver.parameters.num_workers = 1
        status = solver.Solve(model)
        if status == cp_model.INFEASIBLE:
            return
        if status != cp_model.OPTIMAL:
            raise RuntimeError(solver.StatusName(status))
        idx = solver.Value(shape)
        plans.append(
            {
                "idx": idx,
                "parent": eligible[idx][0],
                "counts": [solver.Value(a), solver.Value(b)],
                "estimate": solver.Value(bound),
                "scope": scope,
            }
        )

    # Resolve score ties in discovery order. Require the unchanged incumbent in the shortlist.
    ranked = sorted(range(len(eligible)), key=lambda i: eligible[i][1]["cycles"])

    def representative(predicate):
        return next(i for i in ranked if predicate(eligible[i][0]))

    shapes = [
        0,
        representative(lambda name: name.startswith("deep-")),
        representative(lambda name: name.startswith("third-")),
    ]
    for idx in shapes:
        for scope in ("early", "late", "balanced"):
            solve(idx, scope, 1, 4)
            solve(idx, scope, 8, 16)
            solve(idx, scope)
    for _ in range(6):
        solve()
    (out / "proposals.json").write_text(json.dumps(plans, indent=2))


def measure(out):
    from scripts.attribute_kernel_gap import packet_copy_consumers
    from generate_ssa_kernel import save_kernel_to_json
    from kernel_build_args import build_kernel_with_args

    baseline = json.loads((out / "parents.json").read_text())
    configs = parents()
    catalogs = {}
    result = []
    best = baseline["incumbent"]["cycles"]
    for point in json.loads((out / "proposals.json").read_text()):
        name = point["parent"]
        access, original = configs[name]
        options = original | {"transform": [*original["transform"], "route-lanes-scratch-one"]}
        if name not in catalogs:
            control = build(access, options | {"route_lane_sites": []}, out, name)
            if control.get("digest") != baseline[name]["digest"]:
                raise ValueError(f"discovery differs from parent {name}: {control}")
            sched = json.loads((out / "last.ssa.json").read_text())
            catalog = sched["route_lane_report"]["candidates"]
            paired = set(packet_copy_consumers(sched, include_sites=True)["site_ids"])
            catalogs[name] = [
                sorted((g, i) for i, (op, rr, g) in enumerate(catalog) if rr == r and op in paired) for r in WINDOWS
            ]
            if [len(sites) for sites in catalogs[name]] != baseline[name]["group_counts"]:
                raise ValueError(f"catalog disagrees with the parent SSA for {name}")
        prefix = point["counts"]
        chosen = sorted(i for sites, n in zip(catalogs[name], prefix) for _, i in sites[:n])
        if len(chosen) != sum(prefix):
            raise ValueError("fewer legal sites than requested")
        options["route_lane_sites"] = chosen
        row = build(access, options, out, name)
        if "cycles" in row:
            sched = json.loads((out / "last.ssa.json").read_text())
            applied = sched["route_lane_report"]["selected_sites"]
            if sorted(applied) != chosen:
                raise ValueError(f"selected sites differ: {applied}, {chosen}")
        row.update(point, ordinals=chosen)
        result.append(row)
        print(name, prefix, row.get("cycles", row.get("refused")), flush=True)
        (out / "results.json").write_text(json.dumps(result, indent=2))
        if "cycles" in row and row["cycles"] < best:
            best = row["cycles"]
            doc = plan_document(access, 10, build_options=options)
            doc.update(
                {
                    k: options[k]
                    for k in (
                        "transform",
                        "route_lane_sites",
                        "packet_groups",
                        "packet_levels",
                        "packet_third_level_groups",
                        "packet_layout",
                        "raw_root_groups",
                        "shallow_packet_groups",
                        "pure_cse_classes",
                        "pure_cse_signature",
                    )
                }
            )
            (out / "winner-plan.json").write_text(json.dumps(doc, indent=2))
            instrs, _ = build_kernel_with_args(
                emission_plan=access, verbose=False, output_json=str(out / "winner.ssa.json"), **options
            )
            save_kernel_to_json(instrs, out / "winner.kernel.json", 10, 256, 16, 123)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("parents", "propose", "measure"))
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.mkdir(exist_ok=True, parents=True)
    {"parents": calibrate, "propose": propose, "measure": measure}[args.phase](args.output)


if __name__ == "__main__":
    main()
