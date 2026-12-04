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
    model, *_ = study.build(6, True, True)
    study.check_assignment(model, bytes.fromhex(receipt["assignment_hex"]))
