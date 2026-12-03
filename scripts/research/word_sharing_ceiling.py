"""Bound fixed-expression arithmetic sharing using distinct observed machine words."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
from random import Random

from upstream.tests import frozen_problem as frozen


@dataclass(frozen=True)
class Word:
    arithmetic: bool
    inputs: tuple[int, ...]


def word_graph(tape):
    """Assign a version to every written word. Reads see the state before the tick."""
    from scripts.research.constant_issue_repair import checked_ops
    from scripts.research.physical_operand_sharing import operand_dialect

    rows = [[] for _ in tape["instrs"]]
    for op in checked_ops(tape):
        rows[op.cycle].append(op)
    versions = [0] * frozen.SCRATCH_SIZE
    words = [Word(False, ())]
    roots = set()
    outputs = []
    for row in rows:
        writes = {}
        for op in row:
            operands = [versions[a : a + w] for _, _, a, w in operand_dialect(op.engine, op.slot)]
            if op.engine in ("load", "store"):
                # Preserve the addresses of all memory events and all stored words.
                roots.update(word for group in operands for word in group)
            for lane, addr in enumerate(op.writes):
                if addr in writes:
                    raise ValueError(f"two concurrent writes to scratch word {addr}")
                writes[addr] = len(words)
                inputs = tuple(group[0 if len(group) == 1 else lane] for group in operands)
                words.append(Word(op.engine in ("alu", "valu"), inputs))
        outputs.append(tuple(writes))
        for addr, version in writes.items():
            versions[addr] = version
    return words, roots, outputs


def trace(tape, outputs, layout, seed):
    rng = Random(seed)
    tree = frozen.Tree(layout.forest_height, [rng.randrange(1 << 30) for _ in range(layout.n_nodes)])
    inp = frozen.Input(
        [0] * layout.batch_size, [rng.randrange(1 << 30) for _ in range(layout.batch_size)], layout.rounds
    )
    vm = frozen.Machine(frozen.build_mem_image(tree, inp), tape["instrs"], frozen.DebugInfo({}))
    core = vm.cores[0]
    values = [0]
    for bundle, dests in zip(tape["instrs"], outputs, strict=True):
        vm.step(bundle, core)
        values.extend(core.scratch[i] for i in dests)
    return values


def sharing_bound(words, roots, classes, constant):
    """Close necessary inputs shared by every possible producer of each needed class."""
    common_inputs = {}
    free = set()
    for word, group, stable in zip(words, classes, constant, strict=True):
        # A constant literal can supply its word without operands, even when
        # the word only appears constant because the samples missed variation.
        requirements = set() if stable else {classes[i] for i in word.inputs}
        # A class's first producer cannot already consume a word of that class.
        if group in requirements:
            continue
        if stable or not word.arithmetic:
            free.add(group)
        if group in common_inputs:
            common_inputs[group].intersection_update(requirements)
        else:
            common_inputs[group] = requirements
    needed = {classes[i] for i in roots}
    pending = list(needed)
    while pending:
        for dependency in common_inputs[pending.pop()] - needed:
            needed.add(dependency)
            pending.append(dependency)
    return len(needed - free)


def measure(tape, samples, first_seed=0):
    from verification.memory_alias import MemLayout

    if samples < 1:
        raise ValueError("at least one sample is required")
    layout = MemLayout.from_metadata(tape, require_complete=True)
    words, roots, outputs = word_graph(tape)
    classes = [0] * len(words)
    constant = [True] * len(words)
    checkpoints = {}
    for run in range(samples):
        values = trace(tape, outputs, layout, first_seed + run)
        if run == 0:
            initial = values
        else:
            constant = [same and a == b for same, a, b in zip(constant, initial, values, strict=True)]
        # Exact tuple interning: differing on any observed input separates the words forever.
        ids = {}
        classes = [ids.setdefault(pair, len(ids)) for pair in zip(classes, values, strict=True)]
        count = run + 1
        if count & (count - 1) == 0 or count == samples:
            checkpoints[count] = sharing_bound(words, roots, classes, constant)
    return sum(word.arithmetic for word in words), checkpoints


def main():
    from scripts.research.affine_select_repack import read_json
    from scripts.research.constant_issue_repair import instruction_digest

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("--samples", type=int, default=64)
    parser.add_argument("--first-seed", type=int, default=0)
    args = parser.parse_args()
    tape = read_json(args.kernel)
    total, checkpoints = measure(tape, args.samples, args.first_seed)
    print(f"Instruction SHA-256 {instruction_digest(tape['instrs'])}")
    print(f"Source arithmetic lanes {total}")
    for samples, lower in checkpoints.items():
        print(f"{samples} samples: at least {lower} arithmetic lanes, at most {total - lower} removable")


if __name__ == "__main__":
    main()
