"""Build a complete ordinary frame-preserving signed row workload."""

import argparse
from collections import Counter
import json
import os
from hashlib import sha256
from pathlib import Path

from kernel_build_args import build_kernel_with_args
from solver.count_bounds.replay import simulate_samples
from verification.kernel_dataflow import check

ROUNDS, GROUPS, HEIGHT = 9, 10, 8


def options(*, reverse, offer, unit, greedy):
    return dict(
        rounds=ROUNDS,
        batch_size=8 * GROUPS,
        forest_height=HEIGHT,
        use_greedy=greedy,
        greedy_priority="wavefront",
        index_form="mirrored",
        values_only=True,
        execution_contract="graded",
        memory_contract="frame-preserving",
        cached_select="bits",
        tree_reduce_max_depth=2,
        greedy_barriers="none",
        greedy_stagger_cycles=9,
        greedy_groups_in_flight=8,
        packet_records=[
            {"depth": 3, "offset": 0, "fields": [2, 0, 1]},
            {
                "depth": 5,
                "offset": 24,
                "fields": [2, 0, 1],
                "stride": 4,
                "lease_values": True,
                "reverse_rows": reverse,
                "unit_carry": unit,
            },
        ],
        packet_address_reuse_prefix=[GROUPS if r in (5, 7) else 0 for r in range(ROUNDS)],
        deep_pointer_mode="window-flow",
        deep_pointer_prefix=[GROUPS if r >= 7 else 0 for r in range(ROUNDS)],
        packet_address_full_bias_sites=[[7, g] for g in range(GROUPS)],
        cpsat_unit_fma_choice=offer,
        const_choice="load",
        select_choice="vselect",
        valu_shift="valu",
        cpsat_symmetry_rows="none",
        cpsat_greedy_alap_slack="none",
        cpsat_greedy_bounds="policy-only",
        cpsat_objective="makespan",
        cpsat_workers=1,
        cpsat_random_seed=0,
        cpsat_deterministic_time=2,
        cpsat_interleave=True,
        force_zero_gap=True,
        enable_eliminate_vbroadcast=False,
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=("greedy", "export", "replay"))
    p.add_argument("out", type=Path)
    p.add_argument("--ascending", action="store_true")
    p.add_argument("--unit", action="store_true", help="emit the binary unit operation directly")
    p.add_argument("--offer", action="store_true", help="offer the native unit FMA implementation choice")
    args = p.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    if args.mode == "export":
        os.environ.update(CPSAT_EXPORT_ONLY="1", CPSAT_EXPORT_MODEL=str(args.out / "model.pb"))
    elif args.mode == "replay":
        os.environ["CPSAT_REPLAY_DIR"] = str(args.out)
    schedule = args.out / "schedule.json"
    config = options(reverse=not args.ascending, offer=args.offer, unit=args.unit, greedy=args.mode == "greedy")
    try:
        instructions, stats = build_kernel_with_args(output_json=str(schedule), verbose=False, **config)
    except (RuntimeError, ValueError) as exc:
        if args.mode == "export" and "export-only: model written" in str(exc) and (args.out / "model.pb").is_file():
            return
        raise
    if args.mode == "export":
        raise ValueError("native export did not stop before solving")
    observed = dict(instrs=instructions, forest_height=HEIGHT, batch_size=8 * GROUPS, rounds=ROUNDS, values_only=True)
    ssa = json.loads(schedule.read_bytes())
    checked = check(observed, ssa)
    if not checked.ok:
        raise ValueError(checked.findings[:5])
    address_producers = {
        parent
        for op in ssa["ssa_ops"]
        if op["opcode"] == "vload"
        and (op.get("source_info") or {}).get("round") == 7
        and (op.get("source_info") or {}).get("phase") == "tree_access"
        for parent in op["dep_ids"]
    }
    address_ops = Counter(op["opcode"] for op in ssa["ssa_ops"] if op["id"] in address_producers)
    result = dict(
        replay=simulate_samples(observed),
        tape_sha256=sha256(json.dumps(instructions, separators=(",", ":")).encode()).hexdigest(),
        r7_address=dict(address_ops),
        slots=Counter(engine for bundle in instructions for engine, ops in bundle.items() for _ in ops),
        peak_scratch=stats["peak_live"],
        admitted=dict(stats["transform_sites"]).get("unit-fma-choice"),
    )
    (args.out / "receipt.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
