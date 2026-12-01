import pytest

from scripts.research.literal_fragment import bank_handoff, sample
from scripts.research.warm_bank_handoff import check_case, compile_pair, run
from upstream.tests.frozen_problem import SCRATCH_SIZE, VLEN


pytestmark = pytest.mark.deep


@pytest.mark.parametrize("profile", ["full", "half"])
def test_bank_handoffs_match_under_one_frame(profile):
    results = run(profile, 128)
    assert results["literal"]["cycles"] == 27
    assert results["optimized"]["cycles"] == 5
    assert results["literal"]["issues"]["store"] == results["optimized"]["issues"]["store"] == 1


def test_bank_handoffs_can_cover_either_memory_edge():
    fragment, _, _ = bank_handoff()
    ports, programs = compile_pair("full")
    for seed in (0, 1):
        entry, memory = sample("bank-handoff", fragment.inputs, seed)
        entry["base"] = 0 if entry["h0"] & 1 else len(memory) - VLEN + 1
        check_case(programs, ports, entry, memory)


def test_bank_handoff_rejects_an_undeclared_store_even_if_restored():
    fragment, _, _ = bank_handoff()
    ports, programs = compile_pair("full")
    entry, memory = sample("bank-handoff", fragment.inputs, 0)
    # The first parity is even, so the last word of the odd window is protected.
    protected = entry["base"] + VLEN - 1
    pointer, value = SCRATCH_SIZE - 2, SCRATCH_SIZE - 1
    restored = programs["literal"] + [
        {"load": [("const", pointer, protected), ("const", value, memory[protected] ^ 1)]},
        {"store": [("store", pointer, value)]},
        {"load": [("const", value, memory[protected])]},
        {"store": [("store", pointer, value)]},
    ]
    with pytest.raises(ValueError, match=rf"store outside fragment write permission at word {protected}$"):
        check_case({"restored": restored}, ports, entry, memory)
