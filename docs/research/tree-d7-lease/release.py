"""Measure scratch release after moving native tables out of the protected tree."""

import argparse
from collections import Counter
import json
from pathlib import Path

from geometry import s, z
from scripts.research.frozen_region import FrozenRegion
from verification.scratch_lane_demand import load_demand

base = s.base
g = base.graph


def d3_reads(header):
    root_origins = set(range(header + 7, header + 15))
    found = set()

    def observe(t, scratch, memory):
        for i, (op, _, pointer, *_) in enumerate(base.tape[t].get("load", ())):
            if op != "vload":
                continue
            addresses = scratch[pointer].values
            if len(addresses) != 8:
                continue
            if any({memory[a + lane].origin for a in addresses} == root_origins for lane in range(8)):
                found.add((t, "load", i))

    base.prove(base.tape, header, observe=observe)
    return found


def releases():
    data, final, footprint = base.merge_profiles(s.profiles)
    bank_stores = {store for (ref, _), links in data.items() if ref in base.bank for store, _ in links}
    d5 = {g.source(g.slots[store][2], store[0]) for store in bank_stores}
    d3 = d3_reads(7)
    assert len(d3) == 512 and d3 == d3_reads(8) and len(d5) == 256
    masks = load_demand(base.tape)
    d5_stores = {store for (ref, lane), links in data.items() if ref in d5 and lane < 5 for store, _ in links}
    d3_stores = {
        store
        for (ref, lane), links in data.items()
        if ref in d3 and masks[ref[0], g.write[ref][0]] & (1 << lane)
        for store, _ in links
    }
    existing, _ = base.frame_cover(data, final, footprint, set())
    layouts = {}
    for name, moved in (
        ("d5", d5_stores),
        ("d3_d5", d3_stores | d5_stores),
        ("d3_d5_and_r7_bank", d3_stores | d5_stores | bank_stores),
    ):
        # The contents and readers keep their original semantic dependencies.
        # Only the obligation to restore these stores' old tree footprints goes away.
        remaining = footprint | {ref: set() for ref in moved}
        migrated, _ = base.frame_cover(data, final, remaining, set())
        assert migrated <= existing
        retired = {r for r, _ in existing} - {r for r, _ in migrated}
        layouts[name] = retired
        print(json.dumps({"tables_moved": name, "retired": Counter(r[1] for r in retired)}), flush=True)
    return layouts


def price(audit_dir, modes):
    for name, code, dates, peak in (
        ("767", base.tape, dict(enumerate(range(len(base.tape)))), 335),
        ("779", *z.compose(s.executable, 3, 57), 348),
    ):
        graph = FrozenRegion(code, (), start=0, stop=len(code))
        at_peak = {}
        future = {
            word: {r for r in graph.versions[word, writer] if r[0] >= peak}
            for word in range(1536)
            if (writer := graph.source(word, peak)) is not None
        }
        future = {word: readers for word, readers in future.items() if readers}

        for header in (7, 8):

            def observe(t, scratch, _):
                if t == peak:
                    at_peak[header] = {word: scratch[word].origin for word in future}

            base.prove(code, header, observe=observe)

        for mode, retired in modes.items():
            physical_retired = {
                (dates[t], engine, j)
                for t, engine, i in retired
                for j, slot in enumerate(code[dates[t]].get(engine, ()))
                if slot == g.slots[t, engine, i]
            }
            assert len(physical_retired) == len(retired)
            released = {word for word, readers in future.items() if readers <= physical_retired}
            for offset in (-5, 3, 11):
                for header, alive in at_peak.items():
                    stages = json.loads((audit_dir / f"{name}-{header}+{offset}.json").read_text())
                    needed = {
                        header + int(word)
                        for word, start in stages["stage"].items()
                        if start < peak <= stages["restore"][word]
                    }
                    before = set(alive.values()) & needed
                    after = {origin for word, origin in alive.items() if word not in released} & needed
                    duplicate_credit = len(released) - len(before - after)
                    original_peak = len(alive) + len(needed - before)
                    lower = original_peak - duplicate_credit
                    print(
                        json.dumps(
                            {
                                "source": name,
                                "tables_moved": mode,
                                "header": header,
                                "tree_offset": offset,
                                "tick": peak,
                                "native_scratch_released": len(released),
                                "raw_snapshots_still_required": len(before - after),
                                "net_scratch_credit": duplicate_credit,
                                "original_snapshot_peak": original_peak,
                                "snapshot_lower_bound_after_move": lower,
                            }
                        ),
                        flush=True,
                    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("audit_dir", type=Path)
    price(parser.parse_args().audit_dir, releases())
