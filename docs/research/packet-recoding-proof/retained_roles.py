"""Compare issued roles on 861 with the operations retained by the native R7 oracle cut."""

import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import sys

from scripts import lane_role_attribution as roles
from scripts.research.affine_select_repack import issue, layouts
from scripts.research.constant_splat_calendar import source_slots, operations
from verification.kernel_dataflow import _WrittenMemory
from verification.memory_alias import AliasTerms
from problem import SCRATCH_SIZE


def profile(tape, seed, keep=None):
    machine, layout, values = roles.run(tape, seed)
    classified, _ = roles.classify(machine, layout, values)
    counts = Counter()
    broadcasts = set()
    for node, (role, *_) in classified.items():
        pc, engine, slot, _, opcode, dynamic = machine.g.info[node]
        if keep is not None and (pc, engine, slot) not in keep:
            continue
        counts[role] += 1
        if opcode == "vbroadcast":
            broadcasts.add(dynamic)
    return {
        "arithmetic": sum(counts.values()),
        "roles": dict(sorted(counts.items())),
        "broadcast_issues": len(broadcasts),
    }


def scalar_inputs(tape, keep):
    rows = defaultdict(list)
    for op in operations(source_slots({"instrs": tape})):
        rows[op.cycle].append(op)
    inputs = []
    for layout in layouts({}):
        terms = AliasTerms()
        memory = _WrittenMemory(terms, layout.header())
        scratch = [terms.const(0)] * SCRATCH_SIZE
        values = {}
        for tick, row in rows.items():
            for i, slot in enumerate(tape[tick].get("valu", ())):
                if slot[0] == "vbroadcast" and (tick, "valu", i) in keep:
                    values[tick, i] = terms.const_value(scratch[slot[2]])
            issue(terms, memory, scratch, row)
        inputs.append(values)
    kinds = Counter()
    for site, frozen in inputs[0].items():
        extended = inputs[1][site]
        if frozen is None or extended is None:
            kinds["unresolved_scalar"] += 1
        elif frozen == extended:
            kinds["same_constant"] += 1
        else:
            kinds["header_dependent_constant"] += 1
    return dict(sorted(kinds.items()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("native_study", type=Path, help="dual16-anchor-retirement directory from PR 771")
    parser.add_argument("public_861", type=Path)
    args = parser.parse_args()
    sys.path.insert(0, str(args.native_study.resolve()))
    from measure import report, sym, tape

    _, _, keep = report([(header, sym(header)) for header in (7, 8)])
    public = json.loads(args.public_861.read_bytes())["instrs"]
    for code, expected in (
        (public, "e25422b9281428cbde21b50e12606a9d672e9c34ecf706ed186b18c98572b4d4"),
        (tape, "ff4f57c1c88cbadee419d838be1406b5d1322ed1a4e75625c4da38294c7971ae"),
    ):
        if hashlib.sha256(json.dumps(code, separators=(",", ":")).encode()).hexdigest() != expected:
            raise ValueError("unexpected physical program")
    data = {"retained_broadcast_inputs": scalar_inputs(tape, keep), "seeds": {}}
    for seed in (123, 9241):
        data["seeds"][seed] = {"retained_native": profile(tape, seed, keep), "public": profile(public, seed)}
    print(json.dumps(data, indent=2))


if __name__ == "__main__":
    main()
