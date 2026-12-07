import pytest

from problem import DebugInfo, Machine, SLOT_LIMITS, VLEN
from scripts.research.scratch_lane_calendar import solve
from scripts.research.scratch_lane_materialization import LaneMaterializations


def replay(tape, scratch=None):
    machine = Machine([0] * 32, tape, DebugInfo({}))
    if scratch:
        for word, value in scratch.items():
            machine.cores[0].scratch[word] = value
    machine.run()
    return machine.mem, machine.cores[0].scratch, machine.cycle


def test_mixed_store_and_coissued_old_read_survive_reallocation():
    tape = [
        {"load": [("const", 15, 13), ("const", 30, 42)]},
        {"valu": [("vbroadcast", 8, 30)], "alu": [("|", 24, 15, 15)]},
        {"store": [("vstore", 0, 15)]},
    ]
    plan = LaneMaterializations(tape, terminal_words=(24,))
    (group,) = plan.discover()
    assert group.lanes == ((15, ((2, "store", 0),)),)
    result, code = solve(plan, (group,), "forced", recolor=True)
    assert result.status == "OPTIMAL"
    assert result.forms == ("forward",)
    assert result.lane_savings == VLEN
    assert replay(tape)[0] == replay(code)[0] == [42] + [0] * 31
    assert replay(tape)[1][24] == replay(code)[1][24] == 13


def test_copy_with_overwritten_source_and_same_bundle_reads():
    tape = [
        {"load": [("const", 50, 9)]},
        {"valu": [("vbroadcast", 16, 50)], "load": [("const", 50, 44)]},
        {"store": [("store", 0, 23)]},
    ]
    plan = LaneMaterializations(tape)
    (group,) = plan.discover()
    assert all(op.tick == 1 for option in group.alternatives for op in option.emitted if option.form != "producer")
    result, code = solve(plan, (group,), "forced")
    assert result.status == "OPTIMAL"
    assert replay(tape)[0] == replay(code)[0] == [9] + [0] * 31


def test_open_can_prefer_original_on_actual_charged_cycles():
    tape = [
        {
            "valu": [("vbroadcast", 16, 50)],
            "flow": [("add_imm", 51, 50, 0)],
            "alu": [("|", word, 50, 50) for word in range(100, 100 + SLOT_LIMITS["alu"])],
        },
        {},
    ]
    plan = LaneMaterializations(tape, terminal_words=(23,))
    (group,) = plan.discover()
    assert {option.form for option in group.alternatives} == {"original", "alu", "flow"}
    rows = {}
    for mode in ("original", "forced", "open"):
        result, code = solve(plan, (group,), mode)
        assert result.status == "OPTIMAL"
        observed = [replay(code, {50: value}) for value in (0, 9, 1 << 31, (1 << 32) - 1)]
        assert all(row[1][23] == value for row, value in zip(observed, (0, 9, 1 << 31, (1 << 32) - 1), strict=True))
        assert all(row[2] == result.cycles for row in observed)
        rows[mode] = result
    assert rows["forced"].cycles == 2
    assert rows["original"].cycles == rows["open"].cycles == 1
    assert rows["open"].forms == ("original",)


def test_forwarding_refuses_scalar_producer_with_another_reaching_reader():
    plan = LaneMaterializations(
        [
            {"load": [("const", 50, 9)]},
            {"valu": [("vbroadcast", 16, 50)], "flow": [("add_imm", 51, 50, 0)]},
        ],
        terminal_words=(23, 51),
    )
    (group,) = plan.discover()
    assert plan.forwardable((group,)) == {}
    with pytest.raises(ValueError, match="exclusive scalar producer"):
        plan.recolor_forwarded({group.broadcast: 23})


def test_guard_bundle_retains_precommit_predicate_and_coissued_read():
    from scripts.research.scratch_lane_study import split_guard

    tape = [
        {"load": [["const", 9, 1]]},
        {"flow": [["cond_jump", 9, 4]], "alu": [["|", 9, 15, 15]]},
        {"store": [["store", 0, 9]]},
        {"flow": [["jump", 5]]},
        {"store": [["store", 0, 11]]},
    ]
    prefix, live = split_guard(tape)
    assert prefix == tape[:1]
    assert live == [0, 9, 11, 15]


@pytest.mark.parametrize("opcode", ["//", "cdiv", "%"])
def test_neighbor_donors_keep_faults_at_their_original_bundle(opcode):
    from dataclasses import replace

    from upstream.tests import frozen_problem

    tape = [
        {"load": [("const", 50, 19)]},
        {"store": [("store", 0, 50)]},
        {
            "valu": [("vbroadcast", 16, 50)],
            "alu": [(opcode, 99, 80, 81), *(("|", word, 80, 80) for word in range(100, 111))],
        },
        {"store": [("store", 0, 23)]},
    ]
    plan = LaneMaterializations(tape)
    (group,) = plan.discover(neighbor_radius=1)
    fault = (2, "alu", 0)
    assert all(fault not in choice.removed for choice in group.alternatives)
    safe = next(
        choice
        for choice in group.alternatives
        if any(op.tick == 1 and op.read_from == (2, "alu", 1) for op in choice.emitted)
    )
    lowered = plan.emit([safe])
    for machine_type, debug_type in ((Machine, DebugInfo), (frozen_problem.Machine, frozen_problem.DebugInfo)):
        for code in (tape, lowered):
            model = machine_type([0] * 16, code, debug_type({}))
            with pytest.raises(ZeroDivisionError):
                model.run()
            assert model.mem[0] == 19 and model.cycle == 2

    donor = (2, "alu", 1)
    stale = replace(
        safe,
        removed=tuple(fault if ref == donor else ref for ref in safe.removed),
        emitted=tuple(
            replace(op, slot=plan.slot(fault), producer=fault, read_from=fault) if op.read_from == donor else op
            for op in safe.emitted
        ),
    )
    with pytest.raises(ValueError, match="potentially faulting"):
        plan.emit([stale])
