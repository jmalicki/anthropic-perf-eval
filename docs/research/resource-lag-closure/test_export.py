"""The study can create a new model file without replacing an existing destination."""

import os

from ortools.sat import cp_model_pb2 as pb
import pytest

from single_choices import export_model


def test_export_protects_existing_files_and_links(tmp_path):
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
