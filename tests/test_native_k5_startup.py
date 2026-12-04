"""Replay the source-bound K5 startup projection witness."""

import gzip
import importlib.util
import json
from pathlib import Path


def test_w6_witness_satisfies_nested_and_split_floors():
    root = Path(__file__).resolve().parents[1]
    folder = root / "docs/research/native-k5-startup"
    spec = importlib.util.spec_from_file_location("native_k5_startup_study", folder / "study.py")
    study = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(study)
    receipt = json.loads(gzip.decompress((folder / "w6-witness.json.gz").read_bytes()))
    assert receipt["source_sha256"] == study.SHA
    assert receipt["counted_lanes"] == [8, 9, 54, 60, 60, 60]
    model, (source, _, _, _, tasks), symbols, *_ = study.build(6, True, True)
    values = bytes.fromhex(receipt["assignment_hex"])
    study.check_assignment(model, values)
    issued = {
        source.variables[tasks[task][1]].name: tick
        for (task, tick), symbol in symbols["issues"].items()
        if values[symbol.index]
    }
    clocks = json.loads((folder / "load-clocks.json").read_bytes())
    for name, tick in (clocks["required_load_dates"] | clocks["required_vector_dates"]).items():
        assert issued[name] == tick
    for name, tick in clocks["additional_clock_upper_bounds"].items():
        assert issued[name] <= tick
    for name, tick in clocks["postponed_clock_lower_bounds"].items():
        assert issued.get(name, 6) >= tick
    assert sum(issued.get(name) == 2 for name in clocks["c24_dependent_alu"]) >= 2


def test_wrong_branch_hint_is_rejected(tmp_path):
    import pytest

    root = Path(__file__).resolve().parents[1]
    folder = root / "docs/research/native-k5-startup"
    spec = importlib.util.spec_from_file_location("native_k5_hint_study", folder / "study.py")
    study = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(study)
    receipt = json.loads(gzip.decompress((folder / "w6-witness.json.gz").read_bytes()))
    assert receipt["core_valu_first4"] == 14
    receipt["valu4"] = 13
    bad = tmp_path / "wrong-branch.json.gz"
    bad.write_bytes(gzip.compress(json.dumps(receipt).encode()))
    with pytest.raises(ValueError, match="linear row violated"):
        study.read_hint(bad, 7)


def test_receipt_write_is_exclusive(tmp_path):
    import pytest

    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location(
        "native_k5_write_study", root / "docs/research/native-k5-startup/study.py"
    )
    study = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(study)
    output = tmp_path / "output.gz"
    study.write_receipt(output, {"status": "UNKNOWN"})
    before = output.read_bytes()
    with pytest.raises(FileExistsError):
        study.write_receipt(output, {"status": "OPTIMAL"})
    assert output.read_bytes() == before
    dangling = tmp_path / "link.gz"
    target = tmp_path / "missing.gz"
    dangling.symlink_to(target)
    with pytest.raises(FileExistsError):
        study.write_receipt(dangling, {})
    assert not target.exists()


def test_invalid_budget_rejected_before_build(tmp_path):
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[1]
    script = root / "docs/research/native-k5-startup/study.py"
    for value in ("0", "-1", "nan", "inf"):
        result = subprocess.run(
            [sys.executable, str(script), "--width", "5", "--budget", value, "--output", str(tmp_path / "out")],
            capture_output=True,
            text=True,
        )
        assert result.returncode != 0
        assert "budget must be finite and positive" in result.stderr
