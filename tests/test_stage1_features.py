"""stage1_features: valid rows on a tiny graph, and the literal model's pair effect."""

from scripts.research import stage1_features as sf


def chain_ssa():
    # load -> valu(multiply_add) -> valu(^) -> store ; plus a free ALU op.
    ops = [
        {"id": 0, "engine": "load", "opcode": "vload", "dep_ids": []},
        {"id": 1, "engine": "valu", "opcode": "multiply_add", "dep_ids": [0]},
        {"id": 2, "engine": "valu", "opcode": "^", "dep_ids": [1]},
        {"id": 3, "engine": "store", "opcode": "vstore", "dep_ids": [2]},
        {"id": 4, "engine": "alu", "opcode": "+", "dep_ids": []},
        {"id": 5, "engine": "flow", "opcode": "select_choice", "dep_ids": [0]},
    ]
    return {"ssa_ops": ops}


def test_rows_are_valid_on_a_chain():
    rows = sf.graph_rows(chain_ssa(), depth=4)
    # The chain needs 4 cycles; no row may claim more.
    assert sf.row_bound(rows)[0] == 4
    assert rows["valu:1:2"] == 1  # multiply_add: head 1, tail 2; the shiftable ^ is not in it
    assert rows["arith:0:0"] == 8 + 8 + 1  # pooled lanes count both vector ops and the ALU op
    assert not any(k.startswith("flow") for k in rows)  # the choice op is in no capacity row
    assert rows["sel:0:0"] == 1 and "sel:2:0" not in rows  # ...only in the select counts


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
    assert best["objective"] == 9 and {"HR", "PI"} <= set(best["globals"])


def test_joint_bound_splits_selects_between_flow_and_valu():
    # 10 fixed FLOW ops, 4 selects, 600 pooled lanes. All on FLOW: 14 cycles; all four in
    # the VALU form: ceil(632 / 60) = 11; three: max(11, ceil(624 / 60)) = 11.
    rows = {"flow:0:0": 10, "arith:0:0": 600, "sel:0:0": 4}
    assert sf.joint_bound(rows)[0] == 11
    assert sf.row_bound(rows)[0] == 10  # the rows without selects are weaker


def test_joint_bound_counts_only_the_selects_a_window_must_hold():
    # Two selects, one in window (1, 0). Moving one select to VALU need not touch that window.
    rows = {"flow:0:0": 0, "flow:1:0": 5, "arith:0:0": 0, "sel:0:0": 2, "sel:1:0": 1}
    assert sf.joint_bound(rows)[0] == 1 + 5 + 0  # x = 1: the windowed select may be the VALU one


def test_graded_only_offer_is_excluded_on_frame_preserving():
    base = {"arith:0:0": 600}
    probes = {"base": base, **{g: base for g in sf.GLOBALS}}
    table = sf.table_from_probes(probes)
    table["coef"]["CHAIN"] = {"arith:0:0": -120}
    table["offers"] = {"CHAIN": {"requires": [], "sites": [], "contract": "graded"}}
    graded = sf.solve(table, top=1, contract="graded")[0]
    frame = sf.solve(table, top=1, contract="frame-preserving")[0]
    assert "CHAIN" in graded["globals"] and graded["objective"] == 8
    assert "CHAIN" not in frame["globals"] and frame["objective"] == 10
