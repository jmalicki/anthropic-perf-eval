"""Exercise native address rematching, bank lowering and full-frame replay."""

import json

import pytest

from scripts.research import graded_root_prefixes as study
from solver.emission_plan import expand_plan


@pytest.fixture(scope="module")
def archived(tmp_path_factory):
    seed = json.loads(study.SEED.read_text())
    access = expand_plan(seed, 16, study.GROUPS, study.HEIGHT)
    options = seed["build_options"]
    forms, _ = study.archived_address_choices(access, options, tmp_path_factory.mktemp("archived"))
    return access, options, forms


@pytest.mark.parametrize(
    ("rounds", "refusal"),
    [
        (7, "requires a complete depth-5 to 7 band"),
        (9, "packet_address_reuse_prefix needs"),
    ],
)
def test_native_prefix_refuses_ineligible_incumbent_options(archived, rounds, refusal, tmp_path):
    rows, options, _ = archived
    errors = study.refusal_checks(rows[:rounds], options, rounds, tmp_path)
    assert refusal in errors["resized-incumbent"]
    assert "three-bit packet-to-tree address carry" in errors["flow-bias-without-r8-carry"]
    assert "not the destination" in errors["stale-address-form-vregs"]


def test_seven_round_prefix_rematches_r3_but_has_no_r7_bank(archived, tmp_path):
    rows, seed, forms = archived
    rows = rows[:7]
    label = "two-level-bank-request"
    options, address_check, missing = study.rematch_variant(
        rows, study.variants(seed, 7)[label], label, tmp_path, forms
    )
    assert missing == []
    assert set(options["address_forms"]).isdisjoint(map(int, seed["address_forms"]))
    result = study.measure(rows, options, 7, label, tmp_path, address_check)
    assert result["address_forms_checked"] == 32
    assert result["transform_sites"]["address-forms"] == 30
    assert result["transform_sites"][study.BANK] == 0
    assert result["r7_bank_groups"] == []


def test_nine_round_bank_issues_real_stores_and_preserves_both_frames(archived, tmp_path):
    rows, seed, forms = archived
    rows = rows[:9]
    variants = study.variants(seed, 9)
    options, address_check, missing = study.rematch_variant(rows, variants["bank-16"], "bank-16", tmp_path, forms)
    assert address_check is None and missing == [(3, group) for group in range(32)]
    bank = study.measure(rows, options, 9, "bank-16", tmp_path)
    scratch = study.measure(rows, variants["three-level-scratch"], 9, "three-level-scratch", tmp_path)
    assert bank["r7_bank_groups"] == list(range(16))
    assert scratch["r7_bank_groups"] == []
    assert bank["slots"]["store"] - scratch["slots"]["store"] == 32 * 16
    assert {(s["header"], s["values_checked"], s["protected_words"]) for s in bank["samples"]} == {
        (7, 256, 2054),
        (8, 256, 4662),
    }
