"""The study can create a new model file without replacing an existing destination."""

import os
from pathlib import Path
import runpy
from unittest.mock import patch
import sys

from ortools.sat import cp_model_pb2 as pb
import pytest


def test_export_protects_existing_files_and_links(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[1]
    study = root / "docs/research/resource-lag-closure"
    monkeypatch.syspath_prepend(str(root / "packages/cpsat_lab"))
    monkeypatch.syspath_prepend(str(study))
    with patch.dict(sys.modules):
        for name in ("study", "native_input"):
            sys.modules.pop(name, None)
        export_model = runpy.run_path(str(study / "single_choices.py"))["export_model"]
    source = tmp_path / "source.pb"
    source.write_bytes(b"existing source")
    symlink = tmp_path / "symlink.pb"
    symlink.symlink_to(source)
    hardlink = tmp_path / "hardlink.pb"
    os.link(source, hardlink)
    dangling = tmp_path / "dangling.pb"
    dangling.symlink_to(tmp_path / "missing")
    model = pb.CpModelProto(name="priced")
    for dest in (source, hardlink, symlink, dangling):
        with pytest.raises(FileExistsError):
            export_model(dest, model)
    assert not (tmp_path / "missing").exists()
    assert source.read_bytes() == b"existing source"
    fresh = tmp_path / "priced.pb"
    export_model(fresh, model)
    assert pb.CpModelProto.FromString(fresh.read_bytes()) == model
