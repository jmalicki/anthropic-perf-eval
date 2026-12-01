"""Replay the literal compiler on the warm 880 packet and direct-cover ABIs."""

import argparse
from collections import Counter
from random import Random

from problem import DebugInfo, Machine, SLOT_LIMITS, VLEN
from solver.count_bounds.fragment_memory import EntryWord, FragmentMemory, WordRegion
from solver.count_bounds.literal_fragment import Fragment, Statement, compile_literal, evaluate
from solver.count_bounds.memory_effects import Base, Case, Layout

FULL = {engine: SLOT_LIMITS[engine] for engine in ("alu", "valu", "load", "store", "flow")}
HALF = {"alu": 6, "valu": 3, "load": 1, "store": 1, "flow": 1}


def warm_packet():
    inputs = tuple(f"{port}{lane}" for port in "psb" for lane in range(4))
    outputs = tuple(f"{port}{lane}" for port in "xc" for lane in range(4))
    statements = []
    for lane in range(4):
        left, right, parent = (f"{field}{lane}" for field in ("left", "right", "parent"))
        statements.extend((
            Statement("packet", (left, right, parent), (f"p{lane}",)),
            Statement("xor", (f"x{lane}",), (f"s{lane}", parent)),
            Statement("select", (f"c{lane}",), (f"b{lane}", right, left)),
        ))
    bases = dict(p=31, s=8, b=15, x=32, c=23)
    ports = {f"{port}{lane}": base + 2 * lane for port, base in bases.items() for lane in range(4)}
    return Fragment(inputs, outputs, tuple(statements)), ports, 39


def bank_handoff():
    inputs = ("base",) + tuple(f"{field}{lane}" for field in "hlrq" for lane in range(VLEN))
    outputs = tuple(f"x{lane}" for lane in range(VLEN))
    statements = [Statement("constant", ("one",), immediate=1)]
    for lane in range(VLEN):
        statements.extend((
            Statement("and", (f"bit{lane}",), (f"h{lane}", "one")),
            Statement("select", (f"child{lane}",), (f"bit{lane}", f"r{lane}", f"l{lane}")),
            Statement("xor", (f"x{lane}",), (f"h{lane}", f"child{lane}")),
        ))
    statements.extend((
        Statement("offset", ("bank",), ("base",), immediate=-1),
        Statement("add", ("target",), ("bank", "bit0")),
        Statement("store", (), ("target", *[f"q{lane}" for lane in range(VLEN)])),
    ))
    ports = {word: physical for physical, word in enumerate(inputs + outputs)}
    return Fragment(inputs, outputs, tuple(statements)), ports, len(ports) + 2


def sample(name, inputs, seed):
    rng = Random(seed)
    entry = {word: rng.getrandbits(32) for word in inputs}
    memory = [rng.getrandbits(32) for _ in range(80)]
    if name == "warm-packet":
        for lane, pointer in enumerate(
            ((0, 16, 32, 64), (7, 7, 7, 7), (3, 4, 7, 10))[(seed // 16) % 3]
        ):
            entry[f"p{lane}"] = pointer
            entry[f"b{lane}"] = (seed >> lane) & 1
    else:
        entry["base"] = rng.randrange(1, len(memory) - VLEN + 1)
        entry["h0"] = (entry["h0"] & ~1) | (seed & 1)
    return entry, memory


def memory_contract(name, ports, scratch, memory):
    """Resolve the shared benchmark memory ABI against the actual entry state."""
    if name == "warm-packet":
        pointers = [f"p{lane}" for lane in range(4)]
        contract = FragmentMemory(
            reads={pointer: WordRegion(Base(pointer), VLEN) for pointer in pointers},
            entry_bases={pointer: EntryWord("scratch", ports[pointer]) for pointer in pointers},
        )
        layout = Layout(name, len(memory), {}, ())
        return contract.resolve(layout, memory, scratch), {}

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


def replay_case(fragment, program, ports, scratch_size, entry, memory, *, benchmark=None):
    expected_words, expected_memory = evaluate(fragment, entry, memory)
    machine = ReplayMachine(memory, program, scratch_size)
    scratch = machine.cores[0].scratch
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


FIXTURES = {"warm-packet": warm_packet, "bank-handoff": bank_handoff}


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
