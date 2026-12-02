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
