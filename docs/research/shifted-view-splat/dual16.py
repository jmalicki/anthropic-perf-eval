"""Compose two shifted-view splats with the relocated dual16 staging bank."""

import argparse
import json
from pathlib import Path

from replay import (
    CopyTerms,
    MASK_VALUES,
    Versions,
    counts,
    digest,
    load_tape,
    native_replay,
    operations,
    redirect_scalar,
    source_slots,
    verify_same_memory,
)

ORIGINAL = "8ba50f954b5e9a384568285de24574fad4601a3256cc09bc87e82b3fabd2aac4"
RELOCATED = "ed46e44a2b50f43d51636f6e1d4c4a616bf7e81222ed4971623ae315004d6723"
REPLAY_SEEDS = (123, 9241, 42, 1729)
MASK = 1215
CARRIER = 1232  # First selected word. The complete pair of arm views spans 1231..1240.
ZERO = 185

REMOVE = {
    (86, "load", ("const", 298, 4294967292)),
    (87, "load", ("const", 297, 4294967288)),
    (87, "valu", ("vbroadcast", 289, 298)),
    (89, "valu", ("vbroadcast", 297, 297)),
}
INSERT = [
    (8, "alu", ["+", CARRIER, 97, 1535]),
    (8, "alu", ["-", CARRIER + 1, 9, 89]),
    *((9, "alu", ["+", CARRIER + i, CARRIER + i % 2, ZERO]) for i in range(2, 8)),
    (88, "flow", ["vselect", 289, MASK, CARRIER, CARRIER - 1]),
    (91, "flow", ["vselect", 297, MASK, CARRIER + 1, CARRIER]),
]


def compose(original, relocated):
    before, middle = original["instrs"], relocated["instrs"]
    if (digest(before), digest(middle)) != (ORIGINAL, RELOCATED):
        raise ValueError("expected the pinned dual16 tape and relocated bank")
    if len(before) != 887 or len(middle) != 887:
        raise ValueError("expected the fixed 887-bundle calendar")
    versions = Versions(middle)
    if not REMOVE <= versions.slots or any(middle[tick].get("flow") for tick in (88, 91)):
        raise ValueError("expected the original splats and both relocated FLOW slots")
    scratch = [*range(MASK, MASK + 8), *range(CARRIER - 1, CARRIER + 9)]
    for word in scratch:
        if any(slot[0] <= 91 for slot in versions.writes[word]) or versions.readers[word, None]:
            raise ValueError(f"original operand would overlap the new scratch word {word}")
    if any(slot[0] < 9 for slot in versions.writes[ZERO]):
        raise ValueError("copy operand changed before use")

    edits = {}
    for lane, literal in enumerate(MASK_VALUES):
        (old,) = (
            slot
            for slot in versions.slots
            if slot[0] < 6 and slot[2][0] in ("const", "add_imm") and slot[2][-1] == literal
        )
        destination = MASK + 2 * lane
        edits[old] = [old[2][0], destination, *old[2][2:]]
        redirect_scalar(edits, versions, old, destination)

    output = [{} for _ in middle]
    for slot in source_slots(relocated):
        if slot not in REMOVE:
            tick, engine, raw = slot
            output[tick].setdefault(engine, []).append(edits.get(slot, list(raw)))
    for tick, engine, raw in INSERT:
        output[tick].setdefault(engine, []).append(raw)
    Versions(output)
    if any(not bundle for bundle in output):
        raise ValueError("changed charged calendar")

    after = relocated | {"instrs": output}
    final_ops = operations(source_slots(after))
    for control in (original, relocated):
        reference = operations(source_slots(control))
        verify_same_memory(after, final_ops, [op.cycle for op in final_ops], reference, terms_type=CopyTerms)
        native_replay(control["instrs"], output, cycles=887, seeds=REPLAY_SEEDS)
    return after, {
        "tapes": {
            name: {"sha256": digest(code), "cycles": len(code), "issues": counts(code)}
            for name, code in (("original", before), ("relocated", middle), ("composed", output))
        },
        "mask_scratch": [MASK, MASK + 7],
        "carrier_scratch": [CARRIER - 1, CARRIER + 8],
        "carrier_seed_tick": 8,
        "carrier_copy_tick": 9,
        "splat_ticks": [88, 91],
        "replay_seeds_per_layout": REPLAY_SEEDS,
        "layouts": [7, 8],
        "arithmetic_lanes_saved_against_original": 8 * (counts(before)["valu"] - counts(output)["valu"])
        + counts(before)["alu"]
        - counts(output)["alu"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("original", type=Path)
    parser.add_argument("relocated", type=Path)
    parser.add_argument("--out", type=Path)
    opts = parser.parse_args()
    output, report = compose(load_tape(opts.original), load_tape(opts.relocated))
    if opts.out:
        with opts.out.open("x") as handle:
            json.dump(output, handle)
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
