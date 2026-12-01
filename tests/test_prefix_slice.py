from scripts.research.prefix_slice import measure
from scripts.research.reduced_packet_machine import STANDARD, compile_kernel


def test_prefix_slice_finds_live_outs_and_checks_every_program():
    code, _ = compile_kernel(3, 16, False, STANDARD)
    tape = {"forest_height": 3, "batch_size": 16, "rounds": 4, "instrs": code}
    row = measure(tape, 1, 2, check_seeds=tuple(range(30, 34)))
    assert 0 < row["kept_slots"]
    assert row["thinned"]["cycles"] >= row["value_critical_path"]
    assert "cycles" in row["rescheduled"]
