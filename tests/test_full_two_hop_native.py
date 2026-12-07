"""Check the full-depth comparison rejects matching incomplete transformations."""

import json
import sys

import pytest

from scripts.research import full_two_hop_native


@pytest.mark.parametrize("incomplete", [False, True])
def test_paired_build_requires_valid_applied_forms(tmp_path, monkeypatch, capsys, incomplete):
    out = tmp_path / "paired"
    monkeypatch.setattr(sys, "argv", ["full_two_hop_native", "--out", str(out)])
    monkeypatch.setattr(full_two_hop_native, "memory_frame_report", lambda *args, **kwargs: {"ok": True})

    def fake_build(_plan, _options, _rounds, destination, variant, _encoding):
        assert destination == out and out.is_dir()
        kernel = destination / f"{variant}.json"
        scheduler = destination / f"{variant}.ssa.json"
        kernel.write_text("{}")
        scheduler.write_text(json.dumps({"run_options": {"address_forms": {"r3.g0": "b"}}, "ssa_ops": []}))
        row = {
            "instrs": [],
            "lanes": 0,
            "passed": True,
            "proved": True,
            "kernel": str(kernel),
            "scheduler_json": str(scheduler),
            "transform_sites": {"address-forms": 1},
        }
        if incomplete:
            row["invalid"] = "address-forms applied 1 of 2 requested"
        return row

    monkeypatch.setattr(full_two_hop_native, "build_one", fake_build)
    assert full_two_hop_native.main() == int(incomplete)
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert rows[-1] == {"matched_address_form_sites": True, "matched_second_visit_ops": True}
    assert all(("invalid" in row) == incomplete for row in rows[:2])
