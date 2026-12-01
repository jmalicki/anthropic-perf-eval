"""Header-lane constants (Form B stage a): header words 0..3 as ConstChoice value producers.

The feature specialises a kernel to its shape, so it is guarded by the memory contract's
`header-matches-shape` precondition (solver/memory_contract, Rust `require_header_shape`):

1. requested without the precondition: the build fails, naming the precondition;
2. declared: it builds, PROVED and PASSED; the saved kernel records the precondition and shape,
   and `--validate-only` on a header of another shape is refused without running the kernel;
3. a reduced-shape build derives from that shape's own values;
4. without the request, nothing changes (no lane producers; CP-SAT model identity was checked
   with scripts/cpsat_model_identity.py, cells default and header-read).
"""

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import generate_ssa_kernel  # noqa: E402
from kernel_build_args import args_to_build_kwargs  # noqa: E402
from verification.kernel_dataflow import check  # noqa: E402

scheduler_rs = pytest.importorskip("scheduler_rs")

HEIGHT, BATCH, ROUNDS = 3, 32, 4
DECLARED = "frame-preserving,pre=header-matches-shape"


def kwargs(tmp_path, **extra):
    options = (
        dict(
            forest_height=HEIGHT,
            batch_size=BATCH,
            rounds=ROUNDS,
            use_greedy=True,
            use_git_sha=False,
            transform=["header-read"],
            greedy_const_policy="alu-first",
            output_json=str(tmp_path / "sched.json"),
        )
        | extra
    )
    return args_to_build_kwargs(None, **options) | {"verbose": False}


def build(tmp_path, **extra):
    instrs, _ = scheduler_rs.build_tick_tock_kernel_ssa(**kwargs(tmp_path, **extra))
    instrs = json.loads(json.dumps(list(instrs)))
    sched = json.loads((tmp_path / "sched.json").read_text())
    return instrs, sched


def test_requested_without_the_precondition_fails_naming_it(tmp_path):
    with pytest.raises(Exception, match="header-matches-shape"):
        build(tmp_path, header_lane_constants=True)


def test_declared_builds_records_its_shape_and_refuses_another_header(tmp_path):
    instrs, sched = build(tmp_path, header_lane_constants=True, memory_contract=DECLARED)
    assert check({"instrs": instrs}, sched).ok  # PROVED (for its benchmark headers, both layouts)
    contract = (
        json.loads(sched["run_options"]["memory_contract"])
        if isinstance(sched["run_options"]["memory_contract"], str)
        else sched["run_options"]["memory_contract"]
    )
    path = tmp_path / "kernel.json"
    generate_ssa_kernel.save_kernel_to_json(
        instrs, str(path), HEIGHT, BATCH, ROUNDS, 123, values_only=True, memory_contract=contract
    )
    saved = json.loads(path.read_text())
    assert saved["memory_contract"]["preconditions"]["header-matches-shape"] == {
        "rounds": ROUNDS,
        "n_nodes": 2 ** (HEIGHT + 1) - 1,
        "batch_size": BATCH,
        "forest_height": HEIGHT,
    }
    assert generate_ssa_kernel.run_validate_only(str(path), HEIGHT, BATCH, ROUNDS, 123) == 0  # PASSED
    # The same kernel offered entries of another shape: refused before it runs.
    other = tmp_path / "other.json"
    other.write_text(json.dumps(saved | {"batch_size": 2 * BATCH}))
    assert generate_ssa_kernel.run_validate_only(str(other), HEIGHT, 2 * BATCH, ROUNDS, 123) == 1


def test_reduced_shape_derives_from_its_own_values(tmp_path):
    _, sched = build(tmp_path, header_lane_constants=True, memory_contract=DECLARED)
    marked = [o for o in sched["ssa_ops"] if o.get("lane_constants")]
    assert len(marked) == 1 and marked[0]["opcode"] == "vload"
    assert marked[0]["lane_constants"] == [ROUNDS, 2 ** (HEIGHT + 1) - 1, BATCH, HEIGHT, None, None, None, None]


def test_not_requested_no_lane_producers(tmp_path):
    _, sched = build(tmp_path, memory_contract=DECLARED)  # declared but not requested
    assert not any(o.get("lane_constants") for o in sched["ssa_ops"])
    _, sched = build(tmp_path)
    assert not any(o.get("lane_constants") for o in sched["ssa_ops"])
