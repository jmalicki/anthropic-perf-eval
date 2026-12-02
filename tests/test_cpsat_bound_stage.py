"""Bound stage: a time-indexed LP bound, checked exactly, as the CP-SAT makespan domain's floor.

docs/research/cpsat-bound-stage.md. The LP and its certificate run in subprocesses (pip OR-Tools
and scheduler_rs cannot share a process).
"""

import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

# The 3-round / batch-64 benchmark instance of docs/research/cpsat-bound-diagnosis.md.
R3B64 = [
    "--rounds",
    "3",
    "--batch-size",
    "64",
    "--values-only",
    "--execution-contract",
    "graded",
    "--merge-hash-stages",
    "--index-form",
    "mirrored",
    "--cached-select",
    "bits",
    "--select-bit-source",
    "path",
    "--greedy-barriers",
    "none",
    "--greedy-priority",
    "wavefront",
    "--greedy-split-shift",
    "--pressure-inflation-threshold",
    "0.95",
    "--greedy-justify",
    "10",
    "--cpsat-greedy-bounds",
    "policy-only",
    "--cpsat-split-shift-hint",
    "--cpsat-objective",
    "makespan",
    "--no-dataflow-check",
    "-q",
]


def _run(args, timeout=600):
    r = subprocess.run([sys.executable, *args], cwd=ROOT, capture_output=True, text=True, timeout=timeout)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]
    return r.stdout


def test_certified_lower_bound_accepts_only_checked_certificates(tmp_path):
    import argparse

    from kernel_build_args import certified_lower_bound

    good = {"lp_bound": 53, "certificate_at": 52, "certificate": {"valid": True}, "ssa_sha256": "ab"}
    path = tmp_path / "c.json"
    path.write_text(json.dumps(good))
    assert certified_lower_bound(str(path))["value"] == 53
    path.write_text(json.dumps({**good, "scratch_budget": 1}))
    with pytest.raises(argparse.ArgumentTypeError, match="without --scratch-budget"):
        certified_lower_bound(str(path))
    for bad in (
        {**good, "certificate": {"valid": False}},
        {**good, "certificate_at": 51},
        {k: v for k, v in good.items() if k != "ssa_sha256"},
        {**good, "lp_bound": None},
    ):
        path.write_text(json.dumps(bad))
        with pytest.raises(argparse.ArgumentTypeError):
            certified_lower_bound(str(path))


def test_graph_digest_ignores_order_and_sees_alternatives():
    from scripts.research.time_indexed_bound import graph_sha256

    a = [(1, [(0, 1)], [{"valu": 1}, {"alu": 8}]), (0, [], [{"load": 1}])]
    b = [(0, [], [{"load": 1}]), (1, [(0, 1)], [{"alu": 8}, {"valu": 1}])]
    assert graph_sha256(a) == graph_sha256(b)
    assert graph_sha256(a) != graph_sha256([(0, [], [{"load": 1}]), (1, [(0, 1)], [{"valu": 1}])])


def test_memory_edges_are_read_as_written():
    """schedule_output.rs writes mem_deps as {source, kind, latency}; they are edges of the
    relaxation and part of the digest."""
    from scripts.research.time_indexed_bound import graph_sha256, ops_with_alternatives

    def sched(mem_deps):
        st = {"id": 1, "engine": "load", "opcode": "load", "dep_ids": []}
        if mem_deps:
            st["mem_deps"] = mem_deps
        return {"ssa_ops": [{"id": 0, "engine": "store", "opcode": "store", "dep_ids": []}, st]}

    edge = [{"source": 0, "kind": "raw", "latency": 1}]
    ops = {i: deps for i, deps, _ in ops_with_alternatives(sched(edge))}
    assert ops[1] == [(0, 1)]
    assert graph_sha256(ops_with_alternatives(sched(edge))) != graph_sha256(ops_with_alternatives(sched(None)))


def test_fma_latency_sees_flow_contention(tmp_path):
    """Two groups' selects (no precomputed delta) ready in the same cycle: FLOW takes one per
    cycle, the multiply-add path takes 2 cycles, so one group loses a cycle (the mechanism of the
    last cycle at r3, docs/research/cpsat-bound-diagnosis.md). The LP sees it only with
    --fma-latency: 4 without (the critical path), 5 with (certified at 4)."""
    ops = []
    for b in (0, 10):
        ops += [
            {"id": b, "engine": "load", "opcode": "vload", "dep_ids": [], "dest": "v_v"},
            {
                "id": b + 1,
                "engine": "flow",
                "opcode": "select_choice",
                "dep_ids": [b],
                "dest": "s_v",
                "select_fma_vector_ops": 2,
                "select_result_latency": 2,
            },
            {"id": b + 2, "engine": "valu", "opcode": "^", "dep_ids": [b + 1], "dest": "x_v"},
            {"id": b + 3, "engine": "store", "opcode": "vstore", "dep_ids": [b + 2], "dest": None},
        ]
    frag = tmp_path / "frag.json"
    frag.write_text(json.dumps({"ssa_ops": ops, "run_options": {"enable_valu_shift": False}}))
    got = {}
    for flag in ([], ["--fma-latency"]):
        out = tmp_path / f"cert{len(flag)}.json"
        _run(
            [
                "-m",
                "scripts.research.time_indexed_bound",
                str(frag),
                "--no-check",
                "--certify",
                "--json",
                str(out),
                *flag,
            ]
        )
        cert = json.loads(out.read_text())
        if cert["lp_bound"] > cert["critical_path"]:  # at the critical path no certificate is needed
            assert cert["certificate"]["valid"] is True and cert["certificate_at"] == cert["lp_bound"] - 1
        assert cert["fma_latency"] is bool(flag)
        got[bool(flag)] = cert["lp_bound"]
    assert got == {False: 4, True: 5}


def test_fma_latency_is_per_select():
    """--fma-latency: latency 2 only for a select whose multiply-add form needs the subtract; a
    select with a precomputed delta is one multiply_add that never reads the true arm: the true-arm
    edge holds for the vselect form only, the multiply-add form waits for the true arm's operands."""
    from scripts.research.time_indexed_bound import ops_with_alternatives

    def vr(i):
        return {"VReg": {"id": i, "width": "vector"}}

    def sched(fma_ops):
        return {
            "ssa_ops": [
                {"id": 0, "engine": "load", "opcode": "vload", "dep_ids": [], "dest": "v0_v"},
                {"id": 1, "engine": "valu", "opcode": "+", "dep_ids": [0], "dest": "v1_v"},
                {
                    "id": 2,
                    "engine": "flow",
                    "opcode": "select_choice",
                    "dep_ids": [0, 1],
                    "dest": "v2_v",
                    "srcs": [vr(0), vr(1), vr(0)],
                    "select_fma_vector_ops": fma_ops,
                    "select_result_latency": fma_ops,
                },
            ],
            "run_options": {"enable_valu_shift": False},
        }

    cases = (
        (2, [(0, 1), (1, 1)], [{"flow": 1}, {"valu": 1, "_slot_offset": 1, "_lat": 2}]),
        # delta select: the true arm (op 1) only before the vselect form; the multiply-add form
        # waits for the true arm's operands (op 0) instead
        (1, [(0, 1)], [{"flow": 1, "_after": ((1, 1),)}, {"valu": 1, "_after": ((0, 1),)}]),
    )
    for fma_ops, deps, alts in cases:
        sel = {i: (d, a) for i, d, a in ops_with_alternatives(sched(fma_ops), fma_latency=True)}[2]
        assert sorted(sel[0]) == deps and sel[1] == alts
        plain = {i: (d, a) for i, d, a in ops_with_alternatives(sched(fma_ops))}[2]
        plain_fma = {"valu": 1, "_slot_offset": 1} if fma_ops == 2 else {"valu": 1}
        assert sorted(plain[0]) == [(0, 1), (1, 1)] and plain[1] == [{"flow": 1}, plain_fma]

    legacy = sched(2)
    del legacy["ssa_ops"][-1]["select_result_latency"]
    assert ops_with_alternatives(legacy, fma_latency=True)[-1][2] == [{"flow": 1}, {}]
    assert ops_with_alternatives(legacy, fma_latency=True, legacy_fma_field=True)[-1][2] == cases[0][2]


def test_select_latency_safe_default():
    """The LP takes latency 2 only from the model's own predicate (select_result_latency). A JSON
    without it counts 1 (the safe side: a latency the model lacks would make the bound stronger than
    the model), even when select_fma_vector_ops says 2 (a hand-built SsaOp: needs_subtraction set,
    no sub_temp_vreg, has that count but latency 1 in the model); the legacy proxy only on request."""
    from scripts.research.time_indexed_bound import select_result_latency

    assert select_result_latency({"select_fma_vector_ops": 2}) == 1
    assert select_result_latency({}) == 1
    assert select_result_latency({"select_fma_vector_ops": 2}, legacy_fma_field=True) == 2
    assert select_result_latency({"select_fma_vector_ops": 2, "select_result_latency": 1}, legacy_fma_field=True) == 1
    assert select_result_latency({"select_fma_vector_ops": 1, "select_result_latency": 2}) == 2


@pytest.mark.parametrize("fma_latency", [False, True])
def test_bound_uses_exported_select_dependencies(tmp_path, fma_latency):
    from generate_ssa_kernel import check_bound_applies
    from scripts.research.time_indexed_bound import graph_sha256, ops_with_alternatives, readers_of

    # Op 1 is a predecessor of the true arm (op 2), but the multiply-add reads
    # only op 0. A valid three-cycle FMA schedule skips the true-arm edge.
    select = {
        "id": 3,
        "engine": "flow",
        "opcode": "select_choice",
        "srcs": [0, {"VReg": {"id": 2}}, 0],
        "dep_ids": [2],
        "select_fma_vector_ops": 1,
        "select_result_latency": 1,
        "vselect_only_deps": [2],
        "fma_only_deps": [0],
    }
    sched = {
        "run_options": {"enable_valu_shift": False},
        "ssa_ops": [
            {"id": 0, "engine": "load", "opcode": "vload", "dep_ids": []},
            {"id": 1, "engine": "load", "opcode": "vload", "dep_ids": []},
            {"id": 2, "engine": "valu", "opcode": "+", "dep_ids": [0, 1], "dest": "v2_v"},
            select,
            {"id": 4, "engine": "store", "opcode": "vstore", "dep_ids": [3]},
        ],
    }
    ops = ops_with_alternatives(sched, fma_latency)
    assert ops[3] == (3, [], [{"flow": 1, "_after": ((2, 1),)}, {"valu": 1, "_after": ((0, 1),)}])
    assert readers_of(sched) == {0: [2], 1: [2], 3: [4]}

    path = tmp_path / "input.json"
    out = tmp_path / "bound.json"
    path.write_text(json.dumps(sched))
    # An old plain certificate treated the true arm as a hard dependency.
    old_sched = json.loads(path.read_text())
    for key in ("vselect_only_deps", "fma_only_deps"):
        del old_sched["ssa_ops"][3][key]
    stale = graph_sha256(ops_with_alternatives(old_sched))
    with pytest.raises(SystemExit, match="the bound does not apply"):
        check_bound_applies({"value": 4, "ssa_sha256": stale}, str(path))

    args = ["-m", "scripts.research.time_indexed_bound", str(path), "--stop", "3", "--json", str(out)]
    _run([*args, "--fma-latency"] if fma_latency else args)
    assert json.loads(out.read_text())["lp_bound"] == 3

    # Empty explicit edge sets are authoritative, too. They keep the true-arm
    # edge unconditional even when legacy export fields suggest a delta select.
    select.update(vselect_only_deps=[], fma_only_deps=[])
    hard = ops_with_alternatives(sched, fma_latency)
    assert hard[3] == (3, [(2, 1)], [{"flow": 1}, {"valu": 1}])
    assert graph_sha256(hard) != graph_sha256(ops)


def test_schedule_point_check_uses_selected_encoding():
    from scripts.research.time_indexed_bound import schedule_point_violations

    ops = [
        (0, [], [{"valu": 1}]),
        (1, [], [{"flow": 1, "_after": ((0, 1),)}, {"valu": 1, "_lat": 2, "_slot_offset": 1}]),
        (2, [(1, 1)], [{"store": 1}]),
    ]
    selected = {"from_select_choice": 1, "opcode": "multiply_add"}
    sched = {
        "ssa_ops": [
            {"id": 0, "opcode": "+", "cycle": 1},
            {"id": 1, "opcode": "select_choice", "cycle": 0},
            {"id": 2, "opcode": "vstore", "cycle": 1},
        ],
        "ops": [selected],
        "total_cycles": 2,
    }
    bad = schedule_point_violations(sched, ops)
    assert [(b["op"], b["pred"], b["lat"]) for b in bad] == [(2, 1, 2)]

    selected["opcode"] = "vselect"
    bad = schedule_point_violations(sched, ops)
    assert [(b["op"], b["pred"], b["lat"]) for b in bad] == [(1, 0, 1)]

    # A delayed sink must fit its physical slot before the makespan ends.
    selected["opcode"] = "multiply_add"
    sched["ssa_ops"][1]["cycle"] = 1
    assert schedule_point_violations(sched, ops[:2]) == [{"kind": "horizon", "op": 1, "slot_cycle": 2, "horizon": 2}]


def test_delta_broadcast_with_an_fma_only_reader_keeps_its_valu_slot():
    from scripts.research.time_indexed_bound import ops_with_alternatives
    from scripts.static_bounds import ops_from_schedule_json

    sched = {
        "ssa_ops": [
            {"id": 0, "opcode": "const", "engine": "load", "dep_ids": []},
            {"id": 1, "opcode": "vbroadcast", "engine": "valu", "dep_ids": [0]},
            {"id": 2, "opcode": "+", "engine": "valu", "dep_ids": [1]},
            {
                "id": 3,
                "opcode": "select_choice",
                "engine": "flow",
                "dep_ids": [2],
                "vselect_only_deps": [2],
                "fma_only_deps": [1],
                "select_result_latency": 1,
            },
        ]
    }
    for use_fma in (False, True):
        ops = ops_with_alternatives(sched, fma_latency=use_fma)
        assert ops[1][2] == [{"valu": 1}]
        assert ops[3][2][1]["_after"] == ((1, 1),)
    assert ops_from_schedule_json(sched)[1].work["valu"] == 1


def test_select_latency_cross_check_marks_sinks_unverified(tmp_path):
    _run(
        [
            "-c",
            """
import json
import sys
from pathlib import Path

from ortools.sat import cp_model_pb2
from scripts.research.check_select_latency import check

schedule, model = map(Path, sys.argv[1:])
ops = [{"id": 17, "opcode": "select_choice", "select_result_latency": 2, "dep_ids": []}]
proto = cp_model_pb2.CpModelProto()
proto.variables.add(name="select_choice_0")
schedule.write_text(json.dumps({"ssa_ops": ops}))
model.write_bytes(proto.SerializeToString())
assert "UNVERIFIED" in check(str(schedule), str(model))[1]

ops.append({"id": 99, "opcode": "store", "dep_ids": [17]})
schedule.write_text(json.dumps({"ssa_ops": ops}))
assert "MISMATCH" in check(str(schedule), str(model))[1]
proto.constraints.add(name="select_fma_extra_0_1")
model.write_bytes(proto.SerializeToString())
assert check(str(schedule), str(model))[0]

proto.ClearField("variables")
model.write_bytes(proto.SerializeToString())
assert "use --select-choice optimize" in check(str(schedule), str(model))[1]
""",
            str(tmp_path / "schedule.json"),
            str(tmp_path / "model.pb"),
        ]
    )


def test_bound_charges_two_cycle_select_at_multiply_add_cycle():
    # With six other VALU operations at issue, a shared SUB's FMA consumer is
    # feasible if its multiply-add runs on the next cycle. Moving those six
    # operations to that next cycle makes it infeasible.
    _run(
        [
            "-c",
            """
from scripts.research.time_indexed_bound import ip_solve, lp_feasible

ops = [(i, [], [{"valu": 1}]) for i in range(6)]
ops.append((6, [], [{"valu": 1, "_slot_offset": 1, "_lat": 2}]))
for valu_cycle, feasible in [(0, True), (1, False)]:
    head = {i: valu_cycle for i in range(6)} | {6: 0}
    tail = {i: 1 - valu_cycle for i in range(6)} | {6: 1}
    assert lp_feasible(ops, head, tail, 2)[0] == feasible
    expected = "OPTIMAL" if feasible else "INFEASIBLE"
    assert ip_solve(ops, head, tail, 2, workers=1)["status"] == expected
    # A single bucket admits the feasible FMA schedule.
    assert lp_feasible(ops, head, tail, 2, buckets=[(0, 1)])[0]
""",
        ]
    )


@pytest.mark.parametrize("legacy", [False, True])
def test_terminal_select_latency_does_not_extend_its_fma_slot(tmp_path, legacy):
    # The native schedule_output regression places both of these FMA forms at
    # cycle zero. They carry a result latency even though they have no readers.
    select = {
        "engine": "flow",
        "opcode": "select_choice",
        "dep_ids": [],
        "select_fma_vector_ops": 1,
        "select_result_latency": 2,
    }
    if not legacy:
        select["select_fma_slot_offset"] = 0
    artifact = tmp_path / "schedule.json"
    output = tmp_path / "bound.json"
    artifact.write_text(json.dumps({"ssa_ops": [{**select, "id": i} for i in range(2)]}))
    _run(
        [
            "-m",
            "scripts.research.time_indexed_bound",
            str(artifact),
            "--fma-latency",
            "--stop",
            "1",
            "--json",
            str(output),
        ]
    )
    assert json.loads(output.read_text())["lp_bound"] == 1


@pytest.mark.deep
def test_bound_stage_at_three_rounds(tmp_path):
    """r3b64: the LP bound is 53, certified at 52; the CP-SAT model starts from it (its own
    capacity floor is 46) and records the certificate."""
    sched = tmp_path / "sched.json"
    out = _run(
        [
            "generate_ssa_kernel.py",
            *R3B64,
            "--cpsat-bound-stage",
            "--cpsat-deterministic-time",
            "2",
            "--cpsat-workers",
            "1",
            "--output-json",
            str(sched),
            "--save-kernel",
            str(tmp_path / "k.json"),
        ],
        timeout=900,
    )
    assert "certified makespan lower bound 53" in out, out[-3000:]
    cert = json.loads((tmp_path / "sched.bound.json").read_text())
    assert cert["lp_bound"] == 53 and cert["certificate_at"] == 52 and cert["certificate"]["valid"]
    d = json.loads(sched.read_text())
    bound = d["run_options"]["cpsat_tuning"]["makespan_lower_bound"]
    assert bound["value"] == 53 and len(bound["certificate_sha256"]) == 64
    assert d["lb_cycles"] >= 53
    assert d["total_cycles"] >= 53
