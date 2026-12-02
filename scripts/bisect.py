#!/usr/bin/env python3
"""Unified bisection across choice, constraint, and size axes.

Bisect CP-SAT validation failures by sweeping any combination of:
- Choice: const_choice, select_choice, valu_shift (instruction encoding options)
- Constraints: which optional CP-SAT constraint groups to disable
- Size: rounds, batch_size, forest_height (problem size)

Usage (from project root):
  # Which choice options cause failure? (default 8 combinations, backward compat with bisect_cpsat_validation)
  uv run python scripts/bisect.py --sweep-choice

  # Sweep choice with explicit values (e.g. include fma)
  uv run python scripts/bisect.py --sweep-choice --const-choice optimize load --select-choice optimize fma vselect --valu-shift alu valu

  # Which constraint group correlates with failure? (none + each single group disabled)
  uv run python scripts/bisect.py --sweep-constraints single

  # Sweep size (rounds × batch × forest_height) with fixed select=fma, valu=valu
  uv run python scripts/bisect.py --sweep-size --rounds 1 2 --batch-size 8 16 32 --forest-height 8 9 10 --select-choice fma --valu-shift valu

  # Shrink to find minimal failing config
  uv run python scripts/bisect.py --shrink --select-choice fma --valu-shift valu

  # Find smallest depth-3 validation failure (tree-reduce depth 3, no CSE)
  uv run python scripts/bisect.py --shrink-depth3

  # Fixed config only (single run)
  uv run python scripts/bisect.py --rounds 2 --batch-size 16
"""

import argparse
import itertools
import os
import sys

# Ensure project root is first so stdlib "bisect" is not shadowed by this script
_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _root)
_script_dir = os.path.dirname(os.path.abspath(__file__))
if _script_dir in sys.path:
    sys.path.remove(_script_dir)

from scripts.bisect_common import run_one, parse_solver_status


def _constraint_group_names():
    try:
        import scheduler_rs

        return list(scheduler_rs.optional_constraint_group_names())
    except Exception:
        return [
            "redundant_linear_bounds",
            "capacity_valu",
            "capacity_alu",
            "capacity_flow",
            "capacity_load",
        ]


def _choice_axis_default():
    """Default grid for --sweep-choice (backward compat: 8 combos like bisect_cpsat_validation)."""
    return (
        ["optimize", "load"],  # const_choice
        ["optimize", "vselect"],  # select_choice
        ["alu", "valu"],  # valu_shift
    )


def _constraint_axis_single():
    """(label, disable_constraints) for sweep-constraints single: none + each group disabled."""
    names = _constraint_group_names()
    yield ("none", None)
    for g in names:
        yield (f"disable_{g}", [g])


def _constraint_axis_all():
    """Single run with all constraint groups disabled."""
    return [("disable_all", _constraint_group_names())]


def main():
    parser = argparse.ArgumentParser(
        description="Bisect validation failures across choice, constraint, and/or size axes"
    )
    # Base config (single value when not sweeping size)
    parser.add_argument("--rounds", type=int, nargs="+", default=[2], help="Rounds (default: 2)")
    parser.add_argument(
        "--batch-size", type=int, nargs="+", default=[16], help="Batch size, multiple of 8 (default: 16)"
    )
    parser.add_argument("--forest-height", type=int, nargs="+", default=[10], help="Forest height (default: 10)")
    parser.add_argument("--cpsat-time-limit", type=float, default=60.0, help="CP-SAT time limit per run (default: 60)")
    parser.add_argument("--seed", type=int, default=123, help="Random seed (default: 123)")
    parser.add_argument("--full-output", action="store_true", help="Build and validate final indices as well as values")
    parser.add_argument("--use-greedy", action="store_true", help="Run greedy only (one run, no CP-SAT)")
    parser.add_argument(
        "--skip-greedy-baseline",
        action="store_true",
        help="With --sweep-choice: run CP-SAT grid even if greedy baseline fails",
    )

    # Sweep axes
    parser.add_argument("--sweep-choice", action="store_true", help="Sweep const/select/valu choice options")
    parser.add_argument(
        "--const-choice",
        type=str,
        nargs="*",
        default=None,
        metavar="C",
        help="Const choice values (with --sweep-choice). Default: optimize load",
    )
    parser.add_argument(
        "--select-choice",
        type=str,
        nargs="*",
        default=None,
        metavar="S",
        help="Select choice values (with --sweep-choice) or single fixed value. Default sweep: optimize vselect",
    )
    parser.add_argument(
        "--valu-shift",
        type=str,
        nargs="*",
        default=None,
        metavar="V",
        help="VALU shift values (with --sweep-choice) or single fixed value. Default sweep: alu valu",
    )
    parser.add_argument(
        "--sweep-constraints",
        nargs="*",
        default=None,
        metavar="MODE|SET",
        help="Sweep constraint groups: none (1 run), single (none + each group disabled), all (all disabled), or list of disable sets e.g. capacity_valu capacity_valu,capacity_alu",
    )
    parser.add_argument(
        "--disable-cpsat-constraints",
        type=str,
        default=None,
        metavar="G1,G2",
        help="Fixed disable set when not sweeping constraints (e.g. capacity_valu,capacity_alu)",
    )
    parser.add_argument("--sweep-size", action="store_true", help="Sweep rounds × batch_size × forest_height grid")
    parser.add_argument(
        "--shrink",
        action="store_true",
        help="Shrink from reference (2,16,10): vary one dimension at a time, report pass/fail",
    )
    parser.add_argument(
        "--shrink-depth3",
        action="store_true",
        help="Find smallest depth-3 validation failure: sweep (r,b) with tree-reduce-max-depth 3, no-cse-groups",
    )
    parser.add_argument(
        "--tree-reduce-max-depth",
        type=int,
        default=None,
        metavar="N",
        help="Pass --tree-reduce-max-depth N to generate_ssa_kernel (e.g. 3 for depth-3)",
    )
    parser.add_argument(
        "--no-cse-groups",
        action="store_true",
        help="Pass --no-cse-groups to generate_ssa_kernel (simplify debugging)",
    )

    args = parser.parse_args()

    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    script = os.path.join(project_root, "generate_ssa_kernel.py")
    if not os.path.isfile(script):
        print(f"Error: generate_ssa_kernel.py not found at {script}", file=sys.stderr)
        return 1

    # Validate batch sizes (must be multiple of 8)
    for b in args.batch_size:
        if b % 8 != 0:
            print(f"Error: batch_size must be a multiple of 8 (VLEN). Got {b}.", file=sys.stderr)
            return 1

    # Extra kwargs for depth-3 / CSE debugging
    extra_kw = {"values_only": not args.full_output}
    if args.tree_reduce_max_depth is not None:
        extra_kw["tree_reduce_max_depth"] = args.tree_reduce_max_depth
    if args.no_cse_groups:
        extra_kw["no_cse_groups"] = True

    # Resolve single-value vs sweep for choice
    if args.sweep_choice:
        const_list = args.const_choice if args.const_choice is not None else _choice_axis_default()[0]
        select_list = args.select_choice if args.select_choice is not None else _choice_axis_default()[1]
        valu_list = args.valu_shift if args.valu_shift is not None else _choice_axis_default()[2]
        choice_tuples = list(itertools.product(const_list, select_list, valu_list))
        choice_axis = [
            (f"const={c} select={s} shift={v}", {"const_choice": c, "select_choice": s, "valu_shift": v})
            for c, s, v in choice_tuples
        ]
    else:
        const = (args.const_choice or ["optimize"])[0]
        select = (args.select_choice or ["optimize"])[0]
        valu = (args.valu_shift or ["optimize"])[0]
        choice_axis = [("", {"const_choice": const, "select_choice": select, "valu_shift": valu})]

    # Constraint axis
    if args.sweep_constraints is not None:
        if len(args.sweep_constraints) == 0:
            # --sweep-constraints with no args: treat as "single"
            constraint_axis = list(_constraint_axis_single())
        elif len(args.sweep_constraints) == 1:
            mode = args.sweep_constraints[0].lower()
            if mode == "none":
                constraint_axis = [("none", None)]
            elif mode == "single":
                constraint_axis = list(_constraint_axis_single())
            elif mode == "all":
                constraint_axis = _constraint_axis_all()
            else:
                # Single disable set
                constraint_axis = [(mode, [s.strip() for s in mode.split(",") if s.strip()])]
        else:
            # Explicit list of disable sets
            constraint_axis = []
            for i, s in enumerate(args.sweep_constraints):
                groups = [x.strip() for x in s.split(",") if x.strip()]
                label = s if len(s) < 40 else f"set{i}"
                constraint_axis.append((label, groups if groups else None))
            # If any entry is "none", use None for disable_constraints
            constraint_axis = [
                (lbl, None if grps is not None and len(grps) == 0 else grps) for lbl, grps in constraint_axis
            ]
            # Fix: "none" string could have been passed as one set
            for i, (lbl, grps) in enumerate(constraint_axis):
                if grps is not None and len(grps) == 1 and grps[0].lower() == "none":
                    constraint_axis[i] = (lbl, None)
    else:
        fixed_disable = None
        if args.disable_cpsat_constraints:
            fixed_disable = [s.strip() for s in args.disable_cpsat_constraints.split(",") if s.strip()]
        constraint_axis = [("", fixed_disable)]

    # Size axis
    if args.shrink:
        # Handled in separate code path below
        size_axis = None
    elif args.sweep_size:
        rounds_list = sorted(set(args.rounds))
        batch_list = sorted(set(args.batch_size))
        height_list = sorted(set(args.forest_height))
        size_axis = [
            (f"r={r} b={b} h={h}", {"rounds": r, "batch_size": b, "forest_height": h})
            for r in rounds_list
            for b in batch_list
            for h in height_list
        ]
    else:
        r, b, h = args.rounds[0], args.batch_size[0], args.forest_height[0]
        size_axis = [("", {"rounds": r, "batch_size": b, "forest_height": h})]

    # ---- Shrink depth-3 mode (smallest repro for depth-3 validation bug) ----
    if args.shrink_depth3:
        depth3_kw = {
            "values_only": not args.full_output,
            "tree_reduce_max_depth": 3,
            "no_cse_groups": True,
            "const_choice": "optimize",
            "select_choice": "optimize",
            "valu_shift": "optimize",
            "cpsat_time_limit": min(args.cpsat_time_limit, 90.0),
            "seed": args.seed,
            "validate": True,
            "quiet": True,
        }
        print("Shrink depth-3: find smallest (rounds, batch_size) that fails validation")
        print("  tree_reduce_max_depth=3, no_cse_groups, forest_height=10")
        print("  (Use --use-greedy for faster iteration; CP-SAT for accuracy)")
        print()

        # Grid: rounds 2,3,4 × batch 8,16,32,40,48,56,64 (from BUGS.md: 4r/8 fails, 3r/40-64 fail)
        configs = [
            (2, 8),
            (2, 16),
            (2, 32),
            (3, 8),
            (3, 16),
            (3, 32),
            (3, 40),
            (3, 48),
            (3, 56),
            (3, 64),
            (4, 8),
            (4, 16),
            (4, 32),
        ]
        use_greedy = args.use_greedy
        failed = []
        for rounds, batch in configs:
            ok, _ = run_one(
                project_root,
                script,
                rounds=rounds,
                batch_size=batch,
                forest_height=10,
                use_greedy=use_greedy,
                **depth3_kw,
            )
            status = "FAIL" if not ok else "PASS"
            print(f"  rounds={rounds} batch={batch}: {status}")
            if not ok:
                failed.append((rounds, batch))

        print()
        if failed:
            r, b = min(failed, key=lambda t: (t[0], t[1]))
            print(f"Smallest failing: rounds={r}, batch_size={b}")
            output_flag = " --full-output" if args.full_output else ""
            print(
                f"  uv run generate_ssa_kernel.py --rounds {r} --batch-size {b}{output_flag} --tree-reduce-max-depth 3 --no-cse-groups --validate --save-kernel kernel_{r}r_{b}b_d3.json"
            )
        else:
            print("No failures in grid. Try larger batch (e.g. 4r/256) or different choice options.")
        return 0 if not failed else 1

    # ---- Shrink mode ----
    if args.shrink:
        r0, b0, h0 = 2, 16, 10
        const = (args.const_choice or ["optimize"])[0]
        select = (args.select_choice or ["fma"])[0]
        valu = (args.valu_shift or ["valu"])[0]
        fixed_disable = None
        if args.disable_cpsat_constraints:
            fixed_disable = [s.strip() for s in args.disable_cpsat_constraints.split(",") if s.strip()]

        print("Shrink mode: try smaller configs to find minimal failing (rounds, batch_size, forest_height)")
        print(f"  Reference: rounds={r0}, batch_size={b0}, forest_height={h0}")
        print(f"  Choice: const={const} select={select} shift={valu}")
        print()

        base_kw = {
            "rounds": r0,
            "batch_size": b0,
            "forest_height": h0,
            "use_greedy": False,
            "cpsat_time_limit": args.cpsat_time_limit,
            "seed": args.seed,
            "const_choice": const,
            "select_choice": select,
            "valu_shift": valu,
            "disable_constraints": fixed_disable,
            "validate": True,
            "quiet": True,
            **extra_kw,
        }

        ok, _ = run_one(project_root, script, **{**base_kw, "use_greedy": True})
        if not ok:
            print("  Greedy failed at reference; cannot use as baseline.", file=sys.stderr)
            return 1

        print("  Varying batch_size (rounds=2, forest_height=10):")
        for batch in [16, 8, 4, 2]:
            if batch % 8 != 0:
                continue
            ok, _ = run_one(project_root, script, **{**base_kw, "batch_size": batch})
            print(f"    batch_size={batch}: CP-SAT {'PASS' if ok else 'FAIL'}")

        print("  Varying rounds (batch_size=16, forest_height=10):")
        for rounds in [2, 1]:
            ok, _ = run_one(project_root, script, **{**base_kw, "rounds": rounds})
            print(f"    rounds={rounds}: CP-SAT {'PASS' if ok else 'FAIL'}")

        print("  Varying forest_height (rounds=2, batch_size=16):")
        for height in [10, 9, 8, 7]:
            ok, _ = run_one(project_root, script, **{**base_kw, "forest_height": height})
            print(f"    forest_height={height}: CP-SAT {'PASS' if ok else 'FAIL'}")

        print()
        print("To reproduce minimal failure, use the smallest failing combo, e.g.:")
        print("  uv run python scripts/bisect.py --rounds 2 --batch-size 16 --select-choice fma --valu-shift valu")
        return 0

    # ---- Product of axes ----
    if args.use_greedy:
        # Single run
        (clbl, ckw) = choice_axis[0]
        (conlbl, condisable) = constraint_axis[0]
        (slbl, skw) = size_axis[0]
        label = " ".join(filter(None, [clbl, conlbl, slbl])).strip() or "greedy"
        kwargs = {
            **ckw,
            **skw,
            "disable_constraints": condisable,
            "use_greedy": True,
            "cpsat_time_limit": args.cpsat_time_limit,
            "seed": args.seed,
            "validate": True,
            "quiet": True,
            **extra_kw,
        }
        print(f"Greedy (baseline): {label}...", flush=True)
        ok, _ = run_one(project_root, script, **kwargs)
        print(f"  {'PASS' if ok else 'FAIL'}")
        return 0 if ok else 1

    # Optional greedy baseline when sweeping choice (like bisect_cpsat_validation)
    if args.sweep_choice and not args.sweep_size and len(constraint_axis) == 1 and constraint_axis[0][1] is None:
        (_, skw) = size_axis[0]
        print("Greedy (baseline)...", flush=True)
        ok, _ = run_one(
            project_root,
            script,
            **skw,
            const_choice="optimize",
            select_choice="optimize",
            valu_shift="optimize",
            disable_constraints=None,
            use_greedy=True,
            cpsat_time_limit=args.cpsat_time_limit,
            seed=args.seed,
            validate=True,
            quiet=True,
            **extra_kw,
        )
        print(f"  Greedy (baseline): {'PASS' if ok else 'FAIL'}")
        if not ok and not args.skip_greedy_baseline:
            print(
                "  Greedy failed; fix baseline before bisecting (or use --skip-greedy-baseline to run CP-SAT grid anyway).",
                file=sys.stderr,
            )
            return 1
        print()

    # When sweeping constraint groups, capture solver status to diagnose infeasibility
    sweep_constraints = len(constraint_axis) > 1
    results = []
    for clbl, ckw in choice_axis:
        for conlbl, condisable in constraint_axis:
            for slbl, skw in size_axis:
                label_parts = [p for p in (clbl, conlbl, slbl) if p]
                label = " | ".join(label_parts) if label_parts else "run"
                kwargs = {
                    **ckw,
                    **skw,
                    "disable_constraints": condisable,
                    "use_greedy": False,
                    "cpsat_time_limit": args.cpsat_time_limit,
                    "seed": args.seed,
                    "validate": True,
                    "quiet": True,
                    "return_full_output": sweep_constraints,
                    **extra_kw,
                }
                print(f"  {label}...", end=" ", flush=True)
                if sweep_constraints:
                    ok, _, stdout, stderr = run_one(project_root, script, **kwargs)
                    solver_status = parse_solver_status(stdout, stderr)
                    status = "PASS" if ok else "FAIL"
                    if status == "PASS":
                        print(f"{status}")
                    else:
                        print(f"{status} (solver {solver_status or '?'})")
                    results.append((label, status, solver_status))
                else:
                    ok, _ = run_one(project_root, script, **kwargs)
                    status = "PASS" if ok else "FAIL"
                    results.append((label, status, None))
                    print(status)

    # Summary
    print()
    passed = sum(1 for r in results if r[1] == "PASS")
    failed_list = [r[0] for r in results if r[1] == "FAIL"]
    print(f"Summary: {passed}/{len(results)} passed.")
    if failed_list:
        print("Failing configs:")
        for r in results:
            if r[1] == "FAIL":
                extra = f" (solver {r[2]})" if r[2] else ""
                print(f"  {r[0]}{extra}")
    # When sweeping constraints only (one choice, one size): highlight which disabled group(s) made the model feasible
    if sweep_constraints and len(constraint_axis) > 1 and len(choice_axis) == 1 and len(size_axis) == 1:
        none_label = constraint_axis[0][0]  # "none"
        baseline_ok = any(r[1] == "PASS" and (r[0] == none_label or r[0].endswith(" | " + none_label)) for r in results)
        if not baseline_ok:
            feasible_when_disabled = [r[0] for r in results if r[1] == "PASS" and "disable_" in r[0]]
            if feasible_when_disabled:
                print(
                    "Infeasibility vs constraint groups: baseline (no groups disabled) infeasible; became feasible when disabling:"
                )
                for lbl in feasible_when_disabled:
                    print(f"  {lbl}")
    return 0 if not failed_list else 1


if __name__ == "__main__":
    sys.exit(main())
