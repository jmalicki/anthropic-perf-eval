"""Check finite-width pruning for the native hash suffix."""

from scripts.research.hash_suffix_certificate import (
    affine_xor_mask,
    certify,
    coefficient_lifts,
    polynomial_obstruction,
    unfold,
)


def test_complete_suffix_certificate():
    report = certify()
    assert report["last_input_for_coverage"] == 2746
    assert set(range(33)) - report["excluded_shift_witnesses"].keys() == {16}
    assert report["polynomial_obstruction"] == (14, 2, 1024)
    assert report["coefficient_lifts"]["parallel_xor"][-2:] == [16, 0]
    assert all(counts[-1] == 0 for counts in report["coefficient_lifts"].values())
    assert report["masked_affine_deltas"] == [1536, 512]
    assert report["strided_high_slice"]["coefficient_lifts"] == [2, 4, 4, 4, 4, 0]
    assert report["strided_high_slice"]["last_stride_index_for_coverage"] == 1209
    assert set(report["z3"].values()) == {"unsat"}


def test_pruning_preserves_constructive_fits():
    width = 6
    values = [(29 * x + 9) ^ 3 for x in range(1 << width)]
    assert coefficient_lifts(values, width, 2, affine_xor_mask)[-1] > 0
    polynomial = [3 * x**9 - x**4 + 8 for x in range(32)]
    assert polynomial_obstruction(polynomial, 11) is None


def test_xor_fold_inverse_including_overshift():
    for shift in range(1, 33):
        for word in (0, 1, 0xC761C23C, 0xFFFFFFFF):
            assert unfold(word ^ (word >> shift), shift, 32) == word
