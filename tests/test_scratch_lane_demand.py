import pytest

from verification.scratch_lane_demand import load_demand


def test_selection_reads_both_arms_only_for_observed_lane():
    tape = [
        {"load": [["vload", 48, 1], ["vload", 56, 2]]},
        {"flow": [["vselect", 84, 32, 48, 56]]},
        {"store": [["store", 8, 87]]},
    ]
    assert load_demand(tape) == {(0, 48): 8, (0, 56): 8}
    assert load_demand(tape, [84])[0, 48] == 9


def test_same_bundle_store_reads_previous_value_and_faults_remain_observable():
    tape = [
        {"load": [["vload", 16, 1]]},
        {"load": [["vload", 16, 2]], "store": [["store", 3, 20]]},
        {"valu": [["//", 56, 16, 40]]},
    ]
    assert load_demand(tape) == {(1, 16): 255, (0, 16): 16}


def test_dead_load_results_keep_their_addresses_live():
    tape = [
        {"load": [["vload", 16, 2]]},
        {"load": [["load_offset", 48, 16, 3]]},
    ]
    assert load_demand(tape) == {(0, 16): 8, (1, 51): 0}


def test_overwrite_kills_old_lane_version():
    tape = [
        {"load": [["vload", 16, 1], ["vload", 32, 2]]},
        {"flow": [["vselect", 48, 8, 16, 32]]},
        {"load": [["const", 55, 0]], "alu": [["+", 3, 48, 4]]},
        {"store": [["store", 1, 55], ["store", 2, 3]]},
    ]
    assert load_demand(tape) == {(0, 16): 1, (0, 32): 1, (2, 55): 1}


def test_unhandled_effect_and_ambiguous_writes_fail_closed():
    with pytest.raises(ValueError, match="unsupported instruction"):
        load_demand([{"flow": [["jump", 42]]}])
    with pytest.raises(ValueError, match="ambiguous simultaneous writes"):
        load_demand([{"load": [["vload", 16, 1], ["vload", 19, 4]]}])
    with pytest.raises(ValueError, match="scratch access out of bounds"):
        load_demand([{"load": [["load", 16, -1]]}])
