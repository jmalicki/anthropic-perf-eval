"""Run matched direct and automatic native calendar trials on the pinned affine inputs."""

import argparse
from collections import Counter
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from kernel_build_args import build_kernel_with_args
from solver.count_bounds.replay import simulate_samples
from solver.emission_plan import expand_plan
from verification.kernel_dataflow import check

MODEL_SHA = "befbf7937d193dfe39320970f157440fdcd6308e884c62c48e2da91e6a7574e0"
TAPE_SHA = "4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b"
METRICS = (
    "cpsat_status",
    "lb_cycles",
    "cpsat_deterministic_time",
    "cpsat_stop",
    "cpsat_variables",
    "cpsat_constraints",
    "cpsat_scratch_budget",
    "cpsat_issue_hint",
    "cycles",
    "peak_live",
    "empty_cycle_count",
    "pause_cycles",
    "cpsat_capacity_lower_bound",
)


def digest(data):
    return sha256(data).hexdigest()


def save_model(path):
    raw = path.read_bytes()
    identity = {"source_sha256": digest(raw), "source_bytes": len(raw), "archive_model_match": digest(raw) == MODEL_SHA}
    if not identity["archive_model_match"]:
        path.with_suffix(".pb.gz").write_bytes(gzip.compress(raw, compresslevel=1, mtime=0))
    path.unlink()
    return identity


def run_arm(path, options, emission_plan, target):
    path.mkdir()
    model = path / "model.pb"
    schedule = path / "schedule.json"
    os.environ["CPSAT_EXPORT_MODEL"] = str(model)
    try:
        instructions, stats = build_kernel_with_args(
            **options,
            emission_plan=emission_plan,
            cpsat_issue_hint_target=target,
            output_json=str(schedule),
            verbose=True,
        )
    except RuntimeError as exc:
        receipt = {"target": target, "error": str(exc), **(save_model(model) if model.exists() else {})}
        (path / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
        print(json.dumps(receipt), flush=True)
        return receipt
    meta = save_model(model)
    optimizer = {key: stats[key] for key in METRICS if key in stats}
    phases = optimizer.get("cpsat_issue_hint")
    if target is not None and phases is not None:
        phase_total = sum(
            phases[key] for key in ("launch_dtime", "projection_dtime", "completion_dtime", "final_dtime")
        )
        assert abs(phase_total - optimizer["cpsat_deterministic_time"]) < 1e-10
    tape = {"instrs": instructions, "forest_height": 10, "batch_size": 256, "rounds": 16, "values_only": True}
    saved_schedule = json.loads(schedule.read_bytes())
    verified = check(tape, saved_schedule)
    assert verified.ok, verified.findings[:5]
    machine = simulate_samples(tape)
    issue_counts = Counter(e for instr in instructions for e, slots in instr.items() for _ in slots)
    tape_sha = digest(json.dumps(instructions, separators=(",", ":")).encode())
    if tape_sha != TAPE_SHA:
        (path / "new.kernel.json.gz").write_bytes(
            gzip.compress(json.dumps(tape, separators=(",", ":")).encode(), mtime=0)
        )
        (path / "new.schedule.json.gz").write_bytes(gzip.compress(schedule.read_bytes(), compresslevel=1, mtime=0))
    schedule.unlink()
    receipt = {
        "target": target,
        **meta,
        "optimizer": optimizer,
        "tape_sha256": tape_sha,
        "native_archive_tape_match": tape_sha == TAPE_SHA,
        "tape_bundles": len(instructions),
        "physical_issues": dict(issue_counts),
        "source_dataflow_match": verified.ok,
        "machine": machine,
    }
    (path / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
    print(json.dumps(receipt), flush=True)
    return receipt


def initial_model_matches(arms):
    hashes = []
    for name in ("direct", "auto"):
        model_sha = arms[name].get("source_sha256")
        if not isinstance(model_sha, str) or re.fullmatch(r"[0-9a-f]{64}", model_sha) is None:
            raise ValueError(f"{name} arm has no valid model export SHA-256")
        hashes.append(model_sha)
    return hashes[0] == hashes[1]


def main():
    import scheduler_rs

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("archive", type=Path)
    ap.add_argument("out", type=Path)
    args = ap.parse_args()
    src = json.loads((args.archive / "result.json").read_bytes())
    plan = json.loads(Path("docs/studies/stage1-graded-883-plan.json").read_bytes())
    assert digest((args.archive / "model.pb").read_bytes()) == MODEL_SHA
    assert src["tape_sha256"] == TAPE_SHA and src["cycles"] == 883
    options = src["options"] | {"cpsat_deterministic_time": 4, "cpsat_time_limit": 480}
    assert options["cpsat_workers"] == 1 and options["cpsat_random_seed"] == 0
    assert options["cpsat_objective"] == "makespan" and options["cpsat_boolean_select_fma"]
    assert not ({"cpsat_makespan_lower_bound", "cpsat_issue_hint_target"} & options.keys())
    for var in ("CPSAT_EXPORT_ONLY", "CPSAT_REPLAY_DIR", "CPSAT_EXPORT_MODEL_DIR", "CPSAT_MAX_DETERMINISTIC_TIME"):
        assert var not in os.environ, (var, "unmatched environment override")
    assert scheduler_rs.cpsat_available()
    args.out.mkdir()
    emission = expand_plan(plan, 16, 32, 10)
    print("NATIVE_EXTENSION", scheduler_rs.__file__, flush=True)
    arms = {}
    for name, target in (("direct", None), ("auto", "auto")):
        arms[name] = run_arm(args.out / name, options, emission, target)
    report = {
        "native_extension_sha256": digest(Path(scheduler_rs.__file__).read_bytes()),
        "requested_deterministic_budget_per_arm": 4,
        "options": options,
        "same_initial_model": initial_model_matches(arms),
        "arms": arms,
    }
    (args.out / "receipt.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({key: val for key, val in report.items() if key != "options"}), flush=True)


if __name__ == "__main__":
    main()
