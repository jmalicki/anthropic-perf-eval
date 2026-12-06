"""Regression checks for the audit of the full native issue-hint trial."""

from hashlib import sha256
from pathlib import Path
import runpy

from ortools.sat import cp_model_pb2
import pytest

STUDY = Path(__file__).resolve().parents[1] / "docs/research/native-issue-hint-full"


def test_shifted_index_cannot_restore_an_archived_constraint_verbatim(tmp_path, monkeypatch):
    original = cp_model_pb2.CpModelProto()
    for name, domain in (("shift_0", [0, 1]), ("later", [0, 10])):
        variable = original.variables.add()
        variable.name = name
        variable.domain.extend(domain)
    row = original.constraints.add()
    row.linear.vars.append(1)
    row.linear.coeffs.append(1)
    row.linear.domain.extend([2, 10])
    archived = tmp_path / "archive.pb"
    archived.write_bytes(original.SerializeToString())

    updated = cp_model_pb2.CpModelProto()
    updated.CopyFrom(original)
    old_later = updated.variables.pop()
    side = updated.variables.add()
    side.name = "total_shifted_ops"
    side.domain.extend([0, 1])
    updated.variables.add().CopyFrom(old_later)
    updated.constraints[0].linear.vars[0] = 2
    fresh = tmp_path / "fresh.pb"
    fresh.write_bytes(updated.SerializeToString())

    checker = runpy.run_path(str(STUDY / "check_source.py"))["check"]
    monkeypatch.setitem(checker.__globals__, "ARCHIVE_SHA", sha256(archived.read_bytes()).hexdigest())
    monkeypatch.setitem(checker.__globals__, "CURRENT_SHA", sha256(fresh.read_bytes()).hexdigest())

    # The row now looks byte-identical to the archive, but index 1 refers
    # to the new aggregate, not to the original later variable.
    updated.constraints[0].CopyFrom(original.constraints[0])
    fresh.write_bytes(updated.SerializeToString())
    with pytest.raises(ValueError, match=r"fresh\.pb: expected model SHA-256"):
        checker(archived, fresh)


@pytest.mark.parametrize("missing", [("direct",), ("auto",), ("direct", "auto")])
def test_model_match_requires_both_export_hashes(missing):
    matches = runpy.run_path(str(STUDY / "run.py"))["initial_model_matches"]
    hashes = {name: {} if name in missing else {"source_sha256": "a" * 64} for name in ("direct", "auto")}
    with pytest.raises(ValueError, match=r"arm has no valid model export SHA-256"):
        matches(hashes)


def test_model_match_compares_present_hashes():
    matches = runpy.run_path(str(STUDY / "run.py"))["initial_model_matches"]
    direct = {"source_sha256": "a" * 64}
    assert matches({"direct": direct, "auto": direct})
    assert not matches({"direct": direct, "auto": {"source_sha256": "b" * 64}})
