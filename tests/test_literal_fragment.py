import pytest

from scripts.research.literal_fragment import (
    FIXTURES,
    FULL,
    HALF,
    replay_case,
    sample,
)
from solver.count_bounds.literal_fragment import Fragment, Statement, compile_literal, evaluate


@pytest.mark.parametrize("capacities", [FULL, HALF])
@pytest.mark.parametrize("name", list(FIXTURES))
def test_literal_program_matches_semantics(capacities, name):
    fragment, ports, scratch_size = FIXTURES[name]()
    program = compile_literal(fragment, ports, scratch_size, capacities)
    assert compile_literal(fragment, ports, scratch_size, capacities) == program
    for seed in range(48):
        entry, memory = sample(name, fragment.inputs, seed)
        words, image = evaluate(fragment, entry, memory)
        if name == "warm-packet":
            for lane in range(4):
                p, b, s = (entry[f"{port}{lane}"] for port in "pbs")
                assert words[f"x{lane}"] == s ^ memory[p + 2]
                assert words[f"c{lane}"] == memory[p + b]
            assert image == memory
        else:
            for lane in range(8):
                h = entry[f"h{lane}"]
                child = entry[f"{'r' if h & 1 else 'l'}{lane}"]
                assert words[f"x{lane}"] == h ^ child
            target = entry["base"] - 1 + (entry["h0"] & 1)
            assert image[target : target + 8] == [entry[f"q{lane}"] for lane in range(8)]
            assert image[:target] == memory[:target]
            assert image[target + 8 :] == memory[target + 8 :]
        replay_case(fragment, program, ports, scratch_size, entry, memory, benchmark=name)


def test_packet_allocation_counts_dead_written_tail():
    spec = Fragment(("p", "keep"), ("keep", "x"), (Statement("packet", ("x",), ("p",)),))
    with pytest.raises(ValueError, match="no scratch span of 8 words"):
        compile_literal(spec, {"p": 8, "keep": 7, "x": 0}, 9, FULL)


def test_ordered_store_precedes_aliased_load():
    spec = Fragment(
        ("address", "update"),
        ("word",),
        (
            Statement("store", (), ("address", "update")),
            Statement("packet", ("word",), ("address",)),
        ),
    )
    ports = {"address": 8, "update": 9, "word": 0}
    program = compile_literal(spec, ports, 10, FULL)
    replay_case(spec, program, ports, 10, {"address": 0, "update": 5}, [0] * 8)
    assert len(program) == 2
