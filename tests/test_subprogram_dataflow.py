"""Dataflow replay of a cut sub-program: live-ins seeded from the scheduler JSON's
`subprogram` section, live-outs checked at the end (verification/kernel_dataflow.py).

Hand-built scheduler JSONs: no scheduler_rs build or solve is needed.
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from verification.kernel_dataflow import check  # noqa: E402


def _vreg(vid: int, width: str = "vector") -> dict:
    return {"VReg": {"id": vid, "width": width}}


def _sched(live_out_addr: int = 200) -> dict:
    """c = (a + b) ^ a, with a, b live-ins at 100 and 108 and c a live-out."""
    return {
        "ssa_ops": [
            {
                "id": 0,
                "engine": "valu",
                "opcode": "+",
                "dest": "v10_v",
                "srcs": [_vreg(1), _vreg(2)],
                "dep_ids": [],
                "cycle": 0,
            },
            {
                "id": 1,
                "engine": "valu",
                "opcode": "^",
                "dest": "v11_v",
                "srcs": [_vreg(10), _vreg(1)],
                "dep_ids": [0],
                "cycle": 1,
            },
        ],
        "vector_group_lanes": {},
        "subprogram": {
            "live_ins": {"v1_v": {"ready": 0, "addr": 100}, "v2_v": {"ready": 0, "addr": 108}},
            "live_outs": {"v11_v": live_out_addr},
        },
    }


def test_cut_kernel_is_proved():
    instrs = [{"valu": [("+", 300, 100, 108)]}, {"valu": [("^", 200, 300, 100)]}]
    report = check(instrs, _sched())
    assert report.ok, [f.message for f in report.findings]


def test_wrong_live_in_address_is_caught():
    # Reads b where it should read a in the second op.
    instrs = [{"valu": [("+", 300, 100, 108)]}, {"valu": [("^", 200, 300, 108)]}]
    report = check(instrs, _sched())
    kinds = {f.kind for f in report.findings}
    assert "wrong-live-out" in kinds, kinds


def test_live_out_overwritten_is_caught():
    # The right value is computed, then clobbered by a later write to the live-out's words.
    instrs = [
        {"valu": [("+", 300, 100, 108)]},
        {"valu": [("^", 200, 300, 100)]},
        {"valu": [("+", 200, 100, 100)]},
    ]
    report = check(instrs, _sched())
    assert any(f.kind == "wrong-live-out" for f in report.findings), [f.message for f in report.findings]


def test_whole_kernel_json_unchanged_without_subprogram():
    # Without the section, a read of an undefined VReg other than the zero VReg is an error,
    # as before.
    sched = _sched()
    del sched["subprogram"]
    try:
        check([{"valu": [("+", 300, 100, 108)]}], sched)
    except ValueError as exc:
        assert "undefined VRegs" in str(exc)
    else:
        raise AssertionError("undefined live-ins must still be rejected without a subprogram section")


def test_lane_of_a_live_in_vector_reads_its_word():
    """A cut reading lane 3 of a live-in vector (a decomposed group) reads word addr + 3."""
    sched = {
        "ssa_ops": [
            {
                "id": 0,
                "engine": "alu",
                "opcode": "+",
                "dest": "v10_s",
                "srcs": [_vreg(23, "scalar"), _vreg(23, "scalar")],
                "dep_ids": [],
                "cycle": 0,
            },
        ],
        "vector_group_lanes": {"1": [20, 21, 22, 23, 24, 25, 26, 27]},
        "subprogram": {"live_ins": {"v1_v": {"ready": 0, "addr": 100}}, "live_outs": {"v10_s": 200}},
    }
    assert check([{"alu": [("+", 200, 103, 103)]}], sched).ok
    assert not check([{"alu": [("+", 200, 102, 102)]}], sched).ok


def test_shared_delta_select_fma_normalises_to_the_select():
    """cond * delta + f with a proven 0/1 condition and a precomputed (constant) delta is the
    select it lowers: select(cond, f + delta, f)."""
    from verification.kernel_dataflow import Terms

    t = Terms()
    x = t.mem(t.const(7))
    cond = t.binop("&", x, t.const(1))
    assert t.fma(cond, t.const(-1 % 2**32), t.const(0x1F9)) == t.select(cond, t.const(0x1F8), t.const(0x1F9))
    # A multiplier that is not provably 0/1 stays a multiply-add.
    assert t.defs[t.fma(x, t.const(3), t.const(5))][0] == "fma"


def test_context_reconstructs_a_live_in_from_scalar_lane_definitions():
    from verification.kernel_dataflow import Terms, ssa_values

    lanes = list(range(20, 28))
    sched = {
        "ssa_ops": [
            {
                "id": 0,
                "engine": "alu",
                "opcode": "+",
                "dest": "v90_s",
                "srcs": [_vreg(23, "scalar"), _vreg(23, "scalar")],
                "dep_ids": [],
                "cycle": 0,
            }
        ],
        "vector_group_lanes": {"1": lanes},
        "subprogram": {"live_ins": {"v1_v": {"ready": 0, "addr": 100}}, "live_outs": {"v90_s": 200}},
    }
    context = {
        "ssa_ops": [{"id": lane, "opcode": "const", "dest": f"v{lane}_s", "srcs": [{"Imm": lane}]} for lane in lanes],
    }
    terms = Terms()
    values = ssa_values(sched, terms, context=context)
    assert values.values[1] == [terms.const(lane) for lane in lanes]
    report = check([{"alu": [("+", 200, 103, 103)]}], sched, context=context)
    assert report.ok, [f.message for f in report.findings]


@pytest.mark.parametrize("stop", ["wall-clock backstop", "early stop"])
def test_cli_reports_incumbent_after_incomplete_stop(tmp_path, monkeypatch, capsys, stop):
    import json
    from argparse import Namespace

    from scripts.subprogram import cmd_schedule

    cut = tmp_path / "cut.json"
    cut.write_text('{"ops": [1]}')
    monkeypatch.setattr(
        "solver.subprogram.schedule_ssa_subprogram",
        lambda *args, **kwargs: (
            [],
            {
                "cycles": 8,
                "lb_cycles": 7,
                "cpsat_status": "Feasible",
                "cpsat_stop": stop,
                "cpsat_deterministic_time": 0.125,
            },
        ),
    )
    args = Namespace(
        options=None,
        plan=None,
        cut=cut,
        scratch_budget=None,
        workers=1,
        cpsat_deterministic_time=1.0,
        cpsat_time_limit=5.0,
        out_json=None,
        verbose=False,
        save_kernel=None,
        context=None,
    )
    assert cmd_schedule(args) == 2
    summary = json.loads(capsys.readouterr().out)
    assert summary["status"] == f"INCOMPLETE ({stop})"
    assert summary["cycles"] == 8 and summary["dtime"] == 0.125
