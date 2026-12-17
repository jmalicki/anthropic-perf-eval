"""Export or replay the graded input, or compile a protected alternate donor."""

import argparse
import json
import os
from hashlib import sha256
from pathlib import Path

from kernel_build_args import build_kernel_with_args
from solver.count_bounds.replay import simulate_samples
from solver.emission_plan import expand_plan
from verification.kernel_dataflow import check


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("mode", choices=("export", "replay", "donor"))
    ap.add_argument("out", type=Path)
    ap.add_argument("--protected", action="store_true")
    args = ap.parse_args()
    out = args.out.resolve()
    plan = json.loads(Path("docs/studies/stage1-graded-883-plan.json").read_text())
    encoding = plan["incumbent"]["address_encoding"]
    forms = {f"r3.g{i}": f for i, f in enumerate(encoding)}
    if args.mode == "donor":
        from scripts.memory_contract_report import report
        from scripts.research.greedy_neighbourhood import build_one

        out.mkdir()
        records = json.loads(Path(__file__).with_name("protected-records.json").read_text())
        for record in records:
            if record.get("lookup") == "anchor":
                record["digit_flow"] = True
        options = plan["build_options"] | dict(
            use_greedy=True,
            address_forms=forms,
            packet_records=records,
            greedy_priority="wavefront",
            greedy_groups_in_flight=32,
        )
        built = build_one(plan, options, 16, out, "result", None)
        if not (
            built.get("passed")
            and built.get("proved")
            and report(Path(built["kernel"]), spec="frame-preserving", layouts="all")["ok"]
        ):
            raise ValueError(built.get("error", "donor did not pass both-layout replay and frame checks"))
        print(
            json.dumps(
                dict(cycles=built["cycles"], ssa_sha256=sha256((out / "result.ssa.json").read_bytes()).hexdigest())
            )
        )
        return

    out.mkdir(parents=True, exist_ok=True)
    options = plan["build_options"] | dict(
        rounds=16,
        batch_size=256,
        forest_height=10,
        use_greedy=False,
        enable_eliminate_vbroadcast=False,
        cpsat_split_shift_hint=True,
        cpsat_greedy_bounds="policy-only",
        cpsat_greedy_alap_slack="none",
        cpsat_symmetry_rows="none",
        debug_ablation="disable-makespan-bounds",  # Pinned exports in endpoint_floor.py.
        cpsat_objective="makespan",
        cpsat_deterministic_time=4,
        cpsat_workers=1,
        cpsat_interleave=True,
        cpsat_random_seed=0,
        cpsat_supplied_affine_select=True,
        force_zero_gap=True,
        address_forms=forms,
    )
    if args.protected:
        options["packet_records"] = json.loads(Path(__file__).with_name("protected-records.json").read_text())
    if args.mode == "export":
        os.environ.update(CPSAT_EXPORT_ONLY="1", CPSAT_EXPORT_MODEL=str(out / "model.pb"))
    else:
        os.environ["CPSAT_REPLAY_DIR"] = str(out)
    schedule = out / "schedule.json"
    try:
        instrs, stats = build_kernel_with_args(
            emission_plan=expand_plan(plan, 16, 32, 10), output_json=str(schedule), verbose=True, **options
        )
    except (RuntimeError, ValueError) as exc:
        if args.mode == "export" and "export-only: model written" in str(exc) and (out / "model.pb").is_file():
            return
        raise
    if args.mode != "replay":
        raise RuntimeError("expected export without a solve")
    tape = dict(instrs=instrs, forest_height=10, batch_size=256, rounds=16, values_only=True)
    checked = check(tape, json.loads(schedule.read_bytes()))
    if not checked.ok:
        raise ValueError(checked.findings[:5])
    print(
        json.dumps(
            dict(
                tape_sha256=sha256(json.dumps(instrs, separators=(",", ":")).encode()).hexdigest(),
                replay=simulate_samples(tape),
                admitted=dict(stats["transform_sites"])["supplied-affine-select"],
            )
        )
    )


if __name__ == "__main__":
    main()
