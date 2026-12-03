"""CP-SAT cases for scripts/research/stage1_features.py, run in a child pytest by
tests/test_stage1_features.py (OR-Tools and scheduler_rs cannot share a process)."""

import pytest

from scripts.research import stage1_features as sf


def test_solve_finds_a_pair_that_only_pays_together():
    base = {"arith:0:0": 600}  # bound 10
    probes = {
        "base": base,
        "HR": {"arith:0:0": 600},
        "PI": {"arith:0:0": 660},
        "FOLD": base,
        "CP": base,
        "VC": base,
        "CF": base,
        "HR+PI": {"arith:0:0": 540},
    }
    table = sf.table_from_probes(probes)
    best = sf.solve(table, top=1)[0]
    assert best["predicted_objective"] == 9 and {"HR", "PI"} <= set(best["globals"])


def test_graded_only_offer_is_excluded_on_frame_preserving():
    base = {"arith:0:0": 600}
    probes = {"base": base, **{g: base for g in sf.GLOBALS}}
    table = sf.table_from_probes(probes)
    table["coef"]["CHAIN"] = {"arith:0:0": -120}
    table["offers"] = {"CHAIN": {"requires": [], "sites": [], "memory_contract": "graded"}}
    graded = sf.solve(table, top=1, memory_contract="graded")[0]
    frame = sf.solve(table, top=1, memory_contract="frame-preserving")[0]
    assert "CHAIN" in graded["globals"] and graded["predicted_objective"] == 8
    assert graded["memory_contract"] == "graded" and graded["execution_contract"] == "graded"
    assert "CHAIN" not in frame["globals"] and frame["predicted_objective"] == 10


def test_unknown_memory_contract_is_an_error():
    probes = {"base": {"arith:0:0": 600}, **{g: {"arith:0:0": 600} for g in sf.GLOBALS}}
    table = sf.table_from_probes(probes)
    with pytest.raises(ValueError):
        sf.solve(table, top=1, memory_contract="frame-preserved")


def test_cert_rows_do_not_bind_the_model():
    base = {"arith:0:0": 600, "cert:0:0": 6000}  # cert alone would say 100 cycles
    probes = {"base": base, **{g: base for g in sf.GLOBALS}}
    best = sf.solve(sf.table_from_probes(probes), top=1)[0]
    assert best["predicted_objective"] == 10 and best["cert_estimate"] == 100


def test_allowed_sites_limit_the_model():
    base = {"arith:0:0": 600}
    probes = {"base": base, **{g: base for g in sf.GLOBALS}, "site:15": {"arith:0:0": 540}}
    table = sf.table_from_probes(probes)
    assert len(sf.solve(table, top=1)[0]["sites"]) == 32
    table["allowed_sites"] = [[15, 0], [15, 1]]
    assert sf.solve(table, top=1)[0]["sites"] == [(15, 0), (15, 1)]
