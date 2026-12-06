"""Lower a sparsely used VBROADCAST while keeping its original physical calendar."""

import argparse
from copy import deepcopy
from itertools import groupby
import json
from pathlib import Path

from problem import SLOT_LIMITS
from scripts.reduced_ladder import tape_sha
from scripts.research.affine_select_repack import read_json
from scripts.research.dead_packet_store_lanes import (
    checked_tape,
    dead_output_labels,
    remove_dead_issues,
    verify,
)


def is_broadcast(op):
    return op.engine == "valu" and op.slot[0] == "vbroadcast"


def is_vector_select(op):
    return op.engine == "flow" and op.slot[0] == "vselect"


def scalar_selections(ops, live):
    """Rebind scalarized selects only to a copy source with the same reaching value."""
    definitions, values, bound_sources, selections, reused = {}, {}, {}, {}, set()
    for _, group in groupby(ops, key=lambda op: op.cycle):
        batch = list(group)
        for op in batch:
            if is_broadcast(op):
                source = op.slot[2]
                bound_sources[op.index] = (source, values.get(source, ("initial", source)))
            elif is_vector_select(op) and len(live[op.index]) == 1:
                (dest,) = live[op.index]
                lane = dest - op.slot[1]
                sources = [base + lane for base in op.slot[2:]]
                suppliers = set()
                for i, word in enumerate(sources):
                    owner = definitions.get(word)
                    if owner not in bound_sources:
                        continue
                    source, expected = bound_sources[owner]
                    if values.get(source, ("initial", source)) == expected:
                        sources[i] = source
                        suppliers.add(owner)
                if suppliers:
                    selections[op.index] = ["select", dest, *sources]
                    reused.update(suppliers)
        # Every slot in the bundle saw the prior scratch state.
        for op in batch:
            for word in op.writes:
                definitions[word] = op.index
                values[word] = bound_sources[op.index][1] if is_broadcast(op) else (op.index, word)
    return selections, reused


def lower(tape):
    original = checked_tape(tape)
    candidates = [op for op in original if is_broadcast(op) or is_vector_select(op)]
    labels = {op.index: {word: (op.index, word) for word in op.writes} for op in candidates}
    dead = dead_output_labels(tape, original, labels)
    live = {op.index: [word for word in op.writes if (op.index, word) not in dead] for op in candidates}
    selections, reused = scalar_selections(original, live)
    result = deepcopy(tape)
    for op in original:
        if op.index in selections:
            slots = result["instrs"][op.cycle]["flow"]
            slots[slots.index(op.slot)] = selections[op.index]

    retired = set()
    if reused:
        result, retired = remove_dead_issues(result, checked_tape(result), reused)
        if not retired:
            result = deepcopy(tape)
            selections.clear()

    copied = 0
    for op in candidates:
        if not is_broadcast(op) or op.index in retired or not 0 < len(live[op.index]) < len(op.writes):
            continue
        bundle = result["instrs"][op.cycle]
        if len(bundle.get("alu", ())) + len(live[op.index]) > SLOT_LIMITS["alu"]:
            continue
        bundle["valu"].remove(op.slot)
        if not bundle["valu"]:
            del bundle["valu"]
        source = op.slot[2]
        bundle.setdefault("alu", []).extend(["|", dest, source, source] for dest in live[op.index])
        copied += 1

    proof = verify(tape, original, checked_tape(result))
    if retired or copied:
        result.pop("physical_postpass", None)
    return result, dict(
        original=tape_sha(tape),
        result=tape_sha(result),
        retired=len(retired),
        copied=copied,
        scalar_selects=len(selections),
        proof=proof,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--allow-unsupported", action="store_true")
    args = parser.parse_args()
    tape = read_json(args.source)
    try:
        result, report = lower(tape)
    except ValueError as exc:
        if not args.allow_unsupported:
            raise
        result, report = tape, {"skipped": str(exc)}
    with args.output.open("x") as stream:
        json.dump(result, stream, separators=(",", ":"))
    print(json.dumps(report))


if __name__ == "__main__":
    main()
