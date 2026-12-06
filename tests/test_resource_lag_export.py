"""Keep native CP-SAT imports out of the pytest process that loads scheduler_rs."""

import os
from pathlib import Path
import runpy
import subprocess
import sys


def exercise_export(directory):
    from ortools.sat import cp_model_pb2 as pb

    root = Path(__file__).resolve().parents[1]
    study = root / "docs/research/resource-lag-closure"
    sys.path[:0] = [str(study), str(root / "packages/cpsat_lab")]
    export_model = runpy.run_path(str(study / "single_choices.py"))["export_model"]
    source = directory / "source.pb"
    source.write_bytes(b"existing source")
    symlink = directory / "symlink.pb"
    symlink.symlink_to(source)
    hardlink = directory / "hardlink.pb"
    os.link(source, hardlink)
    dangling = directory / "dangling.pb"
    dangling.symlink_to(directory / "missing")
    model = pb.CpModelProto(name="priced")
    for dest in (source, hardlink, symlink, dangling):
        try:
            export_model(dest, model)
        except FileExistsError:
            continue
        raise AssertionError(f"existing destination was replaced: {dest}")
    assert not (directory / "missing").exists()
    assert source.read_bytes() == b"existing source"
    fresh = directory / "priced.pb"
    export_model(fresh, model)
    assert pb.CpModelProto.FromString(fresh.read_bytes()) == model


def test_export_protects_existing_files_and_links(tmp_path):
    subprocess.run([sys.executable, __file__, str(tmp_path)], check=True)


if __name__ == "__main__":
    exercise_export(Path(sys.argv[1]))
