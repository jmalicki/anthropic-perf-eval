"""Measure native per-site Stage 1 R7 bank choices against the full 895-cycle plan."""

import argparse
from dataclasses import asdict
import hashlib
import json
import math
import multiprocessing
from pathlib import Path
import subprocess

from generate_ssa_kernel import cycle_counts, save_kernel_to_json
from kernel_build_args import build_kernel_with_args
from scripts.address_forms_producer import implements, rematch_packet_addresses
from scripts.emission_encoded_gather_choices import unplaced_graph
from scripts.kernel_lift import check_schedule, lift
from solver.count_bounds.grandchild_banks import (
    Capture,
    bank_cones,
    phase_limits,
    project,
    scratch_cone,
    select_portfolio,
    selected_banks,
    work,
)
from solver.count_bounds.providers import solve
from solver.count_bounds.replay import ReplayFailure, replay
from solver.emission_plan import expand_plan, plan_document
from verification.ssa_equivalence import check_temporal_equivalence

ROOT = Path(__file__).resolve().parents[2]
SEED = ROOT / "docs/studies/stage1-graded-address-895-plan.json"
BANK = "packet-grandchild-bank"
LIMIT = "packet_grandchild_bank_limit"
SITES = "packet_grandchild_bank_sites"
HEIGHT, ROUNDS, GROUPS, BATCH = 10, 16, 32, 256


def write(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n")


def build(rows, options, out, name, semantic, seed_forms=None):
    args = options | dict(
        forest_height=HEIGHT, batch_size=BATCH, emission_plan=rows, verbose=False, liveness_detail="full"
    )
    discovery = unplaced_graph(args | {"address_forms": None}, out / f"{name}.unplaced.json")
    semantic, encoding, mapped = rematch_packet_addresses(discovery, seed_forms, semantic)
    options = options | mapped
    ssa = out / f"{name}.ssa.json"
    kernel = out / f"{name}.kernel.json"
    instrs, stats = build_kernel_with_args(output_json=str(ssa), **(args | mapped))
    graph = json.loads(ssa.read_text())
    if stats["budget_exceeded"] or stats["relaxed_scratch"] or stats["execution_contract"] != "graded":
        raise ValueError(f"{name}: compiler did not produce a legal graded schedule")
    checked = implements(graph, encoding, discovery)["checked"]
    capture = Capture(graph, instrs)
    save_kernel_to_json(instrs, str(kernel), HEIGHT, BATCH, ROUNDS, 123, values_only=True)
    write(out / f"{name}.plan.json", plan_document(rows, HEIGHT, build_options=options))
    measured = replay(kernel, ssa)
    timing = cycle_counts(instrs, stats["cycles"], pause_bundles=0)
    if not timing["verified_shape"] or timing["cycles"] != measured["cycles"]:
        raise ValueError(f"{name}: frozen timing disagrees with exact graded cycle accounting")
    result = (
        measured
        | timing
        | dict(
            peak_live=stats["peak_live"],
            max_addr=stats["max_addr"],
            slots=asdict(work(graph["ops"])),
            address_forms_checked=len(checked),
            bank_groups=sorted(g for _, g in capture.roots("vload")),
            bank_limit=options.get(LIMIT),
            bank_sites=options.get(SITES),
            instruction_sha256=hashlib.sha256(
                json.dumps(instrs, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest(),
        )
    )
    if result["cycles"] != result["scheduled_cycles"]:
        raise ValueError(f"{name}: graded schedule length and frozen replay disagree")
    if len(result["bank_groups"]) != dict(stats["transform_sites"]).get(BANK, 0):
        raise ValueError(f"{name}: physical bank ownership and compiler site count disagree")
    return capture, options, semantic, result


def verify(capture, scratch, name, out, strict):
    lifted = lift(capture.instrs)
    errors = check_schedule(lifted, [op.cycle for op in lifted.ops])
    if errors:
        raise ValueError(f"{name}: exact physical edge check failed: {errors[:5]}")
    equivalence = check_temporal_equivalence(scratch.graph, capture.graph, values_only=True)
    if not all(row.ok for row in equivalence):
        raise ValueError(f"{name}: temporal frame check failed: {[row.verdict for row in equivalence]}")
    result = {
        "exact_edges": len(lifted.edges),
        "exact_memory_edges": lifted.mem_edges,
        "temporal_frame": [row.verdict for row in equivalence],
    }
    return result | (strict_replay(name, out) if strict else {})


def strict_replay(name, out):
    log = subprocess.run(
        ["sh", "scripts/check_upstream.sh", "--strict", "--kernel", str(out / f"{name}.kernel.json")],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    (out / f"{name}.strict.log").write_text(log.stdout + log.stderr)
    if log.returncode:
        raise ValueError(f"{name}: strict frozen harness exited {log.returncode}")
    return {"strict_frozen": "passed"}


def search(rows, options, out, *, budget=4, deterministic_time=0.08, strict=False, portfolio_from=None):
    """Check both representations, then rebuild at most budget non-prefix covers."""
    from scheduler_rs import ScratchBudgetExceeded

    if budget < 1 or not math.isfinite(deterministic_time) or deterministic_time <= 0:
        raise ValueError("R7 search requires a positive proposal budget and a finite positive solve limit")
    if portfolio_from is not None and budget > 3:
        raise ValueError("the R7 portfolio supports up to three different ranking strategies")
    if (
        len(rows) != ROUNDS
        or any(len(row) != GROUPS for row in rows)
        or options.get("execution_contract") != "graded"
        or not options.get("values_only")
        or BANK not in (options.get("transform") or ())
    ):
        raise ValueError("R7 search requires a full graded h10/b256 bank seed")
    if not options.get("address_forms"):
        raise ValueError("R7 search requires the seed's packet address recipes")
    out = Path(out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    seed_forms = {int(k): v for k, v in options["address_forms"].items()}
    bank, winner, semantic, seed = build(rows, options, out, "incumbent", {}, seed_forms)
    scratch, scratch_options, _, control = build(rows, options | {LIMIT: None, SITES: []}, out, "scratch", semantic)
    model, forms = project(bank, scratch)
    baseline_banks = selected_banks(model, forms, model.baseline)
    if len(baseline_banks) != GROUPS:
        raise ValueError("R7 search requires a fully banked incumbent across all 32 groups")
    projection = phase_limits(bank, scratch, forms)
    portfolio = None
    # Python and native OR-Tools may use different shared libraries.
    with multiprocessing.get_context("spawn").Pool(1) as pool:
        if portfolio_from is None:
            selection = pool.apply(
                solve,
                (model,),
                dict(tie_limit=budget, deterministic_time=deterministic_time, selection_bounds=projection.bounds),
            )
            proposals = [(None, cover) for cover in selection["covers"]]
            solver_report = {k: v for k, v in selection.items() if k not in ("covers", "baseline")}
        else:
            records = json.loads(Path(portfolio_from).read_text())["measurements"]
            archived = {row["name"]: row for row in records}
            if archived["incumbent"]["instruction_sha256"] != seed["instruction_sha256"]:
                raise ValueError("portfolio record describes a different incumbent tape")
            anchors = [
                tuple((7, group) for group in range(GROUPS) if group not in row["scratch_groups"]) for row in records
            ]
            proposals, portfolio = pool.apply(
                select_portfolio, (model, forms, projection, anchors, budget, deterministic_time)
            )
            solver_report = None
    best = min(seed["cycles"], control["cycles"])
    if control["cycles"] < seed["cycles"]:
        winner = scratch_options
    report = {
        "checkout_revision": bank.graph["git_sha"],
        "proposal_budget": budget,
        "deterministic_seconds_per_solve": deterministic_time,
        "seed_cycles": seed["cycles"],
        "best_cycles": best,
        "provider_background": asdict(model.background),
        "provider_work": {p.id: asdict(p.work) for p in model.providers},
        "shared_setup_ops": len(model.setups),
        "phase_windows": projection.windows,
        "phase_issue_rows": sum(row.id.startswith("phase-") for row in projection.bounds),
        "live_word_rows": sum(row.id.startswith("live:") for row in projection.bounds),
        "solve": solver_report,
        "incumbent": seed,
        "scratch": control,
        "proposals": [],
    }
    if portfolio is not None:
        report["portfolio"] = portfolio | {"anchor_source": Path(portfolio_from).name}
    # The archive provides diversity anchors. Current control proofs use the
    # rebuilt SSA and machine tapes.
    seed.update(verify(bank, scratch, "incumbent", out, strict))
    control.update(verify(scratch, scratch, "scratch", out, strict))
    if portfolio is not None:
        seed.update(projection.metrics(model.baseline))
        scratch_ids = tuple(p for p, (_, name, _) in forms.items() if name == "scratch")
        control.update(projection.metrics(scratch_ids))
    print(f"incumbent {seed['cycles']} cycles, all-scratch {control['cycles']} cycles", flush=True)
    write(out / "results.json", report)

    scratch_sites = {key: cone for key, name, cone in forms.values() if name == "scratch"}
    for i, (strategy, cover) in enumerate(proposals, 1):
        label = f"proposal-{i}"
        sites = selected_banks(model, forms, cover)
        if len(sites) == GROUPS or [g for _, g in sites] == list(range(len(sites))):
            raise ValueError("CP-SAT returned a prefix instead of a heterogeneous R7 cover")
        proposal = {
            "name": label,
            "requested_bank_sites": sites,
            "scratch_groups": sorted(g for r, g in scratch_sites.keys() - set(sites)),
        }
        proposal.update(projection.metrics(cover))
        if strategy is not None:
            proposal["strategy"] = strategy
        try:
            candidate, trial, _, result = build(rows, options | {LIMIT: None, SITES: sites}, out, label, semantic)
            if set(bank_cones(candidate, scratch, scratch_sites)) != set(sites):
                raise ValueError("rebuild did not apply the requested bank ownership")
            expected_scratch = scratch_sites.keys() - set(sites)
            retained = candidate.roots("select_choice")
            if retained.keys() != expected_scratch:
                raise ValueError("rebuild changed the unselected native scratch sites")
            for key, root in retained.items():
                original = scratch_sites[key]
                resident = scratch_cone(candidate, root)
                if candidate.ssa[root]["dest"] != scratch.ssa[original.root]["dest"] or candidate.ports(
                    resident.inputs
                ) != scratch.ports(original.inputs):
                    raise ValueError(f"{key}: retained scratch provider has different boundary values")
            proposal.update(result | verify(candidate, scratch, label, out, strict))
            if result["cycles"] < best:
                best, winner = result["cycles"], trial
        except (ScratchBudgetExceeded, ReplayFailure, ValueError) as exc:
            proposal["refused"] = str(exc)
        report["proposals"].append(proposal)
        report["best_cycles"] = best
        write(out / "results.json", report)
        print(
            f"{label}, scratch groups {proposal['scratch_groups']}: {proposal.get('cycles', proposal.get('refused'))}",
            flush=True,
        )

    if not any("cycles" in row for row in report["proposals"]):
        raise ValueError(f"no heterogeneous cover passed rebuild and verification. See {out / 'results.json'}")
    write(out / "winner.plan.json", plan_document(rows, HEIGHT, build_options=winner))
    return winner, report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, default=SEED)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--budget", type=int, help="number of proposals (default 4, or 3 for a portfolio)")
    parser.add_argument(
        "--portfolio-from",
        type=Path,
        metavar="MEASUREMENTS",
        help="select distinct counts and sites from an archived R7 measurement record",
    )
    parser.add_argument("--deterministic-time", type=float, default=0.08)
    parser.add_argument("--strict", action="store_true", help="run the vendored frozen harness on each measured kernel")
    parser.add_argument(
        "--incumbent-only",
        action="store_true",
        help="rebuild and measure only the plan itself (one 16-round build), no search",
    )
    args = parser.parse_args()
    plan = json.loads(args.plan.read_text())
    rows = expand_plan(plan, ROUNDS, GROUPS, HEIGHT)
    if args.incumbent_only:
        out = args.out.resolve()
        out.mkdir(parents=True, exist_ok=True)
        options = plan["build_options"]
        seed_forms = {int(k): v for k, v in options["address_forms"].items()}
        try:
            _, _, _, result = build(rows, options, out, "incumbent", {}, seed_forms)
        except ValueError as err:
            if "does not fit its pre-address graph" not in str(err):
                raise
            # An emission change renumbered the graph: carry the recipes by site order (the
            # seed's site ids ascend with (round, group) as the new graph's do).
            from scripts.address_forms_producer import match_sites

            build_args = options | dict(
                forest_height=HEIGHT,
                batch_size=BATCH,
                emission_plan=rows,
                verbose=False,
                liveness_detail="full",
                address_forms=None,
            )
            sites = sorted(
                match_sites(unplaced_graph(build_args, out / "incumbent.unplaced.json")), key=lambda site: site["dest"]
            )
            if len(sites) != len(seed_forms):
                raise
            keys = [(site["region"]["round"], site["region"]["group"]) for site in sites]
            if keys != sorted(keys):
                raise ValueError("site order does not follow (round, group)") from err
            semantic = {key: seed_forms[old] for key, old in zip(keys, sorted(seed_forms))}
            print(f"address recipes carried by site order: {semantic}")
            _, _, _, result = build(rows, options, out, "incumbent", semantic, None)
        if args.strict:
            result |= strict_replay("incumbent", out)
        write(out / "incumbent.result.json", result)
        print(
            json.dumps(
                {k: result[k] for k in ("cycles", "scheduled_cycles", "peak_live", "instruction_sha256") if k in result}
                | {"strict_frozen": result.get("strict_frozen")}
            )
        )
        return
    budget = args.budget if args.budget is not None else 3 if args.portfolio_from is not None else 4
    search(
        rows,
        plan["build_options"],
        args.out,
        budget=budget,
        deterministic_time=args.deterministic_time,
        strict=args.strict,
        portfolio_from=args.portfolio_from,
    )


if __name__ == "__main__":
    main()
