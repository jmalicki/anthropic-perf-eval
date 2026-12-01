"""NW-A child-select fragment: the hand-written overlap form and the census helpers."""
import pytest

from scripts.research import child_select_fragment as cs


def test_rewrite_program_uses_the_overlap_resources():
    frag = cs.rewrite_fragment()
    engines = [op["engine"] for op in frag["ops"]]
    # 8 overlapping record loads, 8 root XORs, 2 half-used vselects, 8 child XORs
    assert engines.count("load") == 8 and engines.count("flow") == 2 and engines.count("alu") == 16
    late = [k for k in frag["reads_late"] if k]
    assert sum("B" in k for k in late) == 2 and sum(k == {"T"} for k in late) == 8


def test_rewrite_program_in_program_order_matches_the_semantics():
    frag = cs.rewrite_fragment()
    order = list(range(len(frag["ops"])))  # one op per bundle: always legal
    assert "semantic oracle" in cs.check_rewrite(frag, order, 48)


def test_root_is_read_before_the_next_load_overwrites_it():
    frag = cs.rewrite_fragment()
    ops, edges = frag["ops"], set(frag["edges"])
    loads = [i for i, o in enumerate(ops) if o["engine"] == "load"]
    roots = [i for i, o in enumerate(ops) if o["engine"] == "alu" and o["slot"][1] < 80]
    # every root XOR has a zero-lag WAR edge to the load that overwrites its root word
    war = {(i, j) for i, j, lag in edges if lag == 0 and i in roots and j in loads}
    assert len(war) == 6  # two streams x three later loads


@pytest.mark.deep
def test_rewrite_program_retimed_by_cp_sat():
    frag = cs.rewrite_fragment()
    for caps in (cs.FULL, cs.HALF):
        solved, code = cs.measure(frag, caps, seconds=5)
        assert solved["status"] == "OPTIMAL"
        cs.check_rewrite(frag, solved["times"], 32)
    solved, _ = cs.measure(frag, cs.FULL, seconds=5, late=8)
    # T at 8, B at 9: select at 9 and 10 (one flow slot), last child XOR at 11
    assert solved["upper_bound"] == 12
