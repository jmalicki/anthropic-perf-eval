"""Compose the affine constant recipe with the pinned dual deep-pointer image."""

import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path

from scripts.inspect_schedule import slot_effects
from scripts.research.broadcast_carriers import discover, scalar_witness
from scripts.research.pinned_deep_pointer import combine, prove_recurrence, rebase_header7, specialize
from scripts.study_bank_pointer import simulator_check
from solver.count_bounds import affine_constant_views as affine


def compact_addresses(program, graph):
    """Check the original-to-compacted view map using retained physical slots."""
    facts, families = affine.families(graph)
    _, pairs = max(families.items(), key=lambda row: len(row[1]))
    substitutions, removed = affine.cut(facts, pairs, affine.fixed_slots(graph, program), program)
    compacted, _ = affine.compact(program, substitutions, removed)
    addresses = {0: 0}
    for tick, bundle in enumerate(program):
        for engine, slots in bundle.items():
            retained = [(i, slot) for i, slot in enumerate(slots) if (tick, engine, i) not in removed]
            for (i, slot), other in zip(retained, compacted[tick].get(engine, ()), strict=True):
                writes, reads = slot_effects(engine, slot)
                nwrites, nreads = slot_effects(engine, other)
                if (substitution := substitutions.get((tick, engine, i))) is not None:
                    replaced = {substitution[0], 4}
                    reads = [item for j, item in enumerate(reads, 2) if j not in replaced]
                    nreads = [item for j, item in enumerate(nreads, 2) if j not in replaced]
                for (old, width), (new, new_width) in zip(writes + reads, nwrites + nreads, strict=True):
                    if width != new_width:
                        raise ValueError("affine cover changes a required physical operand width")
                    for lane in range(width):
                        if addresses.setdefault(old + lane, new + lane) != new + lane:
                            raise ValueError("inconsistent compact scratch projection")
    if len(set(addresses.values())) != len(addresses):
        raise ValueError("compact scratch projection aliases distinct source words")
    return addresses


def relocate_edits(source, changed, woven, addresses):
    """Apply only localized edits whose original compacted slots still exist."""

    def translate(slot):
        stop = len(slot) - (slot[0] in ("const", "add_imm"))
        return [slot[0], *(addresses[addr] for addr in slot[1:stop]), *slot[stop:]]

    result = deepcopy(woven)
    for tick, (base, target) in enumerate(zip(source["instrs"], changed["instrs"], strict=True)):
        if set(target) - set(base):
            raise ValueError("site repair added an engine")
        for engine, old in base.items():
            new = target.get(engine, [])
            if old == new:
                continue
            row = result["instrs"][tick][engine]
            if len(old) == len(new):
                for prior, final in zip(old, new, strict=True):
                    if prior != final:
                        row[row.index(translate(prior))] = translate(final)
            else:
                if new:
                    raise ValueError("partial engine deletion is outside this composition")
                for slot in old:
                    row.remove(translate(slot))
            if not row:
                del result["instrs"][tick][engine]
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("kernel", "ssa", "recipe", "out"):
        parser.add_argument(arg, type=Path)
    args = parser.parse_args()
    raw = args.ssa.read_bytes()
    if hashlib.sha256(raw).hexdigest() != "fce038573bfec9b82705babd42e80711b374167608e3097f7bed659fdca941d1":
        parser.error("expected the pinned graded 895 SSA")
    kernel = json.loads(args.kernel.read_text())
    graph = json.loads(raw)
    recipe = json.loads(args.recipe.read_text())
    affine_kernel, _ = affine.materialize(kernel, graph, recipe=recipe)
    woven, _ = scalar_witness(affine_kernel, *discover(affine_kernel))
    addresses = compact_addresses(kernel["instrs"], graph)
    prove_recurrence()
    seven, changes, _ = specialize(rebase_header7(kernel, graph)[0], graph)
    eight, changes8, _ = specialize(kernel, graph)
    if not changes or changes != changes8:
        raise ValueError("different realized forwarding set across the two layouts")
    arms = [relocate_edits(kernel, arm, woven, addresses) for arm in (seven, eight)]
    result = combine(*arms)
    print(json.dumps(simulator_check(result["instrs"]), indent=2))
    args.out.write_text(json.dumps(result) + "\n")


if __name__ == "__main__":
    main()
