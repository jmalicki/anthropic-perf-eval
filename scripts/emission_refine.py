"""Use measured schedules to recenter a sequence of stage-one CP-SAT plan solves.

The search targets the path-bit benchmark with its pinned greedy scheduler.
The values-only model prices the emission from calibrated SSA counts, including the
per-group tail liveness, before the critical-path rewrites. --full-output uses the
native derivation for the diagnostic that also stores final indices. Its objective
is a ranking heuristic for this pipeline. No measured cycle count is used as a model bound.
"""
import argparse
import json
import multiprocessing
import os
import tempfile
import time
from pathlib import Path

from scripts import emission_structure as es
from scripts import justify_on_best_sweep as pinned
from scripts.emission_memory_choices import (
    PLAN_KEYS, ROUTE_SITE, ROUTE_SUBSET, SHARED_ROUTE_RULE, TERMINALS, TWO_BIT_RULE,
    scratch_routes_applied, seed_memory_options, without_graph_choices,
)
from scripts.emission_packet_choice import seed_packet_options
from scripts.emission_rewrite_choices import seed_rewrites
from solver.emission_plan import expand_plan, load_plan, plan_document


def main(argv=None):
    from generate_ssa_kernel import CycleAccountingError, cycle_breakdown, scored_cycle_counts
    from kernel_build_args import EMISSION_DEFAULTS, TRANSFORM_RULES, build_kernel_with_args
    import scheduler_rs

    parser = argparse.ArgumentParser(prog="emission_structure refine", description=__doc__)
    es.add_output_arguments(parser)
    parser.add_argument("--table", help="SSA cost table for the selected output contract (values-only is calibrated on first use)")
    parser.add_argument("--execution-contract", choices=("graded", "per-yield", "per-yield-wrapped"),
                        help="execution contract (default: seed contract, otherwise per-yield-wrapped)")
    parser.add_argument("--seed-plan", help="start from an existing access plan and its recorded rewrite choices")
    parser.add_argument("--max-changed-rounds", type=int, default=1, help="number of rounds a local solve can change")
    parser.add_argument("--budget", type=int, default=40, help="maximum local CP-SAT proposals")
    parser.add_argument("--batch-size", type=int, default=256,
                        help="batch size (a multiple of 8; height 10 and 16 rounds are fixed); reduced batches are "
                             "for the reduced ladder (scripts/reduced_ladder.py)")
    parser.add_argument("--out", required=True, help="winning, validated emission plan")
    parser.add_argument("--capacity-only", action="store_true", help="ablate feedback of measured engine demand")
    parser.add_argument("--save-kernel", help="also write the verified winning kernel")
    parser.add_argument("--rewrites", action="store_true", help="choose the emission rewrites with CP-SAT")
    parser.add_argument("--place", action="store_true", help="also optimize individual group assignments with CP-SAT")
    parser.add_argument("--packet-budget", type=int, default=0, help="CP-SAT packet-prefix proposals after access and rewrite selection")
    parser.add_argument("--joint-packet-budget", type=int, default=0, help="additional CP-SAT proposals changing tree counts and packet coverage jointly")
    parser.add_argument("--paired-packet-proposals", type=int, default=0, help="joint two-round and packet proposals per scale (4 scales, up to 2 passes)")
    parser.add_argument("--tree-prefix-budget", type=int, default=0,
                        help="joint CP-SAT prefix search after ordinary access selection (extra proposals)")
    parser.add_argument("--tree-prefix-axes", default="deep,root,shallow",
                        help="comma-separated prefix families to vary: deep, root, shallow (per complete visit)")
    parser.add_argument("--memory-budget", type=int, default=0,
                        help="joint measured CP-SAT proposals for available emission rules and packet coverage "
                             "after access selection, including experimental single-site rules")
    parser.add_argument("--bank-pointer-budget", type=int, default=0,
                        help="joint CP-SAT packet bank and carried-pointer proposals after other phases")
    parser.add_argument("--two-bit-budget", type=int, default=0,
                        help="calibrated CP-SAT two-bit path proposals on the best measured packet plan")
    parser.add_argument("--encoded-gather-budget", type=int, default=1,
                        help="maximum nonseed gather covers to verify per retained parent")
    parser.add_argument("--encoded-gather-choice", type=int, metavar="DEPTH",
                        help="compare raw, consumed-values and restored-tree gathering at one level")
    parser.add_argument("--packet-address-budget", type=int, default=0,
                        help="measured packet-address carries on the best and alternate packet plans")
    parser.add_argument("--provider-budget", type=int, default=0,
                        help="number of compatible Stage 1 provider covers to materialize and score")
    parser.add_argument("--provider-family", choices=("address", "packet-records", "record-groups", "r7-banks"), default="address",
                        help="native provider discovery to apply with --provider-budget")
    parser.add_argument("--provider-portfolio-from", type=Path, metavar="MEASUREMENTS",
                        help="use an archived R7 measurement record as diversity anchors (up to three R7 proposals)")
    parser.add_argument("--terminal-payload", action="store_true",
                        help="try one solver-selected terminal scalar payload plan and preserve the measured incumbent")
    parser.add_argument("--trace", help="save solve statuses, proposed plans and measured scores")
    parser.add_argument("--show-scheduled-cycles", action="store_true",
                        help="diagnostic: also print the winner's schedule length (cycles are always simulator cycles)")
    args = parser.parse_args(argv)
    from scripts.emission_tree_prefixes import AXES
    axes = args.tree_prefix_axes.split(",")
    if args.tree_prefix_budget < 0 or set(axes) - set(AXES):
        parser.error("--tree-prefix-budget must be nonnegative and axes chosen from deep,root,shallow")
    if args.paired_packet_proposals < 0 or (args.paired_packet_proposals and not args.packet_budget):
        parser.error("--paired-packet-proposals needs nonnegative proposals and a fixed-prefix --packet-budget")
    if args.joint_packet_budget < 0 or (args.joint_packet_budget and not args.packet_budget):
        parser.error("--joint-packet-budget needs a nonnegative budget and a fixed-prefix --packet-budget")
    if args.packet_budget < 0:
        parser.error("--packet-budget must be nonnegative")
    if args.memory_budget < 0:
        parser.error("--memory-budget must be nonnegative")
    if args.bank_pointer_budget < 0:
        parser.error("--bank-pointer-budget must be nonnegative")
    if args.bank_pointer_budget and not args.values_only:
        parser.error("--bank-pointer-budget requires values-only output")
    if args.two_bit_budget < 0:
        parser.error("--two-bit-budget must be nonnegative")
    if args.packet_address_budget < 0 or (args.packet_address_budget and not args.values_only):
        parser.error("--packet-address-budget requires a nonnegative budget and values-only output")
    if args.encoded_gather_budget < 0:
        parser.error("--encoded-gather-budget must be nonnegative")
    if args.provider_budget < 0:
        parser.error("--provider-budget must be nonnegative")
    if args.provider_portfolio_from and (args.provider_family != "r7-banks" or not 1 <= args.provider_budget <= 3):
        parser.error("--provider-portfolio-from requires r7-banks and a provider budget of 1–3")
    if args.terminal_payload and not args.values_only:
        parser.error("--terminal-payload requires values-only output")
    if args.budget < 0:
        parser.error("--budget must be nonnegative")
    if args.max_changed_rounds < 1:
        parser.error("--max-changed-rounds must be positive")
    if args.batch_size < es.VLEN or args.batch_size % es.VLEN:
        parser.error(f"--batch-size must be a positive multiple of {es.VLEN}")
    ctx = es.Context(select_bit_source="path", values_only=args.values_only, batch_size=args.batch_size)
    replay_only = (args.seed_plan and not any((args.budget, args.place, args.rewrites, args.packet_budget,
                    args.tree_prefix_budget, args.memory_budget, args.bank_pointer_budget,
                    args.two_bit_budget, args.packet_address_budget)))
    if replay_only:
        table = None  # No proposal needs a calibrated predictor; replay the seed directly.
    elif args.table or ctx.values_only:
        with tempfile.TemporaryDirectory() as tmp:
            table = es.load_or_calibrate(ctx, args.table, tmp)
    else:
        table, _ = es.derive_table(ctx)
    options = pinned.PRIO | pinned.ALL3 | {"select_bit_source": "path", "values_only": ctx.values_only}
    if ctx.batch_size != 256:
        options["batch_size"] = ctx.batch_size
    seed = load_plan(args.seed_plan) if args.seed_plan else None
    contract = args.execution_contract or (seed or {}).get("build_options", {}).get("execution_contract")
    if contract is not None:
        options["execution_contract"] = contract
    options.update(seed_rewrites(seed))
    options.update(seed_packet_options(seed))
    try:
        options.update(seed_memory_options(seed, EMISSION_DEFAULTS, TRANSFORM_RULES))
    except ValueError as exc:
        parser.error(str(exc))
    if not ctx.values_only and "values-only" in (options.get("transform") or []):
        parser.error("the values-only transform conflicts with --full-output")
    trace = []

    def evaluate(rows, source, trial, result=None, *, capture=None, validator=None):
        offsets = counts = measurement = None
        refused = None
        try:
            instrs, stats = build_kernel_with_args(emission_plan=rows, output_json=str(capture or os.devnull), verbose=False,
                                                   **(pinned.SHAPED | trial))
            requested = trial.get(ROUTE_SITE)
            if requested is not None and stats.get("route_lane_selected") != requested:
                raise ValueError(f"route lane site {requested} did not apply to the seed graph")
            requested_subset = trial.get(ROUTE_SUBSET)
            if requested_subset is not None and not scratch_routes_applied(requested_subset, stats):
                raise ValueError(f"scratch route sites {requested_subset} did not apply to the seed graph")
            counts = None if stats["budget_exceeded"] else scored_cycle_counts(instrs, stats, forest_height=ctx.forest_height, batch_size=ctx.batch_size,
                                                                    rounds=ctx.rounds, values_only=trial.get("values_only", True))
            cycles = None if counts is None else counts["cycles"]
            if cycles is not None:
                if validator is not None:
                    measurement = validator(instrs)
                    measured_cycles = measurement["cycles"]
                    if counts["verified_shape"] and measured_cycles != cycles:
                        raise ValueError("linear provider rebuild disagrees with simulator cycle metric")
                    cycles = measured_cycles
                # Include pause bundles, which consume flow issue slots on the frozen machine.
                slots = {e: sum(len(bundle.get(e, ())) for bundle in instrs) for e in ("load", "alu", "valu", "flow")}
                demand = {"load": slots["load"], "flow": slots["flow"], "compute": es.VLEN * slots["valu"] + slots["alu"]}
                if table is not None and counts["verified_shape"]:
                    predicted = es.issue_demand(table.predict(rows))
                    offsets = {k: v - predicted[k] for k, v in demand.items()}
        except (scheduler_rs.ScratchBudgetExceeded, CycleAccountingError):
            cycles = None
        except ValueError as exc:
            if validator is None:
                raise
            cycles, refused = None, str(exc)
        trace.append({"source": source, "plan": plan_document(rows, ctx.forest_height, build_options=dict(trial)),
                      "cycles": cycles, "simulator_cycles": cycles,
                      "scheduled_cycles": None if counts is None else counts["scheduled_cycles"], "cycle_format": 2,
                      "score_kind": None if counts is None else counts.get("score_kind", "exact_linear"),
                      "samples": None if counts is None else counts.get("samples"),
                      "static_nonempty_bundles": None if counts is None else counts.get("static_nonempty_bundles"),
                      "issue_offsets": offsets, "solves": result["solves"] if result else [],
                      "model_objective": result["objective"] if result else None})
        if measurement is not None:
            trace[-1]["replay_measurement"] = measurement
        if refused is not None:
            trace[-1]["refused"] = refused
        qualifier = " (sampled maximum, not proven worst)" if counts and counts.get("score_kind") == "sampled_max_not_proven_worst" else ""
        print(f"{source}: {cycles if cycles is not None else 'over budget or failed replay'} cycles{qualifier}", flush=True)
        return cycles, offsets

    # The Python and Rust OR-Tools libraries must live in separate processes. Reuse the
    # child across solves so that the budget pays the Python import cost just once.
    with multiprocessing.get_context("spawn").Pool(1) as pool:
        def solve(**kwargs):
            params = dict(max_util={"flow": 0.9}, time_limit=30, deterministic_time=2)
            return pool.apply(es._solve_plan_child, (table.to_json(), params | kwargs))

        if args.seed_plan:
            winner = expand_plan(seed, ctx.rounds, ctx.n_groups, ctx.forest_height)
            best, offsets = evaluate(winner, "seed", options)
        else:
            initial = solve()
            winner = initial["rows"]
            best, offsets = evaluate(winner, "global", options, initial)
        seen = []
        if winner == es.canonical_rows(winner, ctx):
            seen.append(es.plan_model_key(winner, ctx))
        # Alternate scales. A larger move can turn on a shared table whose setup charge
        # makes a single new group look expensive. Fine moves can adjust a binding engine.
        scales = [max(1, ctx.n_groups // n) for n in (4, 8, 16, 32)]
        for i in range(args.budget):
            step = scales[i % len(scales)]
            neighborhood = dict(center=es.plan_model_key(winner, ctx), radius=2 * step, quantum=step,
                                max_changed_rounds=args.max_changed_rounds)
            result = solve(neighborhood=neighborhood, nogoods=seen,
                           issue_offsets=None if args.capacity_only else offsets)
            if result["status"] == "infeasible":
                continue
            rows = result["rows"]
            seen.append(es.plan_model_key(rows, ctx))
            trial = without_graph_choices(options) if rows != winner else options
            cycles, measured_offsets = evaluate(rows, f"local {i+1} (step {step})", trial, result)
            if cycles is not None and (best is None or cycles < best):
                winner, best, offsets, options = rows, cycles, measured_offsets, trial

    if best is None:
        raise RuntimeError("no proposed plan fit the scratch budget")
    doc = plan_document(winner, ctx.forest_height)
    incumbent = (doc, options, best)
    legacy_options = without_graph_choices(options)
    legacy_requested = args.place or args.rewrites or args.packet_budget or args.tree_prefix_budget
    if (args.packet_budget or args.tree_prefix_budget) and legacy_options.get("packet_layout") == "aligned":
        # The legacy coverage models do not constrain occupancy of the index
        # buffer. Packed records leave room for both packet tables.
        legacy_options["packet_layout"] = "packed"
    unbound_legacy = legacy_requested and legacy_options != options
    if unbound_legacy:
        # The legacy helpers compare proposals against their own fixed control.
        # Keep the exact graph-bound incumbent until that trajectory beats it.
        options = legacy_options
        best, _ = evaluate(winner, "legacy unbound control", options)
    run_legacy = best is not None
    if run_legacy and args.place:
        from scripts.calibrated_group_placement import search
        doc, placement = search(doc, distances=(2, 3, 4, 6), per_distance=10, passes=1,
                                build_options=pinned.SHAPED | options)
        if placement["seed_cycles"] != best:
            raise RuntimeError("placement did not reproduce the count plan")
        best = placement["best_cycles"]
        trace.append({"source": "placement", "plan": doc, **placement})
    if run_legacy and args.rewrites:
        from scripts.emission_rewrite_choices import search
        rows = expand_plan(doc, ctx.rounds, ctx.n_groups, ctx.forest_height)
        options, rewrites = search(rows, pinned.SHAPED | options)
        if rewrites["seed_cycles"] != best:
            raise RuntimeError("rewrite selection did not reproduce the access plan")
        best = rewrites["best_cycles"]
        trace.append({"source": "rewrites", **rewrites})
    if run_legacy and args.packet_budget:
        from scripts.emission_packet_choice import search
        rows = expand_plan(doc, ctx.rounds, ctx.n_groups, ctx.forest_height)
        options, packets = search(rows, pinned.SHAPED | options, args.packet_budget)
        if packets["seed_cycles"] != best:
            raise RuntimeError("packet search did not reproduce its control")
        best = packets["best_cycles"]
        doc["packet_groups"] = options["packet_groups"]
        trace.append({"source": "packets", **packets})
        fixed_rows = rows
        fixed_options = options
        if args.joint_packet_budget:
            from scripts.emission_packet_choice import joint_search
            rows, options, joint = joint_search(rows, options, table, packets, args.joint_packet_budget)
            best = joint["best_cycles"]
            doc = plan_document(rows, ctx.forest_height, packet_groups=options["packet_groups"])
            trace.append({"source": "joint_packet_tree", **joint})
        if args.paired_packet_proposals:
            from scripts.emission_packet_pairs import search
            paired_rows, paired_options, paired = search(fixed_rows, fixed_options, table, packets,
                                                         args.paired_packet_proposals)
            trace.append({"source": "paired_packet_tree", **paired})
            if paired["best_cycles"] < best:
                best, options = paired["best_cycles"], paired_options
                doc = plan_document(paired_rows, ctx.forest_height, packet_groups=options["packet_groups"])
    if run_legacy and args.tree_prefix_budget:
        from scripts.emission_tree_prefixes import search
        rows = expand_plan(doc, ctx.rounds, ctx.n_groups, ctx.forest_height)
        options, prefixes = search(rows, pinned.SHAPED | options, args.tree_prefix_budget, axes, ctx.forest_height)
        if prefixes["seed_cycles"] != best:
            raise RuntimeError("joint prefix search did not reproduce the access plan")
        best = prefixes["best_cycles"]
        trace.append({"source": "tree_prefixes", **prefixes})
    if unbound_legacy and (best is None or best >= incumbent[2]):
        doc, options, best = incumbent
    if args.memory_budget:
        from scripts.emission_memory_choices import search
        rows = expand_plan(doc, ctx.rounds, ctx.n_groups, ctx.forest_height)
        options, memory = search(rows, pinned.SHAPED | options, args.memory_budget, axes, ctx.forest_height)
        if memory["seed_cycles"] != best:
            raise RuntimeError("joint memory search did not reproduce the access plan")
        best = memory["best_cycles"]
        trace.append({"source": "memory", "plan": doc.copy(), **memory})
    address_parents = []
    if args.bank_pointer_budget:
        from scripts.emission_bank_pointer_choices import search
        if not options.get("packet_groups") or options.get("packet_layout", "packed") != "packed":
            parser.error("--bank-pointer-budget requires a packed packet plan")
        terminal_rewrites = (*TERMINALS, "route-lanes-bank-sites", SHARED_ROUTE_RULE)
        if any(rule in terminal_rewrites for rule in options.get("transform") or ()):
            parser.error("--bank-pointer-budget requires a seed without a terminal memory rewrite")
        rows = expand_plan(doc, ctx.rounds, ctx.n_groups, ctx.forest_height)
        options, bank_pointer = search(rows, pinned.SHAPED | options, args.bank_pointer_budget)
        if bank_pointer["seed_cycles"] != best:
            raise RuntimeError("bank/pointer search did not reproduce the seed")
        best = bank_pointer["best_cycles"]
        trace.append({"source": "bank_pointer", "plan": doc.copy(), **bank_pointer})
        if args.packet_address_budget:
            address_parents.extend(proposal["plan"]["build_options"]
                                   for proposal in bank_pointer["proposals"]
                                   if "cycles" in proposal["measured"] and "refused" not in proposal["measured"])
    if args.two_bit_budget:
        from scripts.study_two_bit_path import search

        if TWO_BIT_RULE in (options.get("transform") or ()):
            parser.error("--two-bit-budget requires a seed without a two-bit path selection")
        rows = expand_plan(doc, ctx.rounds, ctx.n_groups, ctx.forest_height)
        seed = plan_document(rows, ctx.forest_height, build_options=pinned.SHAPED | options)
        with tempfile.TemporaryDirectory() as tmp:
            winner, two_bit = search(seed, Path(tmp), args.two_bit_budget)
        if two_bit["seed_cycles"] != best:
            raise RuntimeError("two-bit search did not reproduce the seed")
        options = winner["build_options"]
        best = two_bit["best_cycles"]
        trace.append({"source": "two_bit_path", "plan": doc.copy(), **two_bit})
    if args.packet_address_budget:
        from scripts.emission_packet_address_choices import search

        rows = expand_plan(doc, ctx.rounds, ctx.n_groups, ctx.forest_height)
        options, address = search(rows, pinned.SHAPED | options, address_parents, args.packet_address_budget)
        if address["seed_cycles"] != best:
            raise RuntimeError("packet address search did not reproduce the seed")
        best = address["best_cycles"]
        trace.append({"source": "packet_address", "plan": doc.copy(), **address})
    encoded_parents = [(options, best)]
    if args.provider_budget and args.provider_family == "r7-banks":
        from scripts.research.r7_bank_choices import search

        rows = expand_plan(doc, ctx.rounds, ctx.n_groups, ctx.forest_height)
        with tempfile.TemporaryDirectory() as tmp:
            options, bank_sites = search(rows, pinned.SHAPED | options, tmp, budget=args.provider_budget,
                                         portfolio_from=args.provider_portfolio_from)
        if bank_sites["seed_cycles"] != best:
            raise RuntimeError("R7 provider search did not reproduce the seed")
        best = bank_sites["best_cycles"]
        trace.append({"source": "providers", "family": "r7-banks", **bank_sites})
        encoded_parents.append((options, best))
    elif args.provider_budget:
        if args.provider_family == "packet-records":
            from scripts import emission_record_choices as adapter
        elif args.provider_family == "record-groups":
            from scripts import emission_group_record_choices as adapter
        else:
            from scripts import emission_provider_choices as adapter
        from solver.count_bounds.providers import solve as solve_providers
        from solver.count_bounds.replay import ReplayFailure

        rows = expand_plan(doc, ctx.rounds, ctx.n_groups, ctx.forest_height)
        source_options = adapter.control(pinned.SHAPED | options)
        with tempfile.TemporaryDirectory() as tmp:
            capture = Path(tmp) / "schedule.json"
            try:
                _, stats = build_kernel_with_args(emission_plan=rows, output_json=str(capture),
                                                  verbose=False, **source_options)
            except scheduler_rs.ScratchBudgetExceeded:
                stats = {"budget_exceeded": True}
            if stats["budget_exceeded"]:
                trace.append({"source": "providers", "status": "UNRESOLVED", "reason": "source exceeds scratch"})
            else:
                source = json.loads(capture.read_text())
                discovery = {"source": "providers", "family": args.provider_family}
                if args.provider_family == "record-groups":
                    discovery["incumbent_simulator_cycles"] = best
                    discovery["released_seed_options"] = sorted(name for name, value in options.items()
                                                                 if value != source_options.get(name))
                    if forms := options.get("address_forms"):
                        from scripts.address_forms_producer import match_sites

                        discovery["seed_address_choices_pending"] = len(forms)
                        discovery["fresh_packet_address_sites"] = len(match_sites(source))
                try:
                    problem, recipes, scope = adapter.discover(source, rows=rows, options=source_options)
                except ValueError as exc:
                    if args.provider_family == "address":
                        raise
                    recipes, scope = {}, {"status": "UNRESOLVED", "reason": str(exc)}
                if recipes:
                    with multiprocessing.get_context("spawn").Pool(1) as pool:
                        selection = pool.apply(solve_providers, (problem,), {"tie_limit": args.provider_budget})
                    trace.append(discovery | scope | selection)
                    for cover in selection["covers"]:
                        trial, choices = adapter.candidate(cover, recipes, source, options)
                        if trial == options:
                            continue

                        def check_candidate(instrs):
                            try:
                                return adapter.verify(capture, source, choices, instrs, ctx, trial)
                            except ReplayFailure as exc:
                                raise ValueError(str(exc)) from exc

                        cycles, _ = evaluate(rows, "provider cover", trial, capture=capture,
                                             validator=check_candidate)
                        trace[-1]["cover"] = cover
                        if cycles is not None and args.encoded_gather_choice is not None:
                            encoded_parents.append((trial, cycles))
                        if cycles is not None and cycles < best:
                            options, best = trial, cycles
                else:
                    trace.append(discovery | {"status": "NO_MATCH"} | scope)
    if args.encoded_gather_choice is not None:
        from scripts.emission_encoded_gather_choices import search
        rows = expand_plan(doc, ctx.rounds, ctx.n_groups, ctx.forest_height)
        # A slower address cover can win once a gather producer changes the graph.
        # Keep each verified parent in this bounded search. Scratch failures and
        # measured local scores are not reusable exclusions on other covers.
        for parent, parent_cycles in encoded_parents:
            with tempfile.TemporaryDirectory() as tmp:
                trial, result = search(rows, pinned.SHAPED | parent, args.encoded_gather_choice,
                                       tmp, ctx.forest_height, args.encoded_gather_budget)
            if result["seed_cycles"] != parent_cycles:
                raise RuntimeError("encoded gather comparison did not reproduce its parent")
            trace.append({"source": "encoded_gather", "parent_address_forms": parent.get("address_forms"), **result})
            if result["best_cycles"] < best:
                options, best = trial, result["best_cycles"]
    if args.terminal_payload and not options.get("deep_pointer_scalar_payload") \
            and options.get("deep_pointer_mode") == "window-flow":
        from scripts.select_terminal_payloads import discover, select
        from solver.count_bounds.replay import ReplayFailure, simulate

        rows = expand_plan(doc, ctx.rounds, ctx.n_groups, ctx.forest_height)

        def terminal_replay(instrs):
            try:
                return simulate(dict(instrs=instrs, rounds=ctx.rounds, forest_height=ctx.forest_height,
                                     batch_size=ctx.n_groups * es.VLEN, values_only=True))
            except ReplayFailure as exc:
                raise ValueError(str(exc)) from exc

        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source.ssa.json"
            clock = time.perf_counter()
            recorded, _ = evaluate(rows, "terminal payload source", options, capture=source,
                                   validator=terminal_replay)
            source_wall = time.perf_counter() - clock
            if recorded != best:
                raise RuntimeError("terminal payload source did not reproduce the incumbent")
            schedule = json.loads(source.read_text())
            sites = discover(schedule)
            clock = time.perf_counter()
            if sites:
                with multiprocessing.get_context("spawn").Pool(1) as pool:
                    selection = pool.apply(select, (sites,))
            else:
                selection = select(sites)
            solve_wall = time.perf_counter() - clock
            result = dict(source="terminal payload search", **selection, candidates=len(sites),
                          source_wall=source_wall, solve_wall=solve_wall, accepted=False)
            if selection["sites"]:
                trial = options | {"deep_pointer_scalar_payload": selection["sites"]}
                capture = Path(tmp) / "candidate.ssa.json"
                clock = time.perf_counter()
                cycles, _ = evaluate(rows, "terminal scalar payload", trial, capture=capture,
                                     validator=terminal_replay)
                result["candidate_wall"] = time.perf_counter() - clock
                if cycles is not None:
                    peak = json.loads(capture.read_text())["peak_live_words"]
                    incumbent = (best, schedule["peak_live_words"])
                    result.update(incumbent=list(incumbent), measured=[cycles, peak])
                    if (cycles, peak) < incumbent:
                        best, options = cycles, trial
                        result["accepted"] = True
            trace.append(result)
    doc.update(seed_packet_options({"build_options": options}))
    doc.update({name: options[name] for name in PLAN_KEYS if name in options})
    doc["build_options"] = pinned.SHAPED | options
    if args.trace:
        es.write_json_atomic(args.trace, trace)
    with tempfile.TemporaryDirectory() as tmp:
        candidate = os.path.join(tmp, "candidate.json")
        es.write_json_atomic(candidate, doc)
        verified = pinned.build(options | {"emission_plan": candidate}, save_kernel=args.save_kernel)
        if verified.get("simulator_cycles") != best:
            raise RuntimeError(f"winning score {best} did not reproduce: {verified}")
    es.write_json_atomic(args.out, doc)
    label = " (sampled maximum, not proven worst)" if verified.get("score_kind") == "sampled_max_not_proven_worst" else ""
    print(f"Validated {best} cycles{label}. Wrote {args.out}")
    if args.show_scheduled_cycles:
        print(f"  [diagnostic] {cycle_breakdown(verified)}")
    return 0
