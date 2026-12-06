"""Export or physically replay native typed constant choices on the pinned graded source."""

import argparse
import json
import os
from collections import Counter
from hashlib import sha256
from pathlib import Path

from kernel_build_args import build_kernel_with_args
from scripts.memory_contract_report import report
from solver.count_bounds.replay import simulate_samples
from solver.emission_plan import expand_plan
from verification.kernel_dataflow import check


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("export", "replay"))
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    plan = json.loads(Path("docs/studies/stage1-graded-883-plan.json").read_text())
    options = plan["build_options"] | dict(
        rounds=16,
        batch_size=256,
        forest_height=10,
        use_greedy=False,
        no_cse_groups=True,
        enable_eliminate_vbroadcast=False,
        cpsat_split_shift_hint=True,
        cpsat_greedy_bounds="policy-only",
        cpsat_greedy_alap_slack="none",
        cpsat_symmetry_rows="none",
        cpsat_makespan_rows="none",
        cpsat_objective="makespan",
        cpsat_deterministic_time=2,
        cpsat_workers=1,
        cpsat_interleave=True,
        cpsat_random_seed=0,
        cpsat_resident_scalar_const=True,
        force_zero_gap=True,
        address_forms={f"r3.g{i}": form for i, form in enumerate(plan["incumbent"]["address_encoding"])},
    )
    replay_inputs = {}
    if args.mode == "export":
        os.environ.update(CPSAT_EXPORT_ONLY="1", CPSAT_EXPORT_MODEL=str(output / "model.pb"))
    else:
        os.environ["CPSAT_REPLAY_DIR"] = str(output)
        replay_inputs = {name: (output / name).read_bytes() for name in ("model.pb", "solution.json")}
    schedule = output / "schedule.json"
    try:
        instrs, stats = build_kernel_with_args(
            emission_plan=expand_plan(plan, 16, 32, 10), output_json=str(schedule), verbose=True, **options
        )
    except (RuntimeError, ValueError) as exc:
        if args.mode == "export" and "export-only: model written" in str(exc) and (output / "model.pb").is_file():
            return
        raise
    if args.mode == "export":
        raise RuntimeError("expected model export without a solve")
    tape = dict(instrs=instrs, forest_height=10, batch_size=256, rounds=16, values_only=True)
    schedule_data = schedule.read_bytes()
    checked = check(tape, json.loads(schedule_data))
    if not checked.ok:
        raise ValueError(checked.findings[:5])
    if any((output / name).read_bytes() != data for name, data in replay_inputs.items()):
        raise ValueError("native replay inputs changed during verification")
    replay_inputs["schedule.json"] = schedule_data
    kernel = output / "kernel.json"
    kernel.write_text(json.dumps(tape, separators=(",", ":")) + "\n")
    receipt = dict(
        tape_sha256=sha256(json.dumps(instrs, separators=(",", ":")).encode()).hexdigest(),
        replay=simulate_samples(tape),
        admitted=dict(stats["transform_sites"])["resident-scalar-const"],
        counts=dict(Counter(engine for bundle in instrs for engine, slots in bundle.items() for _ in slots)),
        proved=True,
        replay_artifacts={name: sha256(data).hexdigest() for name, data in replay_inputs.items()},
        protected_frame=report(kernel, spec="frame-preserving", layouts="all")["ok"],
    )
    (output / "replay.json").write_text(json.dumps(receipt, indent=2) + "\n")
    print(json.dumps(receipt))


if __name__ == "__main__":
    main()
