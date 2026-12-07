"""Reproduce matched native CP-SAT controls for the cached high recipes."""

import argparse
import json
from pathlib import Path

from kernel_build_args import build_kernel_with_args
from solver.count_bounds.replay import replay


def run(output):
    shape = dict(forest_height=3, batch_size=8, rounds=3, values_only=True)
    options = dict(
        cached_select="bits-flow",
        index_form="mirrored",
        select_bit_source="path",
        execution_contract="graded",
        memory_contract="frame-preserving",
        merge_hash_stages=True,
        export_error_json=False,
        cpsat_workers=1,
        cpsat_random_seed=0,
        cpsat_deterministic_time=0.25,
        cpsat_objective="makespan",
        cpsat_makespan_rows="floor",
        cpsat_probing_level=0,
        cpsat_greedy_alap_slack="none",
        cpsat_greedy_bounds="policy-only",
        force_zero_gap=True,
    )
    report = {}
    for name, choice in {
        "original": {"cached_pair_high": "sum"},
        "forced": {"cached_pair_high": "broadcast"},
        "open": {"auto_cached_pair_high": True},
    }.items():
        folder = output / name
        folder.mkdir(parents=True)
        source = folder / "ssa.json"
        tape, stats = build_kernel_with_args(**shape, **options, **choice, use_git_sha=False, output_json=str(source))
        path = folder / "kernel.json"
        path.write_text(json.dumps(shape | {"instrs": tape}) + "\n")
        emitted = json.loads(source.read_bytes())["run_options"]
        report[name] = {
            "cycles": stats["cycles"],
            "bound": stats["lb_cycles"],
            "scope": stats["lb_scope"],
            "status": stats["cpsat_status"],
            "deterministic_time": stats["cpsat_deterministic_time"],
            "recipe": emitted["cached_pair_high"],
            "replay": replay(path, source),
        }
    (output / "receipt.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    run(parser.parse_args().output)
