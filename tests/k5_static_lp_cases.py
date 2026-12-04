"""Replay exact K5 LP certificates against the source-bound construction."""

import gzip
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / "docs/research/native-k5-startup"


def test_k5_lp_certificates():
    spec = importlib.util.spec_from_file_location("k5_lp_replay", FOLDER / "static_lp.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for width, point, upper in ((6, "254", "254"), (7, None, "314")):
        receipt = json.loads(gzip.decompress((FOLDER / f"static-lp-w{width}.json.gz").read_bytes()))
        result = module.replay(width, receipt)
        assert result["point"] == point and result["upper_bound"] == upper
