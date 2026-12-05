"""Check and physically replay c + (-1)*x -> c - x on the native address packs."""

import argparse
import json
import random
from collections import Counter, defaultdict
from hashlib import sha256
from pathlib import Path

from check import MASK, SSA_SHA, TAPE_SHA, check, dest, operand

import problem
from scripts.inspect_schedule import slot_effects
from upstream import problem as frozen


def digest(tape):
    return sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest()


def candidate_sites(ssa):
    """Match only a full-width broadcast of an exact scalar literal."""
    literals = set()
    broadcasts = {}
    sites = []
    for op in ssa["ssa_ops"]:
        shape = op["engine"], op["opcode"]
        srcs = op["srcs"]
        if (
            shape in (("load", "const"), ("load", "const_choice"))
            and (srcs[0]["Imm"] & MASK) == MASK
        ):
            literals.add(dest(op))
        elif shape == ("valu", "vbroadcast"):
            [scalar] = map(operand, srcs)
            if scalar in literals:
                broadcasts[dest(op)] = scalar
        elif shape == ("valu", "multiply_add"):
            x, y, offset = map(operand, srcs)
            if y in broadcasts:
                sites.append((op, x, y, offset))
            elif x in broadcasts:
                sites.append((op, y, x, offset))
    return literals, broadcasts, sites


def specialize(archive):
    raw = (archive / "native.ssa.json").read_bytes()
    check(sha256(raw).hexdigest() == SSA_SHA, "different native SSA")
    ssa = json.loads(raw)
    tape = json.loads((archive / "native.kernel.json").read_bytes())["instrs"]
    check(digest(tape) == TAPE_SHA, "different native tape")
    defs = {dest(op): op for op in ssa["ssa_ops"] if op["dest"]}
    literals, broadcasts, sites = candidate_sites(ssa)

    def address(reg):
        number, width = reg
        return ssa["vreg_to_addr"][
            f"VReg {{ id: {number}, width: {width.capitalize()} }}"
        ]

    def bind(op, engine, exact):
        tick = op["cycle"]
        matches = [
            i for i, slot in enumerate(tape[tick].get(engine, [])) if slot == exact
        ]
        check(len(matches) == 1, f"unbound operation {op['id']}")
        return tick, engine, matches[0]

    scalar_key = {v: bind(defs[v], "load", ["const", address(v), -1]) for v in literals}
    broadcast_key = {
        v: bind(defs[v], "valu", ["vbroadcast", address(v), address(scalar)])
        for v, scalar in broadcasts.items()
    }
    replacements = {}
    multiplier = {}
    for op, x, minus_one, offset in sites:
        out = address(dest(op))
        old = ["multiply_add", out, *map(address, map(operand, op["srcs"]))]
        key = bind(op, "valu", old)
        replacements[key] = ["-", out, address(offset), address(x)]
        multiplier[key] = (
            broadcast_key[minus_one],
            set(range(address(minus_one), address(minus_one) + 8)),
        )

    # Use physical reaching versions. A freed scratch word can hold another
    # application's literal at a later date. Reads within a bundle see the old word.
    readers = defaultdict(set)
    last = {}
    for tick, bundle in enumerate(tape):
        writes = {}
        for engine, slots in bundle.items():
            for i, slot in enumerate(slots):
                key = tick, engine, i
                if key in multiplier:
                    proved, words = multiplier[key]
                    check(
                        all(last.get(word) == proved for word in words),
                        "multiplier physical version differs",
                    )
                if key in broadcast_key.values():
                    vector = next(
                        reg for reg, binding in broadcast_key.items() if binding == key
                    )
                    scalar = broadcasts[vector]
                    check(
                        last.get(address(scalar)) == scalar_key[scalar],
                        "broadcast scalar version differs",
                    )
                next_writes, reads = slot_effects(engine, replacements.get(key, slot))
                for start, count in reads:
                    for word in range(start, start + count):
                        readers[last.get(word)].add(key)
                for start, count in next_writes:
                    for word in range(start, start + count):
                        check(word not in writes, "ambiguous same-bundle write")
                        writes[word] = key
        last.update(writes)

    dead = {key for key in broadcast_key.values() if not readers[key]}
    dead.update(key for key in scalar_key.values() if readers[key] <= dead)
    result = []
    for tick, bundle in enumerate(tape):
        changed = {}
        for engine, slots in bundle.items():
            kept = [
                replacements.get((tick, engine, i), slot)
                for i, slot in enumerate(slots)
                if (tick, engine, i) not in dead
            ]
            if kept:
                changed[engine] = kept
        result.append(changed)
    return tape, result, [op["id"] for op, *_ in sites], sorted(dead)


def verify(old, new):
    trials = []
    for abi in (frozen, problem):
        for seed in (123, 9241):
            random.seed(seed)
            tree = abi.Tree.generate(10)
            inp = abi.Input.generate(tree, 256, 16)
            initial = abi.build_mem_image(tree, inp)
            expected = initial.copy()
            for _ in abi.reference_kernel2(expected, {}):
                pass
            outputs = []
            cycles = []
            for tape in (old, new):
                machine = abi.Machine(
                    initial, tape, abi.DebugInfo(scratch_map={}), n_cores=1
                )
                machine.enable_debug = machine.enable_pause = False
                machine.run()
                outputs.append(machine.mem)
                cycles.append(machine.cycle)
            first = initial[6]
            check(outputs[0] == outputs[1], "full memory differs")
            check(
                outputs[1][first : first + 256] == expected[first : first + 256],
                "reference values differ",
            )
            trials.append(
                {
                    "header": initial[4],
                    "seed": seed,
                    "old_cycles": cycles[0],
                    "new_cycles": cycles[1],
                }
            )
    return trials


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    old, new, sites, dead = specialize(args.archive)

    def issues(tape):
        count = Counter()
        for bundle in tape:
            for engine, slots in bundle.items():
                count[engine] += len(slots)
        return dict(count)

    result = {
        "ssa_sha256": SSA_SHA,
        "original": {"sha256": TAPE_SHA, "issues": issues(old)},
        "specialized": {"sha256": digest(new), "issues": issues(new)},
        "ssa_sites": sites,
        "removed_physical_slots": dead,
        "replay": verify(old, new),
    }
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
