from copy import deepcopy

from scripts.research.pinned_native_hash_rebinding import Versions
from scripts.research.startup_port_exchange import shadow_prefix


def test_shadow_moves_earlier_operands_together_and_keeps_original_input():
    original = [{"load": [["const", 18, 17]]}, {"alu": [["+", 24, 18, 31]]}, {"alu": []}]
    code = deepcopy(original)
    bank = shadow_prefix(code, Versions(original), 16, 2)
    assert bank == 0
    assert code[0]["load"] == [["const", 2, 17]]
    assert code[1]["alu"] == [["+", 24, 2, 31]]
    assert original[0]["load"] == [["const", 18, 17]]


def test_shadow_rejects_partial_vector_before_applying_any_edits():
    original = [{"load": [["const", 18, 17]]}, {"valu": [["vbroadcast", 12, 31]]}, {"alu": []}]
    code = deepcopy(original)
    assert shadow_prefix(code, Versions(original), 16, 2) is None
    assert code == original


def test_same_bundle_read_keeps_original_bank_before_displaced_write():
    from scripts.research.startup_port_exchange import exchange

    code = [
        {"load": [["const", 5, 1], ["const", 7, 9999]]},
        {"load": [["const", 6, 1]], "flow": [["add_imm", 100, 0, 5]], "alu": [["+", 30, 0, 5]]},
        {"valu": [["vbroadcast", 60, 6]]},
        {},
        {"valu": [["vbroadcast", 72, 7]], "load": [["load", 81, 72]]},
        {"store": [["store", 0, 100]]},
    ]
    src = {"instrs": code, "forest_height": 3, "rounds": 3, "batch_size": 8}
    got, _ = exchange(src, [{"resource": "arithmetic lanes", "start": 3, "stop": 6, "weight": 1}])
    assert got == src


def test_exchange_rejects_missing_or_inconsistent_shape_before_scanning(tmp_path):
    import json
    import subprocess
    import sys
    import pytest
    from scripts.research.startup_port_exchange import exchange

    src = {"instrs": [], "forest_height": 3, "batch_size": 8}
    with pytest.raises(ValueError, match="rounds"):
        exchange(src, [])
    with pytest.raises(ValueError, match="n_nodes"):
        exchange(src | {"rounds": 3, "n_nodes": 17}, [])
    path, prices, out = (tmp_path / name for name in ("src.json", "prices.json", "out.json"))
    path.write_text(json.dumps(src))
    prices.write_text('{"prices":[]}')
    run = subprocess.run(
        [sys.executable, "-m", "scripts.research.startup_port_exchange", str(path), str(prices), "--out", str(out)],
        capture_output=True,
        text=True,
    )
    assert run.returncode and "rounds" in run.stderr and not out.exists()
