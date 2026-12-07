"""Exact integer implications of the two startup mode bounds."""

import gzip
import json
from pathlib import Path
from types import SimpleNamespace

from ortools.sat import cp_model_pb2
import pytest
import z3


def test_first_arithmetic_guard_must_have_eight_opposite_lanes(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "docs/research/native-proof-strength"))
    from first_issue_service import first_shift

    source = cp_model_pb2.CpModelProto()
    source.variables.add(name="choice", domain=[0, 1])
    tasks = [("cumul_alu", i, 0) for i in range(8)] + [("cumul_valu", 8, -1)]
    # The separately guarded constant materialization is an issue candidate
    # but is excluded from the source compulsory-work objective.
    tasks.append(("cumul_alu", 9, 1))
    events = [SimpleNamespace(index=i) for i in range(10)]
    symbols = {"issues": {(i, 0): v for i, v in enumerate(events)}}
    terms = {"cumul_alu": events[:8], "cumul_valu": [events[8]]}
    assert first_shift(source, tasks, symbols, terms) == 0
    tasks[8] = ("cumul_valu", 8, 0)
    with pytest.raises(ValueError, match="complementary"):
        first_shift(source, tasks, symbols, terms)


def test_composite_rejects_coordinated_first_issue_receipt_and_manifest_changes(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    study = root / "docs/research/native-proof-strength"
    monkeypatch.syspath_prepend(str(study))
    monkeypatch.syspath_prepend(str(root / "packages/cpsat_lab"))
    import composite_decision as composite

    raw = composite.read_model(study / "native-control.pb.gz")
    manifest = json.loads(composite.read_model(study / "composite-rows.json"))
    source, _, _ = composite.verified_candidates(raw, manifest)
    sections = {group["pr"]: group["rows"] for group in manifest["groups"]}
    item = sections[581][0]
    row = cp_model_pb2.ConstraintProto(name=item["name"])
    row.linear.vars.append(composite.unique_variable(source, "total_shifted_ops"))
    row.linear.coeffs.append(1)
    row.linear.domain.extend([905, (1 << 63) - 1])
    item["encoded"] = row.SerializeToString(deterministic=True).hex()

    first = sections[554] + sections[569] + sections[581]
    manifest["ancestors"]["first"] = composite.digest(composite.append_rows(source, first))
    manifest["composite_sha256"] = composite.digest(
        composite.append_rows(source, first + sections[575] + sections[586])
    )
    receipt_path = study / "first-issue-receipt.json.gz"
    read_model = composite.read_model
    receipt = json.loads(read_model(receipt_path))
    receipt["candidate_sha256"] = manifest["ancestors"]["first"]

    def replaced_receipt(path):
        return json.dumps(receipt).encode() if path == receipt_path else read_model(path)

    monkeypatch.setattr(composite, "read_model", replaced_receipt)
    with pytest.raises(ValueError, match="composite optimizer digest differs from the certified assembly"):
        composite.verified_candidates(raw, manifest)


def test_native_first_compulsory_group(monkeypatch):
    study = Path(__file__).resolve().parents[1] / "docs/research/native-proof-strength"
    monkeypatch.syspath_prepend(str(study))
    from endpoint import read_model
    from first_issue_service import first_shift
    from startup_scalar_vector_price import startup_projection

    raw = read_model(study / "native-control.pb.gz")
    source = cp_model_pb2.CpModelProto.FromString(raw)
    from prefix_idle import check_assignment

    model, terms, _, tasks, symbols = startup_projection(raw)
    bit = first_shift(source, tasks, symbols, terms)
    assert source.variables[bit].name == "shift_10"
    receipt = json.loads(gzip.decompress((study / "first-issue-receipt.json.gz").read_bytes()))
    from first_issue_service import PRICES

    cases = receipt["startup"]["cases"]
    assert len(cases) == 2 * len(PRICES)
    assert {(tuple(c["prices"]), c["shifted"]) for c in cases} == {(p, b) for p in PRICES for b in (0, 1)}
    for case in cases:
        witness = bytes.fromhex(case["assignment_hex"])
        check_assignment(model, witness)
        assert witness[symbols["guards"][bit].index] == case["shifted"]
        a, v = case["prices"]
        counts = [sum(witness[x.index] for x in terms[r]) for r in ("cumul_alu", "cumul_valu")]
        assert counts == [case["alu"], case["valu"]]
        assert a * counts[0] + v * counts[1] == case["maximum"] == case["upper"]
        assert case["status"] == "OPTIMAL"


def test_rounded_conditional_bounds_follow_for_either_arm(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "docs/research/native-proof-strength"))
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "packages/cpsat_lab"))
    from first_issue_cut import price_bounds
    from priced_service import drain_frontier

    m, s, k, b = z3.Ints("m s k b")
    # Unequal synthetic ceilings exercise both directions of the decision coefficient.
    for a, v in ((0, 1), (1, 0), (1, 4), (1, 8)):
        for h0, h1 in ((18, 22), (31, 26)):
            cm, cs, ck, cb, rhs = price_bounds((a, v), (h0, h1), 3239, 6177)
            tail = max(a * alu + v * val for val, alu in drain_frontier().items())
            sol = z3.Solver()
            sol.add(m >= 7, k >= 0, s >= 0, b >= 0, b <= 1)
            sol.add(
                a * (3239 + 8 * s) + v * (6177 - s + k) <= (12 * a + 6 * v) * (m - 7) + tail + z3.If(b == 1, h1, h0)
            )
            sol.add(cm * m + cs * s + ck * k + cb * b < rhs)
            assert sol.check() == z3.unsat
