"""Re-encode literal broadcasts from already resident uniform vectors on a physical calendar."""

import argparse
from collections import defaultdict
from itertools import groupby, product
import json
from pathlib import Path

from problem import SCRATCH_SIZE, VLEN
from scripts.output_paths import require_distinct_outputs
from scripts.research.affine_select_repack import issue, read_json
from scripts.research.constant_issue_repair import (
    checked_layouts,
    checked_ops,
    common_literal,
    instruction_digest,
    verify_reference,
)
from verification.kernel_dataflow import _WrittenMemory
from verification.memory_alias import AliasTerms

MASK = (1 << 32) - 1


def recipes(a, b):
    yield "+", (a + b) & MASK
    yield "-", (a - b) & MASK
    if b < 32:
        yield "<<", (a << b) & MASK
    yield "*", (a * b) & MASK
    yield "^", a ^ b
    yield "&", a & b
    yield "|", a | b
    yield ">>", a >> b


def find_recipe(pool, target):
    for a, b in product(pool, repeat=2):
        for opcode, value in recipes(a, b):
            if value == target:
                return opcode, (a, b)
    for a, b, c in product(pool, repeat=3):
        if (a * b + c) & MASK == target:
            return "multiply_add", (a, b, c)
    return None


def uniform_inputs(states, writers, vector_bases):
    by_value = {}
    for base in sorted(vector_bases):
        word = common_literal(states, base)
        if word is None:
            continue
        # A vector definition supplies the complete operand. Removing a scalar
        # literal later cannot invalidate any of these new reads.
        if all(
            writers.get(base + lane) == writers[base] and common_literal(states, base + lane) == word
            for lane in range(1, VLEN)
        ):
            by_value.setdefault(word, base)
    return by_value


def transform(tape):
    ops = checked_ops(tape)
    states = []
    for layout in checked_layouts(tape):
        terms = AliasTerms()
        states.append((terms, _WrittenMemory(terms, layout.header()), [terms.const(0)] * SCRATCH_SIZE))
    writers, readers = {}, defaultdict(set)
    vector_bases = set()
    candidates = []
    for _, group in groupby(ops, key=lambda op: op.cycle):
        bundle = list(group)
        for op in bundle:
            for address in op.reads:
                readers[writers.get(address)].add(op.index)
            if op.slot[0] == "vbroadcast":
                source = writers.get(op.slot[2])
                value = common_literal(states, op.slot[2])
                if source is None or ops[source].slot[0] not in ("const", "add_imm") or value is None:
                    continue
                pool = uniform_inputs(states, writers, vector_bases)
                match = find_recipe(pool, value)
                if match:
                    opcode, args = match
                    candidates.append((source, op.index, value, opcode, args, [pool[a] for a in args]))
        for state in states:
            issue(*state, bundle)
        for op in bundle:
            if len(op.writes) == VLEN:
                vector_bases.add(op.writes[0])
            writers.update((address, op.index) for address in op.writes)
    removed = set()
    replacements = {}
    rows = []
    for source, site, value, opcode, args, homes in candidates:
        if readers[source] != {site}:
            continue
        removed.add(source)
        replacements[site] = [opcode, ops[site].slot[1], *homes]
        rows.append(
            dict(
                value=value,
                input_values=args,
                op=opcode,
                scalar_tick=ops[source].cycle,
                retired=ops[source].engine,
                broadcast_tick=ops[site].cycle,
            )
        )
    bundles = [{} for _ in tape["instrs"]]
    for op in ops:
        if op.index not in removed:
            bundles[op.cycle].setdefault(op.engine, []).append(replacements.get(op.index, op.slot))
    candidate = tape | {"instrs": bundles}
    verify_reference(candidate, tape)
    return candidate, rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--write", type=Path)
    args = parser.parse_args()
    tape = read_json(args.input)
    candidate, rows = transform(tape)
    print(
        json.dumps(
            dict(
                source=instruction_digest(tape["instrs"]),
                result=instruction_digest(candidate["instrs"]),
                replacements=rows,
            ),
            indent=2,
        )
    )
    if args.write:
        require_distinct_outputs([args.write], inputs=[args.input])
        args.write.write_text(json.dumps(candidate, separators=(",", ":")) + "\n")


if __name__ == "__main__":
    main()
