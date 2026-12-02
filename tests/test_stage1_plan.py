"""solver.stage1_plan: the pinned 891 and 894 plans are the 902 base plus Stage 1 literals,
and the round trip literals -> plan reproduces their build keys exactly (so a plan written
from literals replays the pinned builds)."""

import json
from pathlib import Path

import pytest

from solver import stage1_plan as sp

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "docs/studies/stage1-portable-address-902-plan.json"
PINNED = {
    "891": ROOT / "docs/studies/stage1-graded-891-plan.json",
    "894": ROOT / "docs/studies/stage1-graded-address-894-plan.json",
}


def load(path):
    return json.loads(path.read_text())


@pytest.mark.parametrize("name", sorted(PINNED))
def test_pinned_plan_round_trips_through_literals(name):
    base, plan = load(BASE), load(PINNED[name])
    lits = sp.literals_from_plan(plan, base)
    rebuilt = sp.plan_from_literals(base, lits)
    assert sp.build_keys({**rebuilt, "literals": None}) == sp.build_keys({**plan, "literals": None})
    assert rebuilt["literals"] == lits


def test_pinned_literals_are_the_recorded_recipes():
    base = load(BASE)
    l891 = sp.literals_from_plan(load(PINNED["891"]), base)
    assert [g for g, on in l891["globals"].items() if on] == ["HR", "PI", "FOLD", "CP", "VC", "CF"]
    assert len(l891["sites"]) == 16 and l891["execution_contract"] == "graded"
    l894 = sp.literals_from_plan(load(PINNED["894"]), base)
    assert [g for g, on in l894["globals"].items() if on] == ["HR", "CP"]
    assert l894["sites"] == []


def test_site_order_is_kept():
    base = load(BASE)
    sites = [[15, 31, 2], [4, 0, 2], [15, 2, 2]]
    plan = sp.plan_from_literals(base, {"globals": {"CF": True}, "sites": sites})
    assert plan["packet_strided_selects"] == sites
    assert sp.literals_from_plan(plan, base)["sites"] == sites


def test_inexpressible_plans_are_rejected():
    base = load(BASE)
    with pytest.raises(ValueError, match="not literals"):
        sp.literals_from_plan({**base, "transform": base["transform"] + ["pack-xor"]}, base)
    out_of_order = {**base, "transform": base["transform"] + ["header-read", "vector-constants"]}
    with pytest.raises(ValueError, match="APPEND_ORDER"):
        sp.literals_from_plan(out_of_order, base)
    with pytest.raises(ValueError, match="differs"):
        sp.literals_from_plan({**base, "raw_root_groups": 31}, base)
    with pytest.raises(ValueError, match="child-first"):
        sp.plan_from_literals(base, {"sites": [[15, 31, 2]]})
    with pytest.raises(ValueError, match="unknown offer"):
        sp.plan_from_literals(base, {"offers": ["CHAIN"]})


def test_execution_contract_is_validated():
    base = load(BASE)
    with pytest.raises(ValueError, match="unknown execution_contract"):
        sp.plan_from_literals(base, {"execution_contract": "frame-preserving"})
    plan = sp.plan_from_literals(base, {"execution_contract": "per-yield"})
    assert plan["build_options"]["execution_contract"] == "per-yield"


@pytest.mark.parametrize("disabled", [[3, 19], list(range(32))])
def test_bank_mask_replaces_the_prefix_and_round_trips(disabled):
    base = load(BASE)
    plan = sp.plan_from_literals(base, {"banks_off": disabled, "memory_contract": "graded"})
    expected = [[7, g] for g in range(32) if g not in disabled]
    for options in (plan, plan["build_options"]):
        assert options["packet_grandchild_bank_sites"] == expected
        assert options["packet_grandchild_bank_limit"] is None
        assert options["memory_contract"] == "graded"
    assert sp.literals_from_plan(plan, base) == plan["literals"]
    assert base["packet_grandchild_bank_limit"] == 32


def test_bank_mask_refuses_a_partial_baseline_or_missing_round():
    base = load(BASE)
    for patch, message in (
        ({"packet_grandchild_bank_limit": 31}, "all 32 round-7"),
        ({"groups": 31}, "32 groups"),
        ({"rounds": 7, "build_options": base["build_options"] | {"rounds": 7}}, "round 7"),
        ({"packet_child_shared_bank_sites": [[6, 19]]}, "shared child"),
    ):
        with pytest.raises(ValueError, match=message):
            sp.plan_from_literals(base | patch, {"banks_off": [19]})


def test_record_masks_preserve_the_calibrated_placement():
    base = load(BASE)
    base["shallow_packet_groups"] = base["build_options"]["shallow_packet_groups"] = []
    d3 = {"depth": 3, "offset": 256, "fields": [2, 0, 1], "lease_values": True}
    d5 = {"depth": 5, "offset": 320, "fields": [0, 1, 2], "lease_values": True}
    lits = {
        "banks_off": list(range(32)),
        "records": [[5, 31], [3, 7], [3, 1]],
        "record_templates": {"record:d3": d3, "record:d5": d5 | {"replace_family_rounds": [5, 6, 7]}},
    }
    plan = sp.plan_from_literals(base, lits)
    assert (
        plan["packet_records"]
        == plan["build_options"]["packet_records"]
        == [
            d3 | {"users": [1, 7]},
            d5 | {"users": [31]},
        ]
    )
    assert plan["packet_family_exclude"] == [31]
    assert plan["literals"]["replaced_family_sites"] == [[5, 31], [6, 31], [7, 31]]
    assert sp.literals_from_plan(plan, base) == plan["literals"]
    assert "users" not in d3
    with pytest.raises(ValueError, match=r"record:d5 needs a calibrated"):
        sp.plan_from_literals(base, lits | {"record_templates": {"record:d3": d3}})
    coupled = {"record:d3": d3 | {"anchor": {"field": 3, "target_depth": 5}}, "record:d5": d5}
    with pytest.raises(ValueError, match="independent packet record"):
        sp.plan_from_literals(base, lits | {"record_templates": coupled})
    with pytest.raises(ValueError, match="needs calibrated replace_family_rounds"):
        sp.plan_from_literals(base, lits | {"record_templates": {"record:d3": d3, "record:d5": d5}})
    for invalid, message in (({"fields": [0, 0, 0]}, "fields must cover"), ({"stride": 2}, "stride must be")):
        with pytest.raises(ValueError, match=message):
            sp.plan_from_literals(
                base, lits | {"record_templates": lits["record_templates"] | {"record:d3": d3 | invalid}}
            )
    with pytest.raises(ValueError, match=r"family rounds \[5, 6, 7\]"):
        sp.plan_from_literals(
            base,
            lits | {"record_templates": {"record:d3": d3, "record:d5": d5 | {"replace_family_rounds": [5, 6]}}},
        )
