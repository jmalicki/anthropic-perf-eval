"""Replay every reaching memory version and the selected store positions on both headers."""

import argparse
from collections import Counter, defaultdict
from itertools import product
import json
from pathlib import Path

from scripts.research.constant_issue_repair import instruction_digest
from scripts.research.frame_provenance import bundle_effect, commit, constant
from scripts.research.product_record_layout import Layout
from study import initial_memory, record_map


def outgoing(header, key):
    high, middle, low, a, b = key
    rank = 7 - (4 * high + 2 * middle + (1 - low))
    return tuple(
        header - 5 + 4 * (16 * rank + 8 * (1 - a) + 4 * b + 2 * (1 - x) + (1 - y))
        for x, y in product(range(2), repeat=2)
    )


def check(tape, links, receipt, header):
    assert instruction_digest(tape) == receipt["source_sha256"]
    plan = receipt["best"]
    layout = Layout(**plan["layout"])
    parents, children = layout.rows()
    rows = parents | children
    places = {}
    stages = defaultdict(list)
    slab = header + 2047
    for entry in plan["stage"]:
        key = tuple(entry["bits"])
        addr = slab + plan["offset"] + rows[key]
        assert key not in places and addr == slab + entry["relative_word"]
        places[key] = addr
        stages[entry["tick"]].append(key)
    assert places.keys() == rows.keys()
    assert len({addr + i for addr in places.values() for i in range(8)}) == 320
    old_records = record_map()
    old_starts = {key: addr for (_, addr), key in old_records.items()}
    kinds = {tuple(dst): kind for _, dst, kind in links}
    memory = initial_memory(header)
    scratch = [constant(0)] * 1536
    # Distinct identifiers denote the precise reaching STORE and lane, even when
    # the abstract value of both written words is an arbitrary runtime expression.
    before = list(range(len(memory)))
    after = before.copy()
    count = Counter()
    for tick, bundle in enumerate(tape):
        for slot, (op, _, ptr) in enumerate(bundle.get("load", ())):
            if op == "const":
                continue
            width = 8 if op == "vload" else 1
            kind = kinds[tick, "load", slot]
            for addr in scratch[ptr].values:
                if kind in ("d3", "d5"):
                    key = old_records[kind, addr]
                    relocated = places[key]
                    assert after[relocated : relocated + 3] == before[addr : addr + 3], (header, tick, kind, key)
                    count[kind + "_payload_fields"] += 3
                    if kind == "d5":
                        for x, y in product(range(2), repeat=2):
                            expected = 4 * addr + header - 8709 - 8 * x - 4 * y
                            assert after[relocated + 3 + 2 * x + y] == ("cursor", expected)
                            count["outgoing_cursor_fields"] += 1
                else:
                    assert after[addr : addr + width] == before[addr : addr + width], (tick, kind, addr, width)
                    count["unmodified_read_windows"] += 1
        use = 0
        for slot, (op, ptr, _) in enumerate(bundle.get("store", ())):
            (addr,) = scratch[ptr].values
            width = 8 if op == "vstore" else 1
            words = [(tick, slot, i) for i in range(width)]
            before[addr : addr + width] = words
            if not slab <= addr < slab + 256:
                use += 1
                after[addr : addr + width] = words
        for key in stages[tick]:
            use += 1
            at = places[key]
            assert slab <= at and at + 8 <= len(memory)
            old = old_starts[key]
            payload = before[old : old + 3]
            assert all(isinstance(word, tuple) for word in payload), (tick, key, "unproduced field")
            row = [*payload]
            if len(key) == 5:
                row.extend(("cursor", addr) for addr in outgoing(header, key))
            row.extend([("padding", key)] * (8 - len(row)))
            after[at : at + 8] = row
        assert use <= 2, (tick, use)
        commit(bundle_effect(bundle, scratch, memory, tick=tick), scratch, memory)
    assert after[:slab] == before[:slab] and after[slab + 256 :] == before[slab + 256 :]
    count["final_value_store_versions"] = len(after[slab + 256 :])
    return dict(count)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("source", "audit", "receipt"):
        p.add_argument(name, type=Path)
    args = p.parse_args()
    tape = json.loads(args.source.read_text())
    _, links = json.loads(args.audit.read_text())
    receipt = json.loads(args.receipt.read_text())
    for header in (7, 8):
        print(header, check(tape, links, receipt, header))
