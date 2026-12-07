"""Arithmetic capacity needed by a transformed, unplaced instruction graph."""

import argparse
from collections import Counter
import gzip
from hashlib import sha256
import json
from pathlib import Path

from problem import SLOT_LIMITS, VLEN


def floor(path):
    data = gzip.decompress(path.read_bytes()) if path.suffix == ".gz" else path.read_bytes()
    source = json.loads(data)
    ops = source["ssa_ops"]
    if source.get("ssa_placement") != "unplaced" or not ops or any(op["cycle"] not in (-1, None) for op in ops):
        raise ValueError("expected a complete unplaced SSA export")
    if any(op.get("alt_group") is not None for op in ops) or source.get("subprogram"):
        raise ValueError("expected one complete fixed instruction graph")
    vector = Counter(op["opcode"] for op in ops if op["engine"] == "valu")
    scalar = Counter(op["opcode"] for op in ops if op["engine"] == "alu")
    if any(name not in {"+", "-", "*", "^", "&", "==", ">>", "<<", "multiply_add", "vbroadcast"} for name in vector):
        raise ValueError("unexpected optional or unknown vector arithmetic")
    # Keep only full-width non-broadcast vector operations and scalar XORs.
    # This grant covers all address scalar adds, scalar copies, literals and all mux choices.
    capacity = SLOT_LIMITS["alu"] + VLEN * SLOT_LIMITS["valu"]
    paid = (sum(vector.values()) - vector["vbroadcast"]) * VLEN + scalar["^"]
    gather_fmas = Counter(
        op["region"]["round"]
        for op in ops
        if op["opcode"] == "multiply_add" and (op.get("region") or {}).get("kind") == "tree_access:gather"
    )
    return dict(
        source_sha256=sha256(data).hexdigest(),
        vector_opcodes=dict(sorted(vector.items())),
        scalar_opcodes=dict(sorted(scalar.items())),
        retained_lanes=paid,
        lanes_per_cycle=capacity,
        minimum_cycles=(paid + capacity - 1) // capacity,
        excess_at_860=paid - 860 * capacity,
        gather_fmas_by_round=dict(sorted(gather_fmas.items())),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("schedule", type=Path)
    print(json.dumps(floor(parser.parse_args().schedule), indent=2))
