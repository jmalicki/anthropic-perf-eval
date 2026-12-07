"""Compare paired production model exports on the pinned full reserve plan."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path

from kernel_build_args import build_kernel_with_args
from solver.emission_plan import expand_plan


def export(plan, pinned, output, enabled):
    output.mkdir()
    model = output / "model.pb"
    os.environ["CPSAT_EXPORT_ONLY"] = "1"
    os.environ["CPSAT_EXPORT_MODEL"] = str(model)
    os.environ["SCHEDULER_EXPORT_ON_ERROR_PATH"] = str(output / "scheduler.json")
    options = plan["build_options"] | {
        "rounds": 16,
        "batch_size": 256,
        "forest_height": 10,
        "use_greedy": False,
        "enable_eliminate_vbroadcast": False,
        "cpsat_split_shift_hint": True,
        "cpsat_greedy_bounds": "policy-only",
        "cpsat_greedy_alap_slack": "none",
        "cpsat_symmetry_rows": "none",
        "cpsat_makespan_rows": "floor",
        "cpsat_objective": "makespan",
        "cpsat_deterministic_time": 1.0,
        "cpsat_workers": 1,
        "cpsat_interleave": True,
        "cpsat_random_seed": 0,
        "cpsat_boolean_select_fma": True,
        "cpsat_guarded_flow_service": enabled,
        "address_forms": pinned["run_options"]["address_forms"],
    }
    try:
        build_kernel_with_args(emission_plan=expand_plan(plan, 16, 32, 10), verbose=True, **options)
    except RuntimeError as exc:
        if "CP-SAT export-only: model written without solving" not in str(exc) or not model.is_file():
            raise
    else:
        raise ValueError("compiler did not take the export-only path")
    return model.read_bytes()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    raw = args.source.read_bytes()
    if sha256(raw).hexdigest() != "84b67184f2f5983588e585be863c43c7d9969cec7283f91088943a5c341cf43b":
        raise ValueError("unexpected ordinary reserve source")
    pinned = json.loads(raw)
    plan = json.loads(Path("docs/studies/stage1-graded-883-plan.json").read_text())
    args.output.mkdir(parents=True)
    original = export(plan, pinned, args.output / "original", False)
    enabled = export(plan, pinned, args.output / "enabled", True)
    if original != enabled:
        raise ValueError("guarded FLOW fallback changed the exported model")
    print(f"identical full export SHA-256 {sha256(original).hexdigest()}")


if __name__ == "__main__":
    main()
