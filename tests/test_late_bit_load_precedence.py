"""Check that the proof exporter preserves existing paths."""

from hashlib import sha256
from pathlib import Path
from runpy import run_path

from ortools.sat import cp_model_pb2 as pb
import pytest


CHECKER = Path(__file__).resolve().parents[1] / "docs/research/late-bit-load-precedence/check.py"


@pytest.mark.parametrize("destination", ["file", "symlink", "hardlink", "dangling-symlink"])
def test_anchor_export_refuses_existing_paths(tmp_path, destination):
    write_anchor_model = run_path(str(CHECKER))["write_anchor_model"]
    sentinel = tmp_path / "original.pb"
    contents = b"original model"
    sentinel.write_bytes(contents)
    missing = tmp_path / "missing.pb"
    output = tmp_path / "output.pb"
    if destination == "file":
        output = sentinel
    elif destination == "symlink":
        output.symlink_to(sentinel)
    elif destination == "hardlink":
        output.hardlink_to(sentinel)
    else:
        output.symlink_to(missing)

    with pytest.raises(FileExistsError):
        write_anchor_model(pb.CpModelProto(), [], output)

    assert sentinel.read_bytes() == contents
    assert not missing.exists()


def test_anchor_export_writes_a_fresh_model(tmp_path):
    model = pb.CpModelProto()
    for _ in range(2):
        model.variables.add().domain.extend([0, 100])
    output = tmp_path / "fresh.pb"
    write_anchor_model = run_path(str(CHECKER))["write_anchor_model"]

    digest = write_anchor_model(model, [(0, 1, 13)], output)

    data = output.read_bytes()
    archived = pb.CpModelProto.FromString(data)
    assert not model.constraints
    assert len(archived.constraints) == 1
    assert list(archived.constraints[0].linear.vars) == [1, 0]
    assert list(archived.constraints[0].linear.coeffs) == [1, -1]
    assert list(archived.constraints[0].linear.domain) == [13, (1 << 63) - 1]
    assert digest == sha256(data).hexdigest()
