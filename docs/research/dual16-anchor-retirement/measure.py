"""Check consumer-specific store retirement with both frame obligations and exact scratch predicates."""

import argparse
from collections import Counter
import gzip
import json
from pathlib import Path

from closure import (
    bank,
    closed,
    frame_cover,
    graph,
    live_cover,
    lo,
    merge_profiles,
    pred,
    prove,
    replaced,
    src,
    sym,
    tape,
    totals,
    whole,
)
from replay import concrete, filtered, problem, frozen_problem


def supplier_audit(profiles, data, live):
    bank_stores = {r for (load, _), edges in data.items() if load in bank for r, _ in edges}
    table_fields = set()
    for ref in bank_stores:
        op, _, word = graph.slots[ref]
        assert op == "store"
        packet = graph.source(word, ref[0])
        load = graph.slots[packet]
        assert load[0] == "vload" and word - load[1] in (3, 4)
        table_fields.update(data[packet, word - load[1]])

    def version(ref, word):
        parent = graph.source(word, ref[0])
        return parent, word - graph.write[parent][0]

    field_versions = {version(ref, graph.slots[ref][2] + i) for ref, i in table_fields}
    for header, addresses in profiles:
        stages = {}
        for ref, bases in addresses.items():
            if ref[1] != "store" or graph.slots[ref][0] != "vstore" or len(bases) != 1:
                continue
            (base,) = bases
            offset = base - header - 2047
            if offset in range(0, 512, 8):
                stages.setdefault(offset, ref)
        assert len(stages) == 64
        stage_versions = {version(ref, graph.slots[ref][1]) for ref in stages.values()}
        assert field_versions == stage_versions and field_versions <= live
        assert set(stages.values()) <= {r for r, i in live}
    return dict(
        scalar_stores=len(bank_stores),
        d5_table_fields=len(table_fields),
        identical_d7_staging_address_versions=len(field_versions),
        producers=dict(sorted(Counter(graph.slots[r][0] for r, i in field_versions).items())),
    )


def report(profiles):
    data, final, footprint = merge_profiles(profiles)
    roots = set().union(*final.values())
    all_slots = set(graph.slots)

    def summarize(cut):
        old = live_cover(data, roots, cut)
        live, rounds = frame_cover(data, final, footprint, cut)
        kept = {r for r, i in live}
        return live, dict(
            whole_slots_removed=totals(all_slots - kept),
            frame_iterations=rounds,
            extra_frame_saves=totals({r for r, i in old} - kept),
        )

    original, without = summarize(set())
    alternate, with_oracle = summarize(replaced)
    old = {r for r, i in original}
    new = {r for r, i in alternate}
    gain = old - new
    assert not (new - old)
    return (
        dict(
            source_cleanup=without,
            oracle=with_oracle,
            incremental=totals(gain),
            beyond_fixed_stores=totals(gain - closed),
            newly_unused_lanes_of_retained_issues=dict(
                sorted(Counter(r[1] for r, i in original - alternate if r in new).items())
            ),
            supplier=supplier_audit(profiles, data, alternate),
            full_physical_read_control=whole(data, roots, False),
            demanded_word_control=whole(data, roots, True),
            newly_private_arithmetic=[(r, graph.slots[r]) for r in sorted(gain - closed) if r[1] in ("alu", "valu")],
        ),
        old,
        new,
    )


def main():
    if not __debug__:
        raise RuntimeError("run with assertions enabled")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-clean", type=Path)
    args = parser.parse_args()
    symbolic = [(h, sym(h)) for h in (7, 8)]
    result, old, new = report(symbolic)
    corrected = filtered(old)
    conditional = filtered(new)
    assert totals(set(graph.slots) - old)["arithmetic"] == 17
    assert result["beyond_fixed_stores"]["arithmetic"] == 25
    samples = []
    replays = []
    for model in (problem, frozen_problem):
        for seed in (1, 67, 123, 9241):
            addresses = concrete(model, seed, corrected)
            concrete(model, seed, conditional, replaced)
            # Kernel image starts the tree at the header length.
            h = 7 if model is frozen_problem else 8
            samples.append((h, addresses))
            replays.append([model.__name__, seed, 889])
    estimated, est_old, est_new = report(samples)
    assert old == est_old and new == est_new
    if args.write_clean:
        with args.write_clean.open("xb") as f:
            f.write(gzip.compress(json.dumps(corrected, separators=(",", ":")).encode(), mtime=0))
    print(
        json.dumps(
            dict(
                source=src.digest(tape),
                source_slots=src.count(tape),
                preserved_predicate_producers=len(pred),
                fixed_store_retirement=totals(closed),
                all_input=result,
                source_cleanup_slots=[(ref, graph.slots[ref]) for ref in sorted(set(graph.slots) - old)],
                source_cleanup_frame=[prove(corrected, h) for h in (7, 8)],
                additional_vector_stores=[
                    (ref, graph.slots[ref]) for ref in sorted(old - new) if graph.slots[ref][0] == "vstore"
                ],
                sampled_union_matches_all_input_slot_sets=True,
                sampled_union_incremental=estimated["incremental"],
                cleaned_source=src.digest(corrected),
                cleaned_slots=src.count(corrected),
                oracle_slot_counts=src.count(conditional),
                complete_memory_replays=replays,
            ),
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
