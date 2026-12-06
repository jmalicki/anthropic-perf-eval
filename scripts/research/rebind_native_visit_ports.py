"""Bind native tree-access roles to surviving slots of a verified physical retiming.

The output is a region-matching input. It deliberately does not claim to be
a complete retimed SSA schedule.
"""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path


def bind(native, original, shared, guarded, graph, assignment, retimed):
    def slots(tape):
        return [
            (cycle, engine, index, tuple(slot))
            for cycle, bundle in enumerate(tape)
            for engine, ops in bundle.items()
            for index, slot in enumerate(ops)
        ]

    source = defaultdict(list)
    for op in native["ops"]:
        code, *args = op["slot"]
        source[op["cycle"], op["engine"], (code, *map(int, args))].append(op["id"])
    if Counter((c, e, slot) for c, e, _, slot in slots(original)) != Counter(
        {key: len(ids) for key, ids in source.items()}
    ):
        raise ValueError("native source does not match the original tape")
    before, after = slots(shared), slots(guarded)
    if [(c, e, i, s[0]) for c, e, i, s in before] != [(c, e, i, s[0]) for c, e, i, s in after]:
        raise ValueError("guarded recoloring changed slot placement or opcode")
    from scripts.research.scratch_version_layout import verify_versions

    verified = verify_versions(shared, guarded, 1536, 1536)
    changed, substitute = assignment["changed_slot"]
    shifted = set(assignment["shifted"])
    provenance = {}
    expected = Counter()
    for i, ((c, e, _, s), (_, _, _, t)) in enumerate(zip(before, after, strict=True)):
        member = graph["member"][i]
        if graph["cycle"][member] != c:
            raise ValueError("graph membership does not match the guarded tape")
        when = assignment["times"][member]
        ids = source[c, e, s]
        if i == changed:
            e, t = substitute
            ids = []
        if i in shifted:
            op, d, x, y = t
            for lane in range(8):
                expected[when, "alu", (op, d + lane, x + lane, y + lane)] += 1
        else:
            key = (when, e, tuple(t))
            expected[key] += 1
            if len(ids) == 1:
                if key in provenance:
                    raise ValueError("ambiguous retimed physical slot identity")
                provenance[key] = ids[0]
    expected.update((c, e, tuple(s)) for c, e, s in assignment["inputs"])
    issued = slots(retimed)
    if expected != Counter((c, e, s) for c, e, _, s in issued):
        raise ValueError("retiming receipt does not reproduce every output slot")
    ports = []
    for i, (c, e, _, s) in enumerate(issued):
        source_id = provenance.get((c, e, s))
        ports.append(dict(id=source_id if source_id is not None else -i - 1, cycle=c, engine=e, slot=list(s)))
    return dict(
        schema="native-visit-binding-v1",
        run_options=native["run_options"],
        vector_group_lanes=native["vector_group_lanes"],
        source_ops=[{k: v for k, v in op.items() if k != "cycle"} for op in native["ssa_ops"]],
        physical_ports=ports,
        named_ports=len(provenance),
        opaque_ports=len(ports) - len(provenance),
        recolor_reads_verified=verified,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("ssa", "original", "shared", "guarded", "graph", "assignment", "retimed", "output"):
        parser.add_argument(key, type=Path)
    args = parser.parse_args()

    def read(key):
        return json.loads(getattr(args, key).read_bytes())

    def tape(key):
        return read(key)["instrs"]

    result = bind(
        read("ssa"),
        tape("original"),
        tape("shared"),
        tape("guarded"),
        read("graph"),
        read("assignment"),
        tape("retimed"),
    )
    args.output.write_text(json.dumps(result) + "\n")
    print(
        result["named_ports"],
        "named physical ports,",
        result["opaque_ports"],
        "opaque,",
        result["recolor_reads_verified"],
        "verified scratch read versions",
    )


if __name__ == "__main__":
    main()
