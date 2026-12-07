"""Audit exact raw snapshot capture and fixed-date scratch overlap for a D7 Tree lease."""

from collections import Counter, defaultdict
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "shared-d7-staging"))
import sparse_splats as z
from scripts.research.frozen_region import FrozenRegion
from verification.scratch_lane_demand import load_demand

s = z.s
base = s.base


def runs(values):
    pairs = []
    for x in sorted(values):
        if not pairs or x > pairs[-1][1] + 1:
            pairs.append([x, x])
        else:
            pairs[-1][1] = x
    return pairs


def audit(code, dates, header, start, name, output=None):
    inverse = {d: t for t, d in dates.items()}
    start_stage = {start + o + i: dates[ref[0]] for o, ref in s.stages.items() for i in range(8)}
    band = set(start_stage)
    reads = defaultdict(list)
    masked = defaultdict(list)
    writes = defaultdict(list)
    at_stage = {}
    any_exact = set()
    fixed_raw_refs = set()
    fixed_vloads = []
    samples = {}
    demand = load_demand(code)
    d7 = {dates[ref[0]]: set() for _, ops, _ in base.source_sites(base.tape).values() for ref in ops}
    for _, ops, _ in base.source_sites(base.tape).values():
        for r in ops:
            d7[dates[r[0]]].add(base.graph.slots[r][1])
    last_need = defaultdict(lambda: -1)
    stagewords = defaultdict(list)
    for word, t in start_stage.items():
        stagewords[t].append(word)
    possible_raw = defaultdict(set)
    graph = FrozenRegion(code, (), start=0, stop=len(code))
    observed = defaultdict(set)
    snapshots = {}
    live_scratch = {}
    live_masks = {}
    refs_by_tick = defaultdict(list)
    for r in graph.effects:
        refs_by_tick[r[0]].append(r)
    last_use = {k: max(r[0] for r in rs) for k, rs in graph.versions.items() if rs}
    end_at = [-1] * 1536
    stageblocks = list(range(start, start + 512, 8))
    movedelta = start - (s.anchor if name == "779" else header + 2047)

    def collect(t, scratch, memory):
        perhaps = {}
        for reg, w in enumerate(scratch):
            if w.origin in band and w.mask == 0:
                perhaps.setdefault(w.origin, []).append(reg)
        any_exact.update(perhaps)
        snapshots[t] = {w: tuple(qs) for w, qs in perhaps.items()}
        live_scratch[t] = (
            sum(end >= t for end in end_at),
            {w.origin for reg, w in enumerate(scratch) if end_at[reg] >= t and w.origin in band and not w.mask},
        )
        live_masks[t] = {w.origin for reg, w in enumerate(scratch) if end_at[reg] >= t and w.origin in band}
        if t in stagewords:
            for word in stagewords[t]:
                at_stage[word] = perhaps.get(word, [])
        for e in ("load", "store"):
            for i, op in enumerate(code[t].get(e, [])):
                if op[0] == "const":
                    continue
                if e == "load":
                    dest, ptr = op[1:3]
                    v = scratch[ptr].values
                    n = 8 if op[0] == "vload" else 1
                    assert v
                    if n == 8 and len(v) == 1:
                        fixed_vloads.append((t, next(iter(v)), demand[t, dest]))
                    if dest in d7.get(t, ()):
                        for a in v:
                            for j in range(n):
                                if demand[t, dest] & (1 << j):
                                    last_need[a + j + movedelta] = max(last_need[a + j + movedelta], t)
                        continue
                    for j in range(n):
                        q = [memory[a + j] for a in v]
                        header_word = next(iter(v)) + j if len(v) == 1 and next(iter(v)) + j < header else None
                        exact = header_word if header_word is not None else q[0].origin
                        if len(set(q)) == 1 and exact in band:
                            word = exact
                            row = (t, i, j, len(v), dest + j, demand[t, dest] >> j & 1)
                            (masked if q[0].mask else reads)[word].append(row)
                            if len(v) == 1 and n == 8 and q[0].mask == 0:
                                fixed_raw_refs.add((t, i, next(iter(v))))
                        if demand[t, dest] >> j & 1:
                            for a in v:
                                if a + j in band:
                                    observed[a + j].add(
                                        (t, i, j, len(v), memory[a + j].origin == a + j and not memory[a + j].mask)
                                    )
                                if a + j in band and memory[a + j].origin == a + j and not memory[a + j].mask:
                                    possible_raw[a + j].add((t, i, j, len(v)))
                else:
                    ptr = op[1]
                    v = scratch[ptr].values
                    assert v
                    width = 8 if op[0] == "vstore" else 1
                    for a in v:
                        for j in range(width):
                            if a + j in band:
                                writes[a + j].append(
                                    (t, i, j, len(v), op[0], scratch[op[2] + j].origin, scratch[op[2] + j].mask)
                                )
        for ref in refs_by_tick[t]:
            for word in graph.effects[ref][0]:
                end_at[word] = last_use.get((word, ref), -1)
        if t in (100, len(code) - 1):
            samples[t] = perhaps

    base.prove(code, header, observe=collect)
    d7_payload = set(last_need)
    block_restore = {a: max(start_stage[a] + 1, *(last_need.get(w, -1) for w in range(a, a + 8))) for a in stageblocks}
    restore_at = {w: block_restore[start + ((w - start) // 8) * 8] for w in band}
    exact_by_stage = {w for w in band if any(t <= start_stage[w] for t, *_ in reads[w])}
    exact_at_restore = {
        w
        for w, ls in reads.items()
        if any(
            t <= start_stage[w] and all(r[0] >= restore_at[w] or r[0] <= t for r in graph.writers[dst])
            for t, _, _, _, dst, _ in ls
        )
    }
    live_to_restore = {
        w
        for w in band
        if at_stage[w]
        and any(all(r[0] >= restore_at[w] or r[0] < start_stage[w] for r in graph.writers[dst]) for dst in at_stage[w])
    }
    any_stage = {w for w in band if at_stage[w]}
    late_collision = {w: sorted(r for r in possible_raw[w] if start_stage[w] < r[0] <= last_need[w]) for w in band}
    late_collision = {w: rs for w, rs in late_collision.items() if rs}
    early_exact_VLOAD = {
        w
        for w in band
        if any(
            t <= start_stage[w] and a == 1 and (t, i) in {(t, i) for t, i, a in fixed_raw_refs}
            for t, i, _, a, *_ in reads[w]
        )
    }
    # Minimum width-8 contiguous read-cover when all existing early captures are granted.
    missing = band - exact_by_stage - any_stage
    added = []
    while missing:
        a = min(missing)
        added.append(a)
        missing = {w for w in missing if w >= a + 8}
    full_early = [a for a in stageblocks if all(w in exact_by_stage | any_stage for w in range(a, a + 8))]
    full_safe = [
        a
        for a in full_early
        if all(
            not any(start_stage[w] < r[0] <= restore_at[w] for r in observed[w])
            and not any(start_stage[w] <= r[0] <= restore_at[w] for r in writes[w])
            for w in range(a, a + 8)
        )
    ]
    complete_from_one_scratch = []
    kept_complete = []
    for a in full_safe:
        timeline = range(restore_at[a], len(code))
        for t in timeline:
            if not all(
                not any(restore_at[a] < r[0] <= t for r in observed[w] | set(writes[w])) for w in range(a, a + 8)
            ):
                break
            snap = snapshots[t]
            if any(all(reg + i in snap.get(a + i, ()) for i in range(1, 8)) for reg in snap.get(a, ())):
                complete_from_one_scratch.append([a - header, t])
                break
        seen = [
            reg
            for reg in snapshots[start_stage[a]].get(a, ())
            if all(reg + i in snapshots[start_stage[a]].get(a + i, ()) for i in range(1, 8))
        ]
        seen = [
            reg
            for reg in seen
            if all(not any(start_stage[a] <= r[0] < restore_at[a] for r in graph.writers[reg + i]) for i in range(8))
        ]
        if seen:
            kept_complete.append([a - header, seen])
    peak_all = []
    peak_known = []
    peak_safe = []
    for t, (n, live) in live_scratch.items():
        needed = {w for w in band if start_stage[w] < t <= restore_at[w]}
        peak_all.append((n + len(needed - live_masks[t]), t, n, len(needed), len(needed - live_masks[t])))
        known = needed & (exact_by_stage | any_stage)
        peak_known.append((n + len(known - live_masks[t]), t, n, len(known), len(known - live_masks[t])))
        safe = needed & {w for a in full_safe for w in range(a, a + 8)}
        peak_safe.append((n + len(safe - live_masks[t]), t, n, len(safe), len(safe - live_masks[t])))
    store_refs = {(t, i, op) for w in band for t, i, _, _, op, _, _ in writes[w] if start_stage[w] <= t <= last_need[w]}
    by_orig_word = {
        (w - header): [(t, inverse.get(t), i, j, n, dst, d) for t, i, j, n, dst, d in rows]
        for w, rows in reads.items()
        if rows
    }
    late_fixed = [(a, m) for t, a, m in fixed_vloads if t >= max(peak_all)[1]]
    result = dict(
        name=name,
        header=header,
        stage_range=[min(start_stage.values()), max(start_stage.values())],
        d7_last_min_max=[min(last_need[w] for w in d7_payload), max(last_need[w] for w in d7_payload)],
        d7_demanded=len(d7_payload),
        early_exact_loads=len(exact_by_stage),
        early_exact_vload_words=len(early_exact_VLOAD),
        exact_any_time=len([w for w, rs in reads.items() if rs]),
        exact_in_scratch_at_stage=len(any_stage),
        all_source_loaded_or_held_by_stage=len(exact_by_stage | any_stage),
        exact_origin_ever=len(any_exact),
        captured_versions_surviving_until_last_d7=len(exact_at_restore),
        scratch_at_stage_surviving=len(live_to_restore),
        potential_extra_raw_vloads=len(added),
        optimistic_missing_after_all_constant_time_loads=len(band - {w for w, x in reads.items() if x}),
        missing_fixed_stage_relative=runs(w - header for w in band - exact_by_stage - any_stage),
        raw_colliding_words=len(late_collision),
        raw_collision_minmax=[
            min(r[0] for ls in late_collision.values() for r in ls),
            max(r[0] for ls in late_collision.values() for r in ls),
        ]
        if late_collision
        else [],
        exact_full_blocks=len(full_early),
        remaining_full_blocks_relative=[a - header for a in full_safe],
        direct_existing_contiguous_restore_sites=complete_from_one_scratch,
        kept_contiguous_packets=kept_complete,
        peak_all_grant_missing=max(peak_all),
        peak_only_existing_captures=max(peak_known),
        late_fixed_vloads=len(late_fixed),
        late_fixed_undemanded_words=sum(8 - m.bit_count() for a, m in late_fixed),
        late_fixed_iv_reads=sum(header + 2047 <= a < header + 2559 for a, m in late_fixed),
        peak_safe_only=max(peak_safe),
        live_native_peak=max((n, t) for t, (n, _) in live_scratch.items()),
        raw_colliding_refs=len({r[:2] for a in late_collision for r in late_collision[a]}),
        source_stores_active=list(sorted((t, inverse.get(t), i, op) for t, i, op in store_refs)),
        early_captures_by_word=runs([w - header for w in exact_by_stage | any_stage]),
        exact_by_tick100=len(samples.get(100, {})),
        if_fully_delayed_capture_sites=len(fixed_raw_refs),
        late_exact_word_ranges=runs([w - header for w, rs in reads.items() if rs]),
    )
    # Separate raw VLOAD-backed capture that can be repacked from existing memory restores.
    if output is not None:
        with output.open("x") as out:
            json.dump(
                dict(
                    reads=by_orig_word,
                    stage={w - header: t for w, t in start_stage.items()},
                    restore={w - header: t for w, t in restore_at.items()},
                ),
                out,
            )

    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path)
    parser.add_argument("--offset", action="append", type=int, help="tree-relative start (repeatable)")
    args = parser.parse_args()
    if args.out_dir:
        args.out_dir.mkdir()
    sparse, dates = z.compose(s.executable, 3, 57)
    original = base.tape
    for offset in args.offset or (-5, 3, 11):
        for name, code, mapping in (("767", original, dict(enumerate(range(len(original))))), ("779", sparse, dates)):
            for header in (7, 8):
                record = args.out_dir / f"{name}-{header}+{offset}.json" if args.out_dir else None
                print(json.dumps(audit(code, mapping, header, header + offset, name, record)), flush=True)


if __name__ == "__main__":
    main()
