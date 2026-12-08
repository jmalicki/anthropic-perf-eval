"""Run an all-or-none two-bit path portfolio on an ordinary reduced packet input."""

import argparse
import json
from pathlib import Path

from kernel_build_args import build_kernel_with_args
from solver.count_bounds.replay import replay


def solve(output, label, shape, options, *, forced, budget):
    folder = output / label
    folder.mkdir(parents=True)
    source = folder / "ssa.json"
    controls = {} if forced else {"two_bit_path_prefix": [0] * shape["rounds"]}
    tape, stats = build_kernel_with_args(
        **shape,
        **options,
        **controls,
        cpsat_deterministic_time=budget,
        use_git_sha=False,
        output_json=str(source),
    )
    path = folder / "kernel.json"
    path.write_text(json.dumps(shape | {"instrs": tape}) + "\n")
    replayed = replay(path, source)
    assert stats["lb_scope"] == "emission"
    assert dict(stats["transform_sites"])["two-bit-path"] == (4 if forced else 0)
    return {
        "cycles": stats["cycles"],
        "bound": stats["lb_cycles"],
        "scope": stats["lb_scope"],
        "status": stats["cpsat_status"],
        "deterministic_time": stats["cpsat_deterministic_time"],
        "two_bit_sites": stats["two_bit_path_candidates"],
        "replay": replayed,
    }


def run(output):
    shape = dict(forest_height=5, batch_size=32, rounds=5, values_only=True)
    options = dict(
        cached_select="bits-flow",
        index_form="mirrored",
        select_bit_source="path",
        shallow_packet_groups=[2],
        execution_contract="graded",
        memory_contract="frame-preserving",
        merge_hash_stages=True,
        transform=["vector-constants", "two-bit-path"],
        export_error_json=False,
        cpsat_workers=1,
        cpsat_random_seed=0,
        cpsat_objective="makespan",
        cpsat_makespan_rows="floor",
        cpsat_probing_level=0,
        cpsat_greedy_alap_slack="none",
        cpsat_greedy_bounds="policy-only",
        force_zero_gap=True,
    )
    report = {
        name: solve(output, name, shape, options, forced=forced, budget=0.25)
        for name, forced in [("original", False), ("forced", True)]
    }
    arms = {
        name: solve(output, f"open-{name}", shape, options, forced=forced, budget=0.125)
        for name, forced in [("original", False), ("forced", True)]
    }
    best = min(arms, key=lambda name: arms[name]["cycles"])
    report["open"] = {
        "selected": best,
        "cycles": arms[best]["cycles"],
        "bound": min(arm["bound"] for arm in arms.values()),
        "scope": "union of the all-original and all-rewritten emissions",
        "deterministic_time": sum(arm["deterministic_time"] for arm in arms.values()),
        "arms": arms,
    }
    (output / "receipt.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    run(parser.parse_args().output)
