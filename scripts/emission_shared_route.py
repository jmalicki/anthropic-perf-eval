"""Run a bounded stage-1 ablation of shared versus rematerialized lane addresses."""

import argparse
import hashlib
import json
import multiprocessing
import os
from pathlib import Path

RULE = "shared-route"
ENGINES = ("alu", "valu", "load", "store", "flow")


def propose(catalog, seen):
    from ortools.sat.python import cp_model

    model = cp_model.CpModel()
    # A negative family means leave the seed unchanged.
    family = model.NewIntVar(-1, max((row[0] for row in catalog), default=-1), "family")
    mask = model.NewIntVar(0, 7, "payload_mask")
    shared = model.NewBoolVar("share_addresses")
    rank = model.NewIntVar(0, len(catalog) - 1, "coverage_order")
    model.AddAllowedAssignments([family, mask, shared, rank], [(*point, i) for i, point in enumerate(catalog)])
    if seen:
        model.AddForbiddenAssignments([family, mask, shared], seen)
    model.Minimize(rank)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    status = solver.Solve(model)
    if status == cp_model.INFEASIBLE:
        return None
    if status != cp_model.OPTIMAL:
        raise RuntimeError(f"shared-route solver status {solver.StatusName(status)}")
    return tuple(solver.Value(v) for v in (family, mask, shared))


def enumerate_catalog(discovery, limit):
    ranked = []
    for family, issue in enumerate(discovery["shared_route_issue"]):
        if len(issue) != 3 or any(cycle is None or cycle < 0 for cycle in issue):
            continue
        placements = discovery["shared_route_candidates"][family][1]
        masks = {placement[0] for placement in placements}
        eligible_pairs = [
            (left, right) for left, right in ((0, 1), (0, 2), (1, 2)) if ((1 << left) | (1 << right)) in masks
        ]
        left, right = min(eligible_pairs, key=lambda p: (abs(issue[p[0]] - issue[p[1]]), p))
        span = max(issue) - min(issue)
        pair_mask = (1 << left) | (1 << right)
        ranked.append((abs(issue[left] - issue[right]), span, family, (pair_mask, 7) if 7 in masks else (pair_mask,)))
    return [(-1, 0, 0)] + [
        (family, mask, shared) for _, _, family, masks in sorted(ranked)[:limit] for mask in masks for shared in (0, 1)
    ]


def measure(plan, point=None, *, discover=False, output=None):
    import scheduler_rs

    from generate_ssa_kernel import scored_cycle_counts, validate_kernel
    from kernel_build_args import build_kernel_with_args

    options = dict(plan["build_options"])
    batch_size = plan["groups"] * 8
    shape = {"forest_height": plan["forest_height"], "batch_size": batch_size, "rounds": plan["rounds"]}
    if discover or (point is not None and point[0] >= 0):
        options["transform"] = [*options["transform"], RULE]
        if not discover:
            options["shared_route"] = point
    try:
        instrs, stats = build_kernel_with_args(
            emission_plan=plan,
            output_json=os.devnull if output is None else f"{output}.ssa.json",
            use_git_sha=False,
            verbose=False,
            **(options | shape),
        )
    except scheduler_rs.ScratchBudgetExceeded as exc:
        return {"point": point, "scratch_exceeded": True, "detail": str(exc)}
    if stats["budget_exceeded"]:
        return {"point": point, "scratch_exceeded": True, "peak_live": stats["peak_live"]}
    if not validate_kernel(instrs, **shape, seed=123, values_only=options["values_only"]):
        raise ValueError(f"shared route {point} failed simulator validation")
    accounted = scored_cycle_counts(instrs, stats, **shape, values_only=options["values_only"])
    if output is not None:
        from generate_ssa_kernel import save_kernel_to_json

        save_kernel_to_json(instrs, f"{output}.kernel.json", **shape, seed=123, values_only=options["values_only"])
    return {
        "point": point,
        "cycles": accounted["cycles"],
        "simulator_cycles": accounted["cycles"],
        "score_kind": accounted.get("score_kind"),
        "samples": accounted.get("samples"),
        "static_nonempty_bundles": accounted.get("static_nonempty_bundles"),
        "scheduled_cycles": accounted["scheduled_cycles"],
        "cycle_format": accounted["cycle_format"],
        "peak_live": stats["peak_live"],
        "slot_counts": {e: sum(len(bundle.get(e, ())) for bundle in instrs) for e in ENGINES},
        "instruction_sha256": hashlib.sha256(json.dumps(instrs, sort_keys=True).encode()).hexdigest(),
        "transform_sites": stats["transform_sites"],
        "address_fma_cycles": stats.get("shared_route_address_fma_cycles", []),
        **(
            {
                k: stats[k]
                for k in (
                    "shared_route_families",
                    "shared_route_candidates",
                    "shared_route_issue",
                    "shared_route_blocked",
                )
            }
            if discover
            else {}
        ),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--seed-plan", type=Path)
    parser.add_argument("--out", type=Path, required=True, help="path for trace JSON and replay artifacts")
    parser.add_argument("--families", type=int, choices=range(1, 5), default=4)
    parser.add_argument("--keep-trials", type=Path, help="directory for every trial's SSA and machine code")
    mode.add_argument("--replay", metavar="PLAN", type=Path, help="measure a saved winner or trial directly")
    args = parser.parse_args(argv)
    plan = json.loads((args.replay or args.seed_plan).read_text())
    if args.replay is not None:
        row = measure(plan, output=args.out.with_suffix(""))
        if row.get("scratch_exceeded"):
            raise RuntimeError("saved shared-route trial exceeded scratch")
        row["point"] = plan["build_options"].get("shared_route")
        args.out.write_text(json.dumps(row, indent=2) + "\n")
        return

    if args.keep_trials is not None:
        args.keep_trials.mkdir(parents=True, exist_ok=True)
    with multiprocessing.get_context("spawn").Pool(1) as solver:
        discovery = measure(plan, discover=True)
        if discovery.get("scratch_exceeded"):
            raise RuntimeError("shared-route seed exceeded scratch")
        catalog = enumerate_catalog(discovery, args.families)
        trials = []
        seen = []
        while (point := solver.apply(propose, (catalog, seen))) is not None:
            output = None if args.keep_trials is None else args.keep_trials / f"trial-{len(trials):02d}"
            row = measure(plan, point, output=output)
            seen.append(point)
            trials.append(row)
            result = (
                "over scratch budget"
                if row.get("scratch_exceeded")
                else f"{row['simulator_cycles']} cycles, scratch {row['peak_live']}"
            )
            print(f"{point}: {result}", flush=True)
    if trials[0]["instruction_sha256"] != discovery["instruction_sha256"]:
        raise RuntimeError("compiler discovery changed emitted instructions")
    placed = [row for row in trials if not row.get("scratch_exceeded")]
    winner = min(placed, key=lambda row: row["simulator_cycles"])
    routed = [row for row in placed if row["point"][0] >= 0]
    if routed:
        for row in routed:
            _, mask, share = row["point"]
            expected = 1 if share else mask.bit_count()
            if len(row["address_fma_cycles"]) != expected:
                raise RuntimeError(f"shared route {row['point']} did not issue {expected} address FMAs")
    replay = [("winner", winner)]
    if routed and winner is trials[0]:
        replay.append(("best-route", min(routed, key=lambda row: row["simulator_cycles"])))
    for name, result in replay:
        family, mask, share = result["point"]
        saved = plan | {"build_options": dict(plan["build_options"])}
        if family >= 0:
            rules = [*saved["build_options"]["transform"], RULE]
            selection = [family, mask, share]
            saved.update(transform=rules, shared_route=selection)
            saved["build_options"].update(transform=rules, shared_route=selection)
        path = args.out.with_suffix(f".{name}.json")
        path.write_text(json.dumps(saved, indent=2) + "\n")
        measured = measure(saved, output=path.with_suffix(""))
        if measured["instruction_sha256"] != result["instruction_sha256"]:
            raise RuntimeError(f"{name} plan did not reproduce its measured kernel")
    args.out.write_text(json.dumps({"discovery": discovery, "trials": trials, "winner": winner}, indent=2) + "\n")


if __name__ == "__main__":
    main()
