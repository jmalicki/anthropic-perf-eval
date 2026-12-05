import pytest
import z3

from scripts.research.product_record_layout import Layout, measure, search


def test_minimum_four_word_aligned_product_span():
    assert not search(199, alignment=4)
    layouts = search(200, alignment=4)
    assert len(layouts) == 18
    stats = [measure(layout, 3, 4) for layout in layouts]
    assert all(row["span"] == 200 for row in stats)
    assert any((row["mixed_packs"], row["occupied_packs"], row["read_span"]) == (0, 20, 204) for row in stats)


def test_measure_rejects_overlapping_record_payloads():
    with pytest.raises(ValueError, match="share a physical word"):
        measure(Layout(0, 4, (1, 2), (3, 4)), 3, 4)


def test_native_signed_digit_matches_row_for_any_input_word():
    raw, factor, addend = z3.BitVecs("raw factor addend", 32)
    solver = z3.Solver()
    # Establish the signed digit before multiplication to keep the proof linear.
    native = raw | -2
    abstract = 1 + (1 - (raw & 1))
    solver.add(native != -abstract)
    assert solver.check() == z3.unsat
    for bit in (0, 1):
        solver = z3.Solver()
        solver.add(raw & 1 == bit, (-factor) * native + addend != factor * (2 - bit) + addend)
        assert solver.check() == z3.unsat
