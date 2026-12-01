import pytest

from scripts.research.literal_fragment import (
    FIXTURES,
    FULL,
    HALF,
    ReplayMachine,
    memory_contract,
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
        if name in ("warm-word", "warm-packet"):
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


@pytest.mark.parametrize("name", ["warm-word", "warm-packet"])
def test_warm_outputs_ignore_nonsemantic_memory(name):
    fragment, ports, scratch_size = FIXTURES[name]()
    program = compile_literal(fragment, ports, scratch_size, FULL)
    for seed in range(48):
        entry, memory = sample(name, fragment.inputs, seed)
        machine = ReplayMachine(memory, program, scratch_size)
        scratch = machine.cores[0].scratch
        for word in fragment.inputs:
            scratch[ports[word]] = entry[word]
        frame, _ = memory_contract(name, ports, scratch, memory)
        expected_addresses = {
            entry[f"p{lane}"] + offset
            for lane in range(4)
            for offset in (2, entry[f"b{lane}"])
        }
        assert frame.read_addresses == expected_addresses
        perturbed = [
            word if address in expected_addresses else word ^ 0xFFFFFFFF
            for address, word in enumerate(memory)
        ]
        expected, _ = evaluate(fragment, entry, memory)
        changed, _ = evaluate(fragment, entry, perturbed)
        assert expected == changed
        replay_case(fragment, program, ports, scratch_size, entry, perturbed, benchmark=name)
        machine.run()
        if name == "warm-word":
            actual_loads = [address for loads, _ in machine.accesses for address in loads]
            assert len(actual_loads) == 8
            assert set(actual_loads) == expected_addresses


@pytest.mark.parametrize("capacities", [{**FULL, "load": 1.5}, {**FULL, "flow": True},
                                        {key: value for key, value in FULL.items() if key != "load"}])
def test_capacity_profiles_require_complete_integer_limits(capacities):
    fragment, ports, scratch_size = FIXTURES["warm-word"]()
    with pytest.raises(ValueError, match="invalid engine capacities"):
        compile_literal(fragment, ports, scratch_size, capacities)


def test_scratch_and_ports_require_valid_machine_addresses():
    fragment = Fragment(("word",), ("word",), ())
    with pytest.raises(ValueError, match="port addresses"):
        compile_literal(fragment, {"word": 0.0}, 1, FULL)
    with pytest.raises(ValueError, match="machine bounds"):
        compile_literal(fragment, {"word": 0}, 1537, FULL)
