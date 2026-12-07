import random

import pytest

from solver.count_bounds.cursor_mask import WORD, cursor_masks


def test_shared_opcode_for_all_arms():
    rows = [(0, (1, 0)), (1, (1, 0))]
    # Arm zero can force a bit to one with OR; arm one needs AND.
    assert not cursor_masks(rows)
    assert not cursor_masks([])
    with pytest.raises(ValueError):
        cursor_masks([(1, (2,)), (2, (3, 4))])


def test_exact_existence_against_exhaustive_masks():
    rng = random.Random(903)
    for trial in range(96):
        masks = rng.randrange(16), rng.randrange(16)
        rows = []
        for x in rng.sample(range(16), 5):
            targets = tuple(
                (x | m) if trial % 3 == 0 else (x & m) if trial % 3 == 1 else rng.randrange(16) for m in masks
            )
            rows.append((x, targets))
        offered = {fit.opcode for fit in cursor_masks(rows)}
        for name, apply in [("|", int.__or__), ("&", int.__and__)]:
            possible = all(any(all(apply(x, m) == ys[j] for x, ys in rows) for m in range(16)) for j in range(2))
            assert (name in offered) == possible
        for fit in cursor_masks(rows):
            assert all(fit.apply(x, j) == ys[j] for x, ys in rows for j in range(2))


def test_machine_word_wraparound():
    rows = [(-1, (-1, 1)), (0, (0, 0))]
    [fit] = cursor_masks(rows)
    assert fit.opcode == "&"
    assert (fit.apply(-1, 0), fit.apply(-1, 1)) == (WORD, 1)
