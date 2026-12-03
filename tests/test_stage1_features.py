"""stage1_features: valid rows on a tiny graph, and the literal model's pair effect."""

import subprocess
import sys
from pathlib import Path

from scripts.research import stage1_features as sf

HERE = Path(__file__).resolve().parent


def chain_ssa():
    # load -> valu(multiply_add) -> valu(^) -> store ; plus a free ALU op.
    ops = [
        {"id": 0, "engine": "load", "opcode": "vload", "dep_ids": []},
        {"id": 1, "engine": "valu", "opcode": "multiply_add", "dep_ids": [0]},
        {"id": 2, "engine": "valu", "opcode": "^", "dep_ids": [1]},
        {"id": 3, "engine": "store", "opcode": "vstore", "dep_ids": [2]},
        {"id": 4, "engine": "alu", "opcode": "+", "dep_ids": []},
        {"id": 5, "engine": "flow", "opcode": "select_choice", "dep_ids": [0]},
    ]
    return {"ssa_ops": ops}


def test_rows_are_valid_on_a_chain():
    rows = sf.graph_rows(chain_ssa(), depth=4)
    # The chain needs 4 cycles; no row may claim more.
    assert sf.row_bound(rows)[0] == 4
    assert rows["valu:1:2"] == 1  # multiply_add: head 1, tail 2; the shiftable ^ is not in it
    assert rows["arith:0:0"] == 8 + 8 + 1  # pooled lanes count both vector ops and the ALU op
    assert not any(k.startswith("flow") for k in rows)  # the choice op is in no capacity row
    assert rows["sel:0:0"] == 1 and "sel:2:0" not in rows  # ...only in the select counts


def test_joint_bound_splits_selects_between_flow_and_valu():
    # 10 fixed FLOW ops, 4 selects, 600 pooled lanes. All on FLOW: 14 cycles; all four in
    # the VALU form: ceil(632 / 60) = 11; three: max(11, ceil(624 / 60)) = 11.
    rows = {"flow:0:0": 10, "arith:0:0": 600, "sel:0:0": 4}
    assert sf.joint_bound(rows)[0] == 11
    assert sf.row_bound(rows)[0] == 10  # the rows without selects are weaker


def test_joint_bound_counts_only_the_selects_a_window_must_hold():
    # Two selects, one in window (1, 0). Moving one select to VALU need not touch that window.
    rows = {"flow:0:0": 0, "flow:1:0": 5, "arith:0:0": 0, "sel:0:0": 2, "sel:1:0": 1}
    assert sf.joint_bound(rows)[0] == 1 + 5 + 0  # x = 1: the windowed select may be the VALU one


def test_stage1_solve_cases():
    """The CP-SAT model tests run in a child pytest: OR-Tools cannot share a process with
    scheduler_rs (see tests/test_count_bounds.py)."""
    r = subprocess.run(
        [sys.executable, "-m", "pytest", str(HERE / "stage1_features_cases.py"), "-q", "-p", "no:cacheprovider"],
        cwd=HERE.parent,
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert r.returncode == 0, r.stdout[-5000:] + r.stderr[-5000:]


def test_conditional_select_edges_do_not_force_an_extra_cycle_in_the_resource_floor():
    # The precomputed delta lets FMA read the load in cycle 1, alongside the
    # true-arm add needed only by vselect. The final store issues in cycle 2.
    ops = [
        {"id": 0, "engine": "load", "opcode": "vload"},
        {"id": 1, "engine": "valu", "opcode": "+", "dep_ids": [0]},
        {
            "id": 2,
            "engine": "flow",
            "opcode": "select_choice",
            "dep_ids": [0, 1],
            "vselect_only_deps": [1],
            "fma_only_deps": [],
        },
        {"id": 3, "engine": "store", "opcode": "vstore", "dep_ids": [2]},
    ]
    assert sf.row_bound(sf.graph_rows({"ssa_ops": ops}))[0] == 3
    del ops[2]["vselect_only_deps"]
    assert sf.row_bound(sf.graph_rows({"ssa_ops": ops}))[0] == 4


def test_check_reports_graph_bound_without_tape_certificate(tmp_path, capsys, monkeypatch):
    import json

    table = tmp_path / "table.json"
    graph = tmp_path / "graph.json"
    table.write_text(json.dumps({"base": {"arith:0:0": 600, "cert:0:0": 6000}, "coef": {}, "interactions": {}}))
    graph.write_text(json.dumps(chain_ssa()))
    monkeypatch.setattr(sys, "argv", ["stage1_features", "check", str(table), str(graph)])
    assert sf.main() == 0
    assert json.loads(capsys.readouterr().out)["predicted_bound"] == [10, "arith:0:0"]


def test_broadcast_elimination_changes_the_stage1_floor():
    # Deliberately number the broadcast last; SSA identity is independent of issue order.
    ops = [
        {"id": 1, "engine": "alu", "opcode": "+"},
        {"id": 9, "engine": "valu", "opcode": "vbroadcast", "dep_ids": [1]},
        {"id": 2, "engine": "valu", "opcode": "^", "dep_ids": [9]},
        {"id": 3, "engine": "store", "opcode": "vstore", "dep_ids": [2]},
    ]
    graph = {"ssa_ops": ops, "run_options": {"enable_vbroadcast_elimination": True}}
    relaxed = sf.graph_rows(graph)
    assert sf.graph_row_bound(relaxed)[0] == 3
    assert relaxed["arith:0:0"] == 9
    graph["run_options"]["enable_vbroadcast_elimination"] = False
    fixed = sf.graph_rows(graph)
    assert sf.graph_row_bound(fixed)[0] == 4
    assert fixed["arith:0:0"] == 17
