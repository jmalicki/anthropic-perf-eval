from dataclasses import replace
from random import Random

import pytest

from scripts.research.literal_fragment import FULL, HALF, ReplayMachine
from scripts.research.spec_packet_choice import compile_choices, infer_packets
from solver.count_bounds.fragment_memory import EntryWord, FragmentMemory, WordRegion
from solver.count_bounds.literal_fragment import Fragment, Statement, evaluate
from solver.count_bounds.memory_effects import Base, Case, Layout


BOOLEAN_INPUTS = frozenset({"truth"})


def arbitrary_fragment():
    fragment = Fragment(
        ("seek", "truth", "mask", "payload"),
        ("out/0", "out/1"),
        (
            Statement("offset", ("same",), ("seek",), 5),
            Statement("load", ("got",), ("same",)),
            Statement("add", ("where",), ("truth", "seek")),
            Statement("load", ("out/0",), ("where",)),
            Statement("xor", ("out/1",), ("mask", "got")),
        ),
    )
    ports = {"truth": 0, "seek": 2, "mask": 6, "payload": 12, "out/0": 5, "out/1": 7}
    contract = FragmentMemory(
        entry_bases={"seek": EntryWord("scratch", ports["seek"])},
        axes={"truth": 2},
        reads={
            "independent-name-0": WordRegion(Case("truth", (Base("seek"), Base("seek", 1))), 1),
            "independent-name-1": WordRegion(Base("seek", 5), 1),
        },
        readable=(
            WordRegion(Case("truth", (Base("seek", 1), Base("seek"))), 1),
            WordRegion(Base("seek", 2), 3),
            WordRegion(Base("seek", 6), 2),
        ),
    )
    return fragment, ports, contract


@pytest.mark.parametrize("caps", [FULL, HALF])
@pytest.mark.deep
def test_inference_does_not_depend_on_names_or_lane_count(caps):
    fragment, ports, contract = arbitrary_fragment()
    (packet,) = infer_packets(fragment, ports, contract, boolean_inputs=BOOLEAN_INPUTS)
    assert (packet.base, packet.bit, packet.offset) == ("seek", "truth", 5)
    result, program = compile_choices(fragment, ports, contract, 16, caps, boolean_inputs=BOOLEAN_INPUTS)
    assert result["cycles"] == result["lower"] == 3
    assert result["forms"]["packet_flow"] == 1
    rng = Random(334)
    for seek, truth in [(0, 0), (0, 1), (8, 0), (8, 1), (3, 0), (3, 1)]:
        memory = [rng.getrandbits(32) for _ in range(16)]
        entry = dict(seek=seek, truth=truth, mask=rng.getrandbits(32), payload=61)
        expected, expected_memory = evaluate(fragment, entry, memory)
        machine = ReplayMachine(memory, program, 16)
        scratch = machine.cores[0].scratch
        for word, value in entry.items():
            scratch[ports[word]] = value
        frame = contract.resolve(Layout("arbitrary", 16, {}, ()), memory, scratch, assignment={"truth": truth})
        machine.run()
        frame.check_accesses(machine.accesses)
        frame.check(memory, machine.mem, {})
        assert machine.mem == expected_memory
        assert {word: scratch[ports[word]] for word in fragment.outputs} == expected


@pytest.mark.deep
def test_requires_proof_of_every_arm_and_the_actual_entry_pointer_and_bit():
    fragment, ports, contract = arbitrary_fragment()
    for invalid in (
        replace(contract, readable=contract.readable[:-1]),
        replace(contract, readable=(WordRegion(Base("seek", 1), 1), *contract.readable[1:])),
        replace(contract, entry_bases={"seek": EntryWord("scratch", ports["payload"])}),
        replace(contract, axes={}),
    ):
        assert infer_packets(fragment, ports, invalid, boolean_inputs=BOOLEAN_INPUTS) == ()
        result, program = compile_choices(fragment, ports, invalid, 16, FULL, boolean_inputs=BOOLEAN_INPUTS)
        assert result["packets"] == 0
        assert all(slot[0] != "vload" for bundle in program for slot in bundle.get("load", ()))


def test_intervening_store_keeps_old_and_new_memory_dependencies():
    fragment, ports, contract = arbitrary_fragment()
    first, load_first, address, load_second, finish = fragment.statements
    fragment = replace(
        fragment,
        statements=(
            first,
            load_first,
            address,
            Statement("store", (), ("where", "payload")),
            load_second,
            finish,
        ),
    )
    assert infer_packets(fragment, ports, contract, boolean_inputs=BOOLEAN_INPUTS) == ()
    result, program = compile_choices(fragment, ports, contract, 16, FULL, boolean_inputs=BOOLEAN_INPUTS)
    assert result["status"] == "LITERAL_STORE_FALLBACK"
    entry = dict(seek=1, truth=1, mask=90, payload=200)
    memory = list(range(16))
    machine = ReplayMachine(memory, program, 16)
    scratch = machine.cores[0].scratch
    for word, value in entry.items():
        scratch[ports[word]] = value
    machine.run()
    expected, expected_memory = evaluate(fragment, entry, memory)
    assert {word: scratch[ports[word]] for word in fragment.outputs} == expected
    assert machine.mem == expected_memory


@pytest.mark.deep
def test_unobserved_fixed_load_does_not_force_a_live_direct_pair():
    fragment, ports, contract = arbitrary_fragment()
    fragment = replace(fragment, outputs=("out/0",))
    del ports["out/1"]
    assert infer_packets(fragment, ports, contract, boolean_inputs=BOOLEAN_INPUTS) == ()
    result, program = compile_choices(fragment, ports, contract, 16, HALF, boolean_inputs=BOOLEAN_INPUTS)
    assert result["cycles"] == result["lower"] == 2
    assert len(program) == 2


@pytest.mark.deep
def test_memory_axis_does_not_imply_a_boolean_scratch_operand():
    fragment, ports, contract = arbitrary_fragment()
    assert infer_packets(fragment, ports, contract) == ()
    result, program = compile_choices(fragment, ports, contract, 16, FULL)
    assert result["packets"] == 0
    assert all(slot[0] != "vload" for bundle in program for slot in bundle.get("load", ()))


def test_coverage_does_not_need_a_memory_axis_for_the_boolean_scratch_operand():
    fragment, ports, contract = arbitrary_fragment()
    contract = replace(contract, reads={}, readable=(WordRegion(Base("seek"), 8),), axes={})
    (packet,) = infer_packets(fragment, ports, contract, boolean_inputs=BOOLEAN_INPUTS)
    assert (packet.base, packet.bit, packet.offset) == ("seek", "truth", 5)


@pytest.mark.parametrize("capacities", [{**FULL, "load": True}, {**FULL, "flow": 1.0}, {"load": 1}])
def test_choice_compiler_uses_literal_machine_capacity_bounds(capacities):
    fragment, ports, contract = arbitrary_fragment()
    with pytest.raises(ValueError, match="invalid engine capacities"):
        compile_choices(fragment, ports, contract, 16, capacities)
