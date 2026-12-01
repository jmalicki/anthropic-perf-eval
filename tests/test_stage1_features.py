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
    assert rows["valu:1:2"] == 1          # multiply_add: head 1, tail 2; the shiftable ^ is not in it
    assert rows["arith:0:0"] == 8 + 8 + 1  # pooled lanes count both vector ops and the ALU op
    assert not any(k.startswith("flow") for k in rows)  # the choice op is in no row


def test_solve_finds_a_pair_that_only_pays_together():
    base = {"arith:0:0": 600}  # bound 10
    probes = {"base": base, "HR": {"arith:0:0": 600}, "PI": {"arith:0:0": 660},
              "FOLD": base, "CP": base, "VC": base, "CF": base,
              "HR+PI": {"arith:0:0": 540}}
    table = sf.table_from_probes(probes)
    best = sf.solve(table, top=1)[0]
    assert best["bound"] == 9 and {"HR", "PI"} <= set(best["globals"])
