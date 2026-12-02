"""Check coissued guard composition against two independently lowered arms."""

import argparse
import json
from pathlib import Path

from scripts.research.coissue_dual_header import compose, load_region
from verification.kernel_dataflow import Terms, _execute, _check, _WrittenMemory
from verification.memory_alias import AliasTerms
from verification.ssa_equivalence import Layout, _check_in_layout


def relocated_schedule(original, relocated, schedule, old, new):
    """Rebind exactly the three initial SSA definitions and their rewritten slots."""
    by_key = {
        (row["cycle"], row["engine"], tuple([row["opcode"], *map(int, row["slot"][1:])])): row
        for row in schedule["ops"]
    }
    if len(by_key) != len(schedule["ops"]):
        raise ValueError("duplicate scheduler slots")
    ids = []
    for birth, address in zip((0, 0, 1), old, strict=True):
        matches = [row for row in schedule["ops"] if row["cycle"] == birth and address in row["writes"]]
        if len(matches) != 1:
            raise ValueError("initial scalar definition is not unique")
        node = next(node for node in schedule["ssa_ops"] if node["id"] == matches[0]["id"])
        dest = node.get("dest", "")
        if not dest.startswith("v") or not dest.endswith("_s"):
            raise ValueError("entry definition is not a scalar SSA value")
        ids.append(int(dest[1:-2]))
    for t, (before, after) in enumerate(zip(original, relocated, strict=True)):
        for engine, slots in before.items():
            for index, slot in enumerate(slots):
                changed = after[engine][index]
                row = by_key[(t, engine, tuple(slot))]
                row["slot"] = [str(x) for x in changed]
                if engine == "store":
                    _, address, value = changed
                    reads = {address, *(value + i for i in range(8 if changed[0] == "vstore" else 1))}
                    writes = []
                else:
                    terms = Terms()
                    zero = terms.const(0)
                    writes, _, operands = _execute(terms, lambda _: zero, engine, changed)
                    reads = {word for lane in operands for word in lane}
                row["reads"], row["writes"] = sorted(reads), list(writes)
    for vreg, address in zip(ids, new, strict=True):
        key = f"VReg {{ id: {vreg}, width: Scalar }}"
        if key not in schedule["vreg_to_addr"]:
            raise ValueError("missing entry vreg mapping")
        schedule["vreg_to_addr"][key] = address
    schedule["max_addr"] = max(schedule["max_addr"], *new)
    return schedule


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("arms", type=Path)
    ap.add_argument("dual", type=Path)
    args = ap.parse_args()
    program, metadata, relocated = compose(args.arms)
    if json.loads(args.dual.read_text())["instrs"] != program:
        raise ValueError("dual program differs from reconstructed checked composition")
    region = load_region()
    portable = json.loads((args.arms / "portable.ssa.json").read_text())
    for header in (7, 8):
        kernel_path = args.arms / f"{header}.kernel.json"
        scheduler_path = args.arms / f"{header}.ssa.json"
        original, _, _, _ = region.load(kernel_path, scheduler_path)
        schedule = json.loads(scheduler_path.read_text())
        info = metadata[str(header)]
        schedule = relocated_schedule(original["instrs"], relocated[header], schedule, info["old"], info["new"])
        index = header + 2047
        values = index + 256
        memory_header = (16, 2047, 256, 10, header, index, values) + ((values + 256,) if header == 8 else ())
        terms = AliasTerms()
        machine = _check(
            relocated[header],
            schedule,
            terms,
            _WrittenMemory(terms, memory_header),
            _WrittenMemory(terms, memory_header),
        )
        if not machine.ok or machine.unproven_bool_conds:
            raise ValueError(f"{header}-word relocated arm failed machine-to-SSA proof")
        layout = Layout.from_params(16, 256, 10, upstream=header == 7)
        equivalent = _check_in_layout(portable, schedule, layout, True, 4, 0, 20000, 4000, temporal_memory=True)
        if equivalent.verdict != "proved":
            raise ValueError(f"{header}-word arm equivalence was {equivalent.verdict}")
        print(f"{header}-word relocated arm: machine-to-SSA and temporal SSA equivalence PROVED", flush=True)
    print(
        "The reconstructed, capacity-checked guard dispatches header 7/8 to the unchanged corresponding "
        "relocated body; composition holds for benchmark headers and zero initial indices, "
        "assuming portable reference correctness."
    )


if __name__ == "__main__":
    main()
