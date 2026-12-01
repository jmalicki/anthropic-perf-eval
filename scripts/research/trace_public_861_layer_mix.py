"""Match depth-three node consumers to frozen reference words and static case operands."""

import argparse
import collections
import hashlib
import json
import random
from pathlib import Path

from scripts.inspect_schedule import slot_effects
from upstream.tests import frozen_problem as f

PIN = "e25422b9281428cbde21b50e12606a9d672e9c34ecf706ed186b18c98572b4d4"
ROUNDS = (3, 14)


def varying_xors(code):
    # Obtain families from two-bundle exits, independently of the runtime input.
    exits = {
        ("jump_indirect", r)
        for r in (802, 801, 804, 799, 803, 805, 806, 1, 3, 2, 5, 0, 4, 6, 7)
    }
    exits.add(("jump", 61848))
    families = collections.defaultdict(list)
    for pc, b in enumerate(code):
        for flow in b.get("flow", []):
            if tuple(flow) in exits:
                families[tuple(flow)].append(pc - 1)
    assert set(families) == exits and all(
        len(starts) == 64 for starts in families.values()
    )
    choices = {}
    for starts in families.values():
        found = 0
        for off in (0, 1):
            for j in range(len(code[starts[0] + off].get("alu", []))):
                ops = {tuple(code[a + off]["alu"][j]) for a in starts}
                if len(ops) == 1:
                    continue
                assert len(ops) == 8 and all(op[0] == "^" for op in ops)
                [operand] = [i for i in range(4) if len({op[i] for op in ops}) > 1]
                assert operand in (2, 3)
                for a in starts:
                    choices[a + off, j] = operand
                found += 1
        assert found == 2
    return choices


def audit(code, varying, seed, packet_sites=None):
    random.seed(seed)
    tree = f.Tree.generate(10)
    inp = f.Input.generate(tree, 256, 16)
    mem = f.build_mem_image(tree, inp)
    reference = {}
    expected = list(f.reference_kernel2(mem[:], reference))[-1]
    # Also accept the bias shared by both XOR operands. The final reference
    # hash XOR may be moved from the previous state into the next node.
    bias = f.HASH_STAGES[-1][1]
    pairs = collections.defaultdict(list)
    for r in ROUNDS:
        for lane in range(256):
            for mask in (0, bias):
                state = reference[r, lane, "val"] ^ mask
                node = reference[r, lane, "node_val"] ^ mask
                pairs[tuple(sorted((state, node)))].append((r, lane, node))
    writers = {}
    observed = {}

    class Tracer(f.Machine):
        def step(self, bundle, core):
            pc = core.pc - 1
            pending = {}
            for engine, slots in bundle.items():
                for j, slot in enumerate(slots):
                    if engine in ("alu", "valu") and slot[0] == "^":
                        for i in range(f.VLEN if engine == "valu" else 1):
                            x, y = (core.scratch[a + i] for a in slot[2:4])
                            for r, lane, node in pairs.get(tuple(sorted((x, y))), ()):
                                assert x != y and (r, lane) not in observed
                                operand = 2 if x == node else 3
                                register = slot[operand] + i
                                src_pc, op, offset, addr, source_slot = writers[
                                    register
                                ]
                                if (
                                    (pc, j) in varying
                                    and engine == "alu"
                                    and operand == varying[pc, j]
                                ):
                                    scheme = "code-selected scratch"
                                    assert op == "^"
                                else:
                                    assert op == "vload" and offset == 2, (
                                        pc,
                                        j,
                                        r,
                                        lane,
                                    )
                                    scheme = "packet field 2"
                                    if packet_sites is not None and r == 14:
                                        packet_sites[lane] = (
                                            src_pc,
                                            "load",
                                            source_slot,
                                        )
                                observed[r, lane] = (scheme, pc, j, src_pc, addr)
                    writes, _ = slot_effects(engine, slot)
                    for addr, width in writes:
                        for i in range(width):
                            memory = (
                                core.scratch[slot[2]] + i
                                if slot[0] == "vload"
                                else None
                            )
                            pending[addr + i] = (pc, slot[0], i, memory, j)
            writers.update(pending)
            return super().step(bundle, core)

    sim = Tracer(mem, code, f.DebugInfo({}))
    sim.enable_pause = False
    sim.run()
    assert (
        sim.cycle == 861
        and sim.mem[mem[6] : mem[6] + 256] == expected[mem[6] : mem[6] + 256]
    )
    result = {}
    for r in ROUNDS:
        counts = collections.Counter()
        addresses = collections.defaultdict(set)
        examples = {}
        for lane in range(256):
            scheme, pc, j, src_pc, addr = observed[r, lane]
            assert scheme == (
                "code-selected scratch" if r == 14 and lane >= 224 else "packet field 2"
            )
            counts[scheme] += 1
            if addr is not None:
                addresses[reference[r, lane, "idx"]].add(addr)
            examples.setdefault(
                scheme, {"item": lane, "xor_pc": pc, "slot": j, "source_pc": src_pc}
            )
        assert all(len(v) == 1 for v in addresses.values())
        result[r] = {
            "counts": dict(counts),
            "examples": examples,
            "node_addresses": {n: next(iter(v)) for n, v in sorted(addresses.items())},
        }
    assert result[3]["node_addresses"] == result[14]["node_addresses"]
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("program", type=Path)
    parser.add_argument(
        "--seeds", type=int, nargs="+", default=[0, 1, 2, 7, 17, 42, 123, 2026]
    )
    args = parser.parse_args()
    code = json.loads(args.program.read_text())["instrs"]
    assert (
        hashlib.sha256(json.dumps(code, separators=(",", ":")).encode()).hexdigest()
        == PIN
    )
    varying = varying_xors(code)
    for seed in args.seeds:
        print(
            json.dumps(
                {"seed": seed, "rounds": audit(code, varying, seed)}, sort_keys=True
            )
        )
