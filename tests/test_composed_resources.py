import multiprocessing

import pytest

from solver.count_bounds.composed_resources import Alternative, cover_problem, derive_credit, verify_credit
from solver.count_bounds.providers import Setup, Work, validate_cover


def problem():
    atoms = {"a": Work(alu=8), "b": Work(alu=8)}
    choices = (
        Alternative("first", "child", ("a",), Work(alu=2), ("common",)),
        Alternative("second", "address", ("b",), Work(alu=2), ("common",)),
        Alternative("rival", "constant", ("a",), Work(alu=4), conflicts=("second",)),
    )
    return atoms, choices, (Setup("common", Work(alu=3)),)


def test_certificate_counts_setup_once_and_overlapping_owners_once():
    atoms, choices, setups = problem()
    with multiprocessing.get_context("spawn").Pool(1) as pool:
        certificate = pool.apply(derive_credit, (atoms, choices, setups))
    result = verify_credit(atoms, choices, setups, certificate, horizon=0)
    assert result["credit_upper"] == 9
    assert result["uncovered_at_horizon"] == 7

    cover = cover_problem(atoms, choices, setups)
    validate_cover(cover, ("replace:first", "replace:second"))
    with pytest.raises(ValueError, match="multiple selected definitions"):
        validate_cover(cover, ("replace:first", "replace:second", "replace:rival"))
    with pytest.raises(ValueError, match="multiple selected definitions"):
        validate_cover(cover, ("replace:rival", "replace:second"))


def test_credit_rejects_setup_overpayment_and_mismatched_grammar():
    atoms, choices, setups = problem()
    with multiprocessing.get_context("spawn").Pool(1) as pool:
        certificate = pool.apply(derive_credit, (atoms, choices, setups))
    with pytest.raises(ValueError, match="allowance exceeds"):
        verify_credit(atoms, choices, setups, certificate | {"allowances": [["first", "common", 4]]},
                      horizon=1)
    with pytest.raises(ValueError, match="different resource grammar"):
        verify_credit(atoms | {"new": Work(load=1)}, choices, setups, certificate, horizon=1)
