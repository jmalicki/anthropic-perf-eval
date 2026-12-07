"""Compiler-built natives for the round-prefix rungs, in several emission variants, scheduled by CP-SAT.

A prefix rung compares a k-round, G-group kernel (h10, batch 8G, ``--rounds k``, values only) with
the public tapes cut to the same function (scripts/research/prefix_slice.py). This script builds
the native side in one of these variants (one build per process: the generator's CP-SAT log is
read from this process's output by the caller):

    base             the ladder's base emission (reduced_full_kernels.run "base": merged hash,
                     mirrored index, bits-flow cached select, path bits), graded execution contract
    base-graded      base plus ``memory_contract=graded`` (input memory may be overwritten)
    base-transforms  base-graded plus the load/constant transforms the 891 recipe uses that apply
                     at any shape: header-read, coalesce-loads, vector-constants, pure-cse,
                     pointer-increments
    recipe891        the 891 recipe (build_options of docs/studies/stage1-graded-891-plan.json, the
                     902 Stage 1 plan) truncated to k rounds and G groups: per-round prefixes cut
                     to k, group counts capped at G, strided selects outside the shape dropped,
                     shallow packets only at complete D3/D4 visits, the packet band's features
                     (depths 5 to 7) dropped below 8 rounds. Not included: the 30
                     materialised address forms (they are matched on a 32-group baseline).

Every build is scheduled by CP-SAT with the ladder's NativeCpsat settings (open model, makespan
objective, checked symmetry rows and all constraint groups by default), checked by the dataflow
replay (PROVED) and by simulate_samples (values vs the reference, both layouts).

    uv run python -m scripts.research.prefix_native --groups 1 --rounds 3 --variant base --dtime 10 --out DIR
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

if TYPE_CHECKING:
    from scripts.reduced_ladder import NativeCpsat

# The 891 kernel's build options, read from its pinned plan (tests/test_891_incumbent_pin.py).
RECIPE_891 = ROOT / "docs/studies/stage1-graded-891-plan.json"
PLAN_902 = ROOT / "docs/studies/stage1-portable-address-902-plan.json"
VARIANTS = ("base", "base-graded", "base-transforms", "recipe891")
BASE = {
    "execution_contract": "graded",
    "values_only": True,
    "merge_hash_stages": True,
    "index_form": "mirrored",
    "cached_select": "bits-flow",
    "select_bit_source": "path",
}
SHAPE_FREE_TRANSFORMS = ["coalesce-loads", "pure-cse", "vector-constants", "header-read", "pointer-increments"]
GREEDY_ONLY = (
    "use_greedy",
    "greedy_barriers",
    "greedy_priority",
    "greedy_split_shift",
    "pressure_inflation_threshold",
    "greedy_load_priority",
    "greedy_groups_in_flight",
    "greedy_stagger_cycles",
    "greedy_justify",
    "greedy_flow_priority",
    "greedy_alu_priority",
)


def shallow_visits(height: int, rounds: int) -> list[int]:
    return list(range(3, rounds - 1, height + 1)) if height >= 4 else []


def truncated_plan(groups: int, rounds: int) -> dict:
    """The 902 plan's tree access for rounds 0..rounds-1 and groups 0..groups-1 (expanded at its own
    shape, 16 rounds x 32 groups, then cut)."""
    from solver.emission_plan import expand_plan

    plan = json.loads(PLAN_902.read_text())
    full = expand_plan(plan, plan["rounds"], plan["groups"], plan["forest_height"])
    access = [list(row[:groups]) for row in full[:rounds]]
    return {"format": plan["format"], "rounds": rounds, "groups": groups, "forest_height": 10, "access": access}


def access_names(rounds: int, groups: int) -> set[str]:
    return {name for row in truncated_plan(groups, rounds)["access"] for name in row}


def truncated_recipe(groups: int, rounds: int, height: int = 10) -> dict:
    """The 891 options cut to `rounds` rounds and `groups` groups (greedy settings dropped)."""
    opts = json.loads(RECIPE_891.read_text())["build_options"]
    out = {k: v for k, v in opts.items() if k not in GREEDY_ONLY and k != "rounds" and v is not None}
    for key, value in list(out.items()):
        if key.endswith("_prefix") and isinstance(value, list):
            out[key] = [min(v, groups) for v in value[:rounds]]
        elif key in ("packet_groups", "packet_third_level_groups", "raw_root_groups") or key.endswith("_limit"):
            out[key] = min(value, groups)
    if rounds < 8:  # the packet band (depths 5 to 7) is never visited: drop its features
        drop = ("affine_packet_limit", "deep_pointer_mode", "deep_pointer_prefix")
        for key in [k for k in out if k.startswith("packet_") or k in drop]:
            out.pop(key)
        out["transform"] = [t for t in out["transform"] if t not in ("affine-packet-address", "packet-grandchild-bank")]
    if all(a != "gather" for a in access_names(rounds, groups)):
        out.pop("reassociate_gather_xor", None)  # an error without a gather round
    visits = shallow_visits(height, rounds)
    if visits:
        out["shallow_packet_groups"] = [groups] * len(visits)
    else:
        out.pop("shallow_packet_groups", None)
    strided = [s for s in out.pop("packet_strided_selects", []) if s[0] < rounds and s[1] < groups]
    if strided:
        out["packet_strided_selects"] = strided
    return out


def options_for(variant: str, groups: int, rounds: int) -> tuple[dict, object]:
    """(build options, emission plan or None)."""
    if variant == "recipe891":
        from solver.emission_plan import expand_plan

        return truncated_recipe(groups, rounds), expand_plan(truncated_plan(groups, rounds), rounds, groups, 10)
    opts: dict = dict(BASE)
    if variant in ("base-graded", "base-transforms"):
        opts["memory_contract"] = "graded"
    if variant == "base-transforms":
        opts["transform"] = list(SHAPE_FREE_TRANSFORMS)
    return opts, None


def build(groups: int, rounds: int, variant: str, out: Path, solver: NativeCpsat) -> dict:
    from generate_ssa_kernel import save_kernel_to_json
    from kernel_build_args import build_kernel_with_args
    from solver.count_bounds.replay import simulate_samples

    opts, plan = options_for(variant, groups, rounds)
    stem = f"h10-b{8 * groups}-r{rounds}-{variant}"
    ssa, kernel = out / f"{stem}.ssa.json", out / f"{stem}.kernel.json"
    extra: dict = {"emission_plan": plan} if plan is not None else {}
    instrs, stats = build_kernel_with_args(
        forest_height=10,
        batch_size=8 * groups,
        rounds=rounds,
        output_json=str(ssa),
        verbose=True,
        **extra,
        **opts,
        **solver.build_overrides(),
    )
    save_kernel_to_json(instrs, str(kernel), 10, 8 * groups, rounds, 123)
    measured = simulate_samples(
        {"instrs": instrs, "forest_height": 10, "batch_size": 8 * groups, "rounds": rounds, "values_only": True}
    )
    proof = subprocess.run(
        [sys.executable, "-m", "verification.kernel_dataflow", "--kernel", str(kernel), "--scheduler", str(ssa)],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    schedule = json.loads(ssa.read_text())
    slots = {e: sum(len(b.get(e, ())) for b in instrs) for e in ("alu", "valu", "load", "store", "flow")}
    return {
        "groups": groups,
        "rounds": rounds,
        "variant": variant,
        "cycles": measured["cycles"],
        "schedule_cycles": schedule.get("total_cycles"),
        "lb_cycles": schedule.get("lb_cycles"),
        "lb_scope": schedule.get("lb_scope") if schedule.get("lb_scope_version") == 1 else None,
        "proved": "PROVED" in proof.stdout,
        "passed": True,
        "slots": slots,
        "transform_sites": dict(stats.get("transform_sites") or {}),
        "options": {k: v for k, v in opts.items()},
    }


def main(argv=None) -> int:
    from scripts.reduced_ladder import NativeCpsat

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--groups", type=int, required=True)
    parser.add_argument("--rounds", type=int, required=True)
    parser.add_argument("--variant", choices=VARIANTS, default="base")
    parser.add_argument("--dtime", type=float, default=10.0)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    row = build(args.groups, args.rounds, args.variant, args.out, NativeCpsat(args.dtime, workers=args.workers))
    print("PREFIX_NATIVE " + json.dumps(row), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
