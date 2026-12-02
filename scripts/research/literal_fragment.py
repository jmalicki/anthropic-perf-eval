"""Replay the literal compiler on the warm 880 packet and direct-cover ABIs."""

import argparse
from collections import Counter
from random import Random

from solver.count_bounds.fragment_memory import EntryWord, FragmentMemory, WordRegion
from solver.count_bounds.literal_fragment import Fragment, Statement, compile_literal, evaluate
from solver.count_bounds.memory_effects import Base, Case, Layout
from upstream.tests.frozen_problem import DebugInfo, Machine, SLOT_LIMITS, VLEN

FULL = {engine: SLOT_LIMITS[engine] for engine in ("alu", "valu", "load", "store", "flow")}
HALF = {"alu": 6, "valu": 3, "load": 1, "store": 1, "flow": 1}


def warm_interface():
    inputs = tuple(f"{port}{lane}" for port in "psb" for lane in range(4))
    outputs = tuple(f"{port}{lane}" for port in "xc" for lane in range(4))
    bases = dict(p=31, s=8, b=15, x=32, c=23)
    ports = {f"{port}{lane}": base + 2 * lane for port, base in bases.items() for lane in range(4)}
    return inputs, outputs, ports


def warm_word():
    inputs, outputs, ports = warm_interface()
    statements = []
    for lane in range(4):
        pointer = f"p{lane}"
        parent_address = f"parent_address{lane}"
        child_address = f"child_address{lane}"
        parent = f"parent{lane}"
        statements.extend(
            (
                Statement("offset", (parent_address,), (pointer,), immediate=2),
                Statement("add", (child_address,), (pointer, f"b{lane}")),
                Statement("load", (parent,), (parent_address,)),
                Statement("load", (f"c{lane}",), (child_address,)),
                Statement("xor", (f"x{lane}",), (f"s{lane}", parent)),
            )
        )
    return Fragment(inputs, outputs, tuple(statements)), ports, 39


def warm_packet():
    inputs, outputs, ports = warm_interface()
    statements = []
    for lane in range(4):
        left, right, parent = (f"{field}{lane}" for field in ("left", "right", "parent"))
        statements.extend(
            (
                Statement("packet", (left, right, parent), (f"p{lane}",)),
                Statement("xor", (f"x{lane}",), (f"s{lane}", parent)),
                Statement("select", (f"c{lane}",), (f"b{lane}", right, left)),
            )
        )
    return Fragment(inputs, outputs, tuple(statements)), ports, 39


def bank_handoff():
    inputs = ("base",) + tuple(f"{field}{lane}" for field in "hlrq" for lane in range(VLEN))
    outputs = tuple(f"x{lane}" for lane in range(VLEN))
    statements = [Statement("constant", ("one",), immediate=1)]
    for lane in range(VLEN):
        statements.extend(
            (
                Statement("and", (f"bit{lane}",), (f"h{lane}", "one")),
                Statement("select", (f"child{lane}",), (f"bit{lane}", f"r{lane}", f"l{lane}")),
                Statement("xor", (f"x{lane}",), (f"h{lane}", f"child{lane}")),
            )
        )
    statements.extend(
        (
            Statement("offset", ("bank",), ("base",), immediate=-1),
            Statement("add", ("target",), ("bank", "bit0")),
            Statement("store", (), ("target", *[f"q{lane}" for lane in range(VLEN)])),
        )
    )
    ports = {word: physical for physical, word in enumerate(inputs + outputs)}
    return Fragment(inputs, outputs, tuple(statements)), ports, len(ports) + 2


def sample(name, inputs, seed):
    rng = Random(seed)
    entry = {word: rng.getrandbits(32) for word in inputs}
    memory = [rng.getrandbits(32) for _ in range(80)]
    if name in ("warm-word", "warm-packet"):
        layouts = ((0, 16, 32, 64), (7, 7, 7, 7), (3, 4, 7, 10), (0, 4, 32, len(memory) - VLEN))
        for lane, pointer in enumerate(layouts[(seed // 16) % len(layouts)]):
            entry[f"p{lane}"] = pointer
            entry[f"b{lane}"] = (seed >> lane) & 1
    else:
        entry["base"] = rng.randrange(1, len(memory) - VLEN + 1)
        entry["h0"] = (entry["h0"] & ~1) | (seed & 1)
    return entry, memory


def warm_memory(ports):
    reads = {}
    readable = []
    entry_bases = {}
    axes = {}
    for lane in range(4):
        pointer = f"p{lane}"
        predicate = f"b{lane}"
        reads[f"parent{lane}"] = WordRegion(Base(pointer, 2), 1)
        reads[f"child{lane}"] = WordRegion(Case(predicate, (Base(pointer), Base(pointer, 1))), 1)
        readable.append(WordRegion(Case(predicate, (Base(pointer, 1), Base(pointer))), 1))
        readable.append(WordRegion(Base(pointer, 3), VLEN - 3))
        entry_bases[pointer] = EntryWord("scratch", ports[pointer])
        axes[predicate] = 2
    return FragmentMemory(reads=reads, readable=tuple(readable), entry_bases=entry_bases, axes=axes)


def memory_contract(name, ports, scratch, memory):
    """Resolve the shared benchmark memory ABI against the actual entry state."""
    if name in ("warm-word", "warm-packet"):
        contract = warm_memory(ports)
        assignment = {bit: scratch[ports[bit]] for bit in contract.axes}
        layout = Layout(name, len(memory), {}, ())
        return contract.resolve(layout, memory, scratch, assignment=assignment), {}

    if name == "bank-handoff":
        base = Case("odd", (Base("base", -1), Base("base")))
        contract = FragmentMemory(
            writes={"cover": WordRegion(base, VLEN)},
            entry_bases={"base": EntryWord("scratch", ports["base"])},
            axes={"odd": 2},
        )
        layout = Layout(name, len(memory), {}, ((0, len(memory)),))
        parity = scratch[ports["h0"]] & 1
        payload = [scratch[ports[f"q{lane}"]] for lane in range(VLEN)]
        return contract.resolve(layout, memory, scratch, assignment={"odd": parity}), {
            "cover": payload,
        }

    raise ValueError(f"unknown memory contract: {name}")


class TrackedMemory(list):
    """Record actual simulator memory accesses without decoding the ISA."""

    def __init__(self, words):
        super().__init__(words)
        self.reads = []
        self.writes = []

    def __getitem__(self, address):
        self.reads.append(address)
        return super().__getitem__(address)

    def __setitem__(self, address, value):
        self.writes.append(address)
        super().__setitem__(address, value)


class ReplayMachine(Machine):
    def __init__(self, memory, program, scratch_size):
        super().__init__(memory, program, DebugInfo({}), scratch_size=scratch_size)
        self.mem = TrackedMemory(self.mem)
        self.accesses = []

    def step(self, instr, core):
        self.mem.reads.clear()
        self.mem.writes.clear()
        super().step(instr, core)
        self.accesses.append((tuple(self.mem.reads), tuple(self.mem.writes)))


def replay_case(fragment, program, ports, scratch_size, entry, memory, *, benchmark=None, seed=None):
    expected_words, expected_memory = evaluate(fragment, entry, memory)
    machine = ReplayMachine(memory, program, scratch_size)
    scratch = machine.cores[0].scratch
    if seed is not None:
        rng = Random(f"literal scratch {seed}")
        scratch[:] = [rng.getrandbits(32) for _ in range(scratch_size)]
    for word in fragment.inputs:
        scratch[ports[word]] = entry[word]
    if benchmark:
        frame, payloads = memory_contract(benchmark, ports, scratch, memory)
    machine.run()
    if benchmark:
        frame.check_accesses(machine.accesses)
        frame.check(memory, machine.mem, payloads)
    assert {word: scratch[ports[word]] for word in fragment.outputs} == expected_words
    assert machine.mem == expected_memory
    assert machine.cycle == len(program)


def run(name, cases):
    fragment, ports, scratch_size = FIXTURES[name]()
    results = {}
    for profile, capacities in (("full", FULL), ("half", HALF)):
        program = compile_literal(fragment, ports, scratch_size, capacities)
        for seed in range(cases):
            entry, memory = sample(name, fragment.inputs, seed)
            replay_case(fragment, program, ports, scratch_size, entry, memory, benchmark=name)
        counts = Counter()
        for bundle in program:
            counts.update({engine: len(slots) for engine, slots in bundle.items()})
        results[profile] = (len(program), tuple(counts[engine] for engine in FULL))
    return results


FIXTURES = {
    "warm-word": warm_word,
    "warm-packet": warm_packet,
    "bank-handoff": bank_handoff,
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("benchmark", choices=FIXTURES)
    parser.add_argument("--cases", type=int, default=4096)
    args = parser.parse_args()
    if args.cases < 1:
        parser.error("--cases must be positive")
    print(run(args.benchmark, args.cases))


if __name__ == "__main__":
    main()
