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
    table["offers"] = {"CHAIN": {"requires": [], "sites": [], "contract": "graded"}}
    graded = sf.solve(table, top=1, contract="graded")[0]
    frame = sf.solve(table, top=1, contract="frame-preserving")[0]
    assert "CHAIN" in graded["globals"] and graded["predicted_objective"] == 8
    assert "CHAIN" not in frame["globals"] and frame["predicted_objective"] == 10


def test_unknown_contract_is_an_error():
    probes = {"base": {"arith:0:0": 600}, **{g: {"arith:0:0": 600} for g in sf.GLOBALS}}
    table = sf.table_from_probes(probes)
    with pytest.raises(ValueError):
        sf.solve(table, top=1, contract="frame-preserved")


def test_cert_rows_do_not_bind_the_model():
    base = {"arith:0:0": 600, "cert:0:0": 6000}  # cert alone would say 100 cycles
    probes = {"base": base, **{g: base for g in sf.GLOBALS}}
    best = sf.solve(sf.table_from_probes(probes), top=1)[0]
    assert best["predicted_objective"] == 10 and best["cert_estimate"] == 100


def test_count_offer_pays_fixed_once_and_slope_per_group(tmp_path):
    # Base: 600 lanes (10 cycles). Count offer: fixed +120 lanes, then -60 lanes per group
    # (built at N = 8: +120 - 480 = -360; N = 32: +120 - 1920 = -1800).
    import json

    def ssa(lanes):
        # lanes / 8 independent VALU ops (shiftable "^": pooled row only).
        return {"ssa_ops": [{"id": i, "engine": "valu", "opcode": "^", "dep_ids": []} for i in range(lanes // 8)]}

    base = sf.graph_rows(ssa(6000))  # 100 cycles
    probes = {"base": base, **{g: base for g in sf.GLOBALS}}
    table = sf.table_from_probes(probes)
    paths = {}
    for n, lanes in ((8, 6000 + 120 - 8 * 60), (32, 6000 + 120 - 32 * 60)):
        p = tmp_path / f"r{n}.json"
        p.write_text(json.dumps(ssa(lanes)))
        paths[n] = str(p)
    fit = sf.add_count_offer(table, "RCHAIN", paths)
    assert fit["linearity_deviation"] == 0
    assert sf.predict_count(table, "RCHAIN", 0) == {}
    assert sf.predict_count(table, "RCHAIN", 1)["arith:0:0"] == 120 - 60
    best = sf.solve(table, top=1, contract="frame-preserving")[0]
    assert best["count_offers"]["RCHAIN"] == 32
    assert best["predicted_objective"] == -(-(6000 + 120 - 32 * 60) // 60)  # 70
