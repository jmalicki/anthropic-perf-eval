import os
import runpy
from pathlib import Path

import pytest


def test_new_witness_preserves_source_aliases(tmp_path):
    module = Path(__file__).parents[1] / "docs/research/packet-field-placement/output.py"
    write_new = runpy.run_path(str(module))["write_new"]
    source = tmp_path / "source"
    source.write_bytes(b"original")
    hard = tmp_path / "hard"
    os.link(source, hard)
    sym = tmp_path / "sym"
    sym.symlink_to(source)
    for target in (source, hard, sym):
        with pytest.raises(FileExistsError):
            write_new(target, b"witness")
        assert source.read_bytes() == b"original"
    target = tmp_path / "new"
    write_new(target, b"witness")
    assert target.read_bytes() == b"witness"
