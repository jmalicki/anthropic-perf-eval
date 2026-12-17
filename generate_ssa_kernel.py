#!/usr/bin/env python3
"""Generate optimized kernel using SSA builder with CP-SAT.

This is the recommended approach for generating high-quality kernels.
The SSA builder eliminates false dependencies, and CP-SAT finds optimal schedules.

Default settings:
- execution_contract=graded (no pause wrappers; use per-yield for checkpoint debugging)
- enable_valu_shift=True (VALU→ALU shifting for better slot use)
- use_cpsat=True (optimal scheduling)
- cpsat_time_limit=600 (10 minutes - good default)
- validate=True (validate against reference; use --no-validate to skip)

Example usage:
    # Default (CP-SAT with VALU shift, validation on)
    python generate_ssa_kernel.py

    # Quick iteration with greedy scheduler (no validation)
    python generate_ssa_kernel.py --use-greedy --no-validate

    # Longer optimization
    python generate_ssa_kernel.py --cpsat-time-limit 3600

    # Kernel written to kernel_to_validate.json when validating; re-validate without rebuilding:
    python generate_ssa_kernel.py --validate-only kernel_to_validate.json
"""

import argparse
from copy import copy
import dataclasses
import hashlib
import json
import math
import os
from pathlib import Path
import random
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

from kernel_build_args import (
    DEFAULT_SCHEDULER_JSON,
    MACHINE_SCRATCH_SIZE,
    NORMAL_KERNEL_PATHS,
    RELAXED_SCHEDULER_JSON,
    add_kernel_build_args,
    is_relaxed_scratch,
    scratch_settings,
    args_to_build_kwargs,
    build_kernel_with_args,
    n_nodes_for_height,
    non_default_emission_options,
    window_contract_spec,
)
from scripts.output_paths import require_distinct_outputs
from solver.memory_contract import MemoryContract, format_effects, precondition_refusals, run_and_check
from solver.memory_contract.benchmark import observe_indices, perfect_tree_shape, require_matching_shape
from solver.memory_contract.benchmark import shape as problem_shape

BASELINE = 147734

# Default kernel output of a relaxed-scratch build.
RELAXED_KERNEL_JSON = "kernel_relaxed_scratch.json"


def relaxed_scratch_banner(scratch_size, scratch_constraint):
    """Loud multi-line warning that this build is an analysis reference, not a kernel."""
    limit = f"{scratch_size} words" + ("" if scratch_constraint else ", no CP-SAT scratch constraint")
    bar = "!" * 80
    return "\n".join([
        bar,
        f"!!  RELAXED SCRATCH ({limit})",
        f"!!  ANALYSIS ONLY: this kernel is NOT valid on the real machine ({MACHINE_SCRATCH_SIZE} words).",
        "!!  Its cycle count is a heuristic schedule under a relaxed constraint, not a floor;",
        "!!  CP-SAT's lb_cycles is the floor. Never record it as a result.",
        "!!  See docs/RELAXED_SCRATCH_REFERENCE.md.",
        bar,
    ])


class _CommonHelp(argparse.HelpFormatter):
    """Keep routine invocations visible without duplicating the parser or its defaults."""

    common = {
        "--help", "--no-validate", "--validate-only", "--save-kernel", "--seed", "--quiet",
        "--values-only", "--full-output", "--forest-height", "--n-nodes", "--batch-size", "--rounds",
        "--cpsat-time-limit", "--cpsat-workers", "--use-greedy", "--tree-reduce-max-depth",
        "--output-json", "--debug-ablation",
    }
    summaries = {
        "--execution-contract": "Pause behavior (default: %(default)s).",
        "--memory-contract": "Memory to preserve (default: plan or frame-preserving).",
        "--emission-plan": "Load a tree-access plan from JSON.",
        "--cpsat-deterministic-time": "Reproducible work budget per solve. Keep the wall-clock limit generous.",
        "--cpsat-random-seed": "Set the CP-SAT search seed.",
    }

    def add_arguments(self, actions):
        for action in actions:
            for flag in action.option_strings:
                if flag in self.summaries:
                    action = copy(action)
                    action.help = self.summaries[flag]
                elif flag not in self.common:
                    continue
                self.add_argument(action)
                break


class _GeneratorHelp(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        if values == "all":
            parser.formatter_class = argparse.HelpFormatter
        parser.print_help()
        parser.exit()


def main():
    parser = argparse.ArgumentParser(
        description="Generate and validate an SSA kernel with CP-SAT or the greedy scheduler.",
        usage="%(prog)s [options]  (see --help all for the full list)",
        formatter_class=_CommonHelp, add_help=False,
    )
    parser.add_argument("-h", "--help", action=_GeneratorHelp, nargs="?", choices=["common", "all"],
                        const="common", metavar="all", default=argparse.SUPPRESS,
                        help="Show common options. Use --help all for emission, scheduling and solver tuning.")
    add_kernel_build_args(parser)
    # The CLI targets final-output grading. Keep the Python builder's checkpoint default.
    parser.set_defaults(execution_contract="graded")

    # Script-specific options (not passed to Rust)
    parser.add_argument("--validate", action="store_true", default=True,
                        help="Validate against reference kernel (default: True). Kernel is always saved before validation for debugging.")
    parser.add_argument("--no-validate", action="store_false", dest="validate",
                        help="Skip validation (enabled by default).")
    parser.add_argument("--no-dataflow-check", action="store_false", dest="dataflow_check", default=True,
                        help="With --validate, skip the symbolic kernel-vs-SSA replay (verification/kernel_dataflow.py)")
    parser.add_argument("--validate-only", type=str, metavar="PATH", default=None,
                        help="Load kernel from JSON and run validation only (no build). Use same forest_height, batch_size, rounds, seed.")
    parser.add_argument("--save-kernel", type=str, metavar="PATH", default=None,
                        help="Save instruction list to JSON (default when --validate: kernel_to_validate.json). Rerun with --validate-only PATH.")
    parser.add_argument("--seed", type=int, default=123,
                        help="Random seed for validation (default: 123)")
    parser.add_argument("-q", "--quiet", action="store_true",
                        help="Suppress verbose output from Rust scheduler")
    parser.add_argument("--show-scheduled-cycles", action="store_true",
                        help="Diagnostic: also print the schedule length and how it relates to the cycle count "
                             "(the two pause bundles, empty bundles). Cycles is always the simulator count.")
    parser.add_argument("--physical-operand-sharing", type=float, metavar="DTIME",
                        help="After allocation, share proved equal scratch operands in a straight-line graded kernel. "
                             "Opt-in CP-SAT deterministic budget, with separate parent tape and provenance report.")

    parser.add_argument("--count-bounds", action="store_true",
                        help="Compiler slice (off by default): build and replay the greedy incumbent of these options, "
                             "prove encoding bounds at makespan <= its cycles over a relaxation "
                             "(python -m solver.count_bounds.pipeline, Stage 1), and pass the proved restrictions to "
                             "the full-kernel CP-SAT (--choice-restrictions). Needs CP-SAT (not --use-greedy). "
                             "Certificate: <output-json>.count_bounds.json. docs/research/count_bounds.md")

    parser.add_argument("--cpsat-bound-stage", action="store_true",
                        help="Bound stage (off by default): build the greedy schedule of these options, compute the "
                             "time-indexed LP bound of its op graph and check it exactly "
                             "(scripts/research/time_indexed_bound.py --certify, in a subprocess), and pass it to the "
                             "full-kernel CP-SAT as --cpsat-makespan-lower-bound. Certificate: "
                             "<output-json>.bound.json. docs/research/cpsat-bound-stage.md")

    parser.add_argument("--scalar-issue-dtime", type=float,
                        help="Opt in to post-allocation scalar issue selection with this deterministic budget per block")
    parser.add_argument("--scalar-issue-radius", type=int,
                        help="Maximum movement from the original physical issue tick (default: 1)")
    parser.add_argument("--physical-dead-store-producers", action="store_true",
                        help="After allocation, remove pure producers with no path to any observed memory word")
    parser.add_argument("--physical-scratch-retime", action="store_true",
                        help="Try checked physical scratch relocation and retiming, retaining the shorter tape")
    parser.add_argument("--physical-partial-splats", action="store_true",
                        help="After allocation, lower splats with unobserved lanes without moving issue bundles")

    args = parser.parse_args()
    try:
        window_spec = window_contract_spec(vars(args).get)
    except ValueError as exc:
        parser.error(str(exc))
    if args.greedy_alt_policy == "tag":
        if args.validate_only:
            parser.error("--greedy-alt-policy tag requires a new build")
        if args.count_bounds or args.cpsat_bound_stage:
            parser.error("the certificate stages do not model the alternative groups opened by --greedy-alt-policy tag")
    if window_spec is not None and args.validate_only:
        parser.error("--window-contract requires a new build and cannot run with --validate-only")
    if args.scalar_issue_dtime is not None and (
        not math.isfinite(args.scalar_issue_dtime) or args.scalar_issue_dtime <= 0
    ):
        parser.error("--scalar-issue-dtime must be finite and positive")
    if args.scalar_issue_radius is not None and (
        args.scalar_issue_radius < 0 or args.scalar_issue_dtime is None
    ):
        parser.error("--scalar-issue-radius requires --scalar-issue-dtime and a nonnegative radius")
    if args.scalar_issue_dtime is not None and (
        args.validate_only or (args.n_nodes is not None and args.n_nodes != n_nodes_for_height(args.forest_height))
    ):
        parser.error("--scalar-issue-dtime requires a new build with the full benchmark tree")
    for flag in ("physical_dead_store_producers", "physical_partial_splats"):
        if getattr(args, flag) and (
            args.validate_only or (args.n_nodes is not None and args.n_nodes != n_nodes_for_height(args.forest_height))
        ):
            parser.error(f"--{flag.replace('_', '-')} requires a new build with the full benchmark tree")
    if args.physical_operand_sharing is not None:
        if not math.isfinite(args.physical_operand_sharing) or args.physical_operand_sharing <= 0:
            parser.error("--physical-operand-sharing needs a finite positive deterministic budget")
        if args.validate_only or args.execution_contract != "graded":
            parser.error("--physical-operand-sharing needs a new build with --execution-contract graded")
        if args.n_nodes is not None and args.n_nodes != n_nodes_for_height(args.forest_height):
            parser.error("--physical-operand-sharing requires the full benchmark tree")
    # Validate-only: load kernel and run validation, then exit
    if args.validate_only:
        return run_validate_only(
            args.validate_only,
            args.forest_height,
            args.batch_size,
            args.rounds,
            args.seed,
            # Omission preserves the output contract recorded by the producer.
            values_only=getattr(args, "values_only", None),
            # Omission preserves the memory contract recorded by the producer (legacy: frame-preserving).
            memory_contract=getattr(args, "memory_contract", None),
            n_nodes=args.n_nodes,
        )
    if args.validate and args.n_nodes is not None:
        try:
            shape = perfect_tree_shape(args.forest_height, args.batch_size, args.rounds)
            require_matching_shape(shape, {"n_nodes": args.n_nodes}, "build")
        except ValueError as exc:
            parser.error(f"--validate: {exc}")

    scratch_size, scratch_constraint = scratch_settings(lambda name, default=None: getattr(args, name, default))
    relaxed = is_relaxed_scratch(scratch_size, scratch_constraint)
    if args.physical_operand_sharing is not None and (scratch_size != MACHINE_SCRATCH_SIZE or not scratch_constraint):
        parser.error("--physical-operand-sharing requires the normal machine scratch budget")
    if relaxed:
        if args.output_json is None:
            args.output_json = RELAXED_SCHEDULER_JSON
        if args.save_kernel is None:
            args.save_kernel = RELAXED_KERNEL_JSON
        for path in (args.output_json, args.save_kernel):
            if os.path.basename(path) in NORMAL_KERNEL_PATHS:
                print(f"error: refusing to write a relaxed-scratch build to {path}, a normal kernel/result path; "
                      f"use another path (default {RELAXED_KERNEL_JSON} / {RELAXED_SCHEDULER_JSON})",
                      file=sys.stderr)
                return 2
        if args.enable_scratch_tightening and not scratch_constraint:
            print("error: scratch tightening needs a scratch constraint; drop --debug-ablation no-scratch-constraint",
                  file=sys.stderr)
            return 2

    if (window_spec is not None or args.physical_operand_sharing is not None or args.scalar_issue_dtime is not None
            or args.physical_dead_store_producers or args.physical_partial_splats or args.physical_scratch_retime):
        schedule = args.output_json if args.output_json is not None else DEFAULT_SCHEDULER_JSON
        if args.save_kernel is None and args.validate:
            args.save_kernel = "kernel_to_validate.json"
        outputs = [schedule]
        if window_spec is not None:
            # A warm-start dump stops the build before it would write the report.
            outputs.append(window_spec["warm_start_only"] or window_spec["output"])
        if args.physical_operand_sharing is not None:
            if args.save_kernel is None:
                args.save_kernel = f"{schedule}.operand-sharing.kernel.json"
            outputs.extend(sharing_sidecars(schedule))
        if args.save_kernel is not None:
            outputs.append(args.save_kernel)
        base = os.path.splitext(schedule)[0]
        if args.count_bounds:
            outputs.extend((f"{base}.count_bounds_incumbent.json", f"{base}.count_bounds.json"))
        if args.cpsat_bound_stage:
            outputs.extend((f"{base}.bound_greedy.json", f"{base}.bound.json"))
        try:
            inputs = (args.emission_plan, args.transform_plan, args.origin_certificate)
            require_distinct_outputs(outputs, inputs=(p for p in inputs if p))
        except (OSError, ValueError) as exc:
            parser.error(str(exc))

    if getattr(args, "values_only", None) is False and "values-only" in (args.transform or []):
        parser.error("--full-output cannot be combined with --transform values-only")
    if args.cpsat_vector_literal_splats and (args.count_bounds or args.cpsat_bound_stage):
        parser.error("the certificate stages do not model per-lane vector literal splats")
    if args.count_bounds:
        if args.use_greedy:
            parser.error("--count-bounds restricts the CP-SAT model; drop --use-greedy")
        if getattr(args, "choice_restrictions", None) is not None:
            parser.error("--count-bounds derives the restrictions; drop --choice-restrictions")
        if getattr(args, "cpsat_symmetry_rows", None) != "none":
            parser.error("--count-bounds needs --cpsat-symmetry-rows none (declared ordering rows are not invariant "
                         "under per-site restrictions)")
        status = count_bounds_stage1(args)
        if status:
            return status
    if args.cpsat_bound_stage:
        if args.use_greedy:
            parser.error("--cpsat-bound-stage bounds the CP-SAT model; drop --use-greedy")
        if getattr(args, "cpsat_makespan_lower_bound", None) is not None:
            parser.error("--cpsat-bound-stage computes the bound; drop --cpsat-makespan-lower-bound")
        bound_stage(args)
    verbose = not args.quiet  # Show Rust scheduler progress by default

    if relaxed:
        print(relaxed_scratch_banner(scratch_size, scratch_constraint))

    # Derive n_nodes if not set
    n_nodes_val = getattr(args, "n_nodes", None)
    if n_nodes_val is None:
        n_nodes_val = n_nodes_for_height(args.forest_height)
    tree_reduce_max_depth = max(2, min(4, args.tree_reduce_max_depth))
    if tree_reduce_max_depth != args.tree_reduce_max_depth and verbose:
        print(f"  tree_reduce_max_depth clamped to {tree_reduce_max_depth} (allowed 2..4)")
    per_section_optimize = (
        None if args.per_section_optimize_secs is None or args.per_section_optimize_secs <= 0
        else args.per_section_optimize_secs
    )
    cpsat_time_limit = args.cpsat_time_limit
    # force_zero_gap defaults to 2h time limit, but allow explicit override
    if args.force_zero_gap and cpsat_time_limit == 3600.0:  # Only auto-set if using default
        cpsat_time_limit = 7200
        if verbose:
            print(f"  (force_zero_gap: using cpsat_time_limit={cpsat_time_limit:.0f}s to allow proving optimality)")
    elif args.force_zero_gap and verbose:
        print(f"  (force_zero_gap: using explicit cpsat_time_limit={cpsat_time_limit:.0f}s)")

    scheduler_name = "greedy" if args.use_greedy else f"CP-SAT ({cpsat_time_limit:.0f}s)"
    print(f"Building SSA kernel with {scheduler_name}...")
    print(f"  forest_height={args.forest_height}, n_nodes={n_nodes_val}")
    print(f"  batch_size={args.batch_size}, rounds={args.rounds}")
    print(f"  enable_valu_shift={args.enable_valu_shift}")
    print(f"  tree_reduce_max_depth={tree_reduce_max_depth}")
    if per_section_optimize is not None:
        print(f"  per_section_optimize_secs={per_section_optimize}")
    if args.const_choice != "optimize" or args.select_choice != "optimize" or args.valu_shift != "optimize":
        print(f"  const_choice={args.const_choice}, select_choice={args.select_choice}, valu_shift={args.valu_shift}")
    try:
        build_kwargs = args_to_build_kwargs(args)
    except ValueError as e:  # an option combination that would be ignored or overridden
        parser.error(str(e))
    emission = non_default_emission_options(build_kwargs)
    if emission:
        print("  emission options: " + ", ".join(f"{k}={v}" for k, v in emission.items()))
    if build_kwargs.get("optional_constraint_groups_to_disable"):
        names = [g.name for g in build_kwargs["optional_constraint_groups_to_disable"]]
        print(f"  disable_optional_constraint_groups={names}")
    if args.force_zero_gap:
        print("  force_zero_gap=True")
    print(f"  asap_alap_tightening={getattr(args, 'asap_alap_tightening', 'symmetry-aware')}")
    if args.enable_scratch_tightening:
        print("  enable_scratch_tightening=True")
    if args.scheduling_pressure_policy != "adaptive":
        print(f"  scheduling_pressure_policy={args.scheduling_pressure_policy}")
    if getattr(args, "greedy_barriers", "round") != "round":
        print(f"  greedy_barriers={args.greedy_barriers}")
    if getattr(args, "greedy_priority", "fifo") != "fifo":
        print(f"  greedy_priority={args.greedy_priority} (stagger_cycles={args.greedy_stagger_cycles}, "
              f"groups_in_flight={args.greedy_groups_in_flight})")
    if getattr(args, "greedy_split_shift", False):
        hinted = getattr(args, "cpsat_split_shift_hint", False)
        note = "" if args.use_greedy else (" (hinted to CP-SAT lane by lane)" if hinted
                                           else " (ignored: CP-SAT follows the greedy)")
        print("  greedy_split_shift=True" + note)
    if getattr(args, "greedy_shift_policy", "when-full") != "when-full":
        target = getattr(args, "greedy_shift_target", None)
        print(f"  greedy_shift_policy={args.greedy_shift_policy}"
              + (f" (target {target})" if target is not None and "pace" in args.greedy_shift_policy else ""))
    for name, default in (("greedy_load_priority", "key"), ("greedy_flow_priority", "key"),
                          ("greedy_select_overflow", "never"), ("greedy_budget_force", "same-cycle"),
                          ("greedy_alu_priority", "key"), ("greedy_store_fanout_first", False),
                          ("greedy_const_policy", "default"),
                          ("greedy_alt_policy", "off"),
                          ("greedy_early_stagger", None)):
        if getattr(args, name, default) != default:
            print(f"  {name}={getattr(args, name)}")
    if getattr(args, "greedy_justify", 0):
        print(f"  greedy_justify={args.greedy_justify}")
    overrides = {name: getattr(args, name, None) for name in
                 ("pressure_soft_threshold", "pressure_critical_threshold", "pressure_inflation_threshold")}
    if any(v is not None for v in overrides.values()):
        print("  " + ", ".join(f"{k}={v}" for k, v in overrides.items() if v is not None))
    if getattr(args, "greedy_budget_headroom", 0):
        print(f"  greedy_budget_headroom={args.greedy_budget_headroom}")
    if scratch_size != MACHINE_SCRATCH_SIZE or not scratch_constraint:
        print(f"  scratch_size={scratch_size}, cpsat_scratch_constraint={scratch_constraint}")
    if getattr(args, "scratch_model", "words") != "words":
        print(f"  scratch_model={args.scratch_model}")
    memory_contract = MemoryContract.parse(json.loads(build_kwargs["run_options_json"]).get("memory_contract"))
    print(f"  execution_contract={build_kwargs.get('execution_contract')}, memory_contract={memory_contract.name}")
    print()  # Blank line before Rust output
    sys.stdout.flush()  # Ensure header appears before Rust output

    output_json_path = args.output_json if args.output_json is not None else DEFAULT_SCHEDULER_JSON
    start_time = time.time()
    cached_pair_high_score = None
    if (
        (args.auto_cached_pair_high or args.auto_joint_packet_portfolio)
        and args.use_greedy
        and args.physical_scratch_retime
        and not relaxed
        and not (
            args.physical_operand_sharing is not None
            or args.scalar_issue_dtime is not None
            or args.physical_dead_store_producers
            or args.physical_partial_splats
        )
    ):
        def cached_pair_high_score(tape):
            return cached_pair_high_physical_score(tape, args)

    instrs, stats = build_kernel_with_args(
        args,
        verbose=verbose,
        output_json=output_json_path,
        cached_pair_high_score=cached_pair_high_score,
    )
    build_time = time.time() - start_time
    if args.greedy_alt_policy == "tag":
        counts = dict(stats["transform_sites"])
        print(f"Tagged groups with a non-original implementation selected by CP-SAT: "
              f"{counts['tag-taken']} of {counts['tag-offers']}")
    restricted = (getattr(args, "choice_restrictions", None) or {})
    if args.count_bounds and (restricted.get("fix_not") or restricted.get("count_rows")):
        with open(output_json_path) as f:
            sched = json.load(f)
        if (
            sched.get("lb_scope_version") != 1
            or sched.get("lb_scope") != "emission"
            or sched.get("lb_cycles") != sched.get("total_cycles")
        ):
            # fail open: a restricted solve that is not proved optimal gives the default kernel
            print("count bounds: the restricted CP-SAT solve is not proved optimal; rebuilding without "
                  "restrictions (default kernel)")
            args.choice_restrictions = None
            instrs, stats = build_kernel_with_args(args, verbose=verbose, output_json=output_json_path)
            build_time = time.time() - start_time

    if getattr(args, "cpsat_makespan_lower_bound", None) is not None:
        check_bound_applies(args.cpsat_makespan_lower_bound, output_json_path)

    indices_unobserved = indices_unobserved_after_build(build_kwargs["values_only"], build_kwargs["transform"], stats)
    native_instrs = instrs
    postpass = None
    kernel_path = args.save_kernel
    if args.validate and kernel_path is None:
        kernel_path = "kernel_to_validate.json"
    if args.physical_operand_sharing is not None:
        if stats.get("budget_exceeded"):
            parser.error("--physical-operand-sharing requires a valid native scratch assignment")
        try:
            instrs, postpass = share_allocated_kernel(
                native_instrs, args, output_json_path, kernel_path, indices_unobserved, memory_contract
            )
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
    if args.scalar_issue_dtime is not None:
        if relaxed or stats.get("budget_exceeded"):
            print("  Scalar issue selection skipped: requires a valid machine-scratch allocation")
        else:
            instrs, selection = select_scalar_issues(instrs, args)
            if selection:
                if postpass is None:
                    selection["schedule_role"] = "native pre-selection scheduler mapping"
                postpass = append_physical_postpass(postpass, selection)
    score_stats = stats
    for enabled, rewrite in (
        (args.physical_partial_splats, lower_partial_splats),
        (args.physical_dead_store_producers, retire_dead_store_producers),
        (args.physical_scratch_retime, retime_physical_scratch),
    ):
        if not enabled:
            continue
        if relaxed or stats.get("budget_exceeded"):
            print("  Physical word rewrite skipped: requires a valid machine-scratch allocation")
            continue
        try:
            instrs, stage = rewrite(instrs, args)
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
        if stage:
            if rewrite is retime_physical_scratch:
                score_stats = stats | {"cycles": stats["cycles"] + stage["after"] - stage["before"]}
            postpass = append_physical_postpass(postpass, stage)
    if postpass:
        schedule = Path(output_json_path)
        data = json.loads(schedule.read_text())
        data["physical_postpass"] = postpass
        schedule.write_text(json.dumps(data))
    try:
        counts = scored_cycle_counts(instrs, score_stats, forest_height=args.forest_height, batch_size=args.batch_size,
                                     rounds=args.rounds, values_only=indices_unobserved)
        accounting_error = None
    except CycleAccountingError as e:
        counts = None
        accounting_error = str(e)
    cycles = counts["cycles"] if counts else None
    speedup = BASELINE / cycles if cycles else None
    if "values-only" in (args.transform or []) and not indices_unobserved:
        print("\n  NOTE: --transform values-only rewrote no index store; the kernel stores the indices, "
              "so validation compares them too.")

    print("\nResults:")
    print(f"  Build time: {build_time:.1f}s")
    print(f"  Cycles: {cycles if cycles is not None else 'unavailable'}")
    print(f"  Contract: execution {build_kwargs.get('execution_contract')}, memory {memory_contract.name}")
    if speedup is not None:
        print(f"  Speedup: {speedup:.1f}x over baseline ({BASELINE})")
    if counts and args.show_scheduled_cycles:
        print(f"  [diagnostic] {len(instrs)} bundles: {cycle_breakdown(counts)}")
    if counts and not counts["verified_shape"]:
        print(f"  [diagnostic] nonlinear runtime is the observed maximum of "
              f"{len(counts['samples'])} frozen inputs, not a proven worst case; "
              f"static nonempty footprint is {counts['static_nonempty_bundles']} bundles")
    if accounting_error:
        print(f"\n  !! {accounting_error}\n  !! The kernel is still saved and validated, and the run exits 1.\n")
    native_label = "Native " if postpass else ""
    print(f"  {native_label}VRegs: {stats.get('vreg_count', 'N/A')}")
    print(f"  {native_label}Peak live: {stats.get('peak_live', 'N/A')} words")
    print(f"  Budget exceeded: {stats.get('budget_exceeded', False)}")
    if relaxed:
        print(f"  Highest scratch address used: {stats.get('max_addr', 'N/A')} "
              f"(machine has {MACHINE_SCRATCH_SIZE} words)")
        print(f"  CP-SAT scratch budget: {stats.get('cpsat_scratch_budget', 'n/a (greedy)')} (0 = not modelled)")
        print(relaxed_scratch_banner(scratch_size, scratch_constraint))

    budget_exceeded = stats.get("budget_exceeded", False)
    if budget_exceeded:
        print("\n  WARNING: Scratch budget exceeded! Results will be incorrect.")
        print("  The greedy scheduler does not currently respect budget constraints.")
        print("  Use CP-SAT scheduler (default) for correct results.")

    schedule_role = {
        "physical operand sharing": "Pre-sharing schedule JSON",
        "scalar issue selection": "Pre-selection schedule JSON",
        "physical dead store producers": "Pre-retirement schedule JSON",
        "physical scratch retiming": "Native pre-retiming schedule JSON",
        "physical partial splats": "Pre-scalarization schedule JSON",
        "physical post-allocation passes": "Native pre-pass schedule JSON",
    }.get(postpass["kind"], "Schedule JSON") if postpass else "Schedule JSON"
    print(f"\n  {schedule_role} written to: {output_json_path}")
    print_schedule_report(output_json_path, full=verbose, diagnostics=args.show_scheduled_cycles)

    # Always save kernel before validating so failures can be analyzed without re-running.
    if kernel_path:
        save_kernel_to_json(
            instrs,
            kernel_path,
            args.forest_height,
            args.batch_size,
            args.rounds,
            args.seed,
            values_only=indices_unobserved,
            relaxed_scratch_size=simulator_scratch_size(scratch_size, stats.get("max_addr")) if relaxed else None,
            memory_contract=memory_contract,
            physical_postpass=postpass,
            n_nodes=n_nodes_val,
        )
        marked = " [RELAXED SCRATCH: not valid on the machine]" if relaxed else ""
        print(f"\n  Kernel saved to {kernel_path}{marked} (rerun with --validate-only {kernel_path})")

    if args.validate:
        if budget_exceeded:
            print("\nSkipping validation - budget exceeded (results known to be incorrect)")
            return 1
        if args.dataflow_check:
            # Symbolic replay first: it holds for all inputs and, on failure, names the
            # first cycle where the kernel departs from the SSA program.
            print("\nChecking native kernel dataflow against the SSA program..."
                  if postpass else "\nChecking kernel dataflow against the SSA program...")
            if not check_kernel_dataflow(native_instrs, output_json_path):
                return 1
        sim_scratch = simulator_scratch_size(scratch_size, stats.get("max_addr")) if relaxed else None
        if refuse_on_preconditions(memory_contract, args.forest_height, args.batch_size, args.rounds, args.seed):
            return 1
        if sim_scratch is not None:
            print(f"\nValidating against reference kernel on a simulator with {sim_scratch} scratch words "
                  f"(RELAXED; the machine has {MACHINE_SCRATCH_SIZE})...")
        else:
            print("\nValidating against reference kernel...")
        correct = validate_kernel(
            instrs,
            args.forest_height,
            args.batch_size,
            args.rounds,
            args.seed,
            values_only=indices_unobserved,
            scratch_size=sim_scratch,
        )
        if correct:
            print(f"  {passed_message(indices_unobserved)}")
        else:
            print("  FAILED - kernel produces incorrect output")
            return 1
        if not check_memory_contract(instrs, memory_contract, args.forest_height, args.batch_size, args.rounds,
                                     args.seed, values_only=indices_unobserved, scratch_size=sim_scratch):
            return 1

    if accounting_error:
        print(f"\n  !! {accounting_error}")
        return 1
    return 0


def physical_instruction_sha256(instrs):
    return hashlib.sha256(json.dumps(instrs, separators=(",", ":")).encode()).hexdigest()


def sharing_sidecars(scheduler_path):
    return (
        Path(f"{scheduler_path}.operand-sharing-parent.kernel.json"),
        Path(f"{scheduler_path}.operand-sharing.report.json"),
    )


def share_allocated_kernel(instrs, args, scheduler_path, kernel_path, values_only, memory_contract):
    """Keep the OR-Tools sharing process separate and preserve the native mapping as a parent artifact."""
    parent, report_path = sharing_sidecars(scheduler_path)
    require_distinct_outputs((scheduler_path, kernel_path, parent, report_path))
    save_kernel_to_json(
        instrs, parent, args.forest_height, args.batch_size, args.rounds, args.seed,
        values_only=values_only, memory_contract=memory_contract,
    )
    with TemporaryDirectory(prefix="operand-sharing-") as temp:
        output = Path(temp) / "kernel.json"
        process = subprocess.run(
            [
                sys.executable, "-m", "scripts.research.physical_operand_sharing", str(parent),
                "--out", str(output), "--report", str(report_path),
                "--deterministic-time", str(args.physical_operand_sharing),
            ],
            capture_output=True, text=True, check=False,
        )
        if process.returncode:
            raise ValueError(f"physical operand sharing failed. {process.stderr.strip()}")
        shared = json.loads(output.read_text())["instrs"]
    report = json.loads(report_path.read_text())
    provenance = {
        "kind": "physical operand sharing",
        "schedule_role": "native pre-sharing scheduler mapping",
        "parent_kernel": str(parent),
        "report": str(report_path),
        "parent_instruction_sha256": report["parent_instruction_sha256"],
        "result_instruction_sha256": report["result_instruction_sha256"],
    }
    for tape, name in ((instrs, "parent"), (shared, "result")):
        digest = physical_instruction_sha256(tape)
        if digest != provenance[f"{name}_instruction_sha256"]:
            raise ValueError("physical operand sharing report does not match its tape")
    print(f"  Physical operand sharing: {process.stdout.strip()}")
    return shared, provenance


def select_scalar_issues(instrs, args):
    """Keep the pip CP-SAT selector separate from the native scheduler extension."""
    wrapped = linear_pause_wrapped(instrs)
    if not wrapped and not linear_unpaused(instrs):
        print("  Scalar issue selection skipped: requires a straight-line schedule")
        return instrs, None
    body = instrs[1:-1] if wrapped else instrs
    with TemporaryDirectory(prefix="scalar-issue-") as temp:
        source = Path(temp) / "source.json"
        output = Path(temp) / "selected.json"
        source.write_text(json.dumps({
            "instrs": body, "forest_height": args.forest_height, "batch_size": args.batch_size, "rounds": args.rounds,
        }))
        command = [
            sys.executable, "-m", "scripts.research.scalar_issue_selection", str(source),
            "--out", str(output), "--deterministic-time", str(args.scalar_issue_dtime),
        ]
        if args.scalar_issue_radius is not None:
            command.extend(("--radius", str(args.scalar_issue_radius)))
        proc = subprocess.run(command, cwd=os.path.dirname(os.path.abspath(__file__)),
                              check=True, text=True, stdout=subprocess.PIPE)
        report = json.loads(proc.stdout)
        print(
            f"  Scalar issue selection: {report['status']} at {report['deterministic_time']:.6g} dtime "
            f"{report.get('reason', '')}"
        )
        from scripts.research.solver_budget import run_status

        for block in report["blocks"]:
            if not block["complete"] or block["status"] not in ("OPTIMAL", "FEASIBLE"):
                print(f"    Block {block['start']}: {run_status(block)}")
        if not report["verified"]:
            return instrs, None
        print(f"    Moves: {report['moves']}, retimed: {report['retimed']}, body cycles: {report['cycles']}")
        selected = json.loads(output.read_text())["instrs"]
    selected = [instrs[0], *selected, instrs[-1]] if wrapped else selected
    return selected, {
        "kind": "scalar issue selection",
        "parent_instruction_sha256": physical_instruction_sha256(instrs),
        "result_instruction_sha256": physical_instruction_sha256(selected),
        "moves": report["moves"],
        "deterministic_time": report["deterministic_time"],
        "retimed": report["retimed"],
    }


def append_physical_postpass(previous, stage):
    if previous is None:
        return stage
    return {
        "kind": "physical post-allocation passes",
        "schedule_role": "native pre-pass scheduler mapping",
        **({"parent_kernel": previous["parent_kernel"]} if "parent_kernel" in previous else {}),
        "parent_instruction_sha256": previous["parent_instruction_sha256"],
        "result_instruction_sha256": stage["result_instruction_sha256"],
        "stages": [*previous.get("stages", [previous]), stage],
    }


def retire_dead_store_producers(instrs, args):
    return apply_physical_word_rewrite(
        instrs, args, module="dead_packet_store_lanes", kind="physical dead store producers",
        schedule_role="native pre-retirement scheduler mapping", options=("--transitive",), counts=("retired",),
    )


def cached_pair_high_physical_score(instrs, args):
    if not linear_pause_wrapped(instrs) and not linear_unpaused(instrs):
        raise ValueError("cached-pair physical scoring requires a straight-line schedule")
    rewritten, _ = retime_physical_scratch(instrs, args)
    return static_bundle_footprint(rewritten)[0]


def retime_physical_scratch(instrs, args):
    return apply_physical_word_rewrite(
        instrs, args, module="retime_scratch", kind="physical scratch retiming",
        schedule_role="native pre-retiming scheduler mapping", counts=("before", "after", "vector_shifts", "calendars"),
        options=("--scratch-size", str(args.scratch_budget_override or MACHINE_SCRATCH_SIZE)),
    )


def lower_partial_splats(instrs, args):
    return apply_physical_word_rewrite(
        instrs, args, module="partial_splat", kind="physical partial splats",
        schedule_role="native pre-scalarization scheduler mapping", counts=("retired", "copied", "scalar_selects"),
    )


def apply_physical_word_rewrite(instrs, args, *, module, kind, schedule_role, counts, options=()):
    """Run the symbolic proof outside the native solver process."""
    wrapped = linear_pause_wrapped(instrs)
    if not wrapped and not linear_unpaused(instrs):
        print(f"  {kind.capitalize()} skipped: requires a straight-line schedule")
        return instrs, None
    body = instrs[1:-1] if wrapped else instrs
    with TemporaryDirectory(prefix=f"{module}-") as temp:
        source = Path(temp) / "source.json"
        output = Path(temp) / "rewritten.json"
        source.write_text(json.dumps({
            "instrs": body, "forest_height": args.forest_height, "batch_size": args.batch_size,
            "rounds": args.rounds, "values_only": False,
        }))
        process = subprocess.run(
            [sys.executable, "-m", f"scripts.research.{module}", str(source), str(output),
             *options, "--allow-unsupported"],
            cwd=Path(__file__).resolve().parent, capture_output=True, text=True, check=False,
        )
        if process.returncode:
            raise ValueError(f"{kind} proof failed: {process.stderr.strip()}")
        report = json.loads(process.stdout)
        if "skipped" in report:
            print(f"  {kind.capitalize()} skipped: {report['skipped']}")
            return instrs, None
        tally = {key: report[key] for key in counts}
        print(f"  {kind.capitalize()}: " + ", ".join(f"{key.replace('_', ' ')} {value}" for key, value in tally.items()))
        if report["original"] == report["result"]:
            return instrs, None
        rewritten = json.loads(output.read_text())["instrs"]
    if (report["original"] != physical_instruction_sha256(body)
            or report["result"] != physical_instruction_sha256(rewritten)):
        raise ValueError(f"{kind} proof does not match its tapes")
    result = [instrs[0], *rewritten, instrs[-1]] if wrapped else rewritten
    return result, {
        "kind": kind,
        "schedule_role": schedule_role,
        "parent_instruction_sha256": physical_instruction_sha256(instrs),
        "result_instruction_sha256": physical_instruction_sha256(result),
        **tally,
        "proof": report["proof"],
    }


def _greedy_bound_args(args):
    """Keep the window contract and all its options on the final CP-SAT build only."""
    options = {name: value for name, value in vars(args).items()
               if name != "window_contract" and not name.startswith("window_contract_")}
    options["use_greedy"] = True
    return argparse.Namespace(**options)


def count_bounds_stage1(args):
    """--count-bounds: incumbent -> replay -> Stage 1 certificate -> args.choice_restrictions.

    The incumbent is the greedy schedule of the same options, which must be within the scratch
    budget and pass the kernel dataflow proof and the simulator; U is its makespan. Stage 1 runs in
    a subprocess (scheduler_rs and the OR-Tools Python package cannot share a process). Anything
    other than a certificate leaves the CP-SAT model unrestricted, with the reason printed.

    Returns a non-zero exit status when the incumbent itself is not valid, else 0.
    """
    import subprocess

    out_json = args.output_json if args.output_json is not None else DEFAULT_SCHEDULER_JSON
    base = os.path.splitext(out_json)[0]
    inc_json, cert_path = base + ".count_bounds_incumbent.json", base + ".count_bounds.json"
    print(f"count bounds: building the greedy incumbent ({inc_json})...")
    instrs, stats = build_kernel_with_args(_greedy_bound_args(args), verbose=False, output_json=inc_json)
    if stats.get("budget_exceeded"):
        print("count bounds: the greedy incumbent exceeds the scratch budget; it is not a feasible "
              "incumbent, so nothing is restricted")
        return 0
    with open(inc_json) as f:
        values_only = json.load(f).get("run_options", {}).get("values_only", True)
    print("count bounds: replaying the incumbent (kernel dataflow, simulator)...")
    if not check_kernel_dataflow(instrs, inc_json) or not validate_kernel(
            instrs, args.forest_height, args.batch_size, args.rounds, args.seed, values_only=values_only):
        print("count bounds: WARNING the greedy incumbent does not replay; it is not a valid incumbent, so "
              "nothing is restricted (default kernel)")
        return 0
    r = subprocess.run([sys.executable, "-m", "solver.count_bounds.pipeline", inc_json, "--out", cert_path,
                        "--const-forms", "load,add_imm,alu"],
                       cwd=os.path.dirname(os.path.abspath(__file__)), capture_output=True, text=True)
    print(r.stdout.rstrip())
    if r.returncode != 0:
        print(r.stderr.rstrip()[-2000:])
        print("count bounds: no certificate; the CP-SAT model is not restricted")
        return 0
    from solver.count_bounds.producers import to_scheduler

    with open(cert_path) as f:
        cert = json.load(f)
    try:
        restr = to_scheduler(cert)
    except ValueError as e:
        print(f"count bounds: certificate not applied ({e}); default kernel")
        return 0
    restr["scope"] += f"; certificate {cert_path}"
    restr["_model_options"] = cert.get("model_options") or {}
    args.choice_restrictions = restr
    return 0


# Above this many SSA ops the bound stage uses exact cycles only for the first and last 24 cycles
# (one bucket for the middle): still a valid bound, minutes instead of hours at 16 rounds.
BOUND_STAGE_EXACT_OPS = 3000


def bound_stage(args):
    """--cpsat-bound-stage: greedy schedule -> time-indexed LP bound with an exact certificate ->
    args.cpsat_makespan_lower_bound. The LP runs in a subprocess (pip OR-Tools and scheduler_rs
    cannot share a process). Anything but a checked certificate leaves the model unchanged."""
    import subprocess

    from kernel_build_args import certified_lower_bound

    out_json = args.output_json if args.output_json is not None else DEFAULT_SCHEDULER_JSON
    base = os.path.splitext(out_json)[0]
    greedy_json, cert_path = base + ".bound_greedy.json", base + ".bound.json"
    print(f"bound stage: building the greedy schedule ({greedy_json})...")
    build_kernel_with_args(_greedy_bound_args(args), verbose=False, output_json=greedy_json)
    with open(greedy_json) as f:
        n_ops = len(json.load(f).get("ssa_ops") or [])
    # --fma-latency: a select without a precomputed delta takes 2 cycles on the multiply-add path,
    # as in the model (closes the r3 G=2 and G=4 bounds to the proved optima; cpsat-bound-diagnosis.md).
    cmd = [sys.executable, "-m", "scripts.research.time_indexed_bound", greedy_json, "--certify", "--no-check",
           "--fma-latency", "--json", cert_path]
    if n_ops > BOUND_STAGE_EXACT_OPS:
        cmd += ["--fine", "24", "--mid", "1000000"]
    print(f"bound stage: time-indexed LP and certificate ({n_ops} ops)...")
    r = subprocess.run(cmd, cwd=os.path.dirname(os.path.abspath(__file__)), capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stderr.rstrip()[-2000:])
        print("bound stage: no bound; the CP-SAT model is unchanged")
        return
    try:
        args.cpsat_makespan_lower_bound = certified_lower_bound(cert_path)
    except Exception as e:  # noqa: BLE001 - any unusable certificate leaves the model unchanged
        print(f"bound stage: certificate not applied ({e}); the CP-SAT model is unchanged")
        return
    print(f"bound stage: certified makespan lower bound {args.cpsat_makespan_lower_bound['value']} ({cert_path})")


def check_bound_applies(bound, scheduler_json):
    """The certificate must be for the op graph this build scheduled: same digest of ops,
    dependencies and alternatives (time_indexed_bound.graph_sha256). Otherwise the bound may not
    hold for this model, and the result is not trusted.

    Runs after the build: the op graph CP-SAT schedules is known only once it has been emitted and
    transformed, and the build does not stop between greedy and CP-SAT. A mismatch stops the run
    before the kernel is reported, so a wrong floor costs the solve time, never a wrong result."""
    from scripts.research.time_indexed_bound import graph_sha256, ops_with_alternatives

    with open(scheduler_json) as f:
        sched = json.load(f)
    # The certificate is for one of the two relaxations (with or without the multiply-add
    # path's latency 2, --fma-latency); both are valid for the model, so either digest applies.
    digests = {graph_sha256(ops_with_alternatives(sched, fma)) for fma in (False, True)}
    digest = graph_sha256(ops_with_alternatives(sched, True))
    if bound.get("ssa_sha256") not in digests:
        raise SystemExit(f"--cpsat-makespan-lower-bound: the certificate is for op graph {bound.get('ssa_sha256')}, "
                         f"this build scheduled {digest}; the bound does not apply to this model")
    # The injected floor is certified exactly for the LP, but that every schedule of the model is a
    # point of the LP is an argument (time_indexed_bound.py docstring), not a machine proof: say so
    # wherever lb_cycles / OPTIMAL are read, not only in run_options.
    basis = (f"lb_cycles and OPTIMAL rely on the injected time-indexed bound {bound.get('value')} "
             "(LP infeasibility at value - 1 certified exactly; validity of the relaxation for the model "
             "argued, not machine-proved)")
    sched["lb_cycles_basis"] = basis
    with open(scheduler_json, "w") as f:
        json.dump(sched, f)
    print(f"bound stage: {basis}")


def indices_unobserved_after_build(values_only_flag, transforms, stats):
    """Whether the built kernel leaves the final indices unwritten: --values-only was set, or
    --transform values-only rewrote at least one index store (stats["transform_sites"]). A
    values-only transform that rewrote nothing (or was refused) leaves the stores in place, so the
    indices must then be validated."""
    if values_only_flag:
        return True
    if "values-only" not in (transforms or []):
        return False
    return any(name == "values-only" and sites > 0 for name, sites in stats.get("transform_sites", []))


def passed_message(values_only):
    """The validation verdict line; says so when only the values were compared."""
    if values_only:
        return "PASSED (values only) - output values match the reference"
    return "PASSED - kernel produces correct output"


def print_schedule_report(scheduler_json_path, full, diagnostics=False):
    """Print the schedule report: the summary under -q, the whole report (engine use, emitted
    ops, floors, utilisation; scripts/schedule_report.py) otherwise.

    Lines that state a count in scheduled cycles (the schedule length, the gap to the floor,
    round spans) are diagnostics, printed only with `diagnostics` (--show-scheduled-cycles):
    the run's one cycle number is the simulator count. The floor is conditional on the
    emission; it is not a bound on the problem."""
    try:
        from scripts import schedule_report

        with open(scheduler_json_path) as f:
            report = schedule_report.analyze(json.load(f))
        if full:
            lines = schedule_report.format_report(report, scheduled=diagnostics).splitlines()
        else:
            lines = [line for line in schedule_report.summary_lines(report)
                     if diagnostics or not line.startswith("Gap to floor")]
    except Exception as e:  # advisory output: must never abort the build or skip the kernel save
        print(f"\n  (schedule report skipped: {type(e).__name__}: {e})")
        return
    if full:
        print(f"\nSchedule report (uv run python -m scripts.schedule_report {scheduler_json_path}):")
    else:
        print()
    for line in lines:
        print(f"  {line}")


def check_kernel_dataflow(instrs, scheduler_json_path):
    """Prove the emitted kernel computes what its SSA program computes (all inputs).

    Returns False only when the replay finds a divergence; a scheduler JSON without SSA
    ops (e.g. written by an older build) skips the check with a message.
    """
    from verification.kernel_dataflow import check, format_report

    try:
        with open(scheduler_json_path) as f:
            sched = json.load(f)
        # Round-trip through JSON so slots are plain lists, as in a saved kernel.
        report = check(json.loads(json.dumps(list(instrs))), sched)
    except (OSError, ValueError) as e:
        print(f"  SKIPPED - {e}")
        return True
    print("  " + format_report(report).replace("\n", "\n  "))
    return report.ok


def load_kernel_from_json(path):
    """Load instruction list from JSON. If file has 'instrs' key, use saved params; else treat as raw list."""
    with open(path) as f:
        data = json.load(f)
    if isinstance(data, dict) and "instrs" in data:
        raw = data["instrs"]
        params = {
            "forest_height": data.get("forest_height"),
            "n_nodes": data.get("n_nodes"),
            "batch_size": data.get("batch_size"),
            "rounds": data.get("rounds"),
            "seed": data.get("seed"),
            "values_only": bool(data.get("values_only", False)),
            "relaxed_scratch": data.get("relaxed_scratch"),
            # Absent in legacy files: read as frame-preserving (MemoryContract.from_record).
            "memory_contract": data.get("memory_contract"),
        }
    else:
        raw = data
        params = None
    instrs = []
    for bundle in raw:
        restored = {}
        for engine, ops in bundle.items():
            restored[engine] = [tuple(op) for op in ops]
        instrs.append(restored)
    return instrs, params


PAUSE_BUNDLES = 2
"""Pause bundles in the kernel shape the Rust builder emits (scheduler_rs/src/python.rs): the
scheduled bundles with one `{"flow": [("pause",)]}` bundle before them and one after, matching the
two `yield`s of reference_kernel2. Both Machines (problem.py and upstream's frozen_problem.py)
count every executed bundle with a non-debug slot, and `pause` is a flow slot, so both pauses
count whether `enable_pause` is True or False."""

CONTROL_OPS = frozenset({"pause", "halt", "jump", "cond_jump", "cond_jump_rel", "jump_indirect"})
"""Flow ops that stop the core or move the pc: with any of them inside a kernel, executed
bundles need not be the bundles in the list."""


class CycleAccountingError(RuntimeError):
    """A builder-shaped kernel's bundles are not its scheduled cycles plus the two pause bundles,
    or a simulator executed a different number of counted cycles than the kernel's bundles give."""


def static_bundle_footprint(instrs):
    """Nonempty and empty entries in the instruction image, not executed time."""
    counted = sum(1 for bundle in instrs if any(engine != "debug" for engine in bundle))
    return counted, len(instrs) - counted


def simulator_cycles(instrs):
    """Exact static count only for straight-line code with pauses disabled."""
    if not linear_with_pauses(instrs, pause_op_count(instrs)):
        raise CycleAccountingError("nonlinear control flow requires simulator execution")
    return static_bundle_footprint(instrs)


def _ops(bundle, engine):
    return [op[0] for op in bundle.get(engine, ())]


def linear_pause_wrapped(instrs):
    """True for the default shape the builder emits and whose accounting is verified: bundle 0 and
    the last bundle are each exactly one `pause`, and no other bundle has a pause or any other
    control op. Only then are the bundles between the pauses the schedule."""
    def pause_only(bundle):
        return list(bundle) == ["flow"] and _ops(bundle, "flow") == ["pause"]

    if len(instrs) < 2 or not (pause_only(instrs[0]) and pause_only(instrs[-1])):
        return False
    return not any(op in CONTROL_OPS for bundle in instrs[1:-1] for op in _ops(bundle, "flow"))


def pause_op_count(instrs):
    return sum(op == "pause" for bundle in instrs for op in _ops(bundle, "flow"))


def linear_unpaused(instrs):
    """True when no bundle has a pause or any other control op: every bundle runs once and the
    bundles are the schedule (graded contract, or per-yield pauses folded into other bundles
    are excluded here: they are control ops)."""
    return not any(op in CONTROL_OPS for bundle in instrs for op in _ops(bundle, "flow"))


def linear_with_pauses(instrs, pauses):
    """True when the only control ops are `pauses` pause slots (any bundle): straight-line code
    whose pauses are no-ops for the simulators' cycle count (a pause bundle counts as one cycle
    only through its own bundle, not through the pause)."""
    ops = [op for bundle in instrs for op in _ops(bundle, "flow") if op in CONTROL_OPS]
    return ops == ["pause"] * pauses


def cycle_counts(instrs, scheduled_cycles, pause_bundles=PAUSE_BUNDLES, pause_ops=None):
    """Return exact linear cycles or None until a nonlinear program is executed.

    `static_nonempty_bundles` describes the stored image only. On the verified
    linear shape, each bundle executes once and schedule length is checked;
    otherwise a score must come from actual execution (see scored_cycle_counts).
    """
    footprint, empty = static_bundle_footprint(instrs)
    if pause_ops is None:
        pause_ops = 2 if pause_bundles else 0
    # The default contract has exactly one leading and one trailing standalone pause bundle.
    verified = (linear_pause_wrapped(instrs) if (pause_bundles, pause_ops) == (2, 2)
                else linear_with_pauses(instrs, pause_ops))
    if verified and len(instrs) != scheduled_cycles + pause_bundles:
        raise CycleAccountingError(
            f"CYCLE COUNT MISMATCH: {len(instrs)} bundles for {scheduled_cycles} scheduled cycles and "
            f"{pause_bundles} standalone pause bundles (static nonempty {footprint}, empty bundles {empty})")
    return {"cycles": footprint if verified else None, "scheduled_cycles": scheduled_cycles, "empty_bundles": empty,
            "static_nonempty_bundles": footprint, "score_kind": "exact_linear" if verified else "unmeasured",
            "verified_shape": verified, "pause_bundles": pause_bundles, "cycle_format": 2}


def check_executed_cycles(executed, instrs, where="simulator"):
    """For linear code, reject a simulator count that differs from the static count."""
    if not linear_with_pauses(instrs, pause_op_count(instrs)):
        return  # A static image does not determine an executed path.
    counted = static_bundle_footprint(instrs)[0]
    if executed != counted:
        raise CycleAccountingError(f"CYCLE COUNT MISMATCH: {where} counted {executed} cycles, "
                                   f"the kernel's bundles give {counted}")



def run_bounded(machine, *, max_steps=1_000_000):
    """Execute with a cap on visited bundles, including empty entries."""
    step = machine.step
    count = 0
    def bounded(bundle, core):
        nonlocal count
        count += 1
        if count > max_steps:
            raise CycleAccountingError(f"execution exceeded {max_steps} steps")
        return step(bundle, core)
    machine.step = bounded
    try:
        machine.run()
    finally:
        machine.step = step


def execute_program_sample(instrs, memory, *, max_steps=1_000_000):
    """Run one input on the frozen machine, returning its cycles and final memory."""
    from upstream.tests import frozen_problem as model
    machine = model.Machine(memory, list(instrs), model.DebugInfo(scratch_map={}), n_cores=model.N_CORES)
    machine.enable_pause = False
    machine.enable_debug = False
    run_bounded(machine, max_steps=max_steps)
    return machine.cycle, machine.mem


def sampled_benchmark_cycles(instrs, forest_height, batch_size, rounds, *, values_only=True,
                             seeds=(123, 9241), max_steps=1_000_000):
    """Run and validate the frozen benchmark on named seeds; max is observed, not proved worst."""
    from upstream.tests import frozen_problem as model
    if not seeds:
        raise ValueError("at least one benchmark seed is required")
    state = random.getstate()
    samples = []
    try:
        for seed in seeds:
            random.seed(seed)
            tree = model.Tree.generate(forest_height)
            inputs = model.Input.generate(tree, batch_size, rounds)
            memory = model.build_mem_image(tree, inputs)
            expected = list(model.reference_kernel2(memory.copy()))[-1]
            try:
                cycles, actual = execute_program_sample(instrs, memory, max_steps=max_steps)
            except Exception as exc:
                raise CycleAccountingError(f"frozen execution failed at seed {seed}: {exc}") from exc
            ptr = expected[6]
            if actual[ptr:ptr + batch_size] != expected[ptr:ptr + batch_size]:
                raise CycleAccountingError(f"frozen benchmark mismatch at seed {seed}")
            if not values_only:
                ptr = expected[5]
                if actual[ptr:ptr + batch_size] != expected[ptr:ptr + batch_size]:
                    raise CycleAccountingError(f"frozen index mismatch at seed {seed}")
            samples.append({'seed': seed, 'cycles': cycles})
    finally:
        random.setstate(state)
    return {'cycles': max(s['cycles'] for s in samples), 'samples': samples,
            'score_kind': 'sampled_max_not_proven_worst'}


def scored_cycle_counts(instrs, stats, *, forest_height=10, batch_size=256, rounds=16,
                        values_only=True, seeds=(123, 9241)):
    """Use exact linear accounting or an explicitly sampled, validated execution."""
    result = cycle_counts(instrs, stats['cycles'], pause_bundles=stats.get('pause_bundles', 2),
                          pause_ops=stats.get('pause_ops'))
    if result['cycles'] is None:
        result.update(sampled_benchmark_cycles(instrs, forest_height, batch_size, rounds,
                                               values_only=values_only, seeds=seeds))
    return result

def cycle_breakdown(counts):
    """Diagnostic only (--show-scheduled-cycles): how the schedule length relates to the count."""
    if not counts["verified_shape"]:
        return (f"{counts['scheduled_cycles']} scheduled cycles; kernel is not one linear schedule between "
                f"the expected pause bundles, so no relation is asserted")
    empty = counts["empty_bundles"]
    return (f"{counts['scheduled_cycles']} scheduled cycles + {counts.get('pause_bundles', PAUSE_BUNDLES)} pause bundles"
            + (f" - {empty} empty bundle{'s' if empty > 1 else ''} (not counted by the simulator)" if empty else ""))


def simulator_scratch_size(scratch_size, max_addr):
    """Scratch words a simulator needs to run a relaxed-scratch kernel.

    The allocator's limit, capped to what the kernel touches (highest address + 1) so an
    unbounded build does not allocate a million-word scratch, and never below the machine's.
    """
    needed = scratch_size if max_addr is None else min(scratch_size, int(max_addr) + 1)
    return max(MACHINE_SCRATCH_SIZE, needed)


def save_kernel_to_json(instrs, path, forest_height, batch_size, rounds, seed, values_only=True,
                        relaxed_scratch_size=None, memory_contract=None, physical_postpass=None, *, n_nodes=None):
    """Save instruction list and problem params to JSON so --validate-only uses same params.

    relaxed_scratch_size: for a relaxed-scratch build, the scratch words the simulator needs;
    the file is then marked as not valid on the machine and --validate-only uses that size.
    memory_contract: the build's MemoryContract or spec (None: frame-preserving, as for legacy files);
    written only when it is not frame-preserving. Nonstandard node counts are explicit so replay
    does not mistake a custom build for a perfect tree."""
    serializable = []
    for bundle in instrs:
        sb = {}
        for k, v in bundle.items():
            sb[k] = [list(op) for op in v]
        serializable.append(sb)
    payload = {
        "forest_height": forest_height,
        "batch_size": batch_size,
        "rounds": rounds,
        "seed": seed,
        "values_only": bool(values_only),
        "instrs": serializable,
    }
    if n_nodes is not None and n_nodes != n_nodes_for_height(forest_height):
        payload["n_nodes"] = n_nodes
    # Only a non-default contract is written: a file without the field reads as frame-preserving,
    # so every default kernel stays byte-identical to the files saved before the field existed.
    # The observation field duplicates execution_contract here and is not what decides it.
    contract = MemoryContract.parse(memory_contract)
    if dataclasses.replace(contract, observation="final") != MemoryContract.parse(None):
        payload = {**{k: v for k, v in payload.items() if k != "instrs"}, "memory_contract": contract.to_json(),
                   "instrs": serializable}
    if relaxed_scratch_size is not None:
        payload["relaxed_scratch"] = {
            "valid_on_machine": False,
            "scratch_size": int(relaxed_scratch_size),
            "machine_scratch_size": MACHINE_SCRATCH_SIZE,
            "note": "Analysis reference built with a relaxed scratch limit; see docs/RELAXED_SCRATCH_REFERENCE.md",
        }
    if physical_postpass is not None:
        payload["physical_postpass"] = physical_postpass
    with open(path, "w") as f:
        json.dump(payload, f, indent=2)


def run_validate_only(kernel_path, forest_height, batch_size, rounds, seed, values_only=None, memory_contract=None,
                      *, n_nodes=None):
    """Load kernel from JSON and run validation only (no build). Uses params from file if saved."""
    print(f"Loading kernel from {kernel_path}...")
    instrs, saved_params = load_kernel_from_json(kernel_path)
    if saved_params and all(saved_params.get(k) is not None for k in ("forest_height", "batch_size", "rounds", "seed")):
        forest_height = saved_params["forest_height"]
        batch_size = saved_params["batch_size"]
        rounds = saved_params["rounds"]
        seed = saved_params["seed"]
        print(f"  Loaded {len(instrs)} instructions; params from file: forest_height={forest_height}, batch_size={batch_size}, rounds={rounds}, seed={seed}")
    else:
        print(f"  Loaded {len(instrs)} instructions; params from CLI: forest_height={forest_height}, batch_size={batch_size}, rounds={rounds}, seed={seed}")
    expected_shape = perfect_tree_shape(forest_height, batch_size, rounds)
    try:
        require_matching_shape(expected_shape, saved_params or {}, "saved kernel")
        require_matching_shape(expected_shape, {"n_nodes": n_nodes}, "CLI")
    except ValueError as exc:
        print(f"\nREFUSED - {exc}")
        return 1
    # An explicit output flag overrides the saved contract. Older files stored both arrays.
    if values_only is None:
        values_only = bool(saved_params and saved_params.get("values_only"))
    relaxed = (saved_params or {}).get("relaxed_scratch")
    scratch_size = None
    if relaxed:
        scratch_size = int(relaxed["scratch_size"])
        print(f"  RELAXED-SCRATCH kernel (not valid on the machine): simulating with {scratch_size} scratch words")
    # The kernel's saved preconditions always apply (they carry the values it was built for); an
    # explicit contract replaces the region rules, adds preconditions of its own, and must agree
    # with the saved ones. Preconditions still without a value take the validated shape's. A saved
    # precondition always carries the value it was built for: builds never write a null, so a null
    # in a file is refused rather than filled from the shape being validated.
    saved_contract = MemoryContract.from_record(saved_params)
    unvalued = [name for name, value in saved_contract.preconditions if value is None]
    if unvalued:
        print(f"\nREFUSED - the saved kernel declares preconditions without values: {', '.join(unvalued)}")
        return 1
    try:
        contract = saved_contract if memory_contract is None else \
            MemoryContract.parse(memory_contract).with_declared(saved_contract)
        contract = contract.resolve_missing(problem_shape(forest_height, batch_size, rounds))
    except ValueError as exc:
        print(f"\nREFUSED - {exc}")
        return 1
    if refuse_on_preconditions(contract, forest_height, batch_size, rounds, seed):
        return 1
    print("\nValidating against reference kernel...")
    correct = validate_kernel(instrs, forest_height, batch_size, rounds, seed, values_only=values_only,
                              scratch_size=scratch_size)
    if not correct:
        print("  FAILED - kernel produces incorrect output")
        return 1
    print(f"  {passed_message(values_only)}")
    if not check_memory_contract(instrs, contract, forest_height, batch_size, rounds, seed,
                                 values_only=values_only, scratch_size=scratch_size):
        return 1
    return 0


def refuse_on_preconditions(contract, forest_height, batch_size, rounds, seed):
    """True (after printing why) when a sampled validation entry violates a precondition the kernel
    declares: the kernel is specialised to its declared input and is not run on another."""
    refusals = precondition_refusals(contract, shape=problem_shape(forest_height, batch_size, rounds),
                                     seeds=tuple(dict.fromkeys((seed, 9241))))
    if not refusals:
        return False
    print(f"\nREFUSED - the kernel declares preconditions ({', '.join(n for n, _ in contract.preconditions)}) "
          f"that these inputs violate; it is not run:")
    for message in refusals:
        print(f"  !! {message}")
    return True


def check_memory_contract(instrs, contract, forest_height, batch_size, rounds, seed, *, values_only=True,
                          scratch_size=None):
    """Enforce the memory contract (solver/memory_contract): run the kernel on every layout the
    contract names, on the validation seed and 9241, and check every region's rule (preserved
    regions against the entry, outputs against reference_kernel2). Prints the regions the kernel
    changed and the presets it satisfies, so "graded only" is measured. Sampled: the executed
    paths of these inputs, not a proof for every input."""
    contract = observe_indices(contract, values_only)
    seeds = tuple(dict.fromkeys((seed, 9241)))
    report = run_and_check(instrs, contract, shape=problem_shape(forest_height, batch_size, rounds),
                           seeds=seeds, scratch_size=scratch_size)
    print(f"\nMemory contract {contract.name} (preserved: {', '.join(contract.preserved_regions()) or 'none'}; "
          f"compared: {', '.join(contract.output_regions())}):")
    print(f"  regions: {format_effects(report)}")
    print(f"  satisfies: {', '.join(report['satisfies']) or 'no preset'}")
    if report["ok"]:
        print(f"  PASSED - memory contract {contract.name} holds on {len(report['samples'])} samples "
              f"({len(contract.layouts)} layouts x {len(seeds)} seeds; sampled, not all inputs)")
        return True
    for problem in report["violations"]:
        print(f"  !! {problem}")
    print(f"  FAILED - memory contract {contract.name}")
    return False


def validate_kernel(instrs, forest_height, batch_size, rounds, seed, values_only=True, scratch_size=None):
    """Validate kernel against reference implementation.

    scratch_size: scratch words of the simulated machine (default: the real machine's). Only
    relaxed-scratch kernels pass a larger value; the simulator is otherwise unchanged.

    Compare output values with reference_kernel2, as in the upstream harness.
    Set values_only=False to also verify every final index.
    """
    from problem import (
        Machine, Tree, Input, build_mem_image, reference_kernel2, N_CORES, DebugInfo
    )

    random.seed(seed)

    forest = Tree.generate(forest_height)
    inp = Input.generate(forest, batch_size, rounds)
    mem = build_mem_image(forest, inp)

    machine = Machine(
        mem,
        list(instrs),
        DebugInfo(scratch_map={}),
        n_cores=N_CORES,
        trace=False,
        **({} if scratch_size is None else {"scratch_size": scratch_size}),
    )
    machine.enable_pause = False
    machine.enable_debug = False
    machine.prints = False  # Enable to debug

    try:
        run_bounded(machine)
    except Exception:
        # Print last few cycles for debug
        print(f"\nCrash at cycle {machine.cycle}, core 0 pc={machine.cores[0].pc}")
        print(f"Last instruction: {instrs[machine.cores[0].pc - 1] if machine.cores[0].pc > 0 else 'N/A'}")
        raise

    # The headline count is computed from the bundles (simulator_cycles); it must equal what the
    # Machine counted while executing them (it would not if the kernel ever branched).
    try:
        check_executed_cycles(machine.cycle, instrs)
    except CycleAccountingError as e:
        print(f"\n  !! {e}")
        return False

    # Verify against reference
    ref_mem = list(reference_kernel2(mem))[-1]

    inp_values_p = ref_mem[6]
    inp_indices_p = ref_mem[5]

    got_values = machine.mem[inp_values_p : inp_values_p + batch_size]
    ref_values = ref_mem[inp_values_p : inp_values_p + batch_size]
    got_indices = machine.mem[inp_indices_p : inp_indices_p + batch_size]
    ref_indices = ref_mem[inp_indices_p : inp_indices_p + batch_size]

    values_correct = got_values == ref_values
    indices_correct = values_only or got_indices == ref_indices

    if not values_correct:
        first_bad = next(i for i in range(batch_size) if got_values[i] != ref_values[i])
        print(f"\n  Value mismatch: first difference at batch index {first_bad} (of {batch_size})")
        print(f"    Got:      {got_values[first_bad]!r}")
        print(f"    Expected: {ref_values[first_bad]!r}")
        # Show a window around the first mismatch
        lo = max(0, first_bad - 2)
        hi = min(batch_size, first_bad + 6)
        print(f"    Window [{lo}:{hi}]: Got {got_values[lo:hi]}")
        print(f"                 Expected {ref_values[lo:hi]}")

    if not indices_correct:
        first_bad = next(i for i in range(batch_size) if got_indices[i] != ref_indices[i])
        print(f"\n  Index mismatch: first difference at batch index {first_bad} (of {batch_size})")
        print(f"    Got:      {got_indices[first_bad]!r}")
        print(f"    Expected: {ref_indices[first_bad]!r}")
        lo = max(0, first_bad - 2)
        hi = min(batch_size, first_bad + 6)
        print(f"    Window [{lo}:{hi}]: Got {got_indices[lo:hi]}")
        print(f"                 Expected {ref_indices[lo:hi]}")

    return values_correct and indices_correct


if __name__ == "__main__":
    exit(main())
