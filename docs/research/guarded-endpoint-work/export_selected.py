"""Export the ordinary mixed-address winner's native CP-SAT graph with its recorded options."""

import argparse
import json
import os
from pathlib import Path

from kernel_build_args import build_kernel_with_args


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("output", type=Path, help="new directory for the native model, scheduler SSA and physical kernel")
    out = p.parse_args().output.resolve()
    out.mkdir()
    os.environ["CPSAT_EXPORT_MODEL"] = str(out / "model.pb")
    tape, stats = build_kernel_with_args(
        None,
        verbose=False,
        use_git_sha=False,
        output_json=str(out / "source.json"),
        forest_height=10,
        n_nodes=2047,
        batch_size=256,
        rounds=16,
        values_only=True,
        index_form="mirrored",
        select_bit_source="path",
        merge_hash_stages=True,
        cached_select="bits-flow",
        execution_contract="graded",
        memory_contract="frame-preserving",
        greedy_priority="wavefront",
        greedy_barriers="none",
        greedy_groups_in_flight=32,
        greedy_stagger_cycles=9,
        greedy_load_priority="final-last",
        pressure_inflation_threshold=0.95,
        greedy_split_shift=True,
        deep_pointer_mode="window-flow",
        packet_address_flow_bias=True,
        packet_address_reuse_prefix=[0, 0, 0, 0, 0, 32, 0, 0, 32, 0, 0, 0, 0, 0, 0, 0],
        packet_grandchild_shared_sink=True,
        packet_groups=32,
        packet_layout="child-first",
        packet_levels=3,
        raw_root_groups=0,
        relax_dead_sink_waw=True,
        shallow_packet_groups=[32, 32],
        transform=[
            "cancel-xor-masks",
            "coalesce-loads",
            "pure-cse",
            "affine-packet-address",
            "packet-grandchild-bank",
            "pack-xor-strided",
            "pack-xor",
            "vector-constants",
            "hash-tail-fold",
            "header-read",
            "pointer-increments",
            "packet-address-mixed",
        ],
        use_greedy=False,
        cpsat_workers=1,
        cpsat_random_seed=0,
        cpsat_probing_level=0,
        cpsat_deterministic_time=2.0,
        cpsat_objective="makespan",
        cpsat_makespan_rows="floor",
        cpsat_greedy_bounds="policy-only",
        cpsat_greedy_alap_slack="none",
        cpsat_split_shift_hint=True,
    )
    kernel = {"forest_height": 10, "batch_size": 256, "rounds": 16, "values_only": True, "instrs": tape}
    (out / "kernel.json").write_text(json.dumps(kernel))
    print(f"Native incumbent: {stats['cycles']}")


if __name__ == "__main__":
    main()
