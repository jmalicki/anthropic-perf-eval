"""Source-bound expanded affine floor regression, isolated from main pytest."""

import copy
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
STUDY = ROOT / "docs/research/native-affine-expanded"


def test_rejects_changed_source_before_parsing():
    spec = importlib.util.spec_from_file_location("expanded_floor", STUDY / "expanded_floor.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with pytest.raises(ValueError, match="source digest mismatch"):
        module.build(b"not the archived model", [])


def test_source_bound_certificates():
    for script in ("expanded_setup_recovery.py", "setup_conditional.py", "offer_ablation.py"):
        subprocess.run([sys.executable, str(STUDY / script)], cwd=ROOT, check=True)


def test_recovery_rejects_mutated_prerequisites():
    spec = importlib.util.spec_from_file_location("expanded_setup_recovery", STUDY / "expanded_setup_recovery.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    base = json.loads((STUDY / "proof.json").read_bytes())
    priced = json.loads((STUDY / "combined-proof.json").read_bytes())
    altered = copy.deepcopy(base)
    altered["unowned"] = []
    with pytest.raises(ValueError, match="base prerequisite changed"):
        module.proof(b"", altered, priced)
    altered = copy.deepcopy(priced)
    altered["candidate_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="pricing prerequisite changed"):
        module.proof(b"", base, altered)
