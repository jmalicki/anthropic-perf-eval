"""The full-bias address choice preserves every two-bit packet coordinate."""

from itertools import product

import pytest
import z3

from kernel_build_args import args_to_build_kwargs


def test_two_bit_packet_bias_reassociation_mod_u32():
    scaled_parent, base, stride = z3.BitVecs("scaled_parent base stride", 32)
    for high, low in product((0, 1), repeat=2):
        native = scaled_parent + (base - 2 * stride if high else base) - stride * low
        biases = (base, base - stride, base - 2 * stride, base - 3 * stride)
        full = scaled_parent + biases[2 * high + low]
        proof = z3.Solver()
        proof.add(z3.simplify(native != full))
        assert proof.check() == z3.unsat


def test_full_bias_pairs_normalize_and_reject_duplicates():
    options = args_to_build_kwargs(packet_address_full_bias_sites=[[5, 19], [5, 2]])
    assert options["packet_address_full_bias_sites"] == [(5, 2), (5, 19)]
    with pytest.raises(ValueError, match="distinct"):
        args_to_build_kwargs(packet_address_full_bias_sites=[[5, 2], (5, 2)])
