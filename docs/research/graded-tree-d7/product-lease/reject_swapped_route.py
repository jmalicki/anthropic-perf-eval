"""Keep the same D7 address domain but deliberately invert the final selector."""

import argparse
import json
from pathlib import Path

from scripts.research.frozen_region import FrozenRegion
from verify_tape import verify


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("source", "audit", "plan", "tape", "provenance"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    source, (_, links), plan, tape, provenance = (json.loads(path.read_text()) for path in vars(args).values())
    kinds = {tuple(dst): kind for _, dst, kind in links}
    mapped = {tuple(dst): tuple(old) for old, dst, _ in provenance["retained"] if tuple(old) in kinds}
    inverse = {old: dst for dst, old in mapped.items()}
    tick, engine, slot = inverse[tuple(provenance["pointer_groups"][0]["d7_loads"][0])]
    graph = FrozenRegion(tape, (), start=0, stop=len(tape))
    t, e, i = graph.source(tape[tick][engine][slot][2], tick)
    select = tape[t][e][i]
    assert select[0] == "vselect"
    select[3], select[4] = select[4], select[3]
    places = {tuple(r["bits"]): r["relative_word"] for r in plan["best"]["stage"]}
    try:
        verify(source, tape, kinds, mapped, places, 7)
    except ValueError as exc:
        header, old, new, kind, detail = exc.args[0]
        assert kind == "d7" and detail.args[0][0] == "sat", exc
        print("Rejected swapped selector", header, old, new, detail.args[0][1])
        return
    raise AssertionError("same-domain routing error passed the relational proof")


if __name__ == "__main__":
    main()
