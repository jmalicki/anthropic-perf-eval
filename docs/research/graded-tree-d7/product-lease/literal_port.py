"""Materialize layout-independent immediate additions on the LOAD port."""

import argparse
from collections import Counter
import json
from pathlib import Path

from scripts.research.constant_issue_repair import instruction_digest, verify_reference
from scripts.research.frame_provenance import bundle_effect, commit, constant
from study import initial_memory


def immediate_results(tape, header):
    scratch = [constant(0)] * 1536
    memory = initial_memory(header)
    outputs = {}
    for tick, bundle in enumerate(tape):
        for i, slot in enumerate(bundle.get("flow", ())):
            if slot[0] == "add_imm":
                _, _, source, immediate = slot
                value = scratch[source].const
                if value is not None:
                    outputs[tick, i] = (value + immediate) % (1 << 32)
        commit(bundle_effect(bundle, scratch, memory, tick=tick), scratch, memory)
    return outputs


def materialize(tape):
    frozen, local = [immediate_results(tape, h) for h in (7, 8)]
    out = []
    replaced = 0
    for tick, bundle in enumerate(tape):
        row = {e: [] if e == "flow" else list(slots) for e, slots in bundle.items()}
        after = []
        for i, slot in enumerate(bundle.get("flow", ())):
            key = tick, i
            if key not in frozen or frozen[key] != local.get(key):
                row.setdefault("flow", []).append(slot)
                continue
            literal = ["const", slot[1], frozen[key]]
            if len(row.get("load", ())) < 2:
                row.setdefault("load", []).append(literal)
            else:
                # Its destination is committed after all original reads. The
                # inserted bundle still precedes every reader of the new value.
                after.append(literal)
            replaced += 1
        out.append({e: slots for e, slots in row.items() if slots})
        if after:
            out.append({"load": after})
    return out, replaced


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tape", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    tape = json.loads(args.tape.read_text())
    code, replaced = materialize(tape)
    meta = dict(forest_height=10, batch_size=256, rounds=16, values_only=True, seed=123)
    verify_reference(meta | dict(instrs=code), meta | dict(instrs=tape))
    with args.out.open("x") as out:
        json.dump(code, out, separators=(",", ":"))
    issues = Counter(e for bundle in code for e, slots in bundle.items() for _ in slots)
    print(
        json.dumps(
            dict(replaced=replaced, source=instruction_digest(tape), result=instruction_digest(code), issues=issues)
        )
    )


if __name__ == "__main__":
    main()
