"""greedy_neighbourhood: lost plan-keyed sites make a row INVALID, never a result."""

from scripts.research import greedy_neighbourhood as gn


def row(**sites):
    return {"proved": True, "passed": True, "cycles": 891, "lanes": 1, "transform_sites": dict(sites)}


def test_lost_address_forms_mark_the_variant_invalid():
    control = {"plan": row(**{"address-forms": 30, "pure-cse": 34})}
    variant = {"plan": row(**{"address-forms": 0, "pure-cse": 34})}
    gn.mark_invalid(control, variant)
    assert "address-forms 30 -> 0" in variant["plan"]["invalid"]
    assert not gn.valid(variant["plan"])


def test_allowed_changes_and_untracked_keys_stay_valid():
    control = {"plan": row(**{"address-forms": 30, "pack-xor": 96, "pure-cse": 34})}
    variant = {"plan": row(**{"address-forms": 30, "pack-xor": 88, "pure-cse": 30})}
    gn.mark_invalid(control, variant, {"pure-cse"})
    assert gn.valid(variant["plan"])  # pack-xor is not plan-keyed; pure-cse explicitly allowed


def test_partial_address_site_match_raises():
    import pytest

    gn.check_site_count(32, "aa" + "b" * 30)
    gn.check_site_count(0, "a" * 32)  # nothing requested
    gn.check_site_count(31, "aa" + "b" * 30, expected_sites=31)  # explicit allow-partial
    for matched in (0, 31):
        with pytest.raises(ValueError, match="matched"):
            gn.check_site_count(matched, "aa" + "b" * 30)
