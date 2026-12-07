"""Guard the delayed startup calculation against incomplete frontier data."""

import json
from pathlib import Path

import pytest


@pytest.mark.parametrize("mutation", ["missing", "changed"])
def test_reject_changed_terminal_frontier(monkeypatch, mutation):
    root = Path(__file__).resolve().parents[1]
    study = root / "docs/research/native-proof-strength"
    monkeypatch.syspath_prepend(str(root / "packages/cpsat_lab"))
    monkeypatch.syspath_prepend(str(study))
    from delayed_startup_support import checked_drain_frontier

    receipt = json.loads((study / "priced-service-receipt.json").read_text())
    assert set(checked_drain_frontier(receipt)) == set(range(9))
    rows = receipt["scalar_max_for_drain_vector_count"]
    if mutation == "missing":
        del rows["8"]
    else:
        rows["8"] += 1
    with pytest.raises(ValueError, match="complete drain frontier"):
        checked_drain_frontier(receipt)
