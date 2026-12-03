"""Pin the graded packet plans from 891 through 883 cycles and the one-bank 889 alternative.

Each full-size build must reproduce its saved tape and pass the unmodified upstream harness.
"""

import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

PLANS = ROOT / "docs/studies"


@pytest.mark.ci_only
@pytest.mark.parametrize(
    ("cycles", "suffix"),
    [(891, ""), (890, ""), (889, ""), (889, "-one-reload-bank"), (888, ""), (885, ""), (884, ""), (883, "")],
)
def test_graded_plan_replays_proved_passed_and_strict(cycles, suffix):
    plan = json.loads((PLANS / f"stage1-graded-{cycles}{suffix}-plan.json").read_text())
    check_graded_plan(plan, cycles, check_both_frames=cycles == 883)


@pytest.mark.ci_only
def test_late_pure_cse_shares_packet_setup_in_the_full_884_plan():
    plan = json.loads((PLANS / "stage1-graded-884-plan.json").read_text())
    plan["transform"].append("late-pure-cse")
    plan["build_options"]["transform"].append("late-pure-cse")
    plan["incumbent"].update(
        instr_sha256="ad4e2161b2a8d5bcfb9ec754ea5dae370cd82422ab3fcef24265abd02b44aebc",
        kernel_sha256="05ddc985648e9d675225b8d7c0e0344dc79e56c3c56bc179707bd0053675c819",
        late_pure_cse_sites=5,
        resources=dict(
            arithmetic_lanes=52_655, load_slots=1656, flow_slots=860, store_slots=95, peak_scratch_words=1216
        ),
    )
    check_graded_plan(plan, 884)


def check_graded_plan(plan, cycles, *, check_both_frames=False):
    from scripts.research.greedy_neighbourhood import build_one

    want = plan["incumbent"]
    with tempfile.TemporaryDirectory() as out:
        row = build_one(plan, dict(plan["build_options"]), 16, Path(out), "pin", want["address_encoding"])
        assert not row.get("invalid"), row.get("invalid")
        assert row.get("proved"), row.get("error")
        assert row.get("passed"), row.get("error")
        assert row["cycles"] == want["cycles"] == cycles
        listing = json.dumps(row["instrs"], separators=(",", ":"), ensure_ascii=True).encode()
        assert hashlib.sha256(listing).hexdigest() == want["instr_sha256"]
        assert hashlib.sha256(Path(row["kernel"]).read_bytes()).hexdigest() == want["kernel_sha256"]
        if resources := want.get("resources"):
            assert row["lanes"] == resources["arithmetic_lanes"]
            for engine in ("alu", "valu", "load", "flow", "store"):
                if f"{engine}_slots" in resources:
                    assert sum(len(bundle.get(engine, ())) for bundle in row["instrs"]) == resources[f"{engine}_slots"]
            assert row["peak_scratch"] == resources["peak_scratch_words"]
        if "late_pure_cse_sites" in want:
            assert row["transform_sites"]["late-pure-cse"] == want["late_pure_cse_sites"]
        strict = subprocess.run(
            ["sh", "scripts/check_upstream.sh", "--strict", "--kernel", row["kernel"]],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        assert strict.returncode == 0, strict.stdout[-2000:] + strict.stderr[-2000:]
        measured = {line.split()[-1] for line in strict.stdout.splitlines() if line.startswith("CYCLES:")}
        assert measured == {str(cycles)}, measured
        # check_upstream.sh also runs memory_contract_report (informational there); the pin
        # holds the recorded claim to it.
        frame = [line for line in strict.stdout.splitlines() if line.startswith("memory contract frame-preserving")]
        assert frame and frame[0].endswith(": holds"), frame or strict.stdout[-2000:]
        if check_both_frames:
            from scripts.memory_contract_report import report
            from solver.count_bounds.replay import simulate_samples

            kernel = Path(row["kernel"])
            effects = report(kernel, "frame-preserving", "all")
            assert effects["ok"], effects["violations"]
            replay = json.loads(kernel.read_text())
            replay["values_only"] = True
            measured = simulate_samples(replay, index_store_words=replay["batch_size"])
            assert {sample["cycles"] for sample in measured["samples"]} == {cycles}
