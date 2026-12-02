from problem import DebugInfo, Machine, VLEN
from scripts.research.pinned_deep_pointer import ParityChoice, assign_parity_bank, prove_recurrence


def test_recolor_extended_parity_without_clobbering_the_next_scratch_owner():
    parity_home, next_owner_copy = 0, 32
    mask, restored, parity_copy = 40, 48, 56
    ready_at, next_owner_at, fma_at = 0, 1, 2
    choice = ParityChoice("restored", "parity", 10, 11, 12)
    assert choice.edges() == (("restored", 10), ("parity", 12))
    writes = {word: [ready_at, next_owner_at] for word in range(VLEN)}
    reads = {word: [fma_at] for word in range(VLEN)}
    base = assign_parity_bank(parity_home, [ready_at] * VLEN, fma_at, reads, writes, 3, size=16)
    assert base == VLEN

    # The FMA's zero multiplier isolates its newly forwarded parity operand.
    # In the same bundle an independent consumer reads the original bank.
    instructions = [
        {"valu": [("&", base, restored, mask)]},
        {"valu": [("+", parity_home, restored, mask)]},
        {"valu": [("multiply_add", parity_copy, 24, 24, base), ("+", next_owner_copy, parity_home, 24)]},
    ]
    machine = Machine([], instructions, DebugInfo({}))
    scratch = machine.cores[0].scratch
    scratch[mask : mask + VLEN] = [1] * VLEN
    scratch[restored : restored + VLEN] = list(range(20, 28))
    machine.run()
    assert scratch[parity_copy : parity_copy + VLEN] == [0, 1] * 4
    assert scratch[next_owner_copy : next_owner_copy + VLEN] == list(range(21, 29))


def test_window_coordinate_preserves_following_load():
    prove_recurrence()
