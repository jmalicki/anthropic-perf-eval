"""Enumerate live affine predicate encodings on both benchmark headers."""

import argparse
from pathlib import Path
from scripts.research.affine_select_repack import (
    ZERO,
    affine_add,
    affine_terms,
    arithmetic_options,
    issue,
    layouts,
    phased_slots,
    read_json,
)
from scripts.research.constant_splat_calendar import operations, source_slots
from verification.kernel_dataflow import _WrittenMemory
from verification.memory_alias import AliasTerms
from problem import SCRATCH_SIZE, VLEN


def scaled(terms, form, scratch, slot, zero_intercept):
    _, dest, p, a, b = slot
    pvalues = scratch[p : p + VLEN]
    if not all(terms.is_bool(x) for x in pvalues):
        return set()
    pforms = [form(x) for x in pvalues]
    anchor = next(((lane, atom) for lane, (_, xs) in enumerate(pforms) for atom, w in xs if w == 1), None)
    if anchor is None:
        return set()
    lane, atom = anchor
    deltas = [
        affine_add(form(a), form(b), -1) for a, b in zip(scratch[a : a + VLEN], scratch[b : b + VLEN], strict=True)
    ]
    candidate_offsets = range(SCRATCH_SIZE - VLEN + 1)
    forms = list(map(form, scratch))
    recipes = set()
    base = [form(x) for x in scratch[b : b + VLEN]]
    vector_forms = None
    for i in candidate_offsets:
        scale = dict(forms[i + lane][1]).get(atom, 0)
        if scale == 0:
            continue
        q = [affine_add(y, x, -scale) for x, y in zip(pforms, forms[i : i + VLEN], strict=True)]
        if any(x[1] for x in q) or scale == 1 and all(x == ZERO for x in q):
            continue
        offsets = [x[0] for x in q]
        if zero_intercept and any(offsets):
            continue
        for d in candidate_offsets:
            if affine_add(ZERO, forms[d], scale) != deltas[0]:
                continue
            if all(affine_add(ZERO, x, scale) == y for x, y in zip(forms[d : d + VLEN], deltas, strict=True)):
                addend = tuple(affine_add(x, y, -c) for x, y, c in zip(base, forms[d : d + VLEN], offsets, strict=True))
                if vector_forms is None:
                    vector_forms = {}
                    for addr in candidate_offsets:
                        vector_forms.setdefault(tuple(forms[addr : addr + VLEN]), addr)
                if addend in vector_forms:
                    recipes.add(("multiply_add", dest, i, d, vector_forms[addend]))
    return recipes


def census(tape, zero_intercept):
    ops = operations(source_slots(tape))
    results = {}
    for k, layout in enumerate(layouts(tape)):
        terms = AliasTerms()
        form = affine_terms(terms)
        memory = _WrittenMemory(terms, layout.header())
        scratch = [terms.const(0)] * SCRATCH_SIZE
        for tick, slots in phased_slots(ops, [op.cycle for op in ops]):
            for op in slots:
                if op.engine == "flow" and op.slot[0] == "vselect":
                    result = scaled(terms, form, scratch, op.slot, zero_intercept)
                    direct = arithmetic_options(terms, form, scratch, op.slot)
                    if k == 0:
                        results[op.index] = (tick, op.slot, result, direct)
                    else:
                        results[op.index][2].intersection_update(result)
                        results[op.index][3].intersection_update(direct)
            issue(terms, memory, scratch, slots)
    new = [(i, tick, v, sorted(s), len(d)) for i, (tick, v, s, d) in results.items() if s]
    print(
        "tracked",
        len(results),
        "scaled sites",
        len(new),
        "new distinct site count",
        sum(d == 0 for i, tick, v, s, d in new),
    )
    for row in new:
        print(row)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tape", type=Path)
    parser.add_argument("--zero-intercept", action="store_true")
    args = parser.parse_args()
    census(read_json(args.tape), args.zero_intercept)
