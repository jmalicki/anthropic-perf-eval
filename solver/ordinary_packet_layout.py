"""Screen verified native packet layouts before committing to one emission."""

from collections import Counter
import json

from problem import SLOT_LIMITS, VLEN


_PREP = ["coalesce-loads", "pure-cse"]
_LATE_CLEANUP = ["vector-constants", "hash-tail-fold", "header-read", "pointer-increments"]
_CLEANUP = _PREP + _LATE_CLEANUP
_BANK = ["packet-grandchild-bank"]
# The affine matcher consumes typed logical operands. It precedes the late
# cleanup, as does the strided matcher on the current, already banked SSA.
_AFFINE_BANK = _PREP + ["affine-packet-address", *_BANK]
_STRIDED = ["pack-xor-strided"]


def fixed_issue_floor(issues):
    """Resource bound for one emitted tape's fixed physical issues and bindings."""
    return max((issues[e] + SLOT_LIMITS[e] - 1) // SLOT_LIMITS[e] for e in ("alu", "valu", "load", "store", "flow"))


def require_ordinary(options):
    if options["index_form"] != "mirrored" or options["select_bit_source"] != "path":
        raise ValueError("automatic packet bands require mirrored index and path bits")
    if options["execution_contract"] != "graded" or options["tree_reduce_max_depth"] != 3:
        raise ValueError("automatic packet bands require straight-line graded execution and the ordinary shallow cache")
    incompatible = (
        "emission_plan",
        "transform_plan",
        "transform",
        "packet_records",
        "packet_groups",
        "packet_third_level_groups",
        "shallow_packet_groups",
        "raw_root_groups",
        "encoded_gather_depth",
        "packet_address_reuse_prefix",
        "deep_pointer_prefix",
        "packet_strided_selects",
        "enable_trace_ids",
        "per_section_optimize_secs",
        "emit_only",
        "subprogram_json",
    )
    if any(options.get(key) for key in incompatible) or options.get("deep_pointer_mode") not in {None, "off"}:
        raise ValueError("automatic packet bands require an ordinary emission without a separate layout or transform")


def choose(options):
    import scheduler_rs

    require_ordinary(options)
    shape = ("forest_height", "n_nodes", "batch_size", "rounds", "values_only", "memory_contract")
    layouts = json.loads(scheduler_rs.ordinary_packet_layouts(*(options[key] for key in shape)))
    metadata = json.loads(options["run_options_json"])
    if not layouts:
        receipt = {"selected": "original", "trials": [], "legal_layouts": 0}
        return dict(options, run_options_json=json.dumps(dict(metadata, auto_packet_band=receipt))), receipt
    candidates = packet_candidates(layouts, options["select_choice"])
    selected, receipt = _screen(options, candidates, metadata, "auto_packet_band", {"legal_layouts": len(layouts)})
    if (
        receipt["selected"] != "original"
        and selected.get("packet_levels") == 3
        and selected.get("packet_address_reuse_prefix")
        and selected.get("select_choice") in {"optimize", "vselect"}
        and not selected.get("address_forms")
    ):
        selected, receipt["address_cover"] = choose_address_cover(selected)
    return selected, receipt


def packet_candidates(layouts, select_choice):
    """Complete native layout and consumer alternatives, before scheduling."""
    candidates = [({}, [], "original")]
    for layout in layouts:
        shallow = bool(layout["shallow_packet_groups"])
        deep = layout["packet_levels"] if layout["packet_groups"] else 0
        carried = layout["deep_pointer_mode"] == "window-flow"
        linked = layout["packet_address_reuse_prefix"] is not None
        name = f"sibling={shallow}/descendant={deep}/carry={carried}/linked={linked}"
        candidates.append((layout, [], name))
        if shallow and not deep and select_choice in {"optimize", "vselect"}:
            candidates.append((layout, _STRIDED, f"{name}/strided"))
        if deep == 3:
            candidates.extend([(layout, _BANK, f"{name}/bank"), (layout, _BANK + _CLEANUP, f"{name}/bank-cleanup")])
            if shallow and linked:
                candidates.append((layout, _AFFINE_BANK + _LATE_CLEANUP, f"{name}/affine-bank-cleanup"))
                if select_choice in {"optimize", "vselect"}:
                    strided = _AFFINE_BANK + _STRIDED
                    fused = strided + ["pack-xor"] + _LATE_CLEANUP
                    candidates.extend(
                        [
                            (layout, strided + _LATE_CLEANUP, f"{name}/affine-bank-strided"),
                            (layout, fused, f"{name}/affine-bank-fused"),
                            (
                                dict(layout, packet_grandchild_shared_sink=True, relax_dead_sink_waw=True),
                                fused,
                                f"{name}/affine-bank-fused-shared",
                            ),
                            (
                                dict(layout, packet_grandchild_shared_sink=True, relax_dead_sink_waw=True),
                                ["cancel-xor-masks", *fused],
                                f"{name}/affine-bank-fused-shared-cancel",
                            ),
                        ]
                    )

    return candidates


def choose_address_cover(options):
    """Price the discovered mixed form against the same already selected layout."""
    mixed = [*(options.get("transform") or ()), "packet-address-mixed"]
    candidates = [({}, [], "original"), ({}, mixed, "mixed")]
    return _screen(options, candidates, json.loads(options["run_options_json"]), "auto_packet_address_cover", {})


def choose_xor_masks(options):
    if any(
        options.get(key)
        for key in ("transform", "transform_plan", "per_section_optimize_secs", "emit_only", "subprogram_json")
    ):
        raise ValueError("automatic XOR masks require an ordinary whole-program build without a separate transform")
    candidates = [({}, [], "original"), ({}, ["cancel-xor-masks"], "cancel")]
    return _screen(options, candidates, json.loads(options["run_options_json"]), "auto_xor_masks", {})


def choose_cached_pair_high(options, *, score=None):
    """Place both native ways to supply a cached pair's high value."""
    original = options["cached_pair_high"]
    alternates = {"sum": "broadcast", "broadcast": "sum"}
    if original not in alternates:
        raise ValueError("cached pair-high mode must be sum or broadcast")
    alternate = alternates[original]
    candidates = [
        ({}, [], original),
        ({"cached_pair_high": alternate}, list(options.get("transform") or ()), alternate),
    ]
    return _screen(
        options, candidates, json.loads(options["run_options_json"]), "auto_cached_pair_high", {}, score=score
    )


def _screen(options, candidates, metadata, receipt_key, fields, *, score=None):
    import scheduler_rs

    trials = []
    variants = []
    for layout, rules, name in candidates:
        updates = dict(layout, transform=rules) if layout or rules else {}
        variant = dict(options, **updates)
        variant_metadata = dict(metadata, **updates)
        # Only the selected layout gets the final CP-SAT solve and its report.
        trial = dict(
            variant, use_cpsat=False, window_contract_json=None, broadcast_reload_limit=0, force_broadcast_reload=False
        )
        trial_metadata = {
            k: v
            for k, v in variant_metadata.items()
            if k not in ("broadcast_reload_limit", "force_broadcast_reload", "window_contract")
        }
        if options["use_cpsat"]:
            if trial.get("greedy_alt_policy") == "tag":
                trial["greedy_alt_policy"] = trial_metadata["greedy_alt_policy"] = "off"
            trial["greedy_const_policy"] = "default"
            if not options["cpsat_split_shift_hint"]:
                trial["greedy_split_shift"] = False
        variants.append((variant, variant_metadata))
        try:
            tape, stats = scheduler_rs.build_tick_tock_kernel_ssa(
                **dict(
                    trial,
                    force_zero_gap=None,
                    enable_scratch_tightening=None,
                    output_json=None,
                    export_error_json=False,
                    speculative_build=True,
                    run_options_json=json.dumps(trial_metadata),
                    verbose=False,
                )
            )
        except (scheduler_rs.ScratchBudgetExceeded, scheduler_rs.ScratchAllocationFailed) as error:
            trials.append(
                {
                    "name": name,
                    "cycles": None,
                    "budget_exceeded": isinstance(error, scheduler_rs.ScratchBudgetExceeded),
                    "allocation_failed": isinstance(error, scheduler_rs.ScratchAllocationFailed),
                    "reason": str(error.args[0]),
                }
            )
            continue
        issues = Counter()
        for bundle in tape:
            issues.update({engine: len(slots) for engine, slots in bundle.items()})
        result = {
            "name": name,
            "cycles": stats["cycles"],
            "peak_live_words": stats["peak_live"],
            "budget_exceeded": stats["budget_exceeded"],
            "issues": dict(issues),
            "arithmetic_lanes": issues["alu"] + VLEN * issues["valu"],
            "fixed_issue_floor": fixed_issue_floor(issues),
            "transform_sites": dict(stats["transform_sites"]),
        }
        if score is not None and not stats["budget_exceeded"]:
            try:
                result["selection_cycles"] = score(tape)
            except (OSError, ValueError) as error:
                result["selection_refused"] = str(error)
        trials.append(result)
    admitted = [
        i
        for i, trial in enumerate(trials)
        if trial["cycles"] is not None and not trial["budget_exceeded"] and "selection_refused" not in trial
    ]
    # A failed allocation rejects this trial only. If there is no physical
    # witness, let the caller's ordinary native pipeline handle the original.
    winner = min(admitted, key=lambda i: (trials[i].get("selection_cycles", trials[i]["cycles"]), i)) if admitted else 0
    picked, picked_metadata = variants[winner]
    receipt = dict(fields, selected=trials[winner]["name"], trials=trials)
    picked_metadata[receipt_key] = receipt
    return dict(picked, run_options_json=json.dumps(picked_metadata)), receipt
