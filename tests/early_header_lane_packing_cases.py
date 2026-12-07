"""Output protection for the pinned startup experiment."""

import sys

import pytest

from scripts.research.early_header_lane_packing import digest, main, reconstruct


@pytest.mark.parametrize("occupied", ("output", "clocks"))
def test_existing_destination_is_untouched(tmp_path, monkeypatch, occupied):
    source = tmp_path / "source.json"
    source.write_text("{}\n")
    output = tmp_path / "kernel.json"
    clocks = tmp_path / "clocks.json"
    existing = output if occupied == "output" else clocks
    other = clocks if existing == output else output
    existing.write_text("keep me\n")
    monkeypatch.setattr(sys, "argv", ["packing", str(source), "--output", str(output), "--clocks", str(clocks)])

    with pytest.raises(FileExistsError, match="output already exists"):
        main()

    assert existing.read_text() == "keep me\n"
    assert not other.exists()


def test_reconstruct_removes_only_stale_top_level_receipt():
    before = [["const", 1, 7]]
    after = [["const", 1, 8]]
    code = [{"load": before}]
    source = {"instrs": code, "physical_postpass": {"result_sha256": digest(code)}, "batch_size": 256}
    receipt = {
        "source_instruction_sha256": digest(code),
        "result_instruction_sha256": digest([{"load": after}]),
        "changed_rows": [{"tick": 0, "engine": "load", "before": before, "after": after}],
    }

    target = reconstruct(source, receipt)

    assert target == {"instrs": [{"load": after}], "batch_size": 256}
    assert source["physical_postpass"] == {"result_sha256": digest(code)}
    assert source["instrs"] == code
