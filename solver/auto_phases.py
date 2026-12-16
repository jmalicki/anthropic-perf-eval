"""Opt-in greedy search over basic representations and early CP-SAT packet proposals."""

from itertools import product
import json


def candidates(options):
    """Cross the caller's policy and an open wavefront with every basic emission."""
    wavefront = dict(
        greedy_barriers="none",
        greedy_priority="wavefront",
        greedy_groups_in_flight=0,
        greedy_stagger_cycles=9,
        greedy_load_priority="final-last",
        greedy_split_shift=True,
        pressure_inflation_threshold=0.95,
        greedy_justify=max(10, options["greedy_justify"]),
    )
    # Keep the exact caller first, including a non-default starting point. Standard
    # selects do not read branch bits, so their two sources are the same emission.
    yield {}
    seen = {()}
    for policy, index, merge, cache in product(
        ({}, wavefront), ("zero-based", "mirrored"), (False, True), ("standard", "bits", "bits-flow", "mobius")
    ):
        for source in ("index",) if cache == "standard" else ("index", "path"):
            settings = dict(
                policy, index_form=index, merge_hash_stages=merge, cached_select=cache, select_bit_source=source
            )
            changes = {k: v for k, v in settings.items() if options[k] != v}
            key = tuple(sorted(changes.items()))
            if key not in seen:
                seen.add(key)
                yield changes


def variant(options, changes):
    metadata = json.loads(options["run_options_json"]) | changes
    updated = dict(options | changes, run_options_json=json.dumps(metadata))
    if changes.get("packet_records"):
        updated["packet_records"] = json.dumps(changes["packet_records"])
    return updated


def screen(options, choices, report):
    """Try native builds without writing files. Only the winner gets the normal export."""
    import scheduler_rs
    from generate_ssa_kernel import simulator_cycles

    trials = []
    best = None
    for changes in choices:
        trial = {"changes": changes, "cycles": None}
        trials.append(trial)
        try:
            tape, stats = scheduler_rs.build_tick_tock_kernel_ssa(
                **dict(
                    variant(options, changes),
                    output_json=None,
                    speculative_build=True,
                    export_error_json=False,
                    verbose=False,
                )
            )
        except (scheduler_rs.ScratchBudgetExceeded, scheduler_rs.ScratchAllocationFailed) as exc:
            trial["reason"] = str(exc.args[0])
            continue
        if stats["budget_exceeded"]:
            trial["reason"] = "scratch budget exceeded"
            continue
        cycles, _ = simulator_cycles(tape)
        trial.update(cycles=cycles, scheduled_cycles=stats["cycles"], peak_live_words=stats["peak_live"])
        if best is None or cycles < trials[best]["cycles"]:
            best = len(trials) - 1

    report.update(cycle_format=2, selected=best, trials=trials)
    return best


def choose(options, phases, limit, budget, verbose, *, shared=False):
    """Every phase competes against the incumbent. Phase 3 can run without phase 2."""
    metadata = json.loads(options["run_options_json"])
    reports = {}
    # Isolate discovery and screening from the final solve, including any
    # model-specific tuning and diagnostic outputs. Reapply only the winner's
    # emission and greedy policy changes to the original scheduler request.
    trials = dict(
        options,
        run_options_json=json.dumps(
            dict(
                metadata,
                use_cpsat=False,
                window_contract=None,
                force_zero_gap=False,
                enable_scratch_tightening=False,
                cpsat_tuning={},
            )
        ),
        use_cpsat=False,
        force_zero_gap=None,
        enable_scratch_tightening=None,
        cpsat_tuning_json=None,
        window_contract_json=None,
    )
    ordinary, ordinary_changes = trials, {}
    winner = {}
    # Both families must start from the same ordinary program. In shared
    # mode neither packet implementation becomes the input to the other.
    steps = phases
    if shared:
        steps = [1, "shared"] if 1 in phases else ["shared"]
    for phase in steps:
        if phase == 1:
            choices, report = list(candidates(trials)), {}
        else:
            from solver.early_packets import proposals

            proposals_, report = proposals(ordinary, phase, limit, budget)
            choices = [winner, *(ordinary_changes | changes for changes in proposals_)]
        best = screen(trials, choices, report)
        if best is not None:
            winner = choices[best]
            if verbose:
                label = "Shared packet shortlist" if phase == "shared" else f"Phase {phase}"
                print(
                    f"{label}: {len(choices)} trials, winner #{best} ({report['trials'][best]['cycles']} cycles)",
                    flush=True,
                )
        key = "auto_shared_shortlist" if phase == "shared" else f"auto_phase{phase}"
        reports[key] = report
        if phase == 1:
            ordinary_changes = winner
            ordinary = variant(trials, winner)
    chosen = variant(options, winner)
    keys = sorted({k for report in reports.values() for t in report["trials"] for k in t["changes"]})
    chosen["run_options_json"] = json.dumps(
        json.loads(chosen["run_options_json"]) | reports | {"auto_baseline": {k: metadata.get(k) for k in keys}}
    )
    return chosen
