"""Lane compaction (--cpsat-lane-compaction) removes only rows the LANE-compact proof covers.

Two exports of one build, sorted lanes, without and with compaction. The test checks on the
real model what verification/lane_model.py (LANE-compact-implied) assumes:

* the variables, objective, hints and search strategies are identical;
* the compact model's rows are the sorted model's rows minus some (multiset, by content);
* every removed row is linear and one-sided and resolves to the compact model through a chain
  of witnesses: for some op of which it holds exactly one lane, the same row on the end lane
  the rule picks (lane 0 if it grows with the lane, lane 7 otherwise; same enforcement and
  other terms) exists, and is either kept or itself removed and resolved the same way. A row
  that mentions lanes of two ops can be a witness for one and removed through the other
  (lane_compaction.rs, module doc: the chains strictly decrease the number of non-end lanes);
* every lane order row is still present, unconditional;
* every remaining row that mentions lanes has a proved shape (tests/test_cpsat_lane_model.py
  LaneRows, with the uniform rows now present on one lane only).
"""

import collections
import os
import re
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

from test_cpsat_lane_model import LANE_VAR, LANES, _export  # noqa: E402

INF = 2**63 - 1
NINF = -(2**63)


def _row(c, model):
    """Content key of a constraint. Rows that reference intervals by index (cumulative,
    no_overlap) are keyed by the referenced intervals' content: deleting rows before an
    interval renumbers it, so the raw indices differ between the two models."""
    kind = c.WhichOneof("constraint")
    body = getattr(c, kind) if kind else None
    if kind in ("cumulative", "no_overlap"):
        body = type(body)()
        body.CopyFrom(getattr(c, kind))
        resolved = tuple(str(model.constraints[i]) for i in body.intervals)
        del body.intervals[:]
        return (kind, tuple(sorted(c.enforcement_literal)), str(body), resolved)
    return (kind, tuple(sorted(c.enforcement_literal)), str(body) if kind else "", ())


def _lanes(model):
    lane = {}
    for i, v in enumerate(model.variables):
        m = LANE_VAR.match(v.name or "")
        if m:
            lane[i] = (int(m.group(1)), int(m.group(2)))
    index = {(op, k): i for i, (op, k) in lane.items()}
    return lane, index


def _check(plain, compact):
    assert [str(v) for v in plain.variables] == [str(v) for v in compact.variables]
    assert str(plain.objective) == str(compact.objective)
    assert str(plain.solution_hint) == str(compact.solution_hint)
    assert [str(s) for s in plain.search_strategy] == [str(s) for s in compact.search_strategy]

    before = collections.Counter(_row(c, plain) for c in plain.constraints if c.WhichOneof("constraint") != "interval")
    after = collections.Counter(
        _row(c, compact) for c in compact.constraints if c.WhichOneof("constraint") != "interval"
    )
    assert not (after - before), "the compact model has rows the sorted model lacks"
    # Interval rows are kept one for one (their indices are remapped, their content is not).
    assert [str(c) for c in plain.constraints if c.WhichOneof("constraint") == "interval"] == [
        str(c) for c in compact.constraints if c.WhichOneof("constraint") == "interval"
    ]
    removed_keys = before - after
    assert removed_keys, "lane compaction removed nothing: the test checks nothing"

    lane, index = _lanes(plain)

    def key(enforcement, terms, dom):
        return (tuple(sorted(enforcement)), tuple(terms), tuple(dom))

    kept = collections.Counter(
        key(c.enforcement_literal, zip(c.linear.vars, c.linear.coeffs), c.linear.domain)
        for c in compact.constraints
        if c.WhichOneof("constraint") == "linear"
    )
    in_plain = collections.Counter(
        key(c.enforcement_literal, zip(c.linear.vars, c.linear.coeffs), c.linear.domain)
        for c in plain.constraints
        if c.WhichOneof("constraint") == "linear"
    )
    removed = [
        c for c in plain.constraints if c.WhichOneof("constraint") == "linear" and removed_keys[_row(c, plain)] > 0
    ]

    def witnesses(k):
        """The end-lane witnesses of row key k, one per op of which it holds exactly one non-end lane."""
        enforcement, terms, dom = k
        lower = len(dom) == 2 and dom[1] == INF and dom[0] != NINF
        upper = len(dom) == 2 and dom[0] == NINF and dom[1] != INF
        if not (lower or upper):
            return None
        by_op = collections.defaultdict(list)
        for pos, (v, coeff) in enumerate(terms):
            if v in lane:
                by_op[lane[v][0]].append((pos, lane[v][1], coeff))
        out = []
        for op, hits in by_op.items():
            if len(hits) != 1:
                continue
            pos, lane_i, coeff = hits[0]
            end = 0 if (lower and coeff > 0) or (upper and coeff < 0) else LANES - 1
            if lane_i != end:
                w_terms = list(terms)
                w_terms[pos] = (index[(op, end)], coeff)
                out.append((enforcement, tuple(w_terms), dom))
        return out

    resolved = {}

    def resolves(k):
        """k is kept, or has a witness (present in the sorted model) that resolves."""
        if kept[k] > 0:
            return True
        if k not in resolved:
            resolved[k] = False  # the witness count strictly decreases, so no cycle; guard anyway
            ws = witnesses(k) or []
            resolved[k] = any(in_plain[w] > 0 and resolves(w) for w in ws)
        return resolved[k]

    problems = []
    for c in removed:
        k = key(c.enforcement_literal, zip(c.linear.vars, c.linear.coeffs), c.linear.domain)
        if witnesses(k) is None:
            problems.append(f"{c.name}: not one-sided")
        elif not resolves(k):
            problems.append(f"{c.name}: no witness chain to the compact model")
    assert not problems, problems[:20]

    order = [c for c in compact.constraints if re.match(r"lane_order_\d+_\d+$", c.name)]
    ops = {op for op, _ in lane.values()}
    assert len(order) == (LANES - 1) * len(ops)
    assert all(not c.enforcement_literal for c in order)

    # The build's own guard (the same Rust predicate) selects exactly the rows this test
    # just verified independently.
    import scheduler_rs

    chains = [[index[(op, k)] for k in range(LANES)] for op in sorted(ops)]
    guard = scheduler_rs.lane_compaction_removable_rows(plain.SerializeToString(), chains)
    assert sorted(_row(plain.constraints[i], plain) for i in guard) == sorted(_row(c, plain) for c in removed)
    return len(removed)


@pytest.mark.deep
@pytest.mark.timeout(900)
@pytest.mark.parametrize(
    "cfg",
    [
        ["--rounds", "3"],
        ["--rounds", "5"],
        ["--rounds", "3", "--select-choice", "fma"],
        ["--rounds", "3", "--enable-eliminate-vbroadcast"],
        ["--rounds", "3", "--cpsat-lane-model", "sorted-pinned"],
    ],
    ids=["3r", "5r", "3r-fma", "3r-vb-elim", "3r-sorted-pinned"],
)
def test_lane_compaction_removes_only_witnessed_rows(tmp_path, cfg):
    lane_model = [] if "--cpsat-lane-model" in cfg else ["--cpsat-lane-model", "sorted"]
    plain = _export(tmp_path, "plain", [*cfg, *lane_model])
    compact = _export(tmp_path, "compact", [*cfg, *lane_model, "--cpsat-lane-compaction"])
    assert _check(plain, compact) > 0


def test_lane_compaction_requires_sorted_lanes():
    import json

    import scheduler_rs

    with pytest.raises(Exception, match="lane_compaction requires"):
        scheduler_rs.resolve_cpsat_tuning(json.dumps({"lane_compaction": True}))
