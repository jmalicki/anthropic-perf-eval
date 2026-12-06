"""Check source-window last-writer proof without invoking a solver."""

from pathlib import Path
from runpy import run_path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/research/shifted_overlay.py"


def test_all_predicates_orders_and_restoration():
    check = run_path(str(SCRIPT))["check_versions"]
    assert check() == {
        "predicate_pairs": 16,
        "write_orders": 2,
        "checked_cases": 32,
        "overlay_lower_bound": 1,
    }
    with pytest.raises(ValueError, match="bad result last writer"):
        check(overlay=False)
    with pytest.raises(ValueError, match="protected memory was not restored"):
        check(restore=False)
