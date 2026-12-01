import os
from operator import add, mul, or_, sub, xor

import pytest
import z3

from scripts.research import compare_warm_reference as comparison
from scripts.research.literal_fragment import FULL, HALF, VLEN, sample, warm_word
from solver.count_bounds.literal_fragment import compile_literal
from verification.kernel_dataflow import _execute


EXPECTED = {
    "full": {"reference": 12, "packetized_reference": 8, "optimized": 4},
    "half": {"reference": 12, "packetized_reference": 8, "optimized": 5},
}


@pytest.mark.deep
def test_warm_reference_comparison_without_external_capture():
    assert comparison.compare(None, 64) == EXPECTED


@pytest.mark.deep
def test_warm_comparison_with_verified_external_capture():
    tape = os.environ.get("PUBLIC_880_TAPE")
    if not tape:
        pytest.skip("set PUBLIC_880_TAPE to the verified local donor capture")
    assert comparison.compare(tape, 64) == {profile: {**expected, "donor": 5} for profile, expected in EXPECTED.items()}


@pytest.mark.parametrize(("opcode", "error"), [("+", "scratch output differs"), (None, "undeclared entry word")])
def test_warm_reference_comparison_rejects_wrong_output_or_undeclared_load(opcode, error):
    fragment, ports, size = warm_word()
    entry, memory = sample("warm-word", fragment.inputs, 0)
    code = compile_literal(fragment, ports, size, FULL)
    if opcode is None:
        # Entry word 79 is outside all four packet windows at seed zero.
        code = code + [{"load": [("const", 0, 79)]}, {"load": [("load", 0, 0)]}]
    else:
        bundle = next(bundle for bundle in code if any(slot[0] == "^" for slot in bundle.get("alu", ())))
        i = next(i for i, slot in enumerate(bundle["alu"]) if slot[0] == "^")
        bundle["alu"][i] = (opcode, *bundle["alu"][i][1:])
    with pytest.raises(ValueError, match=error):
        comparison.check_case(fragment, ports, {"reference": code}, entry, memory, 0)


class BitVectorTerms:
    """Word operations used by the repository's symbolic slot interpreter."""

    @staticmethod
    def const(value):
        return z3.BitVecVal(value, 32)

    @staticmethod
    def binop(op, left, right):
        return {"+": add, "-": sub, "*": mul, "^": xor, "|": or_}[op](left, right)

    @staticmethod
    def select(predicate, right, left):
        return z3.If(predicate != 0, right, left)


def prove_warm_program(program, ports, *, allow_padding):
    terms = BitVectorTerms()
    scratch = dict(enumerate(z3.BitVecs(" ".join(f"scratch{i}" for i in range(39)), 32)))
    word = z3.BitVecSort(32)
    memory = z3.Array("entry_memory", word, word)
    solver = z3.SolverFor("QF_AUFBV")
    solver.set(timeout=5000)
    expected = {}
    allowed = []
    reads = []
    wrapped_packet = []
    for i in range(4):
        pointer, state, bit = (scratch[ports[f"{port}{i}"]] for port in "psb")
        solver.add(z3.ULE(bit, 1), z3.ULE(pointer, 2**32 - VLEN))
        expected[f"x{i}"] = state ^ z3.Select(memory, pointer + 2)
        expected[f"c{i}"] = z3.Select(memory, pointer + bit)
        allowed.extend(pointer + off for off in (range(VLEN) if allow_padding else (2, bit)))

    def load(address):
        reads.append(address)
        return z3.Select(memory, address)

    for bundle in program:
        writes = {}
        for engine, slots in bundle.items():
            assert engine in {"alu", "load", "flow"}
            for slot in slots:
                assert slot[0] in {"+", "-", "*", "^", "|", "load", "vload", "add_imm", "select", "vselect"}
                if slot[0] == "vload":
                    wrapped_packet.append(z3.UGT(scratch[slot[2]], 2**32 - VLEN))
                destinations, values, _ = _execute(terms, scratch.__getitem__, engine, slot, load)
                assert all(address in scratch and address not in writes for address in destinations)
                writes.update(zip(destinations, values, strict=True))
        scratch.update(writes)

    wrong_read = [z3.And(*(read != address for address in allowed)) for read in reads]
    wrong_output = [scratch[ports[name]] != value for name, value in expected.items()]
    solver.add(z3.Or(*wrapped_packet, *wrong_read, *wrong_output))
    outcome = solver.check()
    assert outcome == z3.unsat, f"warm program has an unproved read or output: {outcome}"


@pytest.mark.parametrize(("profile", "capacities"), [("full", FULL), ("half", HALF)])
@pytest.mark.deep
def test_warm_programs_prove_outputs_and_reads_for_arbitrary_entry_words(profile, capacities):
    _, ports, programs = comparison.programs(os.environ.get("PUBLIC_880_TAPE"), capacities, profile)
    for name, program in programs.items():
        prove_warm_program(program, ports, allow_padding=name != "reference")


def test_warm_proof_rejects_hidden_scratch_input():
    fragment, ports, size = warm_word()
    output = ports["x0"]
    program = compile_literal(fragment, ports, size, FULL)
    program.append({"alu": [("^", output, output, 30)]})
    # The proof treats every scratch word as an independent arbitrary entry word.
    with pytest.raises(AssertionError, match="unproved read or output: sat"):
        prove_warm_program(program, ports, allow_padding=False)


@pytest.mark.parametrize("capacities", [FULL, HALF])
@pytest.mark.deep
def test_inferred_programs_prove_outputs_and_reads_for_arbitrary_entry_words(capacities):
    from scripts.research.literal_fragment import warm_memory, warm_word
    from scripts.research.spec_packet_choice import compile_choices

    fragment, ports, scratch_size = warm_word()
    for enabled in (False, True):
        result, program = compile_choices(
            fragment,
            ports,
            warm_memory(ports),
            scratch_size,
            capacities,
            boolean_inputs=frozenset(f"b{lane}" for lane in range(4)),
            allow_packet=enabled,
        )
        assert result["status"] == "OPTIMAL" and program is not None
        prove_warm_program(program, ports, allow_padding=enabled)
