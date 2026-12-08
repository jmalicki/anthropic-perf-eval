"""Extract recoverable raw words from the D3/D5/D7 fields of the joint placement."""

from collections import defaultdict
from itertools import combinations
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tree-d7-lease"))
from geometry import s
from release import d3_reads

base = s.base
graph = base.graph


def source_fields(header):
    data, _, _ = base.merge_profiles(s.profiles)
    stage = {st for (read, _), edges in data.items() if read in base.bank for st, _ in edges}
    d5 = {graph.source(graph.slots[st][2], st[0]) for st in stage}
    sites = {"d3": d3_reads(header), "d5": d5}
    by_tick = defaultdict(list)
    for name, refs in sites.items():
        for ref in refs:
            by_tick[ref[0]].append((name, ref))
    # Physical reference coordinates only identify data in the source proof.
    # Destination placement is the proposed common displacement on D3/D5,
    # and Tree-5 for the D7 packet stage.
    for off, ref in s.stages.items():
        by_tick[ref[0]].append(("d7", (off, ref)))
    locations = defaultdict(set)

    def capture(tick, scratch, memory):
        for name, r in by_tick[tick]:
            if name == "d7":
                offset, ref = r
                reg = graph.slots[ref][2]
                for lane in (1, 2, 3, 5, 6, 7):
                    word = scratch[reg + lane]
                    locations[name, header - 5 + offset + lane].add((word.origin - header, word.mask))
            else:
                bases = scratch[graph.slots[r][2]].values
                assert bases and len(bases) == (8 if name == "d3" else 32)
                for addr in bases:
                    for lane in range(3):
                        word = memory[addr + lane]
                        assert word.origin is not None
                        locations[name, addr + 2032 + lane].add((word.origin - header, word.mask))

    base.prove(base.tape, header, observe=capture)
    assert all(len(v) == 1 for v in locations.values())
    return {key: next(iter(values)) for key, values in locations.items()}


def minimum_windows(offsets):
    """Use the rightmost in-bounds window covering the first uncovered field."""
    starts = []
    # All locations here are Tree-relative; both layouts have 2559 words
    # from Tree to the end of Values. First candidate is at least Tree-5.
    for addr in sorted(offsets):
        if not starts or addr >= starts[-1] + 8:
            starts.append(min(addr, 2559 - 8))
    return starts


def main():
    profiles = []
    for header in (7, 8):
        locations = source_fields(header)
        profiles.append({(family, a - header): value for (family, a), value in locations.items()})
    assert profiles[0] == profiles[1]
    source = {}
    families = {}
    for (name, address), (origin, mask) in profiles[0].items():
        assert origin not in source and mask == 0xB55A4F09
        source[origin] = address
        families.setdefault(name, []).append(origin)
    assert set(source) == set(range(7, 511))
    # Natural eight-word raw loads wholly inside the Tree-5 overwrite.
    pack = {p: [source[o] for o in range(p, p + 8)] for p in range(7, 503, 8)}
    frontier = []
    for count in range(1, 5):
        best = None
        ties = 0
        for selected in combinations(pack, count):
            reads = minimum_windows(a for p in selected for a in pack[p])
            if best is None or len(reads) < best[0]:
                best = len(reads), selected, reads
                ties = 0
            if len(reads) == best[0]:
                ties += 1
        frontier.append(
            dict(
                raw_packs=count,
                minimum_vloads=best[0],
                attaining_choices=ties,
                example_raw_starts=best[1],
                example_read_starts=best[2],
            )
        )
    print(
        json.dumps(
            dict(
                source_families={k: dict(words=len(v), first=min(v), last=max(v)) for k, v in families.items()},
                overwritten_tree_words=507,
                recoverable_from_demanded_fields=500,
                remaining_tree_words=sorted(set(range(507)) - set(source)),
                frontier=frontier,
            ),
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
