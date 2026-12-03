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
