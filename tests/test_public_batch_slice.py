import json

import pytest

from scripts.research.public_batch_slice import best_schedule, check, measure, slice_tape, thinned_program, word_effects
from scripts.research.reduced_packet_machine import STANDARD, compile_kernel


def _tape(height=3, batch=16):
    code, _ = compile_kernel(height, batch, False, STANDARD)
    return {"forest_height": height, "batch_size": batch, "rounds": height + 1, "instrs": code}


def test_word_effects_are_lane_exact():
    scratch = [0] * 64
    scratch[5] = 100
    effects = dict(word_effects("valu", ("^", 8, 16, 24), scratch))
    assert effects[("scratch", 10)] == [("scratch", 18), ("scratch", 26)]
    effects = dict(word_effects("valu", ("vbroadcast", 8, 3), scratch))
    assert effects[("scratch", 15)] == [("scratch", 3)]
    effects = dict(word_effects("load", ("vload", 8, 5), scratch))
    assert effects[("scratch", 9)] == [("scratch", 5), ("memory", 101)]
    effects = dict(word_effects("store", ("vstore", 5, 8), scratch))
    assert set(effects[("memory", 103)]) == {("scratch", 11), ("scratch", 5)}


def test_slice_of_one_group_is_smaller_and_still_correct():
    tape = _tape()
    full = sum(len(slots) for bundle in tape["instrs"] for slots in bundle.values())
    kept, traced = slice_tape(tape, 1, stable=4)
    assert 0 < len(kept) < full and traced >= 4
    thinned = thinned_program(tape, kept)
    assert check(tape, thinned, 1, range(500, 508)) == len(thinned)


def test_measure_reschedules_and_checks():
    row = measure(_tape(), 1, check_seeds=tuple(range(600, 608)))
    assert row["rescheduled"]["cycles"] <= row["thinned"]["cycles"]
    assert row["rescheduled"]["issues"] == row["thinned"]["issues"]


@pytest.mark.deep
def test_fixed_instructions_are_solved_and_replayed(tmp_path):
    from scripts.reduced_ladder import call_isolated
    from scripts.research.fixed_instruction_control import check_identity

    path = tmp_path / "tape.json"
    path.write_text(json.dumps(_tape()))
    row = call_isolated(
        "scripts.research.public_batch_slice:measure_path", str(path), 1, tuple(range(650, 658)), "alias", 1.0, 1
    )
    solved = row["cpsat"]
    assert solved["status"] == "OPTIMAL"
    assert solved["bound"] == solved["cycles"]
    assert solved["cycles"] <= min(row["thinned"]["cycles"], row["rescheduled"]["cycles"])
    assert solved["valu_shift"] is False
    assert solved["workers"] == 1 and solved["budget"] == 1.0
    check_identity(row["thinned_bundles"], solved["bundles"])


def test_unknown_uses_the_shorter_checked_control():
    row = {"thinned": {"cycles": 4}, "rescheduled": {"cycles": 3}, "cpsat": {"status": "UNKNOWN"}}
    assert best_schedule(row) == "rescheduled"


def test_reallocated_slice_is_replayed():
    row = measure(_tape(), 1, check_seeds=tuple(range(700, 708)), try_reallocation=True)
    fresh = row["reallocated"]
    assert fresh["cycles"] <= row["thinned"]["cycles"]
    assert fresh["issues"] == row["thinned"]["issues"]


def test_reallocation_keeps_vector_live_in_lanes_at_original_addresses():
    from scripts.kernel_lift import lift
    from scripts.research.slice_realloc import reallocate

    code = [
        {"load": [("const", 50, 7)]},
        {"valu": [("^", 60, 50, 50)]},
    ]
    fresh = reallocate(lift(code))["bundles"]
    assert fresh[0]["load"][0][1] == 50
    assert fresh[1]["valu"][0][2:] == [50, 50]


def test_reallocation_counts_and_bounds_initial_words_even_without_any_write():
    import pytest

    from scripts.kernel_lift import lift
    from scripts.research.slice_realloc import AllocationError, reallocate

    # A vector store reads eight initial words. The last word exactly fits in
    # 100 words of scratch, and crossing that boundary by one word must fail.
    source = lift([{"store": [("vstore", 0, 92)]}])
    result = reallocate(source, scratch_size=100)
    assert result["words_used"] == 100
    assert result["bundles"] == [{"store": [["vstore", 0, 92]]}]
    with pytest.raises(AllocationError, match=r"initial scratch word 99 outside"):
        reallocate(source, scratch_size=99)
