"""An optimistic, seed-specific D5–D9 donor cone on the frozen public tapes."""

import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import random

from scripts.inspect_schedule import slot_effects
from scripts.public_hash_trace import key, signatures
from scripts.research.ssa_slot_cut import backward_reach, work
from upstream.tests import frozen_problem as frozen

PINS = {
    861: "e25422b9281428cbde21b50e12606a9d672e9c34ecf706ed186b18c98572b4d4",
    864: "3f4cc919d7c5b05d105b5e41ba2ea3502020a03ec1318388a1138718abf2d4f1",
}
TAIL = {"tail lazy XOR", "tail true from e^C5", "tail true from shift^C5", "tail restore lazy"}
EARLY = {"branch lazy bit", "branch true bit", "branch negative offset"}
NODE = {"node true and raw", "node lazy and encoded"}


def closure(parents, roots, free):
    return backward_reach(parents, (root for root in roots if root is not None), free)[0]


def donated_counts(nodes):
    issued = {node[:3] for node in nodes}
    result = work(issued)
    result["arith"] = sum(node[1] in ("alu", "valu") for node in nodes)
    return result


def trace(instrs, score, seed):
    state = random.getstate()
    try:
        random.seed(seed)
        tree = frozen.Tree.generate(10)
        inputs = frozen.Input.generate(tree, 256, 16)
    finally:
        random.setstate(state)
    memory = frozen.build_mem_image(tree, inputs)
    reference = {}
    final = list(frozen.reference_kernel2(memory.copy(), reference))[-1]
    expected, _ = signatures(tree, inputs)
    parents, dependent, load_address = {}, {}, {}
    heads, tails, early, d10_nodes = defaultdict(set), defaultdict(set), set(), defaultdict(set)
    scratch_version, memory_version = {}, {}
    tick = 0
    value_start = memory[6]

    def record(token, uses, reads_initial_value=False):
        if token in parents:
            raise ValueError("duplicate version")
        uses = tuple(use for use in uses if use is not None)
        parents[token] = uses
        dependent[token] = reads_initial_value or any(dependent[use] for use in uses)

    class Machine(frozen.Machine):
        def step(self, bundle, core):
            nonlocal tick
            scratch_pending, memory_pending = {}, {}
            for engine, slots in bundle.items():
                for index, slot in enumerate(slots):
                    opcode = slot[0]
                    writes, reads = slot_effects(engine, slot)
                    position = (tick, engine, index)
                    if engine == "store":
                        _, address, source = slot
                        for lane in range(frozen.VLEN if opcode == "vstore" else 1):
                            token = (*position, lane)
                            record(token, (scratch_version.get(address), scratch_version.get(source + lane)))
                            memory_pending[core.scratch[address] + lane] = token
                        continue
                    for dest, width in writes:
                        for lane in range(width):
                            token = (*position, lane)
                            regs = [a + (lane if n > 1 else 0) for a, n in reads]
                            args = tuple(core.scratch[a] for a in regs)
                            uses = [scratch_version.get(a) for a in regs]
                            initial_input = False
                            if engine == "load" and opcode != "const":
                                address = args[0] + (lane if opcode == "vload" else 0)
                                stored = memory_version.get(address)
                                initial_input = stored is None and value_start <= address < value_start + 256
                                load_address[token] = (address, uses[0], opcode, lane)
                                uses.append(stored)
                            if opcode in ("select", "vselect"):
                                uses = [uses[0], uses[1 if args[0] else 2]]
                            record(token, uses, initial_input)
                            scratch_pending[dest + lane] = token
                            if engine not in ("alu", "valu"):
                                continue
                            for name, rnd, item in expected.get(key(opcode, *args), ()):
                                cell = rnd, item
                                if name == "head FMA":
                                    raw = reference[rnd, item, "val"] ^ reference[rnd, item, "node_val"]
                                    index_of_input, = [i for i, arg in enumerate(args[:2]) if arg == raw]
                                    heads[cell].add(uses[index_of_input])
                                if name in TAIL:
                                    tails[cell].add(token)
                                if name in EARLY and rnd < 5:
                                    early.add(token)
                                if name in NODE and rnd == 10:
                                    node = reference[rnd, item, "node_val"]
                                    if name == "node lazy and encoded":
                                        node ^= frozen.HASH_STAGES[-1][1]
                                    index_of_node, = [i for i, arg in enumerate(args) if arg == node]
                                    d10_nodes[item].add(uses[index_of_node])
            super().step(bundle, core)
            scratch_version.update(scratch_pending)
            memory_version.update(memory_pending)
            tick += 1

    machine = Machine(memory, instrs, frozen.DebugInfo({}))
    machine.enable_pause = machine.enable_debug = False
    machine.run()
    if machine.cycle != score or machine.mem[value_start:value_start + 256] != final[value_start:value_start + 256]:
        raise ValueError("donor score or reference output differs")

    cells = {(rnd, item) for rnd in range(16) for item in range(256)}
    if heads.keys() != cells or any(len(hits) != 1 or None in hits for hits in heads.values()):
        raise ValueError("head-input observations are incomplete or ambiguous")
    if tails.keys() != cells:
        raise ValueError("hash live-out observations are incomplete")
    hash_outputs = set().union(*tails.values())
    pre_d5 = closure(parents, set().union(*(hits for (rnd, _), hits in heads.items() if rnd < 5)),
                     hash_outputs) | early
    side = {node for node in parents if not dependent[node]}
    roots = set().union(*(hits for (rnd, _), hits in heads.items() if 5 <= rnd <= 9))
    if len(roots) != 5 * 256:
        raise ValueError("expected distinct D5–D9 mix words")

    address_roots = set()
    d10_formats = Counter()
    for item, matches in d10_nodes.items():
        addr = memory[4] + reference[10, item, "idx"]
        reaching = closure(parents, matches, hash_outputs)
        reads = {load_address[node][1:] for node in reaching if node in load_address
                 and load_address[node][0] == addr}
        if len(reads) == 1:
            (start, opcode, offset), = reads
            if start is not None:
                address_roots.add(start)
                d10_formats[f"{opcode}:{offset}"] += 1
    if len(address_roots) != 256 or sum(d10_formats.values()) != 256:
        raise ValueError("D10 address producers are incomplete or ambiguous")

    stops = pre_d5 | hash_outputs
    paid = closure(parents, roots, stops | side)
    with_address = closure(parents, roots | address_roots, stops | side)
    protected = (*range(memory[5]), *range(value_start + 256, len(memory)))
    changed = sum(machine.mem[i] != memory[i] for i in protected)
    return {"seed": seed, "cycles": machine.cycle, "mix_words": len(roots),
            "d10_starts": len(address_roots), "d10_read_formats": d10_formats,
            "warm_mix_only": donated_counts(paid),
            "warm_with_d10_starts": donated_counts(with_address),
            "charged_with_setup_candidate": donated_counts(closure(parents, roots | address_roots, stops)),
            "protected_words_changed": changed}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("--score", required=True, type=int, choices=PINS)
    parser.add_argument("--seeds", type=int, nargs="+", default=[1, 123, 9241])
    args = parser.parse_args()
    instrs = json.loads(args.kernel.read_bytes())["instrs"]
    sha = hashlib.sha256(json.dumps(instrs, separators=(",", ":")).encode()).hexdigest()
    if sha != PINS[args.score]:
        raise ValueError("wrong donor")
    print(json.dumps({"instruction_sha256": sha, "runs": [trace(instrs, args.score, seed)
                                                          for seed in args.seeds]}, indent=2))


if __name__ == "__main__":
    main()
