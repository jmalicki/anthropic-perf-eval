"""Shared kernel build argument group and kwargs for Rust.

Use add_kernel_build_args(parser) to add options to any argparse parser.
Use args_to_build_kwargs(args, **overrides) to get kwargs for scheduler_rs.build_tick_tock_kernel_ssa.
Callers do: instrs, stats = scheduler_rs.build_tick_tock_kernel_ssa(**args_to_build_kwargs(args))

Rust rejects unknown kwargs via PyO3. Both generate_ssa_kernel.py and bisection scripts import from here.
"""

import argparse
from collections.abc import Callable
import dataclasses
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any, Optional

# Pause observability a kernel must provide (--execution-contract). The binding also accepts
# BINDING_ONLY_EXECUTION_CONTRACTS (a legacy fallback), which the CLI does not offer.
EXECUTION_CONTRACTS = ("per-yield-wrapped", "per-yield", "graded")
BINDING_ONLY_EXECUTION_CONTRACTS = ("per-yield-postpass",)

DEFAULT_SCHEDULER_JSON = "scheduler_output.json"
RELAXED_SCHEDULER_JSON = "scheduler_output_relaxed_scratch.json"
NORMAL_KERNEL_PATHS = {
    "kernel_to_validate.json",
    "kernel_upstream_check.json",
    "scheduler_output_upstream_check.json",
    DEFAULT_SCHEDULER_JSON,
}

# Mirrors of DEFAULT_GREEDY_* in scheduler_rs/src/kernel_builder/config.rs.
DEFAULT_GREEDY_STAGGER_CYCLES = 12
DEFAULT_GREEDY_GROUPS_IN_FLIGHT = 16

# Machine scratch size (problem.SCRATCH_SIZE) and the size used for --no-scratch-constraint
# (UNBOUNDED_SCRATCH_WORDS in scheduler_rs/src/kernel_builder/config.rs).
MACHINE_SCRATCH_SIZE = 1536
UNBOUNDED_SCRATCH_WORDS = 1 << 20


def scratch_settings(get) -> tuple:
    """Effective (scratch_size, scratch_constraint) for the relaxed-scratch options.

    get: option lookup (name, default) -> value, as in args_to_build_kwargs.

    Returns (words the greedy and the allocator may use, whether CP-SAT models scratch).
    """
    constraint = get("scratch_constraint", True)
    size = get("scratch_budget_override")
    if size is None:
        size = MACHINE_SCRATCH_SIZE if constraint else UNBOUNDED_SCRATCH_WORDS
    return size, constraint


def is_relaxed_scratch(scratch_size: int, scratch_constraint: bool) -> bool:
    """True when the kernel would not be valid on the machine's 1,536-word scratch."""
    return scratch_size > MACHINE_SCRATCH_SIZE or not scratch_constraint


def n_nodes_for_height(forest_height: int) -> int:
    """Node count of the forest, matching problem.Tree.generate(height).

    A tree of height h has levels 0..h, so 2**(h+1) - 1 nodes (2047 for height 10).
    """
    return (1 << (forest_height + 1)) - 1


_n_nodes = n_nodes_for_height


# ----------------------------------------------------------------------------
# CP-SAT tuning switches (kept together, apart from the other option helpers)
# ----------------------------------------------------------------------------

def _early_stagger(text):
    """K:S for --greedy-early-stagger: K >= 1 groups, S >= 0 cycles."""
    try:
        k, sep, c = text.partition(":")
        k, c = int(k), int(c)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected K:S (two integers), got {text!r}")
    if not sep or k < 1 or c < 0:
        raise argparse.ArgumentTypeError(f"expected K:S with K >= 1 and S >= 0, got {text!r}")
    return (k, c)


def _issue_hint_target(text: str):
    if text.lower() == "auto":
        return "auto"
    value = int(text)
    if value < 0:
        raise argparse.ArgumentTypeError("expected auto or a nonnegative makespan")
    return value


def _head_windows(text: str) -> tuple:
    """`W:N`: N head windows of W cycles (W >= 1, N >= 0)."""
    try:
        width, count = (int(part) for part in text.split(":"))
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected W:N, got {text!r}") from None
    if width < 1 or count < 0:
        raise argparse.ArgumentTypeError(f"expected W >= 1 and N >= 0, got {text!r}")
    return width, count


def window_contract_spec(get) -> Optional[dict]:
    """The window spec `--window-contract` hands the binding (WindowProbeSpec), or None."""
    if not get("window_contract", False):
        # The parser suppresses absent options. A supplied value still requires the
        # contract even when it equals the default used by a contract build.
        for suffix in ("head", "tail", "dtime", "workers", "report", "warm_start"):
            name = f"window_contract_{suffix}"
            if get(name) is not None:
                raise ValueError(f"--{name.replace('_', '-')} needs --window-contract")
        return None
    if get("use_greedy", False):
        raise ValueError("--window-contract replaces the whole-program CP-SAT solve; it cannot run with --use-greedy")
    width, count = get("window_contract_head", (60, 3))
    return {
        "output": get("window_contract_report", "window_contract.json"),
        "deterministic_time": get("window_contract_dtime", 30.0),
        "workers": get("window_contract_workers", 2),
        "sweep": False,
        "rolling": False,
        "contract": {"head_window": width, "head_count": count, "tail_window": get("window_contract_tail", 120)},
        "warm_start_only": get("window_contract_warm_start"),
    }


def _positive_int(text: str) -> int:
    """argparse type: an integer greater than zero."""
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not an integer: {text!r}") from None
    if value < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1, got {text!r}")
    return value


def _slack_or_none(text: str):
    """argparse type: a non-negative integer, or 'none' to switch the cap off."""
    if text.strip().lower() in ("none", "off"):
        return "none"
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected a non-negative integer or 'none', got {text!r}") from None
    if value < 0:
        raise argparse.ArgumentTypeError(f"must be 0 or more (or 'none'), got {text!r}")
    return value


def _name_list(text: str) -> list:
    """argparse type: comma-separated names, e.g. subsolver names. Blank entries are dropped."""
    return [name.strip() for name in text.split(",") if name.strip()]


def _worker_count(text: str) -> int:
    """argparse type: a CP-SAT worker count (OR-Tools 9.15 accepts 1 to 10000)."""
    value = _positive_int(text)
    if value > 10000:
        raise argparse.ArgumentTypeError(f"must be at most 10000, got {text!r}")
    return value


# CP-SAT tuning switches for the full-kernel solve: (argparse dest / override name, CpsatTuning key).
# An option left at None is not sent, so the Rust default applies; scheduler_rs.resolve_cpsat_tuning
# fills in the defaults for run_options. Defaults live in one place (CpsatTuning::default in Rust).
# The string "none" is sent as JSON null (an option that is switched off rather than left unset).
CPSAT_TUNING_OPTIONS = [
    ("cpsat_workers", "workers"),
    ("cpsat_interleave", "interleave_search"),
    ("cpsat_subsolvers", "subsolvers"),
    ("cpsat_extra_subsolvers", "extra_subsolvers"),
    ("cpsat_ignore_subsolvers", "ignore_subsolvers"),
    ("cpsat_objective", "objective"),
    ("cpsat_greedy_alap_slack", "greedy_alap_slack"),
    ("cpsat_horizon_max_latency", "horizon_at_least_max_latency_path"),
    ("cpsat_horizon_num_ops", "horizon_at_least_num_ops"),
    ("cpsat_makespan_interval", "makespan_interval"),
    ("cpsat_compact_precedence", "compact_precedence"),
    ("cpsat_push_tasks_toward_start", "push_all_tasks_toward_start"),
    ("cpsat_cumulative_propagators", "cumulative_propagators"),
    ("cpsat_ttef_max_intervals", "timetable_edge_finding_max_intervals"),
    ("cpsat_lane_model", "lane_model"),
    ("cpsat_lane_compaction", "lane_compaction"),
    ("cpsat_linearization_level", "linearization_level"),
    ("cpsat_probing_level", "probing_level"),
    ("cpsat_makespan_rows", "makespan_rows"),
    ("debug_ablation", "debug_ablation"),
    ("cpsat_pooled_issue_flow_weight", "pooled_issue_flow_weight"),
    ("cpsat_pooled_issue_window", "pooled_issue_window"),
    ("cpsat_vector_literal_splats", "vector_literal_splats"),
    ("cpsat_boolean_select_fma", "boolean_select_fma"),
    ("cpsat_factored_shallow_addresses", "factored_shallow_addresses"),
    ("cpsat_cursor_mask_choice", "cursor_mask_choice"),
    ("cpsat_supplied_affine_select", "supplied_affine_select"),
    ("cpsat_carrier_rebias", "carrier_rebias"),
    ("cpsat_compact_child_staging", "compact_child_staging"),
    ("cpsat_alternating_splat", "alternating_splat"),
    ("cpsat_affine_bit_join", "affine_bit_join"),
    ("cpsat_packet_full_bias_choices", "packet_full_bias_choices"),
    ("cpsat_affine_select", "affine_select"),
    ("cpsat_affine_select_loaded", "affine_select_loaded"),
    ("cpsat_loaded_address_field_choice", "loaded_address_field_choice"),
    ("cpsat_affine_displacement_choice", "affine_displacement_choice"),
    ("cpsat_unit_fma_choice", "unit_fma_choice"),
    ("cpsat_packed_xor_choice", "packed_xor_choice"),
    ("cpsat_packet_payload_choice", "packet_payload_choice"),
    ("cpsat_resident_scalar_const", "resident_scalar_const"),
    ("cpsat_constant_materialization", "constant_materialization"),
    ("cpsat_shared_constant_dag", "shared_constant_dag"),
    ("cpsat_gather_pack_choice", "gather_pack_choice"),
    ("cpsat_select_precedence_pairs", "select_precedence_pairs"),
    ("cpsat_flow_pair_bound", "flow_pair_bound"),
    ("cpsat_guarded_flow_service", "guarded_flow_service"),
    ("cpsat_terminal_store_bound", "terminal_store_bound"),
    ("cpsat_fork_join_lags", "fork_join_lags"),
    ("cpsat_issue_hint_target", "issue_hint_target"),
    ("cpsat_symmetry_rows", "symmetry_rows"),
    ("cpsat_random_seed", "random_seed"),
    ("choice_restrictions", "choice_restrictions"),
    ("cpsat_makespan_lower_bound", "makespan_lower_bound"),
]

# Tuning keys whose value "none" is an enum variant, not "switched off" (JSON null).
ENUM_TUNING_KEYS = {"symmetry_rows"}

CPSAT_LANE_MODELS = ["free", "sorted", "pinned", "sorted-pinned"]

CUMULATIVE_PROPAGATORS = ["overload_checker", "timetable_edge_finding", "hard_precedences"]


def _choice_restrictions_file(path: str) -> dict:
    """Parse a manual forcing for oracle enumeration."""
    try:
        with open(path) as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise argparse.ArgumentTypeError(f"cannot read {path}: {e}")
    if not isinstance(data, dict):
        raise argparse.ArgumentTypeError(f"{path}: expected a JSON object")
    scope = data.get("scope")
    legacy_proof = isinstance(scope, str) and "; U=" in scope.partition("; instance sha256 ")[2]
    if {"instance_sha256", "refused", "restrictions", "certified"} & data.keys() or legacy_proof:
        raise argparse.ArgumentTypeError(
            f"{path}: saved count-bounds certificates cannot be verified against this emission; "
            "use --count-bounds to derive a fresh certificate")
    unknown = set(data) - {"fix_not", "count_rows", "scope"}
    if unknown:
        raise argparse.ArgumentTypeError(f"{path}: unknown keys {sorted(unknown)}")
    return {**data, "scope": "manual forcing (not certified)"}


def certified_lower_bound(path: str) -> dict:
    """Read a time-indexed bound certificate (scripts/research/time_indexed_bound.py --certify
    --json PATH) into CpsatTuning's makespan_lower_bound. Only a certificate whose exact check
    passed (infeasibility at bound - 1 shown with integer Farkas multipliers) is accepted; the
    LP's own float solve is never trusted for the value."""
    import hashlib

    try:
        raw = open(path, "rb").read()
        data = json.loads(raw)
    except (OSError, ValueError) as e:
        raise argparse.ArgumentTypeError(f"cannot read {path}: {e}")
    if data.get("scratch_budget"):
        raise argparse.ArgumentTypeError(
            f"{path}: the CP-SAT makespan floor requires a certificate computed without --scratch-budget"
        )
    cert = data.get("certificate") or {}
    bound, at = data.get("lp_bound"), data.get("certificate_at")
    if not (cert.get("valid") is True and isinstance(bound, int) and at == bound - 1 and data.get("ssa_sha256")):
        raise argparse.ArgumentTypeError(
            f"{path}: not a checked certificate (need lp_bound, certificate_at = lp_bound - 1, a valid "
            "certificate and ssa_sha256; run time_indexed_bound.py with --certify)")
    return {"value": bound, "certificate_sha256": hashlib.sha256(raw).hexdigest(), "ssa_sha256": data["ssa_sha256"]}


def _propagator_list(text: str) -> list:
    """argparse type: comma-separated cumulative propagator names; 'all' means every one."""
    names = _name_list(text)
    if names == ["all"]:
        return list(CUMULATIVE_PROPAGATORS)
    unknown = [name for name in names if name not in CUMULATIVE_PROPAGATORS]
    if unknown:
        raise argparse.ArgumentTypeError(
            f"unknown cumulative propagator(s) {unknown}; valid: all, {', '.join(CUMULATIVE_PROPAGATORS)}")
    return names


# ----------------------------------------------------------------------------

def _get_git_sha() -> Optional[str]:
    """Return git HEAD SHA (short) or None."""
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=2,
        )
        if out.returncode == 0 and out.stdout:
            return out.stdout.strip()[:12]
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass
    return None


def _positive_finite_float(text: str) -> float:
    """argparse type: a float that is finite and greater than zero."""
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {text!r}") from None
    if not (math.isfinite(value) and value > 0):
        raise argparse.ArgumentTypeError(f"must be a positive finite number, got {text!r}")
    return value


def _non_negative_int(text: str) -> int:
    """argparse type: an integer greater than or equal to zero."""
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not an integer: {text!r}") from None
    if value < 0:
        raise argparse.ArgumentTypeError(f"must be zero or more, got {text!r}")
    return value


# =============================================================================
# Emission options
# =============================================================================
# What ops the kernel contains (docs/EMISSION_ABLATION.md). Kept apart from the scheduler
# options: this dict is the single list of them (name -> default) for the CLI, run_options,
# the binding kwargs and the run header, and add_emission_args is their only argparse block.
EMISSION_DEFAULTS = {
    "merge_hash_stages": False,
    "index_form": "zero-based",
    "prune_dead_index": False,
    "values_only": True,
    "cached_select": "standard",
    "select_bit_source": "index",
    "depth4_select_rounds": "all",
    # Per round and group tree-access encodings (solver/emission_plan.py): a path, a plan dict,
    # or an expanded list. Passed to the binding expanded; None = choose from the flags above.
    "emission_plan": None,
    "packet_groups": 0,
    "packet_levels": 2,
    "packet_records": None,
    "packet_third_level_groups": None,
    "packet_layout": "packed",
    "packet_strided_select": None,
    "packet_strided_selects": None,
    "raw_root_groups": 0,
    "shallow_packet_groups": [],
    "packet_family_exclude": [],
    "early_branch_bit_groups": None,
    "affine_packet_limit": None,
    "pointer_immediate_limit": 0,
    "retain_index_header_lane": False,
    "two_bit_path_prefix": None,
    # Address form per three-bit packet address site (scheduler_rs transform/address_forms.rs):
    # "a" (emitted), "b" or "c". Keyed by the site's round and group, "r<R>.g<G>" (stable under
    # emission changes), or, legacy, by the address op's destination VReg id (int). None/{} = off.
    "address_forms": None,
    "reassociate_gather_xor": False,
    "cached_pair_high": "sum",
    "index_early_terms": "none",
    "select_xor_pushdown": "none",
    # Rewrite rules applied to the finished SSA program before scheduling (list of names, in
    # order); None = none. They read only the ops (scheduler_rs/src/kernel_builder/transform/),
    # except "tree-access", which selects among alternatives the emitter built for it.
    "transform": None,
    # The plan of `--transform tree-access`, in the forms of "emission_plan" (passed to the
    # binding expanded); None without that transform.
    "transform_plan": None,
    "route_lane_site": None,
    "route_lane_sites": None,
    "pack_xor_prefix": None,
    "child_arm_banks": None,
    "packet_grandchild_bank_limit": None,
    "packet_grandchild_bank_sites": None,
    "packet_grandchild_shared_sink": False,
    "packet_bank_payload_select_groups": None,
    "packet_bank_register_select_groups": None,
    "packet_grandchild_reload_banks": None,
    "packet_grandchild_cpsat_choice": False,
    "packet_grandchild_cpsat_seed_bounded": False,
    "packet_child_shared_bank_sites": None,
    "packet_child_dedicated_bank": False,
    "packet_child_exchanged_bank_sites": None,
    "relax_dead_sink_waw": False,
    "broadcast_reload_limit": 0,
    "force_broadcast_reload": False,
    "allow_ordered_store_ties": False,
    "shared_route": None,
    "deep_pointer_mode": "off",
    "deep_pointer_prefix": None,
    "deep_pointer_scalar_payload": None,
    "encoded_gather_depth": None,
    "encoded_gather_in_place": False,
    "packet_address_reuse_prefix": None,
    "packet_address_flow_bias": False,
    "packet_address_full_bias_sites": None,
    "pure_cse_classes": None,
    "pure_cse_signature": None,
}


# Names --transform accepts (scheduler_rs TransformKind::as_str, in declaration order).
TRANSFORM_RULES = ["hash-merge", "prune-index", "values-only", "select-bits-path", "mirror-index",
                   "reassociate-gather-xor", "index-early-final", "index-early-first-gather",
                   "select-xor-pushdown-first-pass", "select-xor-pushdown-all", "early-branch-bit", "early-select-bit", "tree-access",
                   "memory-forward", "loaded-address-field", "collected-field-select-delta", "parallel-mux-delta", "parallel-mux-fma", "collected-field-select-fma",
                   "coalesce-loads", "memory-bank-select", "memory-bank-select-force-one",
                   "snapshot-table", "route-lanes-scratch-one", "route-lanes-bank-one", "fused-load-window", "affine-packet-address", "affine-bit-join", "affine-displacement", "two-bit-path", "route-lanes-bank-sites", "pure-cse", "late-pure-cse", "address-cse", "unit-scale-fma", "observed-vload-lanes", "resident-vector-literal", "pack-xor", "pack-xor-strided", "cancel-xor-masks", "packet-address-mixed", "packet-grandchild-bank", "shared-route", "header-read", "header-load-forward", "pointer-increments", "dead-vstore-padding",
                   "compact-child-staging", "vector-constants", "vector-constants-choice", "hash-tail-fold"]


_SITE_KEY = re.compile(r"r([0-9]+)\.g([0-9]+)")


def address_form_key(key):
    """Return a canonical site key or integer legacy destination VReg id."""
    site = _SITE_KEY.fullmatch(key) if isinstance(key, str) else None
    if site:
        round_, group = map(int, site.groups())
        if max(round_, group) <= 0xFFFFFFFF:
            return address_form_site_key(round_, group)
    text = key[1:] if isinstance(key, str) and key.startswith("v") else key
    if type(text) is int or (isinstance(text, str) and text.isascii() and text.isdecimal()):
        dest = int(text)
        if 0 <= dest <= 0xFFFFFFFF:
            return dest
    raise ValueError(f"invalid address_forms key {key!r}: expected r<round>.g<group> or a destination VReg id")


def address_form_site_key(round_, group):
    return f"r{round_}.g{group}"


def _address_forms_arg(text):
    if os.path.exists(text):
        with open(text) as f:
            data = json.load(f)
    else:
        data = json.loads(text)
    if not isinstance(data, dict):
        raise argparse.ArgumentTypeError("--address-forms expects a JSON object")
    return data

def add_emission_args(parser: argparse.ArgumentParser) -> argparse._ArgumentGroup:
    """Add the emission options to parser. Returns the argument group."""
    group = parser.add_argument_group(
        "Emission options",
        "Choose the output contract, tree access and SSA rewrites. The benchmark observes the final "
        "values. See docs/EMISSION_ABLATION.md.")
    group.add_argument("--merge-hash-stages", action="store_true", default=EMISSION_DEFAULTS["merge_hash_stages"],
                       help="Emit hash stages 2 and 3 as two multiply_adds and an XOR: 10 vector ops per "
                            "hash instead of 11 (proof: R8-hash-stage-merge)")
    group.add_argument("--index-form", choices=["zero-based", "mirrored"], default=EMISSION_DEFAULTS["index_form"],
                       help="Tree index representation between rounds. mirrored tracks n = L_d - idx (position "
                            "in the level from the right): index update in 2 vector ops instead of 3, 1 at depth 0 "
                            "(no multiply_add) and none in the wrap round; initial indices are assumed 0 and "
                            "not loaded "
                            "(proofs: R9 to R11)")
    group.add_argument("--prune-dead-index", action="store_true", default=EMISSION_DEFAULTS["prune_dead_index"],
                       help="Zero-based index form: do not emit index work whose result is known. At depth 0 "
                            "every index is 0, so the update needs no multiply_add and the initial indices are "
                            "not loaded; the wrap round shares one zero vector. Output unchanged (proof: "
                            "R12-index-update-from-root). No effect with --index-form mirrored, which has none "
                            "of this work")
    group.add_argument("--execution-contract", dest="execution_contract", default="per-yield-wrapped",
                       choices=list(EXECUTION_CONTRACTS),
                       help="Pause observability (default: %(default)s). per-yield-wrapped: "
                            "the schedule between a leading and a trailing standalone `pause` bundle "
                            "(2 cycles). graded: no pause (the upstream tests run enable_pause=False and compare only "
                            "the final memory); 2 cycles shorter, but a per-yield harness (perf_takehome, "
                            "enable_pause=True) cannot step it. per-yield: one SSA FLOW pause, ordered before "
                            "compared stores, is placed by the scheduler and serves both reference yields. "
                            "The binding also supports per-yield-postpass, a legacy fallback that places one "
                            "pause after scheduling or adds a leading standalone bundle")
    group.add_argument("--no-pause", dest="execution_contract", action="store_const", const="graded",
                       help="Alias of --execution-contract graded")
    group.add_argument("--memory-contract", dest="memory_contract", default=None, metavar="SPEC",
                       help="Which input memory the kernel may leave overwritten (docs/EXECUTION_CONTRACT.md): "
                            "PRESET[,REGION=preserved|preserved/no-restore|may-overwrite...][,layouts=all|frozen7|local8|frozen7+local8]. Presets: "
                            "frame-preserving (default: header and tree intact, a borrow restored on every path "
                            "allowed; the index array under values-only and the extra room may change) and graded "
                            "(only the output values are observed). Recorded in the scheduler JSON and the saved "
                            "kernel; --validate checks every preserved region on both header layouts. Default: "
                            "the emission plan's memory_contract, else frame-preserving")
    output = group.add_mutually_exclusive_group()
    output.add_argument("--values-only", dest="values_only", action="store_true", default=argparse.SUPPRESS,
                        help="produce output values and eliminate dead final index stores (benchmark default)")
    output.add_argument("--full-output", dest="values_only", action="store_false", default=argparse.SUPPRESS,
                        help="produce and check both output values and final indices")
    group.add_argument("--cached-select", choices=["standard", "bits", "bits-flow", "mobius"],
                       default=EMISSION_DEFAULTS["cached_select"],
                       help="Node selection on the cached tree levels (depth 0 to --tree-reduce-max-depth). bits: "
                            "select tree driven by the branch bits over node constants that already carry the "
                            "deferred hash constant (no compare, root broadcast or XOR per group); leaf selects "
                            "are multiply_adds, the selects above them go to flow or the vector ALU as the "
                            "scheduler chooses. bits-flow: the leaf selects are scheduler's choice too, so all "
                            "2^d - 1 can use the flow engine. mobius: the same table as 2^d - 1 multiply_adds, "
                            "no flow ops (proofs: R13, R14)")
    group.add_argument("--select-bit-source", choices=["index", "path"], default=EMISSION_DEFAULTS["select_bit_source"],
                       help="With --cached-select bits|bits-flow|mobius: where the bits of earlier rounds come "
                            "from. index (default) extracts the older bits used at depths 3 and 4 from the index (2 "
                            "vector ops per group at depth 3, 4 at depth 4; one more for a zero-based index); the "
                            "newest bit and, at depth 2, the depth-0 bit are still read directly. path keeps "
                            "every bit live until the select: no ops, but 8 scratch words per group and earlier "
                            "round, which can exceed the scratch budget (proof: R15-bits-from-index)")
    group.add_argument("--depth4-select-rounds", choices=["all", "after-wrap"],
                       default=EMISSION_DEFAULTS["depth4_select_rounds"],
                       help="With --tree-reduce-max-depth 4: which visits of tree level 4 select among the 16 "
                            "cached nodes instead of gathering. all (default): every visit (rounds 4 and 15 of "
                            "16). after-wrap: only visits after the first wrap (round 15); round 4 gathers. "
                            "Selecting costs 15 selects per group and saves 8 loads per group")
    group.add_argument("--raw-root-groups", type=int, default=None, metavar="N",
                       help="consume the raw input and raw root for the first N vector groups in round zero "
                            "(overrides raw_root_groups in the emission plan; default 0)")
    group.add_argument("--reassociate-gather-xor", action="store_true",
                       default=EMISSION_DEFAULTS["reassociate_gather_xor"],
                       help="Gather rounds: XOR the deferred hash constant into the value, not the loaded node: "
                            "val ^ (node ^ K) = (val ^ K) ^ node, so one XOR instead of two follows the load "
                            "(same op count; proof: R16-gather-xor-reassociation; docs/CRITICAL_PATH.md)")
    group.add_argument("--cached-pair-high", choices=["sum", "broadcast"],
                       default=EMISSION_DEFAULTS["cached_pair_high"],
                       help="bits-flow cached-level leaf pairs: sum (default) builds high = base + delta and "
                            "always emits the delta; broadcast builds high = vbroadcast(node) and emits the "
                            "delta only for bits leaves (9 lanes, 2 ops fewer per pair; R5)")
    group.add_argument("--early-branch-bit-groups", type=int, nargs="+",
                       help="With --transform early-branch-bit or early-select-bit, choose one group prefix per branch round")
    group.add_argument("--index-early-terms", choices=["none", "final", "first-gather"],
                       default=EMISSION_DEFAULTS["index_early_terms"],
                       help="Mirrored index only: write consumers of n' = 2n + bit as madd(n, -2, V) - bit, so "
                            "only one op follows the newest branch bit. 'final': the final index store (same op "
                            "count); 'first-gather': also each group's first gather address after rounds "
                            "without a gather (+1 op per such gather). Proof: R17-index-early-terms")
    group.add_argument("--select-xor-pushdown", choices=["none", "first-pass", "all"],
                       default=EMISSION_DEFAULTS["select_xor_pushdown"],
                       help="Push the round XOR below the top select of a cached-level select tree: "
                            "val ^ select(bit, hi, lo) = select(bit, val ^ hi, val ^ lo), one cycle off the "
                            "chain per select round, one more vector op per group and round; only where the top "
                            "is a SelectChoice (bits-flow; bits from depth 2). 'first-pass': rounds 0 to "
                            "forest_height, up to and including the first wrap round (the chain to the first gather). Proof: R18-select-xor-pushdown")
    group.add_argument("--shallow-packet-groups", type=int, nargs="*", default=None, metavar="N",
                       help="depth-3/4 packet group prefixes, one count per complete visit")
    group.add_argument("--auto-phase1", action=argparse.BooleanOptionalAction, default=False,
                       help="With --use-greedy, compare ordinary index, hash, cached select and bit-source "
                            "choices under the requested and wavefront policies. Keep the fastest build "
                            "(off by default). See run_options.auto_phase1 in the scheduler JSON.")
    group.add_argument("--auto-phase2", action=argparse.BooleanOptionalAction, default=False,
                       help="Use early CP-SAT to shortlist native packet bands for greedy placement")
    group.add_argument("--auto-phase3", action=argparse.BooleanOptionalAction, default=False,
                       help="Use early CP-SAT to shortlist connected packet records, addresses and consumers")
    group.add_argument("--auto-shortlist", type=_positive_int, default=6,
                       help="Maximum CP-SAT proposals per enabled packet phase (default 6)")
    group.add_argument("--auto-dtime", type=_positive_finite_float, default=2.0,
                       help="Total deterministic CP-SAT budget per enabled packet phase (default 2)")
    group.add_argument("--auto-xor-masks", action="store_true",
                       help="Compare the original and common-XOR-mask cancellation before scheduling the selected emission")
    group.add_argument("--auto-packet-band", action="store_true",
                       help="Place legal native sibling and descendant packet layouts, keeping the fastest ordinary or packet arm")
    group.add_argument("--auto-cached-pair-high", action="store_true",
                       help="Compare both cached-pair high recipes on the selected layout and keep the faster placement")
    group.add_argument("--auto-joint-packet-portfolio", action="store_true",
                       help="Discover and compare joint packet covers, mux cohorts and native child routing")
    group.add_argument("--packet-groups", type=int, default=None, metavar="N",
                       help="fetch a consecutive band starting at tree depth 5 with subtree packets for the first N vector groups "
                            "(overrides packet_groups in the emission plan; default 0)")
    group.add_argument("--packet-levels", type=int, choices=[2, 3], default=None,
                       help="Number of tree levels per deep packet (default 2)")
    group.add_argument("--packet-third-level-groups", type=int, metavar="N", default=None,
                       help="Reuse depth 7 for min(N, packet_groups) deep packet groups (default all)")
    group.add_argument("--packet-strided-select", nargs=3, type=int, metavar=("ROUND", "GROUP", "PARITY"),
                       help="Use a demanded packet select at this child-first packet site (parity 2 uses both)")
    group.add_argument("--packet-strided-site", dest="packet_strided_selects", action="append",
                       nargs=3, type=int, metavar=("ROUND", "GROUP", "PARITY"),
                       help="Add a child-first packet choice at a site (repeat for several groups)")
    group.add_argument("--packet-layout", choices=["packed", "child-first", "aligned"], default=None,
                       help="Pack deep records contiguously or align each record to a vector (default packed)")
    group.add_argument("--emission-plan", default=EMISSION_DEFAULTS["emission_plan"], metavar="PATH",
                       help="JSON plan of the tree-access encoding (gather, bits, bits-flow, mobius) of every "
                            "group in every round, as written by scripts/emission_structure.py (format: "
                            "solver/emission_plan.py). Replaces --cached-select, --tree-reduce-max-depth and "
                            "--depth4-select-rounds for the tree access. See docs/EMISSION_STRUCTURE_MODEL.md")
    group.add_argument("--transform", action="append", choices=TRANSFORM_RULES, default=EMISSION_DEFAULTS["transform"],
                       metavar="RULE",
                       help="Rewrite the finished SSA program with RULE before scheduling (repeatable; applied in "
                            "order). hash-merge: find hash stages x = a*m + c; (x + d) ^ (x << k) from the ops "
                            "alone and rewrite them to (a*m + c+d) ^ (a*(m<<k) + (c<<k)), the program "
                            "--merge-hash-stages emits (proof: R8-hash-stage-merge-general; with --merge-hash-stages "
                            "there is nothing left to merge and it warns). prune-index: share the wrap "
                            "round's zero vector and replace multiply_adds with a factor shown to be 0 (the index "
                            "update at depth 0) by their addend, assuming the input indices start at 0; the initial "
                            "index load then dies (proofs: R12). values-only: declare the final indices unobserved, "
                            "so the index stores stop being roots and dead code elimination does the rest; "
                            "validation then compares values only. select-bits-path: a bit-driven tree access "
                            "at depth 3 or more reads the earlier branch bits instead of extracting them from the "
                            "index (the program --select-bit-source path emits; fewer ops, more scratch), from "
                            "forms proved on the ops, assuming the input indices start at 0 (proofs: R15). "
                            "mirror-index: rewrite every index value of a zero-based program to the mirrored "
                            "form n = L_d - idx (the program --index-form mirrored emits), or none if some index "
                            "use is not one of the proved forms, assuming the input indices start at 0 (proofs: R10, "
                            "R15). reassociate-gather-xor: val ^ (node ^ K) as (val ^ K) ^ node at every gather, the "
                            "program --reassociate-gather-xor emits (proof: R16). index-early-final: the final index "
                            "conversion V - (2n + bit) as multiply_add(n, -2, V) - bit, the program "
                            "--index-early-terms final emits; index-early-first-gather: also each group's first "
                            "gather address, as --index-early-terms first-gather (proof: R17; both find sites only "
                            "with a mirrored index). select-xor-pushdown-first-pass / select-xor-pushdown-all: a "
                            "round XOR of the value with a SelectChoice only it reads becomes a SelectChoice of two "
                            "XORs, the programs --select-xor-pushdown first-pass / all emit (proof: R18; first-pass "
                            "= rounds 0 to forest_height by the ops' round labels; no site with --cached-select "
                            "standard, where the flag is an error). These rules assume nothing about the inputs. early-branch-bit computes the upcoming load address bit alongside the hash tail and early-select-bit applies the same identity to cached select predicates (proof: R19). "
                            "pure-cse reuses earlier equal pure computations. address-cse shares equal scalar addresses after "
                            "memory lowering. unit-scale-fma lowers proven unit multipliers after address placement. "
                            "observed-vload-lanes omits memory edges affecting only proven dead VLOAD columns. late-pure-cse repeats discovery after deferred packet "
                            "addresses are installed. memory-forward: replace an in-bounds scalar or vector reload after a matching store "
                            "with the stored SSA value. coalesce-loads: group adjacent scalar reads into an "
                            "in-bounds vector load when the memory version is unchanged. header-read: read the header pointers with one "
                            "vector load from the zero word (store-address readers keep a scalar re-load) and drop p + 0 address copies. "
                            "header-load-forward: reuse an earlier live header-vector lane in place of a redundant scalar load. "
                            "pointer-increments: rebase B + 8k addresses on an earlier address of B by a power-of-two step. tree-access: choose the tree access of every round and group as "
                            "--transform-plan says, giving the program --emission-plan emits for that plan: the "
                            "emitter writes the canonical program (gather at depths 1 to 4) with every alternative "
                            "built next to each site, and the transform selects among them. It must be the first "
                            "transform, needs --index-form mirrored (so it cannot be combined with mirror-index), "
                            "and is an error with --emission-plan, --cached-select, --depth4-select-rounds, "
                            "--reassociate-gather-xor, --index-early-terms or --select-xor-pushdown. Off by default. "
                            "memory-bank-select keeps qualifying vector selects under the conservative cost policy. "
                            "memory-bank-select-force-one materializes one qualifying site for experiments. "
                            "snapshot-table routes one packed row of scalar selects through saved and restored Tree packets. "
                            "route-lanes-scratch-one writes one select's producer lanes directly into vector "
                            "scratch (or use --route-lane-sites to choose a subset). route-lanes-bank-one uses scalar stores into restored output words "
                            "followed by a vector reload. route-lanes-bank-sites reports legal bank sites in "
                            "the schedule JSON's route_lane_report without editing SSA. "
                            "Use any memory-bank-select, snapshot-table, or route-lanes mode as the last transform. "
                            "fused-load-window: use in-tree windows for proved depth 8–10 mirrored gathers and "
                            "fold each lane extraction into a scalar XOR. Off by default")
    group.add_argument("--address-forms", dest="address_forms", type=_address_forms_arg, default=argparse.SUPPRESS,
                       help="Address form per three-bit packet address site: JSON object (or a path to one) "
                            "mapping a site key (r<round>.g<group>) or legacy destination VReg id to a, b, c, d or e "
                            "(count-bounds producer; "
                            "transform/address_forms.rs). Absent = the emitted program, byte-identical")
    group.add_argument("--two-bit-path-prefix", type=_non_negative_int, nargs="+",
                       help="Maximum eligible --transform two-bit-path sites per producing round.")
    group.add_argument("--affine-packet-limit", type=_non_negative_int, metavar="COUNT",
                       help="Maximum eligible sites for --transform affine-packet-address. Omit to use all sites.")
    group.add_argument("--pointer-immediate-limit", type=_non_negative_int, metavar="COUNT",
                       default=argparse.SUPPRESS,
                       help="Use FLOW add_imm at the first COUNT eligible Values addresses in pointer-increments.")
    group.add_argument("--retain-index-header-lane", action=argparse.BooleanOptionalAction, default=argparse.SUPPRESS,
                       help="Let index store addresses keep using the header-read vector lane.")
    group.add_argument("--pure-cse-classes", type=_non_negative_int, nargs="*",
                       help="IDs of expression classes to share. Supply an empty list to discover "
                            "classes while keeping the emitted program.")
    group.add_argument("--pure-cse-signature",
                       help="SSA signature from discovery, required with nonempty --pure-cse-classes.")
    group.add_argument("--packet-address-reuse-prefix", nargs="+", type=_non_negative_int,
                       default=argparse.SUPPRESS, metavar="COUNT",
                       help="Groups reusing an earlier packet address, one count per target round.")
    group.add_argument("--packet-address-flow-bias", action=argparse.BooleanOptionalAction, default=argparse.SUPPRESS,
                       help="Use a wider FLOW bias lookup when reusing a packet address for a three-bit tree entry.")
    group.add_argument("--encoded-gather-in-place", action=argparse.BooleanOptionalAction, default=None,
                       help="Use the tree level itself for the encoded gather, restoring all of its words after use.")
    group.add_argument("--encoded-gather-depth", type=int, metavar="DEPTH",
                       help="Gather a C5-adjusted tree level from consumed value storage; leave it unset for raw nodes.")
    group.add_argument("--deep-pointer-mode", choices=["off", "window", "window-flow", "scalar"],
                       help="Carry node or window pointers across consecutive gathers")
    group.add_argument("--deep-pointer-prefix", nargs="+", type=int, metavar="COUNT",
                       help="Number of eligible groups to begin a pointer chain per round")
    group.add_argument("--broadcast-reload-limit", type=_non_negative_int, default=0, metavar="COUNT",
                       help="Offer up to COUNT certified scalar broadcast reloads to whole-kernel CP-SAT.")
    group.add_argument("--force-broadcast-reload", action="store_true",
                       help=argparse.SUPPRESS)
    group.add_argument("--packet-grandchild-bank-limit", type=int, metavar="COUNT",
                       help="Maximum number of discovered packet-grandchild-bank sites")
    group.add_argument("--packet-child-exchanged-bank-sites", type=json.loads, metavar="JSON", default=argparse.SUPPRESS,
                       help="Exchange the leased windows between these child and grandchild routes.")
    group.add_argument("--packet-child-dedicated-bank", action=argparse.BooleanOptionalAction, default=argparse.SUPPRESS,
                       help="Give selected packet children a reload bank separate from the grandchild banks.")
    group.add_argument("--allow-ordered-store-ties", action=argparse.BooleanOptionalAction, default=argparse.SUPPRESS,
                       help="Allow overlapping STOREs to share a cycle in original write order.")
    group.add_argument("--relax-dead-sink-waw", action=argparse.BooleanOptionalAction, default=argparse.SUPPRESS,
                       help="Relax sink-only output dependencies before a proven unobserved restore.")
    group.add_argument("--packet-child-shared-bank-sites", type=json.loads, metavar="JSON", default=argparse.SUPPRESS,
                       help="Child selectors that borrow their grandchild bank, as [round, group] pairs.")
    group.add_argument("--packet-grandchild-shared-sink", action=argparse.BooleanOptionalAction, default=argparse.SUPPRESS,
                       help="Share a leased discard window across grandchild banks.")
    group.add_argument("--packet-grandchild-reload-banks", type=_positive_int, metavar="COUNT",
                       help="Maximum distinct reload banks for packet-grandchild-bank (four by default)")
    group.add_argument("--packet-grandchild-cpsat-choice", action=argparse.BooleanOptionalAction, default=None,
                       help="Choose the reload-bank allocation and child sites jointly with CP-SAT.")
    group.add_argument("--packet-grandchild-cpsat-seed-bounded", action=argparse.BooleanOptionalAction, default=None,
                       help="Use the seed's child count and source-order route overlap as policy limits.")
    group.add_argument("--packet-grandchild-bank-sites", type=json.loads, metavar="JSON",
                       help="Explicit grandchild bank sites as an array of [round, group] pairs")
    group.add_argument("--pack-xor-prefix", nargs="+", type=int, metavar="COUNT",
                       help="Number of discovered pack-xor sites to apply in each consumer round")
    group.add_argument("--shared-route", type=int, nargs=3, metavar=("FAMILY", "MASK", "SHARE"),
                       help="Select a discovered shared-route family, a payload mask, and sharing (0 or 1).")
    group.add_argument("--transform-plan", default=EMISSION_DEFAULTS["transform_plan"], metavar="PATH",
                       help="The plan --transform tree-access applies (same JSON format as --emission-plan; "
                            "required with that transform, an error without it)")
    group.add_argument("--route-lane-site", type=int, default=argparse.SUPPRESS, metavar="ORDINAL",
                       help="Choose an eligible one-site route by zero-based ordinal after earlier transforms. "
                            "Omit to choose the first eligible site.")
    group.add_argument("--route-lane-sites", type=_non_negative_int, nargs="*",
                       default=argparse.SUPPRESS, metavar="ORDINAL",
                       help="Choose distinct scratch route ordinals. Supply no ordinals for discovery.")
    return group


def resolve_emission_plan(plan, rounds: int, batch_size: int, forest_height: int, cached_select: str,
                          depth4_select_rounds: str):
    """The `emission_plan` value for the binding: `plan` (a path, plan dict or list) expanded to
    one encoding name per round and group, or None. Rejects combining a plan with the flags it
    replaces."""
    if plan is None:
        return None
    from solver.emission_plan import expand_plan, load_plan

    if cached_select != EMISSION_DEFAULTS["cached_select"] or depth4_select_rounds != EMISSION_DEFAULTS["depth4_select_rounds"]:
        raise ValueError("--emission-plan chooses the tree access of every round and group; "
                         "do not combine it with --cached-select or --depth4-select-rounds")
    if isinstance(plan, str):
        plan = load_plan(plan)
    return expand_plan(plan, rounds, batch_size // 8, forest_height)


def resolve_transform_plan(plan, transforms, rounds: int, batch_size: int, forest_height: int, emission_plan,
                           cached_select: str, depth4_select_rounds: str):
    """The `transform_plan` value for the binding: the plan of `--transform tree-access` (a path,
    plan dict or list) expanded to one encoding name per round and group, or None. Rejects a
    plan without the transform, the transform without a plan, and combining it with the emitter
    options that choose the same sites (they would be chosen twice)."""
    wanted = "tree-access" in (transforms or [])
    if plan is None:
        if wanted:
            raise ValueError("--transform tree-access needs a plan: --transform-plan PATH")
        return None
    if not wanted:
        raise ValueError("--transform-plan is the plan of --transform tree-access, which is not given "
                         "(for the emitter's plan use --emission-plan)")
    if (emission_plan is not None or cached_select != EMISSION_DEFAULTS["cached_select"]
            or depth4_select_rounds != EMISSION_DEFAULTS["depth4_select_rounds"]):
        raise ValueError("--transform tree-access chooses the tree access of every round and group from the "
                         "canonical emission; do not combine it with --emission-plan, --cached-select or "
                         "--depth4-select-rounds (the same sites would be chosen twice)")
    from solver.emission_plan import expand_plan, load_plan

    if isinstance(plan, str):
        plan = load_plan(plan)
    return expand_plan(plan, rounds, batch_size // 8, forest_height)


def emission_options(get) -> dict:
    """Every emission option with its value, read through `get(name, default)`. The emission
    plan comes back expanded (resolve_emission_plan)."""
    options = {name: get(name, default) for name, default in EMISSION_DEFAULTS.items()}
    limit = options["broadcast_reload_limit"]
    if type(limit) is not int or limit < 0:
        raise ValueError("broadcast_reload_limit must be a nonnegative integer")
    if options["force_broadcast_reload"] and not limit:
        raise ValueError("force_broadcast_reload requires a positive broadcast_reload_limit")
    if limit and get("use_greedy", False):
        raise ValueError("broadcast_reload_limit requires whole-kernel CP-SAT")
    plan = options["emission_plan"]
    if isinstance(plan, (str, os.PathLike)):
        from solver.emission_plan import load_plan
        plan = load_plan(plan)
    if options["transform"] is None and isinstance(plan, dict):
        options["transform"] = plan.get("transform")
    # The explicit rewrite needs index stores in its input to prove and remove them.
    if "values-only" in (options["transform"] or []) and get("values_only", None) is None:
        options["values_only"] = False
    terminal_transform = next(
        (name for name in reversed(options["transform"] or ()) if name not in ("late-pure-cse", "address-cse", "unit-scale-fma", "observed-vload-lanes", "resident-vector-literal")), None
    )
    missing = object()
    route_site = get("route_lane_site", missing)
    if route_site is missing:
        route_site = plan.get("route_lane_site") if isinstance(plan, dict) else None
    if route_site is not None and (type(route_site) is not int or route_site < 0):
        raise ValueError("route_lane_site must be a nonnegative integer or None")
    if route_site is not None and terminal_transform not in (
        "route-lanes-bank-one", "route-lanes-scratch-one",
    ):
        raise ValueError("route_lane_site requires a terminal one-site lane routing transform")
    options["route_lane_site"] = route_site
    route_sites = get("route_lane_sites", missing)
    if route_sites is missing:
        route_sites = plan.get("route_lane_sites") if isinstance(plan, dict) else None
    if route_sites is not None:
        if not isinstance(route_sites, (list, tuple)) or any(
            type(site) is not int or site < 0 for site in route_sites
        ) or len(set(route_sites)) != len(route_sites):
            raise ValueError("route_lane_sites must be a list of distinct nonnegative integers or None")
        if route_site is not None or terminal_transform != "route-lanes-scratch-one":
            raise ValueError("route_lane_sites requires terminal route-lanes-scratch-one without route_lane_site")
        route_sites = list(route_sites)
    options["route_lane_sites"] = route_sites
    for name in ("deep_pointer_mode", "deep_pointer_prefix", "encoded_gather_depth", "encoded_gather_in_place"):
        value = get(name, None)
        if value is None and isinstance(plan, dict):
            value = plan.get(name, plan.get("build_options", {}).get(name))
        options[name] = EMISSION_DEFAULTS[name] if value is None else value
    payload_sites = get("deep_pointer_scalar_payload", missing)
    if payload_sites is missing:
        payload_sites = plan.get("deep_pointer_scalar_payload", plan.get("build_options", {}).get(
            "deep_pointer_scalar_payload")) if isinstance(plan, dict) else None
    if payload_sites is not None:
        if not isinstance(payload_sites, (tuple, list)) or any(
            not isinstance(site, (tuple, list)) or len(site) != 2
            or any(type(index) is not int or index < 0 for index in site)
            for site in payload_sites
        ):
            raise ValueError("deep_pointer_scalar_payload needs (round, group) pairs")
        if len({tuple(site) for site in payload_sites}) != len(payload_sites):
            raise ValueError("deep_pointer_scalar_payload sites must be distinct")
        payload_sites = [list(site) for site in payload_sites]
    options["deep_pointer_scalar_payload"] = payload_sites
    reuse_prefix = get("packet_address_reuse_prefix", missing)
    if reuse_prefix is missing:
        reuse_prefix = plan.get("packet_address_reuse_prefix", plan.get("build_options", {}).get(
            "packet_address_reuse_prefix")) if isinstance(plan, dict) else None
    if reuse_prefix is not None and (
        not isinstance(reuse_prefix, (list, tuple)) or any(type(n) is not int or n < 0 for n in reuse_prefix)
    ):
        raise ValueError("packet_address_reuse_prefix must be a list of nonnegative counts")
    options["packet_address_reuse_prefix"] = reuse_prefix
    flow_bias = get("packet_address_flow_bias", missing)
    if flow_bias is missing:
        flow_bias = plan.get("packet_address_flow_bias", plan.get("build_options", {}).get(
            "packet_address_flow_bias", False)) if isinstance(plan, dict) else False
    if type(flow_bias) is not bool:
        raise ValueError("packet_address_flow_bias must be a boolean")
    options["packet_address_flow_bias"] = flow_bias
    full_bias = get("packet_address_full_bias_sites", missing)
    if full_bias is missing:
        full_bias = plan.get("packet_address_full_bias_sites", plan.get("build_options", {}).get(
            "packet_address_full_bias_sites")) if isinstance(plan, dict) else None
    if full_bias is not None:
        if (
            not isinstance(full_bias, (list, tuple))
            or any(not isinstance(site, (list, tuple)) or len(site) != 2
                   or any(type(n) is not int or n < 0 for n in site) for site in full_bias)
            or len({tuple(site) for site in full_bias}) != len(full_bias)
        ):
            raise ValueError("packet_address_full_bias_sites must contain distinct (round, group) pairs")
        full_bias = sorted(map(tuple, full_bias))
    options["packet_address_full_bias_sites"] = full_bias
    if options["deep_pointer_mode"] not in ("off", "window", "window-flow", "scalar"):
        raise ValueError("deep_pointer_mode must be off, window, window-flow, or scalar")
    if options["pack_xor_prefix"] is None and isinstance(plan, dict):
        options["pack_xor_prefix"] = plan.get("pack_xor_prefix")
    for key in ("packet_child_shared_bank_sites", "packet_child_exchanged_bank_sites"):
        entries = options[key]
        if entries is None and isinstance(plan, dict):
            entries = plan.get(key, plan.get("build_options", {}).get(key))
        if entries is None:
            continue
        if not isinstance(entries, (list, tuple)) or any(
            not isinstance(row, (list, tuple)) or len(row) != 2 or any(type(x) is not int or x < 0 for x in row)
            for row in entries
        ) or len(set(map(tuple, entries))) != len(entries):
            raise ValueError(f"{key} requires distinct nonnegative [round, group] pairs")
        if entries and "packet-grandchild-bank" not in (options["transform"] or []):
            raise ValueError(f"{key} requires packet-grandchild-bank")
        options[key] = sorted(map(tuple, entries))
    child_sites = options["packet_child_shared_bank_sites"] or []
    exchanged = options["packet_child_exchanged_bank_sites"] or []
    if not set(exchanged) <= set(child_sites):
        raise ValueError("exchanged child banks require selected child sites")
    choose_banks = get("packet_grandchild_cpsat_choice", None)
    if choose_banks is None and isinstance(plan, dict):
        choose_banks = plan.get("packet_grandchild_cpsat_choice", plan.get("build_options", {}).get(
            "packet_grandchild_cpsat_choice"))
    if choose_banks is not None and type(choose_banks) is not bool:
        raise ValueError("packet_grandchild_cpsat_choice must be a boolean")
    if choose_banks and "packet-grandchild-bank" not in (options["transform"] or []):
        raise ValueError("packet_grandchild_cpsat_choice requires packet-grandchild-bank")
    options["packet_grandchild_cpsat_choice"] = bool(choose_banks)
    seed_bounded_key = "packet_grandchild_cpsat_seed_bounded"
    seed_bounded = get(seed_bounded_key, None)
    if seed_bounded is None and isinstance(plan, dict):
        seed_bounded = plan.get(seed_bounded_key, plan.get("build_options", {}).get(seed_bounded_key))
    if seed_bounded is not None and type(seed_bounded) is not bool:
        raise ValueError(f"{seed_bounded_key} must be a boolean")
    if seed_bounded and not choose_banks:
        raise ValueError(f"{seed_bounded_key} requires packet_grandchild_cpsat_choice")
    options[seed_bounded_key] = bool(seed_bounded)
    for name in ("packet_child_dedicated_bank", "relax_dead_sink_waw", "allow_ordered_store_ties"):
        value = get(name, None)
        if value is None and isinstance(plan, dict):
            value = plan.get(name, plan.get("build_options", {}).get(name))
        if value is not None and type(value) is not bool:
            raise ValueError(f"{name} must be a boolean")
        options[name] = bool(value)
    if options["packet_child_dedicated_bank"] and not child_sites:
        raise ValueError("packet_child_dedicated_bank requires selected child sites")
    if choose_banks and (options["packet_child_dedicated_bank"] or exchanged):
        raise ValueError("packet_grandchild_cpsat_choice models shared child routing")
    share_sink = get("packet_grandchild_shared_sink", None)
    if share_sink is None and isinstance(plan, dict):
        share_sink = plan.get("packet_grandchild_shared_sink", plan.get("build_options", {}).get("packet_grandchild_shared_sink"))
    if share_sink is not None and type(share_sink) is not bool:
        raise ValueError("packet_grandchild_shared_sink must be a boolean")
    if share_sink and "packet-grandchild-bank" not in (options["transform"] or []):
        raise ValueError("packet_grandchild_shared_sink requires packet-grandchild-bank")
    options["packet_grandchild_shared_sink"] = bool(share_sink)
    for name in ("packet_bank_payload_select_groups", "packet_bank_register_select_groups"):
        value = get(name, None)
        if value is None and isinstance(plan, dict):
            value = plan.get(name, plan.get("build_options", {}).get(name))
        if value is not None and (not isinstance(value, (list, tuple)) or
                                  any(type(i) is not int or i < 0 for i in value) or len(set(value)) != len(value)):
            raise ValueError(f"{name} must be a list of distinct nonnegative group ordinals")
        if value and "packet-grandchild-bank" not in (options["transform"] or []):
            raise ValueError(f"{name} requires packet-grandchild-bank")
        options[name] = list(value) if value else None
    reload_banks = options["packet_grandchild_reload_banks"]
    if reload_banks is None and isinstance(plan, dict):
        reload_banks = plan.get("packet_grandchild_reload_banks", plan.get("build_options", {}).get(
            "packet_grandchild_reload_banks"))
    if reload_banks is not None:
        if type(reload_banks) is not int or reload_banks <= 0:
            raise ValueError("packet_grandchild_reload_banks must be a positive integer")
        if "packet-grandchild-bank" not in (options["transform"] or []):
            raise ValueError("packet_grandchild_reload_banks requires packet-grandchild-bank")
    options["packet_grandchild_reload_banks"] = reload_banks
    bank_limit = options["packet_grandchild_bank_limit"]
    if bank_limit is None and isinstance(plan, dict):
        bank_limit = plan.get("packet_grandchild_bank_limit")
    if bank_limit is not None:
        if type(bank_limit) is not int or bank_limit < 0:
            raise ValueError("packet_grandchild_bank_limit must be a nonnegative integer")
        if "packet-grandchild-bank" not in (options["transform"] or []):
            raise ValueError("packet_grandchild_bank_limit requires the packet-grandchild-bank transform")
    options["packet_grandchild_bank_limit"] = bank_limit
    bank_sites = options["packet_grandchild_bank_sites"]
    if bank_sites is None and isinstance(plan, dict):
        bank_sites = plan.get("packet_grandchild_bank_sites", plan.get("build_options", {}).get(
            "packet_grandchild_bank_sites"))
    if bank_sites is not None:
        if bank_limit is not None or "packet-grandchild-bank" not in (options["transform"] or []):
            raise ValueError("packet_grandchild_bank_sites requires packet-grandchild-bank without a bank limit")
        if (not isinstance(bank_sites, (list, tuple))
                or any(not isinstance(site, (list, tuple)) or len(site) != 2
                       or any(type(n) is not int or n < 0 for n in site) for site in bank_sites)
                or len(set(map(tuple, bank_sites))) != len(bank_sites)):
            raise ValueError("packet_grandchild_bank_sites requires distinct nonnegative (round, group) pairs")
        options["packet_grandchild_bank_sites"] = sorted(map(tuple, bank_sites))
    if options["child_arm_banks"] is None and isinstance(plan, dict):
        options["child_arm_banks"] = plan.get("child_arm_banks")
    if options["child_arm_banks"] is not None:
        rows = options["child_arm_banks"]
        if not isinstance(rows, (list, tuple)) or any(
            not isinstance(row, (list, tuple)) or len(row) != 3 or
            any(type(n) is not int for n in row) for row in rows
        ):
            raise ValueError("child_arm_banks must contain integer (round, group, mask) rows")
        options["child_arm_banks"] = [tuple(row) for row in rows]
    prefix = options["pack_xor_prefix"]
    if prefix is not None:
        if "pack-xor" not in (options["transform"] or []):
            raise ValueError("pack_xor_prefix requires the pack-xor transform")
        if not isinstance(prefix, (list, tuple)) or any(type(n) is not int or n < 0 for n in prefix):
            raise ValueError("pack_xor_prefix must be a list of nonnegative counts")
    affine_limit = get("affine_packet_limit", None)
    if affine_limit is None and isinstance(plan, dict):
        affine_limit = plan.get("affine_packet_limit")
    if affine_limit is not None:
        if type(affine_limit) is not int or affine_limit < 0:
            raise ValueError("affine_packet_limit must be a nonnegative integer")
        if "affine-packet-address" not in (options["transform"] or []):
            raise ValueError("affine_packet_limit requires --transform affine-packet-address")
    options["affine_packet_limit"] = affine_limit
    for option, default, transform in (
        ("pointer_immediate_limit", 0, "pointer-increments"),
        ("retain_index_header_lane", False, "header-read"),
    ):
        value = get(option, missing)
        if value is missing:
            value = default
            if isinstance(plan, dict):
                value = plan.get(option, plan.get("build_options", {}).get(option, default))
        if type(value) is not type(default) or value < 0:
            raise ValueError(f"invalid {option}: {value!r}")
        if value and (options["transform"] or []).count(transform) != 1:
            raise ValueError(f"{option} requires exactly one --transform {transform}")
        options[option] = value
    path_prefix = get("two_bit_path_prefix", None)
    if path_prefix is None and isinstance(plan, dict):
        path_prefix = plan.get("two_bit_path_prefix")
    if path_prefix is not None:
        if ("two-bit-path" not in (options["transform"] or [])
                or not isinstance(path_prefix, (list, tuple))
                or len(path_prefix) != get("rounds", 16)
                or any(type(n) is not int or not 0 <= n <= get("batch_size", 256) // 8 for n in path_prefix)):
            raise ValueError("two_bit_path_prefix requires two-bit-path and one valid group limit per round")
        options["two_bit_path_prefix"] = list(path_prefix)
    forms = get("address_forms", None)
    if forms is None and isinstance(plan, dict):
        forms = plan.get("address_forms", plan.get("build_options", {}).get("address_forms"))
    if forms is not None and not isinstance(forms, dict):
        raise ValueError("address_forms must map sites (r<R>.g<G>) or destination VReg ids to 'a', 'b', 'c', 'd' or 'e'")
    address_forms = {}
    for key, form in (forms or {}).items():
        norm = address_form_key(key)
        if norm in address_forms or form not in ("a", "b", "c", "d", "e"):
            raise ValueError(f"invalid or duplicate address_forms choice {key!r}: {form!r}")
        address_forms[norm] = form
    options["address_forms"] = address_forms or None
    if isinstance(plan, dict) and options["shared_route"] is None:
        options["shared_route"] = plan.get("shared_route")
    if isinstance(plan, dict) and "pure-cse" in (options["transform"] or []):
        for name in ("pure_cse_classes", "pure_cse_signature"):
            if options[name] is None:
                options[name] = plan.get(name)
    for name in ("packet_groups", "raw_root_groups"):
        count = get(name, None)
        if count is None:
            count = plan.get(name, 0) if isinstance(plan, dict) else 0
        if type(count) is not int or not 0 <= count <= get("batch_size", 256) // 8:
            raise ValueError(f"{name} must be an integer from 0 to the number of vector groups")
        options[name] = count
    for name in ("packet_levels", "packet_layout", "packet_third_level_groups", "packet_records", "packet_strided_select", "packet_strided_selects"):
        value = get(name, None)
        if value is None and isinstance(plan, dict):
            value = plan.get(name)
        options[name] = EMISSION_DEFAULTS[name] if value is None else value
    shallow = get("shallow_packet_groups", None)
    if shallow is None:
        shallow = plan.get("shallow_packet_groups", []) if isinstance(plan, dict) else []
    if not isinstance(shallow, (list, tuple)) or any(type(n) is not int or not 0 <= n <= get("batch_size", 256) // 8 for n in shallow):
        raise ValueError("shallow_packet_groups must be a list of integer group counts within the batch")
    options["shallow_packet_groups"] = list(shallow)
    exclude = get("packet_family_exclude", None)
    if exclude is None:
        exclude = plan.get("packet_family_exclude", []) if isinstance(plan, dict) else []
    n_groups = get("batch_size", 256) // 8
    if (not isinstance(exclude, (list, tuple)) or any(type(g) is not int or not 0 <= g < n_groups for g in exclude)
            or len(set(exclude)) != len(exclude)):
        raise ValueError("packet_family_exclude must be a list of distinct group numbers within the batch")
    options["packet_family_exclude"] = sorted(exclude)
    early = get("early_branch_bit_groups", None)
    if early is None and isinstance(plan, dict):
        early = plan.get("early_branch_bit_groups")
    if early is not None:
        if (not {"early-branch-bit", "early-select-bit"}.intersection(options["transform"] or ())
                or not isinstance(early, (list, tuple)) or len(early) != get("rounds", 16)
                or any(type(n) is not int or not 0 <= n <= get("batch_size", 256) // 8 for n in early)):
            raise ValueError("early_branch_bit_groups requires early-branch-bit or early-select-bit and one group prefix per round")
        options["early_branch_bit_groups"] = list(early)
    options["emission_plan"] = resolve_emission_plan(
        plan, get("rounds", 16), get("batch_size", 256), get("forest_height", 10),
        options["cached_select"], options["depth4_select_rounds"])
    options["transform_plan"] = resolve_transform_plan(
        options["transform_plan"], options["transform"], get("rounds", 16), get("batch_size", 256),
        get("forest_height", 10), options["emission_plan"], options["cached_select"], options["depth4_select_rounds"])
    return options


def resolve_memory_contract(spec, plan=None, execution_contract=None, shape=None):
    """The build's memory contract (solver/memory_contract): an explicit --memory-contract,
    else the emission plan's ``memory_contract`` (top level or in its build_options), else
    frame-preserving. The binding rejects a store into a preserved region that is not a
    save/restore borrow; the validator checks the final memory."""
    from solver.memory_contract import MemoryContract

    if spec is None and isinstance(plan, (str, os.PathLike)):
        from solver.emission_plan import load_plan
        plan = load_plan(plan)
    if spec is None and isinstance(plan, dict):
        spec = plan.get("memory_contract", (plan.get("build_options") or {}).get("memory_contract"))
    contract = MemoryContract.parse(spec)
    if shape is not None:
        # Declared preconditions take their values from this build's parameters (never the spec).
        contract = contract.resolve(shape)
    if execution_contract is not None:
        # The generic observation field: when memory is observed. Here the pause contract decides it.
        contract = dataclasses.replace(
            contract, observation="final" if execution_contract == "graded" else "final+yields")
    return contract


def _binding_memory_contract(record: dict, values_only: bool) -> dict:
    from solver.memory_contract import MemoryContract
    from solver.memory_contract.benchmark import observe_indices

    return observe_indices(MemoryContract.parse(record), bool(values_only)).to_json()


def non_default_emission_options(build_kwargs: dict) -> dict:
    """Emission options in `build_kwargs` that differ from their defaults (for the run header).
    An emission plan is shown as a one-line summary."""
    options = {name: build_kwargs[name] for name, default in EMISSION_DEFAULTS.items()
               if build_kwargs.get(name, default) != default}
    for name in ("emission_plan", "transform_plan"):
        if options.get(name) is not None:
            from solver.emission_plan import describe_plan

            options[name] = describe_plan(options[name])
    return options


def _add_debug_ablations(group: argparse._ArgumentGroup) -> None:
    """Set the same argparse fields as the old switches, before validation and run recording."""
    # The binding accepts the archived single name or a list. Rust resolves compound aliases.
    bounds = {
        "disable-makespan-floor": "Omit the static head/tail floor.",
        "disable-launch-bound": "Omit the startup and FLOW drain proof.",
        "disable-pooled-issue": "Omit pooled issue, terminal store and launch bounds.",
        "disable-makespan-bounds": "Omit both families for archived model replay.",
        "disable-issue-windows": "Omit issue windows and the launch proof.",
        "disable-issue-flow": "Omit mixed FLOW rows while keeping arithmetic pooling.",
        "disable-issue-windows-and-flow": "Omit the issue windows and the mixed FLOW row.",
    }
    options: dict[str, tuple[str, bool | str, str]] = {}

    def switch(name: str, description: str, *, dest: str | None = None, value: bool = True):
        # Keep archived commands working without advertising a second spelling.
        alias = group.add_argument("--" + name, dest=dest or name.replace("-", "_"),
                                   action="store_const", const=value, default=not value, help=argparse.SUPPRESS)
        options[name] = (alias.dest, value, description)

    group.add_argument("--cpsat-compact-precedence", action=argparse.BooleanOptionalAction,
                       default=None, help=argparse.SUPPRESS)
    options["no-cpsat-compact-precedence"] = ("cpsat_compact_precedence", False, "Retain implied precedence rows.")
    options["force-broadcast-reload"] = ("force_broadcast_reload", True,
                                          "Require every offered reload. Needs --broadcast-reload-limit.")
    group.add_argument("--cpsat-scratch-time", choices=["phase", "cycle"], default="phase", help=argparse.SUPPRESS)
    options["cpsat-scratch-cycle"] = ("cpsat_scratch_time", "cycle",
                                      "Count scratch through the last read cycle, overcounting same-cycle reuse.")
    switch("enable-scratch-tightening", "Test scratch tightening. May exclude feasible schedules.")
    switch("precedence-neutral-horizon", "Ignore the greedy schedule when setting the horizon.")
    switch("greedy-full-bounds", "With --use-greedy, also apply ASAP deferral, clamping and capacity deferral.",
           dest="greedy_use_full_bounds")
    switch("enable-eliminate-vbroadcast", "Experimental elimination can produce incorrect shifted ALU reads.")
    switch("bulk-move", "Post-solve compaction can cause same-cycle scratch conflicts.", dest="enable_bulk_move")
    switch("no-verify-scratch-conflict", "Skip the same-cycle scratch write conflict check.",
           dest="verify_same_cycle_scratch", value=False)
    switch("no-scratch-constraint", "Analysis only. Remove the CP-SAT scratch limit. The kernel is invalid "
           "on the real machine.", dest="scratch_constraint", value=False)

    def show(name, description):
        print(textwrap.fill(description, width=80, initial_indent=f"  {name:<35} ", subsequent_indent=" " * 38))

    class DebugAblation(argparse.Action):
        def __call__(self, parser, namespace, values, option_string=None):
            if values == "help":
                print("Usage: --debug-ablation NAME (repeat for independent experiments)")
                print("\nCP-SAT bounds (repeat to combine)")
                for name, description in bounds.items():
                    show(name, description)
                print("\nCompiler and solver experiments")
                for name, (_, _, description) in options.items():
                    show(name, description)
                parser.exit()
            elif values in bounds:
                current = getattr(namespace, self.dest)
                if current is None:
                    setattr(namespace, self.dest, values)
                else:
                    names = [current] if isinstance(current, str) else current
                    if values not in names:
                        setattr(namespace, self.dest, [*names, values])
            elif values in options:
                dest, value, _ = options[values]
                setattr(namespace, dest, value)
            else:
                raise argparse.ArgumentError(self, f"unknown ablation {values!r}. See --debug-ablation help")

    group.add_argument("--debug-ablation", action=DebugAblation, metavar="NAME", default=None,
                       help="List experiments with --debug-ablation help. Repeat to combine independent settings.")


def add_kernel_build_args(parser: argparse.ArgumentParser) -> argparse._ArgumentGroup:
    """Add kernel build options to parser. Returns the argument group."""
    add_emission_args(parser)
    group = parser.add_argument_group("Kernel build")

    # Problem parameters
    group.add_argument("--forest-height", type=int, default=10,
                       help="Tree depth (default: 10, gives 2047 nodes)")
    group.add_argument("--n-nodes", type=int, default=None,
                       help="Number of tree nodes (default: 2^(forest_height+1) - 1, i.e. 2047 for height 10)")
    group.add_argument("--batch-size", type=int, default=256,
                       help="Parallel traversals; must be multiple of 8 (default: 256)")
    group.add_argument("--rounds", type=int, default=16,
                       help="Hash rounds per traversal (default: 16)")

    group.add_argument("--origin-certificate", type=Path, default=None,
                       help="Apply a checked unplaced origin certificate before scheduling")

    # Scheduler options
    group.add_argument("--cpsat-time-limit", type=float, default=3600.0,
                       help="CP-SAT time limit in seconds (default: 3600)")
    group.add_argument("--cpsat-deterministic-time", type=_positive_finite_float, default=None, metavar="DTIME",
                       help="CP-SAT deterministic-time budget per solve. Unlike --cpsat-time-limit it does not "
                            "depend on machine load, so the same command gives the same kernel as long as the "
                            "solve ends on this budget. --cpsat-time-limit remains as a wall-clock backstop; if "
                            "it fires first the result depends on load again (a warning is printed), so keep "
                            "it generous. Defaults to CPSAT_MAX_DETERMINISTIC_TIME if that is set.")
    # CP-SAT tuning switches (full-kernel solve only). Unset = the default named in the help.
    group.add_argument("--cpsat-workers", type=_worker_count, default=None, metavar="N",
                       help="CP-SAT num_workers, 1 to 10000 (default: 8)")
    group.add_argument("--cpsat-interleave", action=argparse.BooleanOptionalAction, default=None,
                       help="CP-SAT interleave_search (default: on). On = deterministic round-robin of "
                            "subsolvers; OR-Tools 9.15 then starts no probing, shaving, lb_tree_search or "
                            "objective_lb_search worker. --no-cpsat-interleave runs the usual parallel "
                            "portfolio, whose result is NOT reproducible from run to run.")
    group.add_argument("--cpsat-subsolvers", type=_name_list, default=None, metavar="NAME,...",
                       help="Replace CP-SAT's list of full-problem subsolvers (default: CP-SAT's own list)")
    group.add_argument("--cpsat-extra-subsolvers", type=_name_list, default=None, metavar="NAME,...",
                       help="Add full-problem subsolvers, e.g. objective_lb_search,objective_shaving")
    group.add_argument("--cpsat-ignore-subsolvers", type=_name_list, default=None, metavar="NAME,...",
                       help="Remove subsolvers (full-problem or LNS) by name")
    group.add_argument("--cpsat-objective", choices=["makespan+tiebreak", "makespan"], default=None,
                       help="CP-SAT objective (default: makespan+tiebreak = scale*makespan + sum of op "
                            "completion cycles). 'makespan' drops the tie-breaker: the solve stops once the "
                            "makespan is proved, and the schedule returned is not left-packed.")
    group.add_argument("--cpsat-greedy-alap-slack", type=_slack_or_none, default=None, metavar="K|none",
                       help="Opt into a local CP-SAT search. Cap each op's latest cycle at its greedy cycle + K. "
                            "The resulting bounds apply to that restricted search. Default: none.")
    group.add_argument("--cpsat-horizon-max-latency", action=argparse.BooleanOptionalAction, default=None,
                       help="Raise the horizon (greedy makespan + 20) to the max-latency critical path, i.e. "
                            "every shiftable op at its worst-case latency (default: on). "
                            "--no-cpsat-horizon-max-latency drops the guard; it relies on the greedy schedule "
                            "being feasible.")
    group.add_argument("--cpsat-horizon-num-ops", action=argparse.BooleanOptionalAction, default=None,
                       help="Raise the horizon (greedy makespan + 20) to the number of ops (default: on). "
                            "--no-cpsat-horizon-num-ops keeps the tight horizon; it relies on the greedy "
                            "schedule being feasible.")
    group.add_argument("--cpsat-makespan-interval", action=argparse.BooleanOptionalAction, default=None,
                       help="Add an interval [makespan, horizon) with demand = capacity to each engine "
                            "cumulative, as OR-Tools' rcpsp_sat.py does, so the LP relaxation and energy cuts "
                            "see the makespan (default: off)")
    group.add_argument("--cpsat-push-tasks-toward-start", action=argparse.BooleanOptionalAction, default=None,
                       help="CP-SAT push_all_tasks_toward_start (experimental solver parameter; default: off)")
    group.add_argument("--cpsat-cumulative-propagators", type=_propagator_list, default=None, metavar="NAME,...",
                       help="Extra CP-SAT cumulative propagators for every worker: all, or a list of "
                            + ", ".join(CUMULATIVE_PROPAGATORS) + " (default: none). hard_precedences sets both "
                            "use_hard_precedences_in_cumulative and exploit_all_precedences: OR-Tools 9.15 "
                            "ignores the first without the second.")
    group.add_argument("--cpsat-ttef-max-intervals", type=_non_negative_int, default=None, metavar="N",
                       help="max_num_intervals_for_timetable_edge_finding (CP-SAT default: 100). Timetable edge "
                            "finding is skipped on larger cumulatives, i.e. on all of ours unless this is raised.")
    group.add_argument("--cpsat-lane-model", choices=CPSAT_LANE_MODELS, default=None,
                       help="Lane variables of a shiftable vector op's 8 scalar ops (default: free). sorted: "
                            "lane_0 <= ... <= lane_7 (removes the 8! lane permutations of each op). pinned: an "
                            "unshifted op's lanes equal its cycle, and lane precedences carry no shift literal. "
                            "sorted-pinned: both. Neither loses a schedule (verification/lane_model.py).")
    group.add_argument("--cpsat-lane-compaction", action=argparse.BooleanOptionalAction, default=None,
                       help="With --cpsat-lane-model sorted or sorted-pinned: drop the rows that bound every lane "
                            "of an op alike except the one on the end lane, which implies the others given the "
                            "lane order (exact; verification/lane_model.py LANE-compact-*). Default: off.")
    group.add_argument("--cpsat-linearization-level", type=int, choices=[0, 1, 2], default=None,
                       help="CP-SAT linearization_level (default: 2; CP-SAT's own default is 1). 2 adds the "
                            "LP relaxations and cuts of cumulatives; see docs/CPSAT_CONFIG_ABLATION.md.")
    group.add_argument("--cpsat-probing-level", type=int, choices=[0, 1, 2, 3], default=None,
                       help="CP-SAT cp_model_probing_level (default: 2)")
    group.add_argument("--cpsat-vector-literal-splats", action=argparse.BooleanOptionalAction, default=None,
                       help="Offer CP-SAT per-lane LOAD or FLOW materialization of proven constant vectors")
    group.add_argument("--cpsat-select-precedence-pairs", action=argparse.BooleanOptionalAction, default=None,
                       help="Add implied guarded pairwise precedence rows for select latency (default: off).")
    group.add_argument("--cpsat-issue-hint-target", type=_issue_hint_target, default=None,
                       help="Try an exact-completion issue hint at this makespan or auto to minimize the projected makespan "
                            "(requires the makespan objective and deterministic time limit).")
    # Compatibility only. Eligible models already enable the terminal store proof.
    group.add_argument("--cpsat-terminal-store-bound", action="store_true", default=None, help=argparse.SUPPRESS)
    group.add_argument("--cpsat-fork-join-lags", action=argparse.BooleanOptionalAction, default=None,
                       help="Add implied mandatory unit-job fork/join capacity lags (default: off).")
    group.add_argument("--cpsat-guarded-flow-service", action=argparse.BooleanOptionalAction, default=None,
                       help="Bound each native implementation by the FLOW work compulsory in that arm.")
    group.add_argument("--cpsat-flow-pair-bound", action=argparse.BooleanOptionalAction, default=None,
                       help="Discover a makespan lower bound from optional unit FLOW pairs (default: off).")
    group.add_argument("--cpsat-factored-shallow-addresses", action=argparse.BooleanOptionalAction, default=None,
                       help="Offer one FLOW select plus one VALU FMA for three-select address prefixes at R3 and R14.")
    group.add_argument("--cpsat-boolean-select-fma", action=argparse.BooleanOptionalAction, default=None,
                       help="Offer exact affine FMA alternatives for Boolean selects of scalar broadcasts "
                            "in the full CP-SAT solver. Keep the original VSELECT and account for setup issues.")
    group.add_argument("--cpsat-cursor-mask-choice", action=argparse.BooleanOptionalAction, default=None,
                       help="Offer proven conditional cursor masks in whole-kernel CP-SAT")
    group.add_argument("--cpsat-supplied-affine-select", action=argparse.BooleanOptionalAction, default=None,
                       help="Offer equivalent FMA and FLOW implementations for Boolean affine expressions with supplied operands.")
    group.add_argument("--cpsat-carrier-rebias", action=argparse.BooleanOptionalAction, default=None,
                       help="Offer shared palette rebiasing for a translated vector gather and affine users.")
    group.add_argument("--cpsat-compact-child-staging", action=argparse.BooleanOptionalAction, default=None,
                       help="Offer compact child-only staging and keep the original memory arm in joint CP-SAT.")
    group.add_argument("--cpsat-alternating-splat", action=argparse.BooleanOptionalAction, default=None,
                       help="Offer alternating-lane VSELECT splats for scalar broadcasts in whole-kernel CP-SAT.")
    group.add_argument("--cpsat-affine-bit-join", action=argparse.BooleanOptionalAction, default=None,
                       help="Offer Boolean affine address joins as whole-kernel CP-SAT alternatives.")
    group.add_argument("--cpsat-packet-full-bias-choices", action=argparse.BooleanOptionalAction, default=None,
                       help="Offer a late-first affine bias tree with optional shared setup.")
    group.add_argument("--cpsat-affine-select", action=argparse.BooleanOptionalAction, default=None,
                       help="Offer two-FMA alternatives for proved Boolean affine select trees.")
    group.add_argument("--cpsat-affine-select-loaded", action=argparse.BooleanOptionalAction, default=None,
                       help="Include staged record fields with proved affine differences in the select matcher.")
    group.add_argument("--cpsat-affine-displacement-choice", action=argparse.BooleanOptionalAction, default=None,
                       help="Let whole-kernel CP-SAT choose whether to fold input translations into affine intercepts.")
    group.add_argument("--cpsat-loaded-address-field-choice", action=argparse.BooleanOptionalAction, default=None,
                       help="Let whole-kernel CP-SAT choose proven loaded address fields while retaining arithmetic.")
    group.add_argument("--cpsat-resident-scalar-const", action=argparse.BooleanOptionalAction, default=None,
                       help="Offer scalar constant sums of existing typed words as CP-SAT alternatives.")
    group.add_argument("--cpsat-packed-xor-choice", type=_non_negative_int, default=None, metavar="ORDINAL",
                       help="Offer packed and register-assembled XOR alternatives for this eligible select.")
    group.add_argument("--cpsat-packet-payload-choice", type=_non_negative_int, default=None, metavar="ORDINAL",
                       help="Offer bank, direct-register and copied-vector implementations for this eligible packet bank.")
    group.add_argument("--cpsat-gather-pack-choice", action=argparse.BooleanOptionalAction, default=None,
                       help="Let whole-kernel CP-SAT pack eight scalar gather users into a vector operation.")
    group.add_argument("--cpsat-unit-fma-choice", action=argparse.BooleanOptionalAction, default=None,
                       help="Offer addition or subtraction in place of vector multiply-add by one or minus one in whole-kernel CP-SAT.")
    group.add_argument("--cpsat-constant-materialization", action=argparse.BooleanOptionalAction, default=None,
                       help="Offer alternate SSA scalar constants and broadcasts from proven header lanes.")
    group.add_argument("--cpsat-shared-constant-dag", action=argparse.BooleanOptionalAction, default=None,
                       help="Offer bounded shared scalar and vector constant DAGs during native whole-kernel scheduling.")
    group.add_argument("--cpsat-makespan-rows", choices=["floor", "static", "factored_static", "bucketed", "engine_load"], default=None,
                       help="The default floor adds one head/tail row when it strengthens the makespan bound "
                            "on a supported whole kernel. "
                            "static: the floor plus per-engine head/tail "
                            "energy rows from static longest-path heads and tails. factored_static: the same rows with "
                            "shared counts for repeated Boolean work terms. bucketed: static plus "
                            "prefix-end/suffix-start variables per bucket of heads that follow the solution. "
                            "engine_load: aggregate selected issue work by engine instead of the legacy "
                            "direct capacity rows. See scheduler_rs/src/cpsat_scheduler/makespan_rows.rs.")
    group.add_argument("--cpsat-pooled-issue-flow-weight", type=_positive_int, default=None, metavar="WEIGHT",
                       help="Set the positive FLOW weight in pooled ALU, VALU and FLOW bounds (default 4). "
                            "The scheduler also bounds arithmetic alone.")
    group.add_argument("--cpsat-pooled-issue-window", type=_positive_int, default=None, metavar="N",
                       help="Set the number of cycles excluded at startup, at the end or at both ends when "
                            "bounding compulsory pooled issue work (default 1).")
    group.add_argument("--cpsat-makespan-lower-bound", type=certified_lower_bound, default=None, metavar="CERT",
                       help="Certified makespan lower bound for the full-kernel CP-SAT model: a certificate JSON from "
                            "scripts/research/time_indexed_bound.py --certify (the time-indexed relaxation of the same "
                            "op graph, infeasibility at bound - 1 checked exactly). Raises the makespan domain; removes "
                            "no schedule. --cpsat-bound-stage computes it. docs/research/cpsat-bound-stage.md")
    group.add_argument("--choice-restrictions", type=_choice_restrictions_file, default=None, metavar="PATH",
                       help="Manual encoding restrictions for the full-kernel CP-SAT (JSON with 'fix_not' or "
                            "'count_rows'). Use --count-bounds to derive certified restrictions. Forbidden encodings "
                            "per SelectChoice SSA id and count rows become constraints on the model's choice "
                            "literals. See docs/research/count_bounds_interface.md.")
    group.add_argument("--cpsat-random-seed", type=int, default=None, metavar="N",
                       help="Set the CP-SAT solver seed (default: CP-SAT's own). Reproducible parallel search "
                            "requires deterministic interleaving and must finish before the wall-clock limit.")
    group.add_argument("--cpsat-symmetry-rows", choices=["declared", "none", "checked"], default=None,
                       help="Symmetry-breaking ordering rows (default: none). declared = search constrained by "
                            "unchecked sym_ord/sym_lex rows from emission. checked = only orderings justified by a "
                            "swap of structurally identical vector groups (one anchor per group; "
                            "scheduler_rs/src/cpsat_scheduler/group_symmetry.rs)")
    group.add_argument("--per-section-optimize-secs", type=float, default=None, metavar="SECS",
                       help="Per-section CP-SAT optimize time; 0 or omit = feasibility only")
    group.add_argument("--use-greedy", action="store_true",
                       help="Use greedy scheduler instead of CP-SAT")
    group.add_argument("--enable-valu-shift", action="store_true", default=True,
                       help="Enable VALU->ALU shifting (default: True)")
    group.add_argument("--no-valu-shift", action="store_false", dest="enable_valu_shift",
                       help="Disable VALU->ALU shifting")
    group.add_argument("--tree-reduce-max-depth", type=int, default=3, metavar="N",
                       help="Max tree depth for tree-reduce (2..4, default: 3)")
    group.add_argument("--const-choice", choices=["optimize", "add_imm", "load"], default="optimize",
                       help="CP-SAT ConstChoice (default: optimize)")
    group.add_argument("--select-choice", choices=["optimize", "fma", "vselect"], default="optimize",
                       help="CP-SAT SelectChoice (default: optimize)")
    group.add_argument("--valu-shift", choices=["optimize", "alu", "valu"], default="optimize",
                       help="VALU shift (default: optimize): 'alu' every shiftable vector op as 8 scalar ops, "
                            "'valu' none. Also under --use-greedy, where 'alu' is very slow (about one shifted "
                            "op per cycle: 7,148 cycles at 16 rounds against 2,007; a warning is printed)")
    group.add_argument("--force-zero-gap", action="store_true",
                       help="Force 0 integral gap for the model being solved. See lb_scope for the scope of a result.")
    group.add_argument("--asap-alap-tightening", choices=["none", "simple", "symmetry-aware", "energetic"],
                       default="energetic",
                       help="ASAP/ALAP tightening mode: none, simple (precedence only), symmetry-aware, or energetic (default: symmetry-aware plus resource-aware earliest/latest cycles). "
                            "The resource-aware part excludes no schedule of the model; the symmetry-aware part "
                            "is valid only with the declared ordering rows and is skipped unless "
                            "--cpsat-symmetry-rows is declared")
    group.add_argument("--symmetry-precedence-integrated", action="store_true",
                       help="Integrate precedence into symmetry ordering tie-breaking (experimental)")
    group.add_argument("--scheduling-pressure-policy",
                       choices=["greedy", "throttled", "gated", "adaptive", "cascade"],
                       default="adaptive",
                       help="Scheduling pressure policy (default: adaptive)")

    group.add_argument("--greedy-barriers", choices=["round", "none"], default="round",
                       help="Round barriers in the greedy scheduler: 'round' (default) runs rounds strictly one "
                            "after another; 'none' drops the barriers so the ready queue may mix rounds (the "
                            "kernel is then one section for the per-section budget check)")
    group.add_argument("--greedy-priority", choices=["fifo", "wavefront"], default="fifo",
                       help="Greedy ready-queue order: 'fifo' (default) or 'wavefront', which staggers the "
                            "independent group chains so some gather while others hash or select. Use with "
                            "--greedy-barriers none")
    group.add_argument("--greedy-stagger-cycles", type=_non_negative_int, default=DEFAULT_GREEDY_STAGGER_CYCLES,
                       metavar="CYCLES",
                       help="Wavefront: virtual start delay between consecutive group chains in cycles "
                            f"(default: {DEFAULT_GREEDY_STAGGER_CYCLES}; 0 = all chains abreast)")
    group.add_argument("--greedy-groups-in-flight", type=_non_negative_int,
                       default=DEFAULT_GREEDY_GROUPS_IN_FLIGHT, metavar="N",
                       help="Wavefront: group chains allowed to run at once, which bounds scratch use "
                            f"(default: {DEFAULT_GREEDY_GROUPS_IN_FLIGHT}; 0 = no limit)")
    group.add_argument("--greedy-split-shift", action="store_true", default=False,
                       help="With --use-greedy: let a vector op run as 8 scalar ops spread over two cycles, so "
                            "all 12 scalar slots carry shifted work (3 shifted ops per 2 cycles instead of 2). "
                            "Ignored with CP-SAT unless --cpsat-split-shift-hint is set")
    group.add_argument("--greedy-shift-policy", choices=["when-full", "reserve", "pace", "reserve-pace"],
                       default="when-full",
                       help="When the greedy runs a shiftable vector op as 8 scalar ops: 'when-full' (default) "
                            "only when the six vector slots are full; 'reserve' also when the free vector slots "
                            "are wanted by multiply_adds later in the cycle's ready order; 'pace' also whenever "
                            "the run is behind a pace toward --greedy-shift-target; 'reserve-pace' either")
    group.add_argument("--greedy-shift-target", type=_non_negative_int, default=None, metavar="N",
                       help="Pace target for --greedy-shift-policy pace/reserve-pace: vector ops to run as 8 "
                            "scalar ops over the schedule (default: the balanced split (2V - A) / 10 of the "
                            "emitted counts, which equalises the vector and scalar ALU floors)")
    group.add_argument("--greedy-load-priority", choices=["key", "tail", "final-last"], default="key",
                       help="Wavefront: which ready loads get the two load slots: 'key' (default) the lowest "
                            "wavefront key; 'tail' the longest dependency path to the end of the program; "
                            "'final-last' loads that no later load depends on (the last gather round) only "
                            "after every other ready load. Other engines keep the wavefront order")
    group.add_argument("--greedy-early-stagger", type=_early_stagger, default=None, metavar="K:S",
                       help="Wavefront: the first K groups are staggered S cycles apart instead of "
                            "--greedy-stagger-cycles (later groups keep that stagger after them); default off "
                            "(docs/GREEDY_CONST_CHOICE.md)")
    group.add_argument("--greedy-const-policy", choices=["default", "alu-first", "alu-when-load-full"],
                       default="default",
                       help="Greedy-only: where a ConstChoice is materialised. 'default' add_imm when the flow "
                            "slot is free and idle, else a load; 'alu-first' derive it on the scalar ALU from "
                            "two constants scheduled earlier and still live: an alternative the emitter offers, "
                            "or else any a + b that equals it (non-negative, below 2^31); else the default; "
                            "'alu-when-load-full' a load while a load slot is free, else ALU derivation, else "
                            "the default (docs/GREEDY_CONST_CHOICE.md)")
    group.add_argument("--window-contract", action="store_true",
                       help="CP-SAT path only: instead of the whole-program solve, contract the warm start "
                            "with windowed CP-SAT: head windows, then one tail window ending at the makespan, "
                            "chained, encodings free inside each window, everything outside pinned; one "
                            "all-fixed check before and a full-model re-check after any gain "
                            "(cpsat_scheduler/window.rs). Off by default")
    group.add_argument("--window-contract-head", type=_head_windows, default=argparse.SUPPRESS, metavar="W:N",
                       help="With --window-contract: N head windows of W cycles from cycle 0 (default 60:3)")
    group.add_argument("--window-contract-tail", type=_non_negative_int, default=argparse.SUPPRESS, metavar="W",
                       help="With --window-contract: tail window of W cycles ending at the makespan; 0 = none "
                            "(default 120)")
    group.add_argument("--window-contract-dtime", type=_positive_finite_float, default=argparse.SUPPRESS,
                       help="With --window-contract: CP-SAT deterministic-time budget per window (default 30)")
    group.add_argument("--window-contract-workers", type=_positive_int, default=argparse.SUPPRESS,
                       help="With --window-contract: CP-SAT workers per window (default 2)")
    group.add_argument("--window-contract-report", default=argparse.SUPPRESS, metavar="PATH",
                       help="With --window-contract: per-window report (JSON, rewritten after every window)")
    group.add_argument("--window-contract-warm-start", default=argparse.SUPPRESS, metavar="PATH",
                       help="With --window-contract: write the warm start (per-op cycles, shifted ops, budget "
                            "flag) to PATH without validation and fail the build intentionally before any CP-SAT solve")
    group.add_argument("--greedy-alt-policy", choices=["off", "first", "floor", "last", "tag"], default="off",
                       help="Alternative groups are off by default. 'tag' keeps the original greedy warm start "
                            "and leaves implementation choices open for whole-kernel CP-SAT. With --use-greedy, "
                            "'first' keeps the original implementation, 'floor' minimizes the capacity floor "
                            "one group at a time, and 'last' takes each group's last implementation.")
    group.add_argument("--greedy-store-fanout-first", action="store_true",
                       help="Prioritize ready stores by the number of memory reads depending on them.")
    group.add_argument("--greedy-alu-priority", choices=["key", "native-first"], default="key",
                       help="Wavefront only (an error otherwise): 'key' (default) native scalar ops and "
                            "shiftable vector ops in one wavefront order; 'native-first' native scalar-ALU ops "
                            "(e.g. address adds) are tried before the cycle's vector ops (lanes of a split shift "
                            "carried from the previous cycle are still placed first and can take scalar slots) "
                            "(docs/STARTUP_AND_STALL_LOOP.md)")
    group.add_argument("--greedy-flow-priority", choices=["key", "feeds-load-first", "chain-first"], default="key",
                       help="Wavefront: which ready flow op gets the flow slot: 'key' (default) the lowest "
                            "wavefront key; 'feeds-load-first' flow ops that a non-final load depends on (the "
                            "selects before the mid-kernel gathers) before the others "
                            "(docs/GREEDY_SHAPE_ABLATION.md section 12); 'chain-first' flow ops by group (chain) rank, then key")
    group.add_argument("--greedy-select-overflow", choices=["never", "valu", "valu2"], default="never",
                       help="Where a SelectChoice runs when the flow slot is taken: 'never' (default) always "
                            "a flow vselect; 'valu' the one-op multiply_add form (selects with a precomputed "
                            "delta) on the vector ALU when a vector slot is free (docs/GREEDY_SHAPE_ABLATION.md "
                            "section 12); 'valu2' also the two-op form of selects without a delta (subtract, "
                            "then multiply_add one cycle later, result one cycle later) when a vector slot is "
                            "free now and next cycle. An ablation switch and a CP-SAT warm-start generator, "
                            "not a tuned option")
    group.add_argument("--greedy-budget-force", choices=["same-cycle", "stall"], default="same-cycle",
                       help="Scratch model words: when an op the greedy's budget check deferred is forced past "
                            "the budget. 'same-cycle' (default) forces one deferred op per cycle whenever it has "
                            "a slot, so a run that reaches the budget overshoots it and fails address "
                            "assignment; 'stall' forces only in a cycle where nothing else was placed, as the "
                            "pools model does (docs/SCRATCH_CEILING_DIAGNOSIS.md). Not safe on every plan: a run can "
                            "paint itself in and then stay over budget (docs/STALL_DEADLOCK.md)")
    group.add_argument("--greedy-select-overflow-limit", type=_positive_int, default=None, metavar="N",
                       help="With --greedy-select-overflow valu: at most N selects take the multiply_add form "
                            "(default: no limit). The structure model's floor resolution gives one value")
    group.add_argument("--greedy-justify", type=_non_negative_int, default=0, metavar="N",
                       help="Shorten the greedy schedule by forward/backward justification, at most N "
                            "iterations (default 0 = off). Keeps the greedy's const/select encodings; a "
                            "candidate that breaks a slot limit, a precedence or the scratch budget is dropped")
    group.add_argument("--pressure-soft-threshold", type=_positive_finite_float, default=None, metavar="FRAC",
                       help="Pressure policy: fraction of the scratch budget above which the ready queue blends "
                            "in net pressure and busy-ALU shifts are suppressed (policy default 0.85)")
    group.add_argument("--pressure-critical-threshold", type=_positive_finite_float, default=None, metavar="FRAC",
                       help="Pressure policy: fraction of the scratch budget above which no vector op is "
                            "shifted (policy default 0.95)")
    group.add_argument("--pressure-inflation-threshold", type=_positive_finite_float, default=None, metavar="FRAC",
                       help="Pressure policy: fraction of the scratch budget above which producers with slack "
                            "are deferred (policy default 0.80; 1.0 or more turns deferral off)")
    group.add_argument("--greedy-budget-headroom", type=_non_negative_int, default=0, metavar="WORDS",
                       help="Scratch words the greedy keeps free below the budget (default 0)")
    group.add_argument("--scratch-model", choices=["words", "pools"], default="words",
                       help="What the schedulers' scratch budget bounds: 'words' (default) = live words at "
                            "every point; 'pools' = 8 * (most vectors live at once) + (most scalars live at "
                            "once) <= budget, under which address assignment always fits (a per-point word "
                            "count does not guarantee that; see docs/ALLOCATION_CONJECTURES.md)")
    group.add_argument("--cpsat-split-shift-hint", action="store_true", default=False,
                       help="With --greedy-split-shift and CP-SAT: keep the greedy's split shifts and hint "
                            "CP-SAT each lane at its own cycle, so the solver starts from the split-shift "
                            "schedule (default: the greedy that feeds CP-SAT makes no split shifts)")
    group.add_argument("--cpsat-greedy-bounds", choices=["full", "policy-only"], default="full",
                       help="How the greedy that feeds CP-SAT uses the ASAP/ALAP bounds: 'full' (default) "
                            "= ASAP deferral, clamping and capacity deferral; 'policy-only' = for the "
                            "pressure policy only, as with --use-greedy, so CP-SAT starts from the "
                            "greedy-only schedule")

    # Relaxed-scratch reference (analysis only; docs/RELAXED_SCRATCH_REFERENCE.md)
    group.add_argument("--scratch-budget-override", type=_positive_int, default=None, metavar="WORDS",
                       help="ANALYSIS ONLY: scratch words the greedy, the per-section repair, CP-SAT and "
                            "address assignment may use instead of the machine's 1536. Above 1536 the kernel "
                            "does not run on the real machine; it is saved as a marked relaxed-scratch kernel "
                            "and validated on a simulator with that much scratch.")

    _add_debug_ablations(group)

    import scheduler_rs
    _constraint_names = ", ".join(scheduler_rs.optional_constraint_group_names())
    group.add_argument("--disable-cpsat-constraints", type=str, default=None,
                       metavar="GROUP1,GROUP2,...",
                       help="Disable CP-SAT constraint groups. Use an empty value to enable every group. "
                            f"Valid: {_constraint_names}")
    group.add_argument("--no-cse-groups", action="store_true",
                       help="Disable CSE groups (debugging depth-3)")
    group.add_argument("--enable-trace-ids", action="store_true",
                       help="Enable trace IDs for semantic debugging (trace_input/trace_output)")

    # Optional encoding hints.
    group.add_argument("--hint-passes", action="store_true", dest="hint_passes",
                       default=False,
                       help="Enable all three hint passes (ConstChoice, SelectChoice, VALU shift).")
    group.add_argument("--const-choice-hint-pass", action="store_true", dest="enable_const_choice_hint_pass",
                       default=False,
                       help="ConstChoice hint pass: set add_imm where Flow has slack and Load is tight.")
    group.add_argument("--select-choice-hint-pass", action="store_true", dest="enable_select_choice_hint_pass",
                       default=False,
                       help="SelectChoice hint pass: free Flow slots where VALU has room for the multiply-add form.")
    group.add_argument("--valu-shift-hint-pass", action="store_true", dest="enable_valu_shift_hint_pass",
                       default=False,
                       help="VALU shift hint pass: add ops to shifted_ops where ALU has slack.")
    group.add_argument("--schedule-with-fixed-choices", action="store_true", dest="enable_schedule_with_fixed_choices",
                       default=False,
                       help="After hint passes, re-run greedy with encodings fixed to fill freed slots.")

    # Output (passed to Rust)
    group.add_argument("--output-json", type=str, default=None,
                       help=f"Schedule JSON path (default: {DEFAULT_SCHEDULER_JSON})")
    group.add_argument("--comment", type=str, default=None, help="Comment for schedule JSON")
    group.add_argument("--liveness-detail", type=str, default=None,
                       choices=["none", "summary", "full"],
                       help="Liveness detail in JSON")

    return group


def check_greedy_shape_combinations(get) -> None:
    """Reject greedy shape options that would be silently ignored (same rules as Rust's
    `config::check_greedy_shape_combinations`, which guards direct binding calls).

    Raises:
        ValueError: --greedy-select-overflow-limit without --greedy-select-overflow valu or valu2;
            --greedy-load-priority or --greedy-flow-priority other than key without
            --greedy-priority wavefront;
            --greedy-select-overflow valu or valu2 when a fixed select encoding (--select-choice fma or
            vselect), the select-choice hint pass (--select-choice-hint-pass, --hint-passes) or
            --schedule-with-fixed-choices owns the select encoding.
    """
    overflow = get("greedy_select_overflow", "never")
    if get("greedy_select_overflow_limit") is not None and overflow not in ("valu", "valu2"):
        raise ValueError("--greedy-select-overflow-limit needs --greedy-select-overflow valu or valu2; otherwise it is ignored")
    load_priority = get("greedy_load_priority", "key")
    if load_priority != "key" and get("greedy_priority", "fifo") != "wavefront":
        raise ValueError(f"--greedy-load-priority {load_priority} orders the wavefront priority only; "
                         "it needs --greedy-priority wavefront")
    flow_priority = get("greedy_flow_priority", "key")
    if flow_priority != "key" and get("greedy_priority", "fifo") != "wavefront":
        raise ValueError(f"--greedy-flow-priority {flow_priority} orders the wavefront priority only; "
                         "it needs --greedy-priority wavefront")
    alu_priority = get("greedy_alu_priority", "key")
    if alu_priority != "key" and get("greedy_priority", "fifo") != "wavefront":
        raise ValueError(f"--greedy-alu-priority {alu_priority} orders the wavefront priority only; "
                         "it needs --greedy-priority wavefront")
    if overflow in ("valu", "valu2"):
        select_choice = get("select_choice", "optimize")
        if select_choice != "optimize":
            owner = f"--select-choice {select_choice}"
        elif get("hint_passes", False) or get("enable_select_choice_hint_pass", False):
            owner = "the select-choice hint pass (--select-choice-hint-pass / --hint-passes)"
        elif get("enable_schedule_with_fixed_choices", False):
            owner = "--schedule-with-fixed-choices"
        else:
            owner = None
        if owner:
            raise ValueError(f"--greedy-select-overflow {overflow} is ignored when {owner} owns the select encoding")


def check_encoding_option_combinations(get) -> None:
    """Reject encoding options another option would silently override or ignore (same rules
    as Rust's `config::check_encoding_option_combinations`, which guards direct binding calls).

    Raises:
        ValueError: --greedy-early-stagger without --greedy-priority wavefront; a forced
            --const-choice / --select-choice / --valu-shift together with the hint pass that
            would overwrite it (--*-hint-pass, --hint-passes); --greedy-const-policy other than
            default under CP-SAT (no --use-greedy), with a forced --const-choice, or with the
            const-choice hint pass, all of which own the ConstChoice encoding instead.
    """
    if get("greedy_early_stagger") is not None and get("greedy_priority", "fifo") != "wavefront":
        raise ValueError("--greedy-early-stagger staggers the wavefront priority only; it needs --greedy-priority wavefront")
    all_hints = get("hint_passes", False)
    for name, hint in (("const_choice", "const_choice"), ("select_choice", "select_choice"), ("valu_shift", "valu_shift")):
        forced = get(name, "optimize")
        if forced != "optimize" and (all_hints or get(f"enable_{hint}_hint_pass", False)):
            flag = name.replace("_", "-")
            raise ValueError(f"--{flag} {forced} forces the encoding, and the {flag} hint pass "
                             f"(--{flag}-hint-pass / --hint-passes) would overwrite it; use one or the other")
    policy = get("greedy_const_policy", "default")
    if policy != "default":
        if not get("use_greedy", False):
            owner = "CP-SAT (it is greedy-only: the CP-SAT hint cannot name an ALU derivation; add --use-greedy)"
        elif get("const_choice", "optimize") != "optimize":
            owner = f"--const-choice {get('const_choice')}"
        elif all_hints or get("enable_const_choice_hint_pass", False):
            owner = "the const-choice hint pass (--const-choice-hint-pass / --hint-passes)"
        else:
            owner = None
        if owner:
            raise ValueError(f"--greedy-const-policy {policy} is ignored when {owner} owns the ConstChoice encoding")
    alt_policy = get("greedy_alt_policy", "off")
    if alt_policy == "tag":
        if get("use_greedy", False) or get("window_contract", False):
            raise ValueError("--greedy-alt-policy tag requires whole-kernel CP-SAT without --use-greedy or --window-contract")
    elif alt_policy != "off" and not get("use_greedy", False):
        raise ValueError(f"--greedy-alt-policy {alt_policy} is greedy-only: with CP-SAT the solver owns the "
                         "alternative groups (add --use-greedy)")


def args_to_build_kwargs(
    args=None,
    *,
    output_json: Optional[str] = None,
    use_git_sha: bool = True,
    **overrides,
) -> dict:
    """
    Produce kwargs for scheduler_rs.build_tick_tock_kernel_ssa from args and/or overrides.

    args: parsed namespace from add_kernel_build_args, or None to use overrides only.
    output_json: override output path.
    use_git_sha: include git SHA in run_options (default True).
    **overrides: kwargs that override args (e.g. rounds=4, batch_size=8).

    Returns dict suitable for scheduler_rs.build_tick_tock_kernel_ssa(**kwargs).
    Rust will reject unknown keys.
    """
    import scheduler_rs

    def get(name, default=None):
        if name in overrides:
            return overrides[name]
        if args is not None:
            return getattr(args, name, default)
        return default

    check_greedy_shape_combinations(get)
    check_encoding_option_combinations(get)
    # Not with --no-valu-shift: shifting is off, so --valu-shift alu shifts nothing.
    if get("use_greedy", False) and get("valu_shift", "optimize") == "alu" and get("enable_valu_shift", True):
        print("WARNING: --valu-shift alu under --use-greedy runs every shiftable vector op as 8 scalar ops, "
              "about one per cycle on the 12 scalar slots: expect a schedule several times longer "
              "(16 rounds: 7,148 cycles against 2,007)", file=sys.stderr)
    forest_height = get("forest_height", 10)
    n_nodes_val = get("n_nodes")
    n_nodes = n_nodes_val if n_nodes_val is not None else _n_nodes(forest_height)
    batch_size = get("batch_size", 256)
    rounds = get("rounds", 16)
    use_cpsat = not get("use_greedy", False)
    cpsat_time_limit = get("cpsat_time_limit", 3600.0)
    # Effective deterministic budget: option/override first, else the environment variable
    # the solver would fall back to, so run_options records what was actually applied.
    cpsat_deterministic_time = get("cpsat_deterministic_time")
    if cpsat_deterministic_time is None and os.environ.get("CPSAT_MAX_DETERMINISTIC_TIME"):
        cpsat_deterministic_time = _positive_finite_float(os.environ["CPSAT_MAX_DETERMINISTIC_TIME"])
    # force_zero_gap defaults to 2h time limit, but allow explicit override
    force_zero_gap = get("force_zero_gap", False)
    if force_zero_gap and cpsat_time_limit == 3600.0:  # Only auto-set if using default
        cpsat_time_limit = 7200
    per_section = get("per_section_optimize_secs")
    per_section_optimize = None if per_section is None or per_section <= 0 else per_section
    tree_reduce_max_depth = max(2, min(4, get("tree_reduce_max_depth", 3)))

    disable_raw = get("disable_cpsat_constraints")
    if disable_raw is None:
        disable_raw = os.environ.get("CPSAT_DISABLE_OPTIONAL_CONSTRAINTS")
    optional_constraint_groups_to_disable = None
    if disable_raw is not None:
        optional_constraint_groups_to_disable = [
            scheduler_rs.OptionalConstraintGroup.from_str(group.strip())
            for group in disable_raw.split(",")
            if group.strip()
        ]

    # CP-SAT tuning: send only what was set; record the effective values (defaults filled in by Rust).
    cpsat_tuning: dict[str, Any] = {
        key: (None if get(dest) == "none" and key not in ENUM_TUNING_KEYS else get(dest))
        for dest, key in CPSAT_TUNING_OPTIONS
        if get(dest) is not None
    }
    cert_model_options = None
    if "choice_restrictions" in cpsat_tuning:
        restr = dict(cpsat_tuning["choice_restrictions"])
        cert_model_options = restr.pop("_model_options", None)
        if cert_model_options is not None:
            from solver.count_bounds.pipeline import ADDRESS_REWRITE_DEFAULTS

            cert_model_options = ADDRESS_REWRITE_DEFAULTS | cert_model_options
        cpsat_tuning["choice_restrictions"] = restr
        if (restr.get("fix_not") or restr.get("count_rows")) and cpsat_tuning.get("symmetry_rows", "none") != "none":
            raise ValueError("--choice-restrictions with restrictions needs --cpsat-symmetry-rows none: "
                             "ordering rows are not invariant under a per-site restriction")
    cpsat_tuning_json = json.dumps(cpsat_tuning) if cpsat_tuning else None
    cpsat_tuning_effective = json.loads(scheduler_rs.resolve_cpsat_tuning(cpsat_tuning_json))

    scratch_size, scratch_constraint = scratch_settings(get)
    relaxed = is_relaxed_scratch(scratch_size, scratch_constraint)

    out_path = output_json if output_json is not None else get("output_json")
    if out_path is None:
        out_path = RELAXED_SCHEDULER_JSON if relaxed else DEFAULT_SCHEDULER_JSON
    elif relaxed and os.path.basename(out_path) in NORMAL_KERNEL_PATHS:
        raise ValueError(f"refusing to write a relaxed-scratch build to {out_path}, a normal kernel/result path")

    emission = emission_options(get)
    window_contract = window_contract_spec(get)
    run_options = {
        "window_contract": window_contract,
        **emission,
        "forest_height": forest_height,
        "n_nodes": n_nodes,
        "batch_size": batch_size,
        "rounds": rounds,
        "use_cpsat": use_cpsat,
        "cpsat_time_limit": cpsat_time_limit,
        "cpsat_deterministic_time": cpsat_deterministic_time,
        "cpsat_scratch_time": get("cpsat_scratch_time", "phase"),
        "cpsat_tuning": cpsat_tuning_effective,
        "disabled_cpsat_constraints": [group.name for group in optional_constraint_groups_to_disable or []],
        "per_section_optimize_secs": per_section_optimize,
        "enable_valu_shift": get("enable_valu_shift", True),
        "tree_reduce_max_depth": tree_reduce_max_depth,
        "const_choice": get("const_choice", "optimize"),
        "select_choice": get("select_choice", "optimize"),
        "valu_shift": get("valu_shift", "optimize"),
        "force_zero_gap": get("force_zero_gap", False) and use_cpsat,
        "asap_alap_tightening": get("asap_alap_tightening", "energetic"),
        "enable_scratch_tightening": get("enable_scratch_tightening", False) and use_cpsat,
        "symmetry_precedence_integrated": get("symmetry_precedence_integrated", False),
        "precedence_neutral_horizon": get("precedence_neutral_horizon", False),
        "scheduling_pressure_policy": get("scheduling_pressure_policy", "adaptive"),
        "enable_cse_groups": not get("no_cse_groups", False),
        "enable_trace_ids": get("enable_trace_ids", False),
        "enable_bulk_move": get("enable_bulk_move", False),
        "enable_vbroadcast_elimination": get("enable_eliminate_vbroadcast", False),
        "greedy_use_full_bounds": get("greedy_use_full_bounds", False),
        "enable_const_choice_hint_pass": get("hint_passes", False) or get("enable_const_choice_hint_pass", False),
        "enable_select_choice_hint_pass": get("hint_passes", False) or get("enable_select_choice_hint_pass", False),
        "enable_valu_shift_hint_pass": get("hint_passes", False) or get("enable_valu_shift_hint_pass", False),
        "enable_schedule_with_fixed_choices": get("enable_schedule_with_fixed_choices", False),
        "greedy_barriers": get("greedy_barriers", "round"),
        "greedy_priority": get("greedy_priority", "fifo"),
        "greedy_stagger_cycles": get("greedy_stagger_cycles", DEFAULT_GREEDY_STAGGER_CYCLES),
        "greedy_groups_in_flight": get("greedy_groups_in_flight", DEFAULT_GREEDY_GROUPS_IN_FLIGHT),
        "greedy_split_shift": get("greedy_split_shift", False),
        "greedy_justify": get("greedy_justify", 0),
        "cpsat_split_shift_hint": get("cpsat_split_shift_hint", False),
        "cpsat_greedy_bounds": get("cpsat_greedy_bounds", "full"),
        "greedy_shift_policy": get("greedy_shift_policy", "when-full"),
        "greedy_shift_target": get("greedy_shift_target"),
        "greedy_load_priority": get("greedy_load_priority", "key"),
        "greedy_flow_priority": get("greedy_flow_priority", "key"),
        "greedy_select_overflow": get("greedy_select_overflow", "never"),
        "greedy_select_overflow_limit": get("greedy_select_overflow_limit"),
        "greedy_budget_force": get("greedy_budget_force", "same-cycle"),
        "greedy_alu_priority": get("greedy_alu_priority", "key"),
        "greedy_store_fanout_first": get("greedy_store_fanout_first", False),
        "greedy_const_policy": get("greedy_const_policy", "default"),
        "greedy_alt_policy": get("greedy_alt_policy", "off"),
        "greedy_early_stagger": get("greedy_early_stagger"),
        "pressure_soft_threshold": get("pressure_soft_threshold"),
        "pressure_critical_threshold": get("pressure_critical_threshold"),
        "pressure_inflation_threshold": get("pressure_inflation_threshold"),
        "greedy_budget_headroom": get("greedy_budget_headroom", 0),
        "scratch_size": scratch_size,
        "scratch_constraint": scratch_constraint,
        "relaxed_scratch": relaxed,
        "scratch_model": get("scratch_model", "words"),
        "memory_contract": resolve_memory_contract(
            get("memory_contract"), get("emission_plan"),
            get("execution_contract") or ("graded" if get("emit_pauses", True) is False else "per-yield-wrapped"),
            {"forest_height": forest_height, "n_nodes": n_nodes, "batch_size": batch_size, "rounds": rounds},
        ).to_json(),
        "execution_contract": get("execution_contract") or ("graded" if get("emit_pauses", True) is False else "per-yield-wrapped"),
        "pause_ops": 0 if (get("execution_contract") == "graded" or get("emit_pauses", True) is False)
                     else (2 if get("execution_contract") in (None, "per-yield-wrapped") else 1),
        "pause_bundles": 2 if get("execution_contract") in (None, "per-yield-wrapped") and get("emit_pauses", True) is not False else 0,
    }
    if not get("verify_same_cycle_scratch", True):
        run_options["verify_same_cycle_scratch"] = False
    if not emission["broadcast_reload_limit"]:
        run_options.pop("broadcast_reload_limit")
        run_options.pop("force_broadcast_reload")
    origin_path = get("origin_certificate")
    origin_bytes = Path(origin_path).read_bytes() if origin_path is not None else None
    if origin_bytes is not None:
        run_options["origin_certificate_sha256"] = hashlib.sha256(origin_bytes).hexdigest()
    git_sha = _get_git_sha() if use_git_sha else None
    enable_cse = False if get("no_cse_groups", False) else None
    if get("auto_packet_band") and get("auto_xor_masks"):
        raise ValueError("select one automatic emission policy")
    joint_portfolio = get("auto_joint_packet_portfolio")
    auto_pair_high = get("auto_cached_pair_high") or joint_portfolio
    auto_emission = get("auto_packet_band") or get("auto_xor_masks") or auto_pair_high
    phases = [i for i in (1, 2, 3) if get(f"auto_phase{i}", False)]
    if phases:
        flag = f"--auto-phase{phases[0]}"
        limit = get("auto_shortlist", 6)
        budget = get("auto_dtime", 2.0)
        if type(limit) is not int or limit < 1:
            raise ValueError("--auto-shortlist must be a positive integer")
        if not isinstance(budget, (int, float)) or not math.isfinite(budget) or budget <= 0:
            raise ValueError("--auto-dtime must be finite and positive")
        if use_cpsat:
            raise ValueError(f"{flag} requires --use-greedy")
        if max(phases) > 1 and (get("enable_trace_ids") or run_options["execution_contract"] != "graded"):
            raise ValueError("early packet selection needs untraced graded execution")
        if auto_emission or per_section_optimize or origin_path is not None or get("subprogram_json") or get("emit_only"):
            raise ValueError(f"{flag} needs a whole ordinary build without other automatic emission policies "
                             "or an origin certificate")
        # An explicit plan can supersede the trial's flags or depend on a particular representation.
        for key, default in EMISSION_DEFAULTS.items():
            if key in {"index_form", "merge_hash_stages", "cached_select", "select_bit_source", "values_only"}:
                continue
            if emission[key] != default:
                raise ValueError(f"{flag} conflicts with --{key.replace('_', '-')}")
    # The deferred bank portfolio returns the best of several scheduled kernels.
    # There is no single final solve to own the report or warm-start dump.
    if (window_contract and emission["packet_grandchild_cpsat_choice"]
            and not emission["packet_grandchild_cpsat_seed_bounded"]):
        raise ValueError("--window-contract needs a fixed bank plan or --packet-grandchild-cpsat-seed-bounded "
                         "with --packet-grandchild-cpsat-choice")
    if joint_portfolio and (
        emission["address_forms"]
        or emission["packet_child_shared_bank_sites"]
        or emission["packet_grandchild_cpsat_choice"]
        or get("auto_xor_masks")
    ):
        raise ValueError("automatic joint packets require independent discovery of packet choices")
    if auto_pair_high and (get("enable_trace_ids") or per_section_optimize):
        raise ValueError("automatic cached-pair choice requires an untraced whole-program build")
    if auto_pair_high and any(isinstance(key, int) for key in (emission["address_forms"] or ())):
        raise ValueError("automatic cached-pair choice requires round/group address-form keys")
    if cpsat_tuning.get("choice_restrictions") and (auto_emission or phases):
        raise ValueError("automatic emission cannot use choice restrictions from another emission")
    if cpsat_tuning.get("makespan_lower_bound") and (auto_emission or phases):
        raise ValueError("automatic emission cannot use a makespan certificate from another emission")
    if cert_model_options:
        diff = {k: (v, run_options.get(k)) for k, v in cert_model_options.items() if run_options.get(k) != v}
        if diff:
            raise ValueError(f"the count-bounds certificate is about other model options (certificate, this build): {diff}")

    return {
        **emission,
        **({"origin_certificate_json": origin_bytes.decode("utf-8")} if origin_bytes is not None else {}),
        "packet_records": json.dumps(emission["packet_records"]) if emission["packet_records"] else None,
        "forest_height": forest_height,
        "n_nodes": n_nodes,
        "batch_size": batch_size,
        "rounds": rounds,
        "enable_valu_shift": get("enable_valu_shift", True),
        "verbose": True,  # caller can override
        "use_cpsat": use_cpsat,
        "cpsat_time_limit": cpsat_time_limit,
        "cpsat_deterministic_time": cpsat_deterministic_time,
        "cpsat_scratch_time": get("cpsat_scratch_time", "phase"),
        "cpsat_tuning_json": cpsat_tuning_json,
        "per_section_optimize_secs": per_section_optimize,
        "output_json": out_path,
        "tree_reduce_max_depth": tree_reduce_max_depth,
        "const_choice": get("const_choice", "optimize"),
        "select_choice": get("select_choice", "optimize"),
        "valu_shift": get("valu_shift", "optimize"),
        "force_zero_gap": get("force_zero_gap", False) if use_cpsat else None,
        "asap_alap_tightening": get("asap_alap_tightening", "energetic"),
        "enable_scratch_tightening": get("enable_scratch_tightening", False) if use_cpsat else None,
        "symmetry_precedence_integrated": get("symmetry_precedence_integrated", False),
        "precedence_neutral_horizon": get("precedence_neutral_horizon", False),
        "run_options_json": json.dumps(run_options),
        "git_sha": git_sha,
        "comment": get("comment"),
        "liveness_detail": get("liveness_detail"),
        "scheduling_pressure_policy": get("scheduling_pressure_policy", "adaptive"),
        "optional_constraint_groups_to_disable": optional_constraint_groups_to_disable,
        "enable_cse_groups": enable_cse,
        "enable_trace_ids": get("enable_trace_ids", False),
        "verify_same_cycle_scratch": get("verify_same_cycle_scratch", True),
        "enable_bulk_move": get("enable_bulk_move", False),
        "enable_vbroadcast_elimination": True if get("enable_eliminate_vbroadcast", False) else None,
        "greedy_use_full_bounds": get("greedy_use_full_bounds", False),
        "enable_const_choice_hint_pass": get("hint_passes", False) or get("enable_const_choice_hint_pass", False),
        "enable_select_choice_hint_pass": get("hint_passes", False) or get("enable_select_choice_hint_pass", False),
        "enable_valu_shift_hint_pass": get("hint_passes", False) or get("enable_valu_shift_hint_pass", False),
        "enable_schedule_with_fixed_choices": get("enable_schedule_with_fixed_choices", False),
        "greedy_barriers": get("greedy_barriers", "round"),
        "greedy_priority": get("greedy_priority", "fifo"),
        "greedy_stagger_cycles": get("greedy_stagger_cycles", DEFAULT_GREEDY_STAGGER_CYCLES),
        "greedy_groups_in_flight": get("greedy_groups_in_flight", DEFAULT_GREEDY_GROUPS_IN_FLIGHT),
        "greedy_split_shift": get("greedy_split_shift", False),
        "greedy_justify": get("greedy_justify", 0),
        "cpsat_split_shift_hint": get("cpsat_split_shift_hint", False),
        "cpsat_greedy_policy_bounds": get("cpsat_greedy_bounds", "full") == "policy-only",
        "greedy_shift_policy": get("greedy_shift_policy", "when-full"),
        "greedy_shift_target": get("greedy_shift_target"),
        "greedy_load_priority": get("greedy_load_priority", "key"),
        "greedy_flow_priority": get("greedy_flow_priority", "key"),
        "greedy_select_overflow": get("greedy_select_overflow", "never"),
        "greedy_select_overflow_limit": get("greedy_select_overflow_limit"),
        "greedy_budget_force": get("greedy_budget_force", "same-cycle"),
        "greedy_alu_priority": get("greedy_alu_priority", "key"),
        "greedy_store_fanout_first": get("greedy_store_fanout_first", False),
        "greedy_const_policy": get("greedy_const_policy", "default"),
        "window_contract_json": json.dumps(window_contract) if window_contract else None,
        "greedy_alt_policy": get("greedy_alt_policy", "off"),
        "greedy_early_stagger": get("greedy_early_stagger"),
        "pressure_soft_threshold": get("pressure_soft_threshold"),
        "pressure_critical_threshold": get("pressure_critical_threshold"),
        "pressure_inflation_threshold": get("pressure_inflation_threshold"),
        "greedy_budget_headroom": get("greedy_budget_headroom", 0),
        "scratch_size": scratch_size,
        "scratch_constraint": scratch_constraint,
        "scratch_model": get("scratch_model", "words"),
        "execution_contract": get("execution_contract") or ("graded" if get("emit_pauses", True) is False else "per-yield-wrapped"),
        # Stage 1 store legality in Rust (scheduler_rs kernel_builder/memory_contract), with this
        # benchmark's output contract applied (the indices are an output unless values-only).
        "memory_contract": json.dumps(_binding_memory_contract(run_options["memory_contract"], emission["values_only"])),
    }


def build_kernel_with_args(
    args: Optional[Any] = None,
    *,
    verbose: bool = True,
    output_json: Optional[str] = None,
    use_git_sha: bool = True,
    cached_pair_high_score: Callable[[list], int] | None = None,
    **overrides: Any,
):
    """
    Call scheduler_rs.build_tick_tock_kernel_ssa with options from args and/or overrides.

    Automatic searches run here, after args_to_build_kwargs constructs and validates
    the baseline. Direct binding calls with the baseline alone skip those searches.
    """
    import scheduler_rs

    kwargs = args_to_build_kwargs(args, output_json=output_json, use_git_sha=use_git_sha, **overrides)
    kwargs["verbose"] = verbose

    def option(key, default):
        return overrides.get(key, getattr(args, key, default))

    phases = [i for i in (1, 2, 3) if option(f"auto_phase{i}", False)]
    if phases:
        from solver.auto_phases import choose as choose_phases

        kwargs = choose_phases(kwargs, phases, option("auto_shortlist", 6), option("auto_dtime", 2.0), verbose)
    joint_portfolio = option("auto_joint_packet_portfolio", False)
    semantic_layout = kwargs
    if joint_portfolio or option("auto_packet_band", False):
        from solver.ordinary_packet_layout import choose

        kwargs, receipt = choose(kwargs)
        if verbose:
            print(f"Packet layout choice: {receipt['selected']} ({receipt['legal_layouts']} legal layouts)", flush=True)
    if option("auto_xor_masks", False):
        from solver.ordinary_packet_layout import choose_xor_masks

        kwargs, receipt = choose_xor_masks(kwargs)
        if verbose:
            print(f"XOR mask choice: {receipt['selected']}", flush=True)
    deferred_bank_portfolio = kwargs["packet_grandchild_cpsat_choice"] and not kwargs["packet_grandchild_cpsat_seed_bounded"]
    ordinary_layout = kwargs
    if joint_portfolio or option("auto_cached_pair_high", False):
        from solver.ordinary_packet_layout import choose_cached_pair_high

        score = None if deferred_bank_portfolio else cached_pair_high_score
        kwargs, receipt = choose_cached_pair_high(kwargs, score=score)
        if verbose:
            print(f"Cached-pair high choice: {receipt['selected']}", flush=True)
    if joint_portfolio:
        from solver.joint_packet_portfolio import choose_joint, choose_record_chain

        kwargs, receipt = choose_joint(ordinary_layout, kwargs, score=cached_pair_high_score)
        kwargs = choose_record_chain(semantic_layout, kwargs, score=cached_pair_high_score)
        if verbose:
            print(f"Joint packet choice: {receipt['selected']}", flush=True)
            chain = json.loads(kwargs["run_options_json"]).get("auto_packet_record_chain")
            if chain is not None:
                print(f"Packet record chain choice: {chain['selected']}", flush=True)
    if deferred_bank_portfolio:
        from solver.packet_bank_portfolio import build_packet_bank_portfolio

        return build_packet_bank_portfolio(
            scheduler_rs.build_tick_tock_kernel_ssa,
            (scheduler_rs.ScratchBudgetExceeded, scheduler_rs.ScratchAllocationFailed),
            kwargs,
        )
    return scheduler_rs.build_tick_tock_kernel_ssa(**kwargs)
