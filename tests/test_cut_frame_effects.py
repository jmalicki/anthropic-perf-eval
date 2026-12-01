import pytest

from scripts.research.cut_frame_effects import SECTIONS, live_memory_words, selected_trial, width_cover


def test_width_cover_spans_holes_without_charging_them_as_words():
    assert width_cover([0, 1, 7, 8, 11, 16, 16, 25]) == [0, 8, 16, 25]
    assert width_cover([]) == []


def test_live_memory_counts_old_value_on_coissued_overwrite():
    producer = (1, "store", 0, 0)
    overwrite = (2, "store", 0, 0)
    selected_loads = [(1, "load", 0), (2, "load", 0), (3, "load", 0)]
    capture = {
        "memory": [0, 0, 0, 0, 7, 100, 356],
        "load_address": {
            (*selected_loads[0], 0): (356, None, "load", 0, None, False),
            (*selected_loads[1], 0): (8, None, "load", 0, producer, False),
            (*selected_loads[1], 1): (357, None, "vload", 1, None, False),
            (*selected_loads[2], 0): (8, None, "load", 0, overwrite, False),
        },
    }
    sites = {*selected_loads, producer[:3], overwrite[:3]}
    assert live_memory_words(capture, sites) == {
        "peak": 2,
        "prebundle_tick": 0,
        "versions": {"initial-values": 2},
    }
    capture["load_address"][(*selected_loads[2], 1)] = (358, None, "vload", 1, None, False)
    capture["load_address"].pop((*selected_loads[0], 0))
    assert live_memory_words(capture, sites) == {
        "peak": 3,
        "prebundle_tick": 2,
        "versions": {"initial-values": 2, "protected": 1},
    }


def test_ownership_trial_requires_unique_section_membership():
    trial = {"sections": sorted(SECTIONS)}
    assert selected_trial({"trials": [trial]}) == (0, trial)
    for trials in ([], [trial, trial]):
        with pytest.raises(ValueError, match="expected one matching ownership trial"):
            selected_trial({"trials": trials})


def test_scratch_holes_keep_the_prebundle_source_of_an_overwrite():
    from scripts.research.deep_cut_frame import scratch_holes

    code = [{"alu": [("+", 2, 2, 3)]}, {"store": [("store", 1, 2)]}]
    pcs = {0: 0, 1: 1}
    assert scratch_holes(code, pcs, 0, 16) == {
        "live_words": 3,
        "holes": 13,
        "aligned_eight_word_holes": 1,
    }


def test_retention_receipt_rejects_a_different_public_tape():
    from scripts.research.cut_frame_effects import validate_ownership

    receipt = {
        "schema": "sampled-whole-tape-exterior/v1",
        "public_sha256": "original",
        "seeds": [7],
        "trials": {"7": {}},
    }
    validate_ownership(receipt, "original")
    with pytest.raises(ValueError, match="different tape"):
        validate_ownership(receipt, "replacement")
