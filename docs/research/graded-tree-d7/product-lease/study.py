"""Price full-width product-layout stores against the actual shallow record lifetimes."""

import argparse
from collections import Counter, defaultdict
from dataclasses import asdict
from itertools import product
import json
from pathlib import Path
import sys

from scripts.research.constant_issue_repair import instruction_digest
from scripts.research.frame_provenance import Word, bundle_effect, commit, constant
from scripts.research.product_record_layout import measure, search

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from signed_parent import tagged_child, tagged_layouts

WIDTH = 8


def record_map():
    parent = next(tagged_layouts())
    records = {}
    for h, m, low in product(range(2), repeat=3):
        # The product grammar consumes digits 1 + low. The source digit is b2 - 2.
        r = 7 - 4 * h - 2 * m - (1 - low)
        records["d3", 2048 + parent.row(r)] = (h, m, low)
        for a, b in product(range(2), repeat=2):
            records["d5", 2048 + tagged_child(r, a, 1 - b)] = (h, m, low, a, b)
    return records


def initial_memory(header):
    slab = header + 2047
    values = slab + 256
    fields = [16, 2047, 256, 10, header, slab, values, values + 256][:header]
    memory = [constant(x) for x in fields] + [Word(origin=i) for i in range(header, slab + 512)]
    memory[slab:values] = [constant(0)] * 256
    return memory


def profile(tape, links, header):
    slab = header + 2047
    values = slab + 256
    memory = initial_memory(header)
    scratch = [constant(0)] * 1536
    kinds = {tuple(dst): kind for _, dst, kind in links}
    records = record_map()
    reads = defaultdict(list)
    stores = defaultdict(list)
    inputs = defaultdict(list)
    outputs = defaultdict(list)
    occupied = Counter()
    for tick, bundle in enumerate(tape):
        for i, (op, _, pointer, *rest) in enumerate(bundle.get("load", ())):
            if op == "const":
                continue
            assert op in ("vload", "load") and not rest
            kind = kinds[tick, "load", i]
            bases = scratch[pointer].values
            assert bases
            width = WIDTH if op == "vload" else 1
            if kind in ("d3", "d5"):
                for addr in bases:
                    reads[records[kind, addr]].append(tick)
            else:
                for addr in bases:
                    for k in range(addr, addr + width):
                        if k >= values:
                            inputs[k - slab].append(tick)
        for op, pointer, _ in bundle.get("store", ()):
            (addr,) = scratch[pointer].values
            width = WIDTH if op == "vstore" else 1
            touched = range(addr, addr + width)
            if slab <= addr < values:
                assert max(touched) < values
                for k in touched:
                    stores[k].append(tick)
            else:
                occupied[tick] += 1
                for k in touched:
                    if k >= values:
                        outputs[k - slab].append(tick)
        commit(bundle_effect(bundle, scratch, memory, tick=tick), scratch, memory)
    assert set(inputs) == set(outputs) == set(range(256, 512))
    assert all(len(s) == 1 for s in [*inputs.values(), *outputs.values()])
    assert len(reads) == 40
    ready = {}
    for (_, start), key in records.items():
        times = {t for word in range(start, start + 3) for t in stores[word]}
        assert len(times) == 1 and max(times) < min(reads[key])
        ready[key] = max(times)
    return dict(
        ready=ready,
        first={k: min(v) for k, v in reads.items()},
        last={k: max(v) for k, v in reads.items()},
        occupied=occupied,
        release={k: v[0] for k, v in inputs.items()},
        deadline={k: v[0] for k, v in outputs.items()},
    )


def assign(windows, occupied):
    """Earliest-deadline unit jobs on a capacitated STORE port, with integer release dates."""
    left = dict(windows)
    chosen = {}
    for tick in range(min(a for a, b in windows.values()), max(b for a, b in windows.values()) + 1):
        due = sorted((b, k) for k, (a, b) in left.items() if a <= tick)
        if due and due[0][0] < tick:
            return None
        for _, k in due[: 2 - occupied[tick]]:
            chosen[k] = tick
            del left[k]
        if not left:
            return chosen
    return None


def store_windows(profiles, rows, offset):
    windows = {}
    late_input = {}
    late_output = {}
    borrowed = set()
    for key, start in rows.items():
        cells = range(offset + start, offset + start + WIDTH)
        borrowed.update(w for w in cells if w >= 256)
        earliest = max(p["ready"][key] for p in profiles)
        latest = min(p["first"][key] - 1 for p in profiles)
        for p in profiles:
            for w in cells:
                if w < 256:
                    continue
                earliest = max(earliest, p["release"][w])
                if p["release"][w] > latest:
                    late_input[w] = p["release"][w] - latest
                if p["last"][key] > p["deadline"][w]:
                    late_output[w] = p["last"][key] - p["deadline"][w]
        windows[key] = (earliest, latest)
    return windows, borrowed, late_input, late_output


def assess(profiles, rows, offset):
    windows, borrowed, late_input, late_output = store_windows(profiles, rows, offset)
    reserved = profiles[0]["occupied"]
    assert all(p["occupied"] == reserved for p in profiles)
    scheduled = None if late_input or late_output else assign(windows, reserved)
    return borrowed, late_input, late_output, scheduled


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("tape", type=Path)
    ap.add_argument("audit", type=Path)
    args = ap.parse_args()
    tape = json.loads(args.tape.read_text())
    _, links = json.loads(args.audit.read_text())
    profiles = [profile(tape, links, h) for h in (7, 8)]
    counts = Counter()
    best = None
    layouts = search(400, 8, 3, 7)
    for layout in layouts:
        parents, children = layout.rows()
        rows = parents | children
        size = measure(layout, 3, 7)["read_span"]
        for offset in range(513 - size):
            borrowed, late_input, late_output, scheduled = assess(profiles, rows, offset)
            counts["placements"] += 1
            counts["input_safe"] += not late_input
            counts["output_safe"] += not late_output
            counts["joint_safe"] += scheduled is not None
            key = (scheduled is None, len(late_input) + len(late_output), len(borrowed), offset)
            if best is None or key < best[0]:
                best = (
                    key,
                    dict(
                        layout=asdict(layout),
                        offset=offset,
                        read_span=size,
                        borrowed_value_words=len(borrowed),
                        input_hazards=len(late_input),
                        output_hazards=len(late_output),
                        stage=[
                            dict(bits=k, relative_word=rows[k] + offset, tick=t)
                            for k, t in sorted((scheduled or {}).items())
                        ],
                    ),
                )
    print(
        json.dumps(
            dict(source_sha256=instruction_digest(tape), layouts=len(layouts), counts=counts, best=best[1]), indent=2
        )
    )


if __name__ == "__main__":
    main()
