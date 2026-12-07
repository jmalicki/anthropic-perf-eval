"""Audit dense three-word D7 geometry and one fixed-source encoding budget."""

from collections import Counter
import json

import shared_stage as s


def audit():
    start = max(layout[1] for layout in s.layouts.values())
    overlap_end = min(layout[3] for layout in s.layouts.values())
    stride = 3
    rows = 128
    first_payload = 5
    size = rows * stride
    block_offsets = range(0, size, s.WIDTH)
    stage_addrs = {start + i for i in block_offsets}
    d7 = {ref for _, loads, _ in s.base.source_sites(s.base.tape).values() for ref in loads}
    assert len(d7) == s.BATCH
    windows = {}
    for header, profile in s.profiles:
        old = s.layouts[header][1]
        old_rows = {old + 4 * row - 4 for row in range(rows)}
        assert all(profile[ref] == old_rows for ref in d7)
        old_anchors = {p for ref in s.stages.values() for p in profile[ref]}
        assert old_anchors == {old + 4 * row - 4 for row in range(1, rows, 2)}
        versions, last = s.base.versions(profile)
        initial = []
        for (ref, lane), sources in versions.items():
            if ref in d7 or ref not in s.executable or not s.demand[ref[0], s.g.write[ref][0]] & (1 << lane):
                continue
            if any(start <= addr + lane < start + size for addr in profile[ref]):
                assert not sources
                initial.append(ref[0])
        final_writes = {
            ref
            for addr, sources in last.items()
            if max(start, s.layouts[header][2]) <= addr < start + size
            for ref, _ in sources
        }
        initial_end = max(initial)
        d7_first = min(ref[0] for ref in d7)
        final_first = min(ref[0] for ref in final_writes)
        assert initial_end < d7_first < final_first
        windows[header] = {
            "initial_read_last": initial_end,
            "d7_read_first": d7_first,
            "final_write_first": final_first,
        }

    anchor_addrs = {start + stride * row - first_payload for row in range(1, rows, 2)}
    read_addrs = {start + stride * row - first_payload for row in range(rows)}
    assert start + size <= overlap_end
    assert min(read_addrs) == start - 5 and max(read_addrs) + s.WIDTH == start + size
    assert set(range(start, start + size)) == {p + i for p in read_addrs for i in range(5, 8)}

    # A width-four staging VSTORE has payload words in lanes 1..3 and 5..7.
    # Compare exact source scratch versions. This gives spatial alignment only,
    # even if an individual payload version lives long enough to be staged later.
    payload_sources = []
    for _, ref in sorted(s.stages.items()):
        op = s.g.slots[ref]
        payload_sources.extend((op[2] + i, s.g.source(op[2] + i, ref[0])) for i in (1, 2, 3, 5, 6, 7))
    assert len(payload_sources) == size and all(ref for _, ref in payload_sources)
    alignment = Counter()
    for i in block_offsets:
        regs = [word for word, _ in payload_sources[i : i + s.WIDTH]]
        alignment[max(Counter(reg - j for j, reg in enumerate(regs)).values())] += 1

    # The original R9 P4 + bias can use k*P3 + new_bias with the same
    # four-leaf full-bias selector. Validate every row and original leaf.
    modulus = 1 << 32
    k = 4 * pow(3, -1, modulus) % modulus
    assert k != 1 and not any(op[0] == "const" and op[-1] == k for op in s.g.slots.values())
    for literal in s.literals:
        bias = s.g.slots[literal][-1]
        for _, old, _, _ in s.layouts.values():
            new_bias = (old - 4 + bias - k * (start - first_payload)) % modulus
            for row in range(rows):
                p3, p4 = start + stride * row - first_payload, old + 4 * row - 4
                assert (k * p3 + new_bias) % modulus == (p4 + bias) % modulus

    # Give the new placement its scratch repack, layout/lease changes, changed
    # D7 FMA coefficients and all new address destinations for free. Charge the
    # one coefficient LOAD and broadcast, and price each distinct address via
    # literal, relative FLOW, or scalar ALU. D9 retains 32 whole vector issues.
    arms = {}
    for name, keep, addresses in (
        ("real_r7", s.executable, stage_addrs | anchor_addrs),
        ("free_r7", s.oracle, stage_addrs),
    ):
        code, _ = s.build(keep)
        counts = Counter(engine for bundle in code for engine, ops in bundle.items() for _ in ops)
        loads = counts["load"] - 65 + len(addresses) + 1
        flow = counts["flow"]
        alu = counts["alu"]
        valu = counts["valu"] + 1
        spare_flow = max(0, 860 - flow)
        paid_scalar = max(0, loads - 1720 - spare_flow)
        arms[name] = {
            "literal_loads": loads,
            "flow": flow,
            "store": counts["store"] - len(s.stages) + len(stage_addrs),
            "literal_lanes": alu + s.WIDTH * valu,
            "minimum_lanes_at_860_load_flow_under_these_forms": alu + paid_scalar + s.WIDTH * valu,
        }
    return {
        "payload_span": [start, start + size],
        "common_slab_words": overlap_end - start,
        "stage_stores": len(stage_addrs),
        "source_memory_epochs": windows,
        "r7_anchor_values": len(anchor_addrs),
        "shared_values": len(stage_addrs & anchor_addrs),
        "distinct_stage_and_anchor_values": len(stage_addrs | anchor_addrs),
        "unchanged_scratch_words_per_dense_tile": dict(sorted(alignment.items())),
        "r9_binary_adds_replaced_by_fmas": len(s.outer),
        "r9_multiplier": k,
        "price_by_fixed_source_forms": arms,
    }


if __name__ == "__main__":
    print(json.dumps(audit(), sort_keys=True))
