"""Recover 861 and native address-FMA ownership through word-level provenance."""

import argparse
import json
import random
from collections import Counter, defaultdict
from functools import cache
from pathlib import Path

from scripts.inspect_schedule import slot_effects
from scripts.public_hash_trace import key, signatures
from upstream.tests import frozen_problem as machine


def trace(code, seed):
    random.seed(seed)
    tree = machine.Tree.generate(10)
    inputs = machine.Input.generate(tree, 256, 16)
    memory = machine.build_mem_image(tree, inputs)
    reference = {}
    expected = list(machine.reference_kernel2(memory[:], reference))[-1]
    known_hash, _ = signatures(tree, inputs)
    triples = defaultdict(list)
    for rnd in range(16):
        for item in range(256):
            for bias in (0, machine.HASH_STAGES[-1][1]):
                node = reference[rnd, item, "node_val"] ^ bias
                val = reference[rnd, item, "val"] ^ bias
                triples[tuple(sorted((node, val)))].append((rnd, item, node))
    words = [(None, None, (), (), None)]
    latest = [0] * machine.SCRATCH_SIZE
    mem_versions = {}
    reloads = {}
    nonhash = set()
    observations = defaultdict(set)

    class Trace(machine.Machine):
        def step(self, bundle, core):
            pending = {}
            memory_writes = {}
            for engine, slots in bundle.items():
                for j, slot in enumerate(slots):
                    op = slot[0]
                    writes, reads = slot_effects(engine, slot)
                    if engine == "store":
                        for lane in range(8 if op == "vstore" else 1):
                            memory_writes[core.scratch[slot[1]] + lane] = (
                                (core.pc - 1, j, lane),
                                latest[slot[2] + lane],
                            )
                    for dest, width in writes:
                        for lane in range(width):
                            regs = [a + (lane if n > 1 else 0) for a, n in reads]
                            parents = tuple(latest[a] for a in regs)
                            values = tuple(core.scratch[a] for a in regs)
                            address = None
                            if op in ("vload", "load", "load_offset"):
                                address = values[0] + (lane if op == "vload" else 0)
                            token = len(words)
                            if address in mem_versions:
                                reloads[token] = mem_versions[address]
                            words.append(
                                (
                                    (core.pc - 1, engine, j, lane),
                                    op,
                                    parents,
                                    values,
                                    address,
                                )
                            )
                            if (
                                op == "multiply_add"
                                and key(op, *values) not in known_hash
                            ):
                                nonhash.add(token)
                            if op == "^":
                                for rnd, item, node in triples.get(
                                    tuple(sorted(values)), ()
                                ):
                                    if values[0] == values[1]:
                                        raise ValueError("ambiguous node operand")
                                    observations[rnd, item].add(
                                        parents[values.index(node)]
                                    )
                            pending[dest + lane] = token
            mem_versions.update(memory_writes)
            for a, tok in pending.items():
                latest[a] = tok
            super().step(bundle, core)

    sim = Trace(memory, code, machine.DebugInfo({}))
    sim.enable_pause = False
    sim.run()
    start = memory[6]
    if (
        sim.mem[start : start + 256] != expected[start : start + 256]
        or len(observations) != 4096
    ):
        raise ValueError("missing output or node observations")
    if any(len(p) != 1 for p in observations.values()):
        raise ValueError("a lane/round has ambiguous node provenance")

    @cache
    def payload(token):
        _, op, parents, values, address = words[token]
        if address is not None:
            return token
        if op in ("select", "vselect"):
            return payload(parents[1 if values[0] else 2])
        if op == "vbroadcast":
            return payload(parents[0])
        biases = (
            (0, machine.HASH_STAGES[-1][1]) if op == "^" else (0,) if op == "+" else ()
        )
        for i, value in enumerate(values):
            if value in biases:
                return payload(parents[1 - i])
        return None

    @cache
    def roots(token):
        _, op, parents, values, address = words[token]
        if token in nonhash or address is not None:
            return frozenset([token])
        if not parents or op == "multiply_add":
            return frozenset()
        if op in ("select", "vselect"):
            parents = (parents[0], parents[1 if values[0] else 2])
        return frozenset().union(*(roots(p) for p in parents))

    ownership = defaultdict(set)
    directly_from_memory = Counter()
    pointer_fields = defaultdict(Counter)
    examples = {}
    table_maps = defaultdict(lambda: defaultdict(set))
    for (rnd, item), versions in sorted(observations.items()):
        load = payload(next(iter(versions)))
        if load is None:
            continue
        location, _, parents, _, address = words[load]
        pointer = parents[0]
        origins = roots(pointer)
        for t in origins & nonhash:
            ownership[t].add(rnd)
        if words[pointer][4] is not None:
            directly_from_memory[rnd] += 1
            if pointer in reloads:
                store, stored = reloads[pointer]
                if words[stored][1] == "vload":
                    field = words[stored][0][3]
                    pointer_fields[rnd][field] += 1
                    if item == 0:
                        examples[f"round{rnd}_routing"] = {
                            "routing_store": store,
                            "stored_packet_field": words[stored],
                            "reload": words[pointer],
                        }

        if rnd in (3, 5, 14) and words[pointer][1] == "multiply_add":
            table_maps[rnd][reference[rnd, item, "idx"]].add(
                words[load][3][0] - memory[5]
            )
        if item == 0:
            examples[rnd] = {
                "load": location,
                "address": address,
                "pointer": words[pointer],
            }
    roles = Counter(tuple(sorted(v)) for v in ownership.values())
    return {
        "cycles": sim.cycle,
        "nonhash_fma_lanes": len(nonhash),
        "lookup_rounds_by_fma_count": {str(k): v for k, v in sorted(roles.items())},
        "direct_memory_pointer_lanes": dict(directly_from_memory),
        "lane0_examples": examples,
        "routed_pointer_packet_fields": dict(pointer_fields),
        "physical_record_offsets": {
            r: {i: sorted(offs) for i, offs in row.items()}
            for r, row in table_maps.items()
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("--seed", type=int, default=1)
    args = parser.parse_args()
    print(
        json.dumps(
            trace(json.loads(args.kernel.read_bytes())["instrs"], args.seed), indent=2
        )
    )
