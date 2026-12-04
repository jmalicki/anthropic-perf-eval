"""Check exact zero-drop projection and both optional literal polarities."""

import gzip
import itertools
import json
import runpy
from collections import Counter
from pathlib import Path

from ortools.sat import cp_model_pb2

ROOT = Path(__file__).resolve().parents[1]
STUDY = runpy.run_path(str(ROOT / "docs/research/native-overload-drops/study.py"))


def test_source_witness_selected_intervals_and_structure():
    raw = gzip.decompress((ROOT / "docs/research/native-proof-strength/native-control.pb.gz").read_bytes())
    p = cp_model_pb2.CpModelProto.FromString(raw)
    source = cp_model_pb2.CpModelProto.FromString(raw)
    archive = json.loads(gzip.decompress((ROOT / "docs/research/native-overload-drops/witness.json.gz").read_bytes()))
    vals = next(w["assignment"] for w in archive["witnesses"] if w["label"] == "advance-542")[: len(p.variables)]
    selected = STUDY["select_overloads"](p, vals)
    assert Counter(x["resource"] for x in selected) == {"cumul_alu": 14, "cumul_valu": 6}
    drops = STUDY["transform"](p, vals, selected)
    assert len(drops) == 20
    implications = {
        tuple(c.bool_or.literals)
        for c in p.constraints[len(source.constraints) :]
        if c.HasField("bool_or") and c.name == "drop_requires_original_presence"
    }
    for a, b in zip(source.constraints, p.constraints, strict=False):
        if a.name not in STUDY["RESOURCES"]:
            assert a == b
        else:
            assert a.cumulative.capacity == b.cumulative.capacity
            assert list(a.cumulative.demands) == list(b.cumulative.demands)
            positions = {r["position"] for r in selected if r["resource"] == a.name}
            for i, (old, new) in enumerate(zip(a.cumulative.intervals, b.cumulative.intervals, strict=True)):
                assert (old != new) == (i in positions)
                if i in positions:
                    original, clone = source.constraints[old], p.constraints[new]
                    assert original.interval == clone.interval
                    assert list(clone.enforcement_literal[:-1]) == list(original.enforcement_literal)
                    drop = ~clone.enforcement_literal[-1]
                    assert drop in drops
                    assert all((~drop, literal) in implications for literal in original.enforcement_literal)
    assert p.solution_hint.values[-20:] == [1] * 20


def test_optional_presence_polarities_exhaustively():
    # The clone is present exactly when the original is present and drop is zero;
    # drop implies every original guard, including a negated literal.
    for original_guard_positive, guard_value, drop in itertools.product((False, True), repeat=3):
        lit = 0 if original_guard_positive else ~0
        values = [int(guard_value), int(drop)]
        original_present = STUDY["active"]([lit], values)
        clone_present = STUDY["active"]([lit, ~1], values)
        implication = STUDY["active"]([~1], values) or original_present
        assert clone_present == (original_present and not drop)
        assert implication == (not drop or original_present)
        if not drop:
            assert clone_present == original_present and implication


def test_served_encoding_exact_for_both_presence_polarities():
    raw = gzip.decompress((ROOT / "docs/research/native-proof-strength/native-control.pb.gz").read_bytes())
    archive = json.loads(gzip.decompress((ROOT / "docs/research/native-overload-drops/witness.json.gz").read_bytes()))
    values = next(w["assignment"] for w in archive["witnesses"] if w["label"] == "advance-542")
    for negative in (False, True):
        model = cp_model_pb2.CpModelProto.FromString(raw)
        vals = values[: len(model.variables)]
        selected = STUDY["select_overloads"](model, vals)
        item = next(x for x in selected if model.constraints[x["interval"]].enforcement_literal)
        original = model.constraints[item["interval"]]
        base = original.enforcement_literal[0]
        if negative:
            original.enforcement_literal[0] = ~base
            vals[base] = 0
        drop = STUDY["transform"](model, vals, [item], served=True)[0]
        clone = next(c for c in model.constraints if c.name == f"capacity_clone_{item['resource']}_{item['position']}")
        assert len(clone.enforcement_literal) == 1
        served = clone.enforcement_literal[0]
        row = next(c.linear for c in model.constraints if c.name == "served_plus_drop_equals_presence")
        assert model.solution_hint.values[drop] == 1 and model.solution_hint.values[served] == 0
        for present_base, drop_value, served_value in itertools.product((0, 1), repeat=3):
            assignment = {base: present_base, drop: drop_value, served: served_value}
            total = sum(assignment[i] * k for i, k in zip(row.vars, row.coeffs, strict=True))
            original_present = 1 - present_base if negative else present_base
            assert (row.domain[0] <= total <= row.domain[-1]) == (served_value + drop_value == original_present)
            if drop_value == 0:
                assert (served_value == original_present) == (total == row.domain[0])


def test_served_source_preserves_rows_and_hints():
    raw = gzip.decompress((ROOT / "docs/research/native-proof-strength/native-control.pb.gz").read_bytes())
    p = cp_model_pb2.CpModelProto.FromString(raw)
    source = cp_model_pb2.CpModelProto.FromString(raw)
    archive = json.loads(gzip.decompress((ROOT / "docs/research/native-overload-drops/witness.json.gz").read_bytes()))
    vals = next(w["assignment"] for w in archive["witnesses"] if w["label"] == "advance-542")[: len(p.variables)]
    selected = STUDY["select_overloads"](p, vals)
    drops = STUDY["transform"](p, vals, selected, served=True)
    assert len(drops) == 20
    assert len(p.variables) == len(source.variables) + 26
    assert len(p.solution_hint.vars) == len(p.variables) == len(p.solution_hint.values)
    served_rows = [c for c in p.constraints if c.name == "served_plus_drop_equals_presence"]
    assert len(served_rows) == 6
    for a, b in zip(source.constraints, p.constraints, strict=False):
        if a.name not in STUDY["RESOURCES"]:
            assert a == b
        else:
            assert a.cumulative.capacity == b.cumulative.capacity
            assert list(a.cumulative.demands) == list(b.cumulative.demands)
            selected_positions = {r["position"] for r in selected if r["resource"] == a.name}
            for i, (old, new) in enumerate(zip(a.cumulative.intervals, b.cumulative.intervals, strict=True)):
                assert (old != new) == (i in selected_positions)
                if i in selected_positions:
                    original, clone = source.constraints[old], p.constraints[new]
                    assert clone.interval == original.interval
                    assert len(clone.enforcement_literal) == 1
                    if original.enforcement_literal:
                        assert p.variables[clone.enforcement_literal[0]].name.startswith("capacity_served_")
                    else:
                        assert clone.enforcement_literal[0] < 0


def test_budget_validation_and_stop_classification():
    import argparse

    import pytest

    budget = STUDY["positive_budget"]
    for invalid in ("nan", "inf", "-inf", "0", "-1", "bad"):
        with pytest.raises(argparse.ArgumentTypeError):
            budget(invalid)
    assert budget("0.25") == 0.25
    stop = STUDY["budget_stop"]
    assert stop("UNKNOWN", 1.5, 8, 600, 600) == "wall-clock backstop"
    assert stop("FEASIBLE", 8, 8, 20, 600) == "dtime"
    assert stop("UNKNOWN", 1, 8, 20, 600) == "early stop"
    assert stop("OPTIMAL", 0.5, 8, 1, 600) == "proof"
