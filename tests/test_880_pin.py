"""Pin the 880-cycle kernel (docs/research/packed-pooled-880).

Two checks:

- Every PR (seconds): the checked-in executable `kernel.json.gz` has its recorded instruction
  digest, passes the unmodified upstream harness with `--strict` at 880 cycles, and keeps the
  frame-preserving memory contract on both header layouts.
- Deep tier (daily), three tests:
  - From the checked-in 881 tape (docs/research/881-constant-issue/native-cold-881.json.gz, the
    cold-retiming output recorded for the 880 result): the post-scheduling passes and pooled
    reallocation must reproduce the checked-in 880 kernel byte for byte. These passes include
    fixed-calendar CP-SAT choices but do not run cold retiming.
    Every step's instruction digest is asserted, so a failure names the step that changed. On the
    way, pooled reallocation from the header-scalar tape (c6) with memory edges lifted from the
    tape (`--lift-memory`, no memory archive) must give 880 at its recorded digest.
  - From the same 881 tape, scripts/research/priced_chain.py with no hand-picked arguments
    (discovered price certificate, derived cover requirements, lifted memory) must reach 880,
    with the recorded chain's stage digests on the way.
  - From main: the stage-1 883 plan through the native compiler must give the recorded 883 tape
    (asserted), then cold retiming (CP-SAT) runs on it. CP-SAT outcomes are not reproducible
    across platforms and OR-Tools builds (on the Linux runner the flow-calendar budget ran out
    where macOS recovered 881), so that step is reported, not pinned: the test xfails with the
    stage report when retiming does not recover, and otherwise requires a valid tape of at most
    881 cycles, noting whether it is the recorded one.

Digests are SHA-256 of `json.dumps(instrs, separators=(",", ":"))`, bundle insertion order
(docs/research/packed-pooled-880/receipt.json `ordered_sha256`).
"""

import gzip
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RECORD = ROOT / "docs/research/packed-pooled-880"
PLAN_883 = ROOT / "docs/studies/stage1-graded-883-plan.json"
TARGET_880 = ROOT / "docs/research/881-constant-issue/target-880.json"
TAPE_881 = ROOT / "docs/research/881-constant-issue/native-cold-881.json.gz"

KERNEL_880 = "98fd3b71b24a49beb43809840dd21fd42f6946bfbe6cfcd9fafad7b792877c7c"
KERNEL_883 = "4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b"
KERNEL_881 = "a7c4d095e843e93476879451eab80ddef3f61ac51f533675aea724a5e299f4a2"
TAPE_881_FILE_SHA256 = "459a45208c0c4a9a51db8731dfa6fadbe49303b11209ae57aa8ec3d6068f2428"
# Pooled reallocation of c6 (instruction digest 91a10e39...) with lifted memory edges.
KERNEL_880_FROM_C6_LIFTED = "62c3676c5b1e1196c101c469e5cd16eb9790c2ece1ed074169609d6d02d5761f"
# scripts/research/priced_chain.py on TAPE_881 with no hand-picked arguments: c6 (header scalar,
# default objective) and the pooled result with lifted memory.
PRICED_CHAIN_C6 = "e9a78488a71f6280fff06b7f68ed87abd65e8cc536f167f3677fefa0fa409943"
KERNEL_880_PRICED_CHAIN = "160dbcb0ca3b7326d31bf3b7e7df82a9c1cc9e38e0ac9f351ca91885c4ac5ec8"


def report_deep_result(title, details):
    """Keep the replay and fresh solve visible independently even when pytest captures xfails."""
    message = f"### {title}\n\n{details}\n\n"
    print(message)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a", encoding="utf-8") as stream:
            stream.write(message)


def instruction_digest(path):
    opener = gzip.open if str(path).endswith(".gz") else open
    with opener(path, "rt") as f:
        kernel = json.load(f)
    instrs = kernel["instrs"] if isinstance(kernel, dict) else kernel
    return hashlib.sha256(json.dumps(instrs, separators=(",", ":"), ensure_ascii=True).encode()).hexdigest()


def run(step, args, timeout):
    """Run one step from the repository root; a failure names the step and shows its output."""
    result = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, timeout=timeout)
    assert result.returncode == 0, f"{step} failed:\n{result.stdout[-3000:]}\n{result.stderr[-3000:]}"
    return result


def check_upstream_strict(kernel, cycles):
    result = run(
        "check_upstream --strict", ["sh", "scripts/check_upstream.sh", "--strict", "--kernel", str(kernel)], 600
    )
    reported = {line.split()[-1] for line in result.stdout.splitlines() if line.startswith("CYCLES:")}
    assert reported == {str(cycles)}, reported


def check_frame_preserving(kernel):
    run(
        "memory contract",
        [
            sys.executable,
            "-m",
            "scripts.memory_contract_report",
            "--kernel",
            str(kernel),
            "--contract",
            "frame-preserving",
            "--layouts",
            "all",
            "--enforce",
        ],
        600,
    )


def test_checked_in_880_kernel_is_strict_and_frame_preserving(tmp_path):
    assert instruction_digest(RECORD / "kernel.json.gz") == KERNEL_880
    kernel = tmp_path / "kernel.json"
    kernel.write_bytes(gzip.decompress((RECORD / "kernel.json.gz").read_bytes()))
    check_upstream_strict(kernel, 880)
    check_frame_preserving(kernel)


# (step name, module, arguments after the input, output, instruction digest). Each step reads the
# previous step's output; T stands for the temporary directory.
POST_SCHEDULING = [
    (
        "early uniform ports",
        "priced_port_materialization",
        [str(TARGET_880), "--early-uniform"],
        "c1.json",
        "c8715c1bf048ec89e85296c2c93f84dcd6f4381621e5ee4e859591afa6e6d130",
    ),
    (
        "startup port exchange",
        "startup_port_exchange",
        [str(TARGET_880)],
        "c2.json",
        "d024ade672c0f77789846222e02853def25ba8f2f24c6d460059ade6b4f704ed",
    ),
    (
        "ports after exchange",
        "priced_port_materialization",
        [str(TARGET_880)],
        "c3.json",
        "312d46a75903a7491464c24028c3126d733a581b087275dd9c3af2b778d827a2",
    ),
    (
        "header vector",
        "header_vector_materialization",
        ["--prefer", "flow", "9", "10", "--prefer", "alu", "15", "16"],
        "c4.json",
        "ab138af979fbec188cb7beceefab7b66a26c366a9b603a04af13666cc8673987",
    ),
    (
        "inverse affine flow",
        "inverse_affine_flow",
        [],
        "c5.json",
        "343392ed229cb393d09aa919f527cd1b21357970099e05084777e88a035973f2",
    ),
    (
        "header scalar",
        "header_vector_materialization",
        ["--engine", "alu", "--prefer", "alu", "2", "877"],
        "c6.json",
        "91a10e39293b4acb1d316d52779723e6e232c846e9c69837196f05d73103d085",
    ),
]


@pytest.mark.deep
@pytest.mark.timeout(3600)  # about 8 minutes locally
def test_880_chain_from_the_881_tape_rebuilds_the_checked_in_kernel(tmp_path):
    # The checked-in tape is the file the recorded run produced (native-cold-route.md): its
    # instruction digest and the SHA-256 of the uncompressed file.
    assert instruction_digest(TAPE_881) == KERNEL_881
    raw = gzip.decompress(TAPE_881.read_bytes())
    assert hashlib.sha256(raw).hexdigest() == TAPE_881_FILE_SHA256
    kernel_881 = tmp_path / "recorded881.json"
    kernel_881.write_bytes(raw)
    check_upstream_strict(kernel_881, 881)

    # Post-scheduling passes, 881 -> 881 (the tape the pooled reallocation starts from).
    previous = kernel_881
    for step, module, extra, name, digest in POST_SCHEDULING:
        out = tmp_path / name
        run(step, [sys.executable, "-m", f"scripts.research.{module}", str(previous), *extra, "--out", str(out)], 1200)
        assert instruction_digest(out) == digest, step
        previous = out

    # Pooled reallocation from c6 with memory edges lifted from the tape (no memory archive):
    # 880 already, without the lane packing and literal-port steps below.
    lifted = tmp_path / "pooled880-c6-lifted"
    run(
        "pooled reallocation from c6, lifted memory",
        [sys.executable, "-m", "scripts.research.pooled_physical_record", str(previous), str(lifted), "--lift-memory"],
        1200,
    )
    assert instruction_digest(lifted / "kernel.json") == KERNEL_880_FROM_C6_LIFTED
    check_upstream_strict(lifted / "kernel.json", 880)
    check_frame_preserving(lifted / "kernel.json")

    packed = tmp_path / "c7.json"
    run(
        "early header lane packing",
        [
            sys.executable,
            "-m",
            "scripts.research.early_header_lane_packing",
            str(previous),
            "--output",
            str(packed),
            "--clocks",
            str(tmp_path / "c7-clocks.json"),
        ],
        1200,
    )
    assert instruction_digest(packed) == "dbb19d418e9c48e12b6397844bbc703a595187b55f8cf63711cb07d9cdf7fee3"
    literal = tmp_path / "c8.json"
    run(
        "literal ports",
        [
            sys.executable,
            "-m",
            "scripts.research.constant_splat_calendar",
            str(packed),
            "--mode",
            "literal-ports",
            "--out",
            str(literal),
            "--report",
            str(tmp_path / "c8-report.json"),
        ],
        1200,
    )
    assert instruction_digest(literal) == "490003c5b9a06c36f0c9ca9dd3e2f152fe778cf93a695a5a2d46b060c8eb40fb"
    assert literal.read_bytes() == gzip.decompress((RECORD / "source.json.gz").read_bytes())

    # Pooled reallocation 881 -> 880: the checked-in executable, byte for byte.
    pooled = tmp_path / "pooled880"
    run(
        "pooled reallocation",
        [
            sys.executable,
            "-m",
            "scripts.research.pooled_physical_record",
            str(literal),
            str(RECORD / "memory.json.gz"),
            str(pooled),
            "--audit-memory",
        ],
        1200,
    )
    assert instruction_digest(pooled / "kernel.json") == KERNEL_880
    assert (pooled / "kernel.json").read_bytes() == gzip.decompress((RECORD / "kernel.json.gz").read_bytes())
    check_upstream_strict(pooled / "kernel.json", 880)
    report_deep_result(
        "Archived 881 → 880 replay passed",
        "Rebuilt the pinned 880 kernel byte for byte from the checked-in 881 tape. No cold solve required.",
    )


@pytest.mark.deep
@pytest.mark.timeout(3600)  # about 3 minutes locally
def test_priced_chain_without_hand_arguments(tmp_path):
    """The chain with a discovered certificate and derived cover requirements reaches 880.

    No archived price file, no `--prefer` windows, no memory archive: stages c1 to c5 must equal
    the recorded chain's (POST_SCHEDULING), the one capacity cut must be the derived ALU row at
    tick 15, and the pooled result must run in 880 cycles under the strict upstream suite.
    """
    raw = gzip.decompress(TAPE_881.read_bytes())
    assert hashlib.sha256(raw).hexdigest() == TAPE_881_FILE_SHA256
    tape = tmp_path / "recorded881.json"
    tape.write_bytes(raw)
    out = tmp_path / "chain"
    run(
        "priced chain",
        [sys.executable, "-m", "scripts.research.priced_chain", str(tape), "--out-dir", str(out)],
        2400,
    )
    report = json.loads((out / "report.json").read_text())
    assert report["status"] == "done", report
    assert report["input_sha256"] == TAPE_881_FILE_SHA256
    assert report["recovered"] is True
    prices = report["prices"]
    assert prices["horizon"] == 880
    assert prices["status"] == "capacity_infeasible"
    assert prices["deficit"] == 19
    # The discovered certificate is the archived one without its two weight-1 FLOW and LOAD rows.
    archived = json.loads(TARGET_880.read_text())
    dropped = [
        {"resource": "flow", "start": 2, "stop": 4, "weight": 1},
        {"resource": "load", "start": 2, "stop": 5, "weight": 1},
    ]
    assert all(row in archived["prices"] for row in dropped)
    key = lambda row: (row["resource"], row["start"], row["stop"], row["weight"])
    found = prices["certificate"]
    assert sorted(found["prices"], key=key) == sorted((r for r in archived["prices"] if r not in dropped), key=key)
    assert (found["horizon"], found["earlier"], found["later"]) == (
        archived["horizon"],
        archived["earlier"],
        archived["later"],
    )
    assert found["project_valu_shift"] == archived["project_valu_shift"]
    stages = report["stages"]
    assert stages["c0"]["instruction_sha256"] == KERNEL_881
    for step, _, _, name, digest in POST_SCHEDULING[:5]:
        assert stages[name.removesuffix(".json")]["instruction_sha256"] == digest, step
    for stage, evidence in stages.items():
        assert instruction_digest(out / f"{stage}.json") == evidence["instruction_sha256"], stage
    initial, repaired = stages["c5"]["attempts"]
    assert initial["required"] == [] and initial["removed_arithmetic_lanes"] == 0
    assert repaired["required"] == stages["c4"]["required"] == [["alu", 15, 1]]
    assert repaired["removed_arithmetic_lanes"] > 0
    assert stages["c6"]["instruction_sha256"] == PRICED_CHAIN_C6
    assert report["cycles"] == 880
    assert instruction_digest(out / "pooled" / "kernel.json") == KERNEL_880_PRICED_CHAIN
    check_upstream_strict(out / "pooled" / "kernel.json", 880)
    check_frame_preserving(out / "pooled" / "kernel.json")


@pytest.mark.deep
@pytest.mark.timeout(3600)  # about 5 minutes locally (cold retiming about 4)
def test_native_883_then_cold_retiming(tmp_path):
    # Native compiler: the stage-1 883 plan, PROVED and PASSED inside build_one. Greedy and
    # deterministic: pinned.
    native = tmp_path / "native"
    run(
        "native 883",
        [
            sys.executable,
            "-m",
            "scripts.research.greedy_neighbourhood",
            "--plan",
            str(PLAN_883),
            "--control-only",
            "--only",
            "plan/justify10",
            "--out",
            str(native),
        ],
        1200,
    )
    kernel_883 = native / "control.plan.justify10.kernel.json"
    assert instruction_digest(kernel_883) == KERNEL_883

    # Cold retiming 883 -> 881: CP-SAT on deterministic budgets, one worker. Reported, not pinned.
    kernel_881 = tmp_path / "recovered881.json"
    stages = tmp_path / "stages881.json"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.research.cold_native_retiming",
            str(kernel_883),
            "--out",
            str(kernel_881),
            "--report",
            str(stages),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=2400,
    )
    assert stages.exists(), f"cold retiming wrote no report:\n{result.stdout[-3000:]}\n{result.stderr[-3000:]}"
    report = json.loads(stages.read_text())
    summary = {
        name: {k: v for k, v in stage.items() if k in ("status", "stop", "cycles", "instruction_sha256")}
        | {k: v for k, v in stage.items() if "deterministic" in k or k in ("dtime", "target_ticks")}
        for name, stage in report["stages"].items()
    }
    details = (
        f"Consumed {report['deterministic_time']} deterministic units.\n\n```json\n{json.dumps(summary, indent=2)}\n```"
    )
    if report["status"] != "recovered":
        # Includes a stop on the one wall-clock limit in the chain (operand sharing's 300 s backstop,
        # status "operand_sharing_incomplete"): that outcome depends on the runner's speed, so it is
        # a platform-dependent non-recovery, not a failure of this test.
        assert result.returncode == 1, result.stderr[-3000:]
        report_deep_result(f"Cold 883 → 881 recovery xfailed ({report['status']})", details)
        pytest.xfail(f"cold retiming did not recover 881 on this platform: {report['status']}; {details}")
    assert result.returncode == 0, result.stderr[-3000:]
    cycles = report["stages"]["output"]["cycles"]
    assert cycles <= 881, cycles
    check_upstream_strict(kernel_881, cycles)
    check_frame_preserving(kernel_881)
    digest = instruction_digest(kernel_881)
    match = "matches" if digest == KERNEL_881 else "differs from"
    report_deep_result(
        f"Cold 883 → 881 recovery passed ({cycles} simulator cycles)",
        f"Instruction digest {match} the archived 881 tape. {details}",
    )
