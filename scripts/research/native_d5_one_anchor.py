"""Place one aligned D7 anchor in the unused lane of each four-word D5 row."""

import argparse
import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

from scripts.research import native_d3_d5_d7_four_stride as four
from scripts.research import native_d3_tree_compact as compact
from scripts.research import native_d5_seven_fields as seven

ARENA = 2048
TABLE_END = 159
BANK_END = 175
NEGATIVE_FOUR = 1560
POSITIVE_FOUR = 1568


@dataclass(frozen=True)
class Layout:
    """Tree-relative starts, in original logical row order."""

    d3: tuple[int, ...]
    d5: tuple[int, ...]
    banks: tuple[int, int]

    def destination(self, word):
        if word < 24:
            row, field = divmod(word, 3)
            return "tree", self.d3[row] + field
        if word < 120:
            row, field = divmod(word - 24, 3)
            return "tree", self.d5[row] + field
        _, offset = four.destination(word)
        return "slab", offset + 1

    def packet_start(self, round_id, old):
        if round_id in (3, 14):
            return "tree", self.d3[old // 3]
        if round_id == 5:
            return "tree", self.d5[(old - 24) // 3]
        assert round_id == 7
        return "slab", 4 * ((old - 120) // 3) - 4

    def restore_packs(self):
        cells = [start + field for start in self.d3 for field in range(3)]
        cells += [start + field for start in self.d5 for field in range(4)]
        if (
            len(cells) != 152
            or len(set(cells)) != len(cells)
            or min(cells) < 7
            or max(cells) >= 511
        ):
            raise ValueError("Invalid or overlapping D3 and D5 fields")
        if len(self.d3) != 8 or len(self.d5) != 32 or len(set(self.banks)) != 2:
            raise ValueError("Unexpected logical row or bank count")
        stores = {7 + (cell - 7) // 8 * 8 for cell in cells}
        if any(
            offset < 7 or offset >= 511 or (offset - 7) % 8 or offset in stores
            for offset in self.banks
        ):
            raise ValueError(
                "Banks must be distinct original raw packs outside the staged fields"
            )
        return stores, stores.union(self.banks)


ORDINARY = Layout(tuple(range(7, 31, 3)), tuple(range(31, 159, 4)), (159, 167))


def destination(word):
    return ORDINARY.destination(word)


def packet_start(round_id, old):
    return ORDINARY.packet_start(round_id, old)


def install_routes(code, raw_pointers, folds):
    def replace(tick, engine, old, new):
        sites = code[tick][engine]
        sites[sites.index(old)] = new

    compact.apply_d3_route(code, raw_pointers[7])
    replace(9, "alu", ["*", 332, 6, 259], ["-", 332, four.TEMP + 6, raw_pointers[31]])
    for target, old, offset in (
        (369, 329, 1527),
        (370, 333, four.TEMP + 7),
        (417, 331, 633),
        (449, 330, 0),
    ):
        replace(11, "alu", ["-", target, old, 332], ["-", target, offset, 332])
    replace(11, "flow", ["add_imm", 489, 0, 4], ["add_imm", 489, 0, 0xAAAAAAB0])
    code[3]["valu"].append(["vbroadcast", NEGATIVE_FOUR, 1528])
    code[4]["valu"].append(["vbroadcast", POSITIVE_FOUR, four.TEMP + 7])
    for tick, slot in folds:
        replace(tick, "valu", list(slot), [*slot[:3], NEGATIVE_FOUR, slot[4]])


def build(archive, *, layout=ORDINARY, install_address_routes=True):
    if install_address_routes and layout != ORDINARY:
        raise ValueError(
            "The existing direct address route requires the ordinary layout"
        )
    original = compact.read_pinned(archive / "native.kernel.json", compact.KERNEL_SHA)[
        "instrs"
    ]
    export = compact.read_pinned(archive / "native.ssa.json", compact.SSA_SHA)
    schedule = compact.Schedule(export)
    owners = {}
    for i, op in enumerate(schedule.lowered):
        sid, _ = schedule.owner[i]
        key = op["cycle"], op["engine"], (op["slot"][0], *map(int, op["slot"][1:]))
        owners[key] = schedule.ssa[sid] if sid is not None else None
    calendar = compact.Calendar(original, ARENA)
    observed, births = compact.observable_words(calendar)
    source = compact.provenance(original, owners, calendar, 7)
    assert compact.provenance(original, owners, calendar, 8) == source
    values, inputs, finals, stage, packets, _, _ = source
    staged_packs, offsets = layout.restore_packs()
    raw, last = seven.scan_raw(original, 7, offsets)
    assert seven.scan_raw(original, 8, offsets) == (raw, last)
    assert not any(
        token in observed
        for sites in packets.values()
        for key, _ in sites
        for token in calendar.effects[key][0][3:]
    )

    addresses = {("slab", word): stage[word][0] for word in range(0, 504, 8)}
    addresses["slab", 504] = inputs[504]
    for w, key in raw.items():
        addresses["restore", w] = key
        if w in staged_packs:
            addresses["tree", w] = key
    shared = set()
    anchors = {}
    for row in range(32):
        _, (token,) = calendar.effects[addresses["slab", 16 * row + 8]][1][0]
        shared.add(token)
        birth = births[token]
        assert len(calendar.effects[birth][0]) == 1 and birth[0] <= 54
        anchors["tree", layout.d5[row] + 3] = birth
    assert len(shared) == len(anchors) == 32

    demand = defaultdict(list)
    for r, sites in packets.items():
        for key, starts in sites:
            for old in starts:
                region, base = layout.packet_start(r, old)
                for lane in range(5, 8) if r == 7 else range(4 if r == 5 else 3):
                    demand[region, base + lane].append(key[0])
    assert all(max(demand["slab", w], default=-1) < tick for w, tick in finals.items())
    ready = {
        layout.destination(w): births[token][0] + 1 for w, (_, token) in stage.items()
    }
    ready.update({field: key[0] + 1 for field, key in anchors.items()})
    capacity = [
        compact.isa.SLOT_LIMITS["store"] - len(bundle.get("store", ()))
        for bundle in original
    ]
    for key in {site for site, _ in stage.values()}:
        capacity[key[0]] += 1
    windows = {}
    for (region, start), key in addresses.items():
        words = range(start, start + 8)
        if region == "restore":
            release = max(
                (t + 1 for w in words for t in demand["tree", w]), default=860
            )
            windows[region, start] = release, len(original) - 1
            continue
        entry = last if region == "tree" else values
        release = max(max(ready.get((region, w), 0), entry.get(w, 0)) for w in words)
        deadline = min(t for w in words for t in demand[region, w]) - 1
        windows[region, start] = release, deadline
    assignments, edits, raw_pointers, extended = seven.place_addresses(
        calendar, births, addresses, windows, capacity, raw, shared=shared
    )
    setup = {}
    if install_address_routes:
        setup = four.d5_setup()
        product = next(slot for slot in setup[7] if slot[1] == four.TEMP + 6)
        product[3] = raw_pointers[7]
    physical = compact.physical_producer(
        original,
        calendar,
        stage,
        addresses,
        raw,
        edits,
        setup,
        seven.RAW_HOME,
        assignments,
        destination=layout.destination,
        extra_definitions=anchors,
        share_store_addresses=True,
        packing_limit=1511 if install_address_routes else 1800,
    )
    if physical["packing_failure"] is not None:
        raise ValueError(physical["packing_failure"])
    body = compact.assemble_producer(
        original, {"anchor_alu": setup, "physical_producer": physical}
    )
    folds = [
        (tick, slot)
        for (tick, engine, slot), owner in owners.items()
        if owner is not None
        and (owner["source_info"] or {}).get("round") == 5
        and engine == "valu"
        and slot[0] == "multiply_add"
        and slot[3] == 137
    ]
    assert len(folds) == 24
    if install_address_routes:
        install_routes(body, raw_pointers, folds)
    assert all(
        len(slots) <= compact.isa.SLOT_LIMITS[engine]
        for bundle in body
        for engine, slots in bundle.items()
    )
    report = {
        "source_words": ARENA,
        "bank_offsets": list(layout.banks),
        "bank_pointers": {w: raw_pointers[w] for w in layout.banks},
        "tree_stage_stores": [
            (offset, assignments["tree", offset]) for offset in sorted(staged_packs)
        ],
        "shared_slab_bases": 32,
        "anchor_formation_issues": 0,
        "scratch_packed_stage_max": physical["packing_max_scratch_word"],
        "setup_counts": dict(
            Counter(
                engine
                for bundle in body
                for engine, slots in bundle.items()
                for _ in slots
            )
        ),
        "restores": {w: t for (kind, w), t in assignments.items() if kind == "restore"},
        "extended_slab_pointers": len(extended),
    }
    return original, export, body, {}, report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    print(json.dumps(build(args.archive)[-1], indent=2))


if __name__ == "__main__":
    main()
