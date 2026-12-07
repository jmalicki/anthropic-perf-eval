"""Check that both field encoding and a wrong final store are rejected by the induction."""

import argparse
from copy import deepcopy
import json
from pathlib import Path

from induction import MASK, verify


def rejected(schedule, reason):
    try:
        verify(schedule, upstream=False, compact=True)
    except ValueError as exc:
        if reason in str(exc):
            return str(exc)
        raise
    raise ValueError("mutated schedule unexpectedly verified")


def controls(source):
    untagged = deepcopy(source)
    constants = [
        op
        for op in untagged["ssa_ops"]
        if op["opcode"] in ("const_choice", "const") and op["srcs"][0].get("Imm") == MASK
    ]
    if not constants:
        raise ValueError("missing mask definition")
    for op in constants:
        op["srcs"][0]["Imm"] = 0
    wrong = deepcopy(source)
    outputs = [
        op
        for op in wrong["ssa_ops"]
        if op["opcode"] == "vstore" and (op.get("source_info") or {}).get("phase") == "store_data"
    ]
    if len(outputs) != 32 or outputs[-1]["srcs"][1] == outputs[-2]["srcs"][1]:
        raise ValueError("unexpected output stores")
    outputs[-1]["srcs"][1] = outputs[-2]["srcs"][1]
    return {
        "cleared_mask": rejected(untagged, "unexpected immutable source or XOR mask"),
        "copied_previous_output": rejected(wrong, "final write mismatch"),
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("schedule", type=Path)
    print(json.dumps(controls(json.loads(p.parse_args().schedule.read_bytes())), indent=2))
