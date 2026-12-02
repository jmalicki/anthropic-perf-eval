"""Native program for the 880 full-group shallow packet (8 lanes), from a scalar spec.

The 880 group-0 packet fragment (docs/research/reduced-exact-packet.md, reference 6 cycles on
the full machine, 9 on the half machine) computes, for 8 lanes with pointer P, state S and
Boolean B in scratch:

    X[lane] = S[lane] ^ mem[P[lane] + 2]      C[lane] = mem[P[lane] + B[lane]]

with memory read-only. This module states that function as a scalar ``Fragment`` with its
``FragmentMemory`` (the warm-word spec of literal_fragment.py, widened from 4 to 8 lanes) and
lowers it with ``spec_packet_choice.compile_choices``: the packet reads are inferred from the
spec, not written by hand. Every program is replayed against the literal evaluator and the
memory frame (reads inside the declared readable words, no writes) on sampled entry states.

    uv run python -m scripts.research.group_packet_native [--lanes 8] [--cases 256]
"""

from __future__ import annotations

import argparse
from collections import Counter
from random import Random

from scripts.research.literal_fragment import FULL, HALF, ReplayMachine
from solver.count_bounds.fragment_memory import EntryWord, FragmentMemory, WordRegion
from solver.count_bounds.literal_fragment import Fragment, Statement, compile_literal, evaluate
from solver.count_bounds.memory_effects import Base, Case, Layout
from upstream.tests.frozen_problem import VLEN

MEMORY_WORDS = 96
ENGINES = ("alu", "valu", "load", "store", "flow")


def donor_ports(lanes: int = 8) -> dict[str, int]:
    """The 880 donor's scratch words for the group packet (reduced_880_group.json and the
    880-full-packet oracle in reduced_exact.check): pointers 570.., states 750.., Booleans 16..,
    X at 894.., C at 914/916/918/920 (even lanes) and 929/931/933/935 (odd lanes)."""
    if lanes != 8:
        raise ValueError("the donor layout has 8 lanes")
    ports = {}
    for lane in range(lanes):
        ports.update(
            {
                f"p{lane}": 570 + lane,
                f"s{lane}": 750 + lane,
                f"b{lane}": 16 + lane,
                f"x{lane}": 894 + lane,
                f"c{lane}": (914 if lane % 2 == 0 else 929) + 2 * (lane // 2),
            }
        )
    return ports


def group_word(lanes: int = 8, layout: str = "compact"):
    """layout "compact": ports at words 1.. (inputs, then outputs); "donor": the 880 donor's words."""
    inputs = tuple(f"{port}{lane}" for port in "psb" for lane in range(lanes))
    outputs = tuple(f"{port}{lane}" for port in "xc" for lane in range(lanes))
    if layout == "donor":
        ports = donor_ports(lanes)
        size = max(ports.values()) + 1 + 12 * lanes + 64
    else:
        ports = {word: address for address, word in enumerate(inputs + outputs, start=1)}
        size = len(ports) + 1 + 12 * lanes + 64
    statements = []
    for lane in range(lanes):
        statements.extend(
            (
                Statement("offset", (f"parent_address{lane}",), (f"p{lane}",), immediate=2),
                Statement("add", (f"child_address{lane}",), (f"p{lane}", f"b{lane}")),
                Statement("load", (f"parent{lane}",), (f"parent_address{lane}",)),
                Statement("load", (f"c{lane}",), (f"child_address{lane}",)),
                Statement("xor", (f"x{lane}",), (f"s{lane}", f"parent{lane}")),
            )
        )
    # Ports, then room for the lowering's temporaries (vectors need 8 aligned-free words each).
    return Fragment(inputs, outputs, tuple(statements)), ports, size


def group_memory(ports, lanes: int = 8) -> FragmentMemory:
    reads, readable, entry_bases, axes = {}, [], {}, {}
    for lane in range(lanes):
        pointer, predicate = f"p{lane}", f"b{lane}"
        reads[f"parent{lane}"] = WordRegion(Base(pointer, 2), 1)
        reads[f"child{lane}"] = WordRegion(Case(predicate, (Base(pointer), Base(pointer, 1))), 1)
        readable.append(WordRegion(Case(predicate, (Base(pointer, 1), Base(pointer))), 1))
        readable.append(WordRegion(Base(pointer, 3), VLEN - 3))
        entry_bases[pointer] = EntryWord("scratch", ports[pointer])
        axes[predicate] = 2
    return FragmentMemory(reads=reads, readable=tuple(readable), entry_bases=entry_bases, axes=axes)


def sample(inputs, seed: int, lanes: int = 8):
    """Entry state and memory; pointers include aliasing, equal and edge-of-memory cases."""
    rng = Random(f"group packet {seed}")
    entry = {word: rng.getrandbits(32) for word in inputs}
    memory = [rng.getrandbits(32) for _ in range(MEMORY_WORDS)]
    top = MEMORY_WORDS - VLEN
    patterns = (
        lambda lane: 8 * lane,  # disjoint, aligned (the donor's layout)
        lambda lane: 7,  # all equal
        lambda lane: (lane // 2) * 3,  # overlapping pairs
        lambda lane: rng.randrange(top + 1),  # arbitrary
        lambda lane: top if lane % 2 else 0,  # memory edges
    )
    pattern = patterns[seed % len(patterns)]
    for lane in range(lanes):
        entry[f"p{lane}"] = pattern(lane)
        entry[f"b{lane}"] = rng.randrange(2)
    return entry, memory


def replay(fragment, program, ports, scratch_size, entry, memory, contract, seed) -> int:
    expected_words, expected_memory = evaluate(fragment, entry, memory)
    machine = ReplayMachine(memory, program, scratch_size)
    scratch = machine.cores[0].scratch
    rng = Random(f"group scratch {seed}")
    scratch[:] = [rng.getrandbits(32) for _ in range(scratch_size)]
    for word in fragment.inputs:
        scratch[ports[word]] = entry[word]
    layout = Layout("group-packet", len(memory), {}, ())
    frame = contract.resolve(layout, memory, scratch, assignment={b: scratch[ports[b]] for b in contract.axes})
    machine.enable_pause = machine.enable_debug = False
    machine.run()
    frame.check_accesses(machine.accesses)
    frame.check(memory, machine.mem, {})
    actual = {word: scratch[ports[word]] for word in fragment.outputs}
    if actual != expected_words or machine.mem != expected_memory:
        raise ValueError(f"seed {seed}: program output differs from the spec")
    if machine.cycle != len(program):
        raise ValueError(f"seed {seed}: program did not run all {len(program)} bundles")
    return machine.cycle


def issue_counts(program) -> dict:
    counts = Counter()
    for bundle in program:
        counts.update({engine: len(slots) for engine, slots in bundle.items()})
    return {engine: counts[engine] for engine in ENGINES}


def build(
    profile: str, *, lanes: int = 8, cases: int = 256, allow_packet: bool = True, layout: str = "compact"
) -> dict:
    from scripts.research.spec_packet_choice import compile_choices

    caps = FULL if profile == "full" else HALF
    fragment, ports, size = group_word(lanes, layout)
    contract = group_memory(ports, lanes)
    result, program = compile_choices(
        fragment,
        ports,
        contract,
        size,
        caps,
        boolean_inputs=frozenset(f"b{lane}" for lane in range(lanes)),
        allow_packet=allow_packet,
    )
    if program is None:
        raise RuntimeError(f"spec lowering failed: {result}")
    literal = compile_literal(fragment, ports, size, caps)
    for seed in range(cases):
        entry, memory = sample(fragment.inputs, seed, lanes)
        replay(fragment, program, ports, size, entry, memory, contract, seed)
        replay(fragment, literal, ports, size, entry, memory, contract, seed)
    return {
        "profile": profile,
        "lanes": lanes,
        "layout": layout,
        "cycles": len(program),
        "issues": issue_counts(program),
        "lower": result.get("lower"),
        "status": result.get("status"),
        "forms": result.get("forms"),
        "packets": result.get("packets"),
        "literal_cycles": len(literal),
        "literal_issues": issue_counts(literal),
        "cases": cases,
        "bundles": program,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--lanes", type=int, default=8)
    parser.add_argument("--cases", type=int, default=256)
    args = parser.parse_args(argv)
    for profile in ("full", "half"):
        row = build(profile, lanes=args.lanes, cases=args.cases)
        row.pop("bundles")
        print(row)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
