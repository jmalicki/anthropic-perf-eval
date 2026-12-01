import copy

import pytest

from solver.finite_jump_domains import analyse, certify, verify
from upstream.tests import frozen_problem


def measured(code, first):
    machine = frozen_problem.Machine([first, 0], code, frozen_problem.DebugInfo({}))
    machine.enable_debug = False
    machine.run()
    return machine.cycle


def test_unequal_diamond_and_unreachable_loop():
    code = [
        {"load": [["load", 1, 0]]},
        {"flow": [["cond_jump", 1, 4]]},
        {"flow": [["jump", 6]]},
        {"flow": [["jump", 3]]},  # Never entered.
        {"alu": [["+", 2, 2, 1]]},
        {"flow": [["jump", 6]]},
        {"flow": [["halt"]]},
    ]
    for known, bounds in [((), (4, 5)), ((0,), (4, 4)), ((1,), (5, 5))]:
        result = certify(code, header=known)
        assert verify(code, result, header=known) == result
        assert (result["lower_cycles"], result["upper_cycles"]) == bounds
    assert [measured(code, n) for n in (0, 1)] == [4, 5]
    forged = copy.deepcopy(result)
    forged["upper_cycles"] -= 1
    with pytest.raises(ValueError, match="inconsistent"):
        verify(code, forged, header=known)
    with pytest.raises(ValueError, match="inconsistent"):
        verify(code, result, header=(0,))


def test_impossible_correlated_edge_only_weakens_bound():
    # The first branch leaves the second branch reachable only if the same
    # register was zero. A nonrelational abstract join forgets that constraint.
    code = [
        {"load": [["load", 1, 0]]},
        {"flow": [["cond_jump", 1, 4]]},
        {"flow": [["cond_jump", 1, 6]]},
        {"flow": [["halt"]]},
        {"flow": [["halt"]]},
        {"flow": [["jump", 5]]},
        {"alu": [["+", 2, 2, 1]]},
        {"alu": [["+", 2, 2, 1]]},
        {"flow": [["halt"]]},
    ]
    out = analyse(code)
    assert out["status"] == "PROVED"
    assert (out["lower_cycles"], out["upper_cycles"]) == (3, 6)
    assert [measured(code, n) for n in (0, 1, 42)] == [4, 3, 3]


def test_unknown_targets_loops_and_unsupported_transfers():
    cases = [
        (
            [{"load": [["load", 1, 0]]}, {"flow": [["jump_indirect", 1]]}],
            "unbounded target",
        ),
        ([{"flow": [["jump", 0]]}], "step budget"),
        ([{"flow": [["pause"]]}], "unsupported instruction"),
        ([{"alu": [["+", 1536, 0, 1]]}], "invalid scratch"),
    ]
    for code, reason in cases:
        result = certify(code, max_steps=5)
        assert result["status"] == "UNKNOWN" and reason in result["reason"]
        assert "upper_cycles" not in result
        with pytest.raises(ValueError, match="incomplete"):
            verify(code, result, max_steps=5)


def test_store_updates_and_prebundle_memory():
    code = [
        {"load": [["const", 1, 1], ["const", 2, 4]]},
        {"store": [["store", 1, 2]], "load": [["load", 3, 1]]},
        {"flow": [["jump_indirect", 3]]},
        {"flow": [["halt"]]},
    ]
    # The simultaneous read observes the old word 3, despite writing 4 there.
    proof = analyse(code, header=(0, 3))
    assert proof["indirect"][0]["targets"] == [3]
    assert proof["upper_cycles"] == 4
    # Word zero is known to contain the exit address 7. The pointer read
    # from word one is unknown; writing through it can clobber word zero.
    code = [
        {"load": [["const", 1, 1], ["const", 2, 3]]},
        {"load": [["load", 3, 1]]},
        {"store": [["store", 3, 2]]},
        {"load": [["load", 4, 0]]},
        {"flow": [["jump_indirect", 4]]},
    ]
    assert analyse(code, header=(7,))["status"] == "UNKNOWN"
    code[2] = {}
    assert analyse(code, header=(7,))["indirect"][0]["targets"] == [7]


def test_may_alias_store_retains_both_target_values():
    code = [
        {"load": [["const", 1, 0], ["const", 2, 1]]},
        {"load": [["const", 3, 5], ["const", 4, 2]]},
        {"load": [["load", 5, 4]]},  # Unknown key at address 2.
        {"flow": [["select", 6, 5, 1, 2]]},
        {"store": [["store", 6, 3]]},
        {"load": [["load", 7, 1]]},
        {"flow": [["jump_indirect", 7]]},
    ]
    # Reaching either 5 or 7 at the jump is possible. The 5 branch loops.
    proof = analyse(code, header=(7, 7), max_steps=12)
    assert proof["status"] == "UNKNOWN" and "step budget" in proof["reason"]
    assert proof["indirect"][0]["targets"] == [5, 7]


def test_mixed_terminating_and_indirect_alternatives():
    code = [
        {"load": [["load", 1, 0], ["const", 2, 4]]},
        {"flow": [["cond_jump", 1, 3]]},
        {"flow": [["jump_indirect", 2]]},
        {"flow": [["halt"]]},
        {"flow": [["halt"]]},
    ]
    result = analyse(code)
    assert (result["lower_cycles"], result["upper_cycles"]) == (3, 4)
    assert result["indirect"][0]["targets"] == [4]
    assert [measured(code, n) for n in (0, 1)] == [4, 3]
    # A simultaneous direct jump can also have an unrelated numeric target.
    code[3] = {"flow": [["jump", 17]]}
    assert analyse(code)["indirect"][0]["targets"] == [4]
