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


def test_relative_region_widths_lease_and_native_digits():
    from solver.count_bounds.record_region import place_relative_records

    # Both materializers own the full blocks they write, including padding.
    for parents, wp, wc in ((3, 1, 2), (8, 3, 4), (16, 3, 3)):
        region = place_relative_records(parents, wp, wc, 2048)
        p = {region.parent(i) + j for i in range(parents) for j in range(wp)}
        starts = [region.child(i, high, low) for i in range(parents) for high in range(2) for low in range(2)]
        c = {start + j for start in starts for j in range(wc)}
        assert len(p) == parents * wp and len(c) == 4 * parents * wc
        assert not {w // 8 for w in p} & {w // 8 for w in c}
        size = max(5 * region.band, max(starts) + 8)
        assert place_relative_records(parents, wp, wc, size) == region
        assert place_relative_records(parents, wp, wc, size - 1) is None


def test_signed_product_tiles_reserve_full_store_packs_and_load_windows():
    from solver.count_bounds.record_region import place_signed_product_records

    for rows, parent_width, child_width in ((8, 3, 3), (16, 3, 4), (32, 4, 3)):
        region = place_signed_product_records(rows, parent_width, child_width, 2048)
        assert region is not None
        parents = [region.parent(p) for p in range(rows)]
        children = [region.child(p, hi, lo) for p in range(rows) for hi in (0, 1) for lo in (0, 1)]
        assert len({b - a for a, b in zip(parents, parents[1:])}) > 1
        parent_words = {p + j for p in parents for j in range(parent_width)}
        child_words = {p + j for p in children for j in range(child_width)}
        assert len(parent_words) == rows * parent_width
        assert len(child_words) == 4 * rows * child_width
        assert {w // 8 for w in parent_words}.isdisjoint(w // 8 for w in child_words)
        assert min(*parents, *children) >= 0
        assert max(*parents, *children) + 8 <= region.extent
