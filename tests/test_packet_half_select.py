"""Construct a complete isolated packet group with observable parent and child outputs."""

from copy import deepcopy

import pytest

from solver.count_bounds.child_arm_layouts import PacketChild
from solver.count_bounds.packet_half_select import (
    Calendar,
    Unresolved,
    materialize,
    offer_half_select,
    region,
    schedule_parents,
)
from verification.packet_layout_frame import compare


def example():
    tape = [{} for _ in range(12)]
    schedule = {"ops": [], "ssa_ops": []}

    def emit(t, engine, op, ident=None, dest=None):
        tape[t].setdefault(engine, []).append(op)
        if ident is not None:
            schedule["ops"].append({"id": ident, "engine": engine, "cycle": t, "slot": op})
        if dest is not None:
            schedule["ssa_ops"].append({"id": ident, "dest": f"v{dest}_v"})

    for lane in range(8):
        ptr, base, value = lane, 32 + 8 * lane, 16 + lane
        emit(lane // 2, "load", ["vload", base, ptr], lane, 10 + lane)
        emit(lane // 2 + 1, "alu", ["^", 112 + lane, value, base + 2])
        for arm in (0, 1):
            emit(5 + arm, "alu", ["^", 128 + 8 * arm + lane, base + arm, value], 20 + 8 * arm + lane)
    emit(7, "flow", ["vselect", 144, 24, 128, 136], 40)
    emit(9, "store", ["vstore", 8, 144])
    emit(10, "store", ["vstore", 9, 112])
    site = PacketChild(
        1, 0, 40, 100, tuple(range(10, 18)), tuple(range(50, 58)), (0, 1), tuple(range(20, 36))
    )
    return tape, schedule, site


def test_parent_read_may_coissue_with_clobber():
    tape, schedule, site = example()
    cal = Calendar(schedule, tape)
    r = region(cal, site)
    from solver.count_bounds.providers import validate_cover

    menu, native, half, failures = offer_half_select(cal, [site])
    validate_cover(menu, menu.baseline)
    validate_cover(menu, (r.provider().id,))
    assert half[r.provider().id] == r and len(native) == 4 and not failures
    times = schedule_parents(cal, r)
    assert times[:6] == (2, 2, 4, 4, 6, 6)
    assert r.provider().work.alu == 8
    from solver.count_bounds.packet_readout import readout_calendar

    solution = readout_calendar(cal, r, times)
    assert all(t % 4 == 0 for t in solution.values())
    compact = materialize(cal, r, times, solution)
    assert len(compact) == len(tape) and compare(tape, compact) == "PROVED"
    result = materialize(cal, r, times)
    assert compare(tape, result) == "PROVED"
    wrong = deepcopy(result)
    selector = next(b["flow"][0] for b in wrong if b.get("flow"))
    selector[3], selector[4] = selector[4], selector[3]
    assert compare(tape, wrong) == "UNKNOWN"
    with pytest.raises(Unresolved, match="lifetime"):
        materialize(cal, r, [t + 2 for t in times])
