"""Pin the 880-cycle kernel (docs/research/packed-pooled-880).

Two checks:

- Every PR (seconds): the checked-in executable `kernel.json.gz` has its recorded instruction
  digest, passes the unmodified upstream harness with `--strict` at 880 cycles, and keeps the
  frame-preserving memory contract on both header layouts.
- Deep tier (daily; about 10 minutes locally): rebuild the whole chain from main with no input
  but the checked-in plans and receipts, and require the checked-in kernel byte for byte. The
  chain is the one recorded for the 880 result: the stage-1 883 plan through the native compiler
  (883), cold retiming (881), the post-scheduling passes (881) and pooled reallocation (880).
  Every step's instruction digest is asserted, so a failure names the step that changed.

Digests are SHA-256 of `json.dumps(instrs, separators=(",", ":"))`, bundle insertion order
(docs/research/packed-pooled-880/receipt.json `ordered_sha256`).
"""

import gzip
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RECORD = ROOT / "docs/research/packed-pooled-880"
PLAN_883 = ROOT / "docs/studies/stage1-graded-883-plan.json"
TARGET_880 = ROOT / "docs/research/881-constant-issue/target-880.json"

KERNEL_880 = "98fd3b71b24a49beb43809840dd21fd42f6946bfbe6cfcd9fafad7b792877c7c"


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
@pytest.mark.timeout(3600)  # about 10 minutes locally (cold retiming alone about 4)
def test_880_chain_rebuilds_the_checked_in_kernel(tmp_path):
    # 1. Native compiler: the stage-1 883 plan, PROVED and PASSED inside build_one.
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
    assert instruction_digest(kernel_883) == "4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b"

    # 2. Cold retiming 883 -> 881 (CP-SAT, one worker, deterministic budgets).
    kernel_881 = tmp_path / "recovered881.json"
    stages = tmp_path / "stages881.json"
    run(
        "cold retiming",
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
        2400,
    )
    report = json.loads(stages.read_text())
    assert report["status"] == "recovered", report["status"]
    # The only wall-clock limit in the chain (operand sharing, 300 s for a 1.0 deterministic budget)
    # must not be what stopped it: then the result would depend on the runner's speed.
    assert report["stages"]["operand_sharing"]["stop"] != "wall-clock backstop"
    assert instruction_digest(kernel_881) == "a7c4d095e843e93476879451eab80ddef3f61ac51f533675aea724a5e299f4a2"
    check_upstream_strict(kernel_881, 881)

    # 3. Post-scheduling passes, 881 -> 881 (the tape the pooled reallocation starts from).
    previous = kernel_881
    for step, module, extra, name, digest in POST_SCHEDULING:
        out = tmp_path / name
        run(step, [sys.executable, "-m", f"scripts.research.{module}", str(previous), *extra, "--out", str(out)], 1200)
        assert instruction_digest(out) == digest, step
        previous = out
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

    # 4. Pooled reallocation 881 -> 880: the checked-in executable, byte for byte.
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
