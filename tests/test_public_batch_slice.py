from scripts.research.public_batch_slice import check, measure, slice_tape, thinned_program, word_effects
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


def test_reallocated_reschedule_is_checked_and_not_slower():
    from scripts.research.slice_realloc import reallocate
    from verification.memory_alias import MemLayout

    tape = _tape()
    kept, _ = slice_tape(tape, 1, stable=4)
    thinned = thinned_program(tape, kept)
    fresh = reallocate(thinned, MemLayout.from_metadata(tape))
    cycles = check(tape, fresh["bundles"], 1, range(700, 708))
    assert cycles == len(fresh["bundles"]) <= len(thinned)
