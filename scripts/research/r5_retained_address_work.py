"""Audit the reaching uses of address arithmetic on a supplied physical tape."""

import argparse
from collections import Counter, defaultdict
import gzip
import hashlib
import json
from pathlib import Path

from scripts.lane_role_attribution import ADDR, DATA, classify, run


def load_tape(path):
    raw = path.read_bytes()
    tape = json.loads(gzip.decompress(raw) if raw.startswith(b"\x1f\x8b") else raw)
    return tape["instrs"] if isinstance(tape, dict) else tape


def audit(tape, seed, reference_round):
    machine, layout, values = run(tape, seed)
    roles, _ = classify(machine, layout, values)
    graph = machine.g
    users = defaultdict(list)
    for reader, predecessors in enumerate(graph.preds):
        for producer, use in predecessors:
            users[producer].append((reader, use))
    counts = Counter()
    slot_sets = defaultdict(set)
    for node, (role, round_id, opcode, engine, _taint, _label) in roles.items():
        if role != "index/address" or round_id != reference_round:
            continue
        if any(graph.kind[reader] == "load" and use == ADDR for reader, use in users[node]):
            relation = "direct load address"
        elif len(users[node]) == 1 and users[node][0][1] == DATA:
            reader, _ = users[node][0]
            consumed = roles.get(reader)
            relation = (
                "private FMA intermediate"
                if consumed is not None and consumed[:3] == ("index/address", reference_round, "multiply_add")
                else "other"
            )
        else:
            relation = "other"
        key = engine, opcode, relation
        counts[key] += 1
        slot_sets[key].add(graph.info[node][5])
    return [
        dict(
            engine=engine, opcode=opcode, relation=relation, lanes=lanes, slots=len(slot_sets[engine, opcode, relation])
        )
        for (engine, opcode, relation), lanes in sorted(counts.items())
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tape", nargs="+", type=Path)
    parser.add_argument("--round", default=5, type=int, dest="reference_round")
    parser.add_argument("--seed", nargs="+", default=[123, 9241], type=int)
    args = parser.parse_args()
    for path in args.tape:
        tape = load_tape(path)
        digest = hashlib.sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest()
        for seed in args.seed:
            print(
                json.dumps(
                    dict(
                        tape=path.name,
                        sha256=digest,
                        seed=seed,
                        round=args.reference_round,
                        address_uses=audit(tape, seed, args.reference_round),
                    )
                )
            )


if __name__ == "__main__":
    main()
