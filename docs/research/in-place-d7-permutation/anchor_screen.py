"""Check existing early suppliers for two anchors per D5 row."""

from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import sys

from scripts.research.frame_provenance import Word, bundle_effect, commit, constant
from study import entry

PIN = "9e9a9cf624a2b853faaef3a02c798a3e96b5a91aa52d8514600cb9859a4aaa55"


def audit(tape, *, first_row=119):
    snapshot = {}
    first_d5 = {}
    ready = {}
    all_d5_loads = Counter()
    for header in (7, 8):
        fields, indices, values = entry(header)
        memory = list(map(constant, fields)) + [Word(origin=i) for i in range(header, values + 256)]
        scratch = [constant(0)] * 1536
        defined = {}
        expected = frozenset(range(indices + 24, indices + 120, 3))
        got_first = False
        for tick, bundle in enumerate(tape):
            shape = sum(op[0] == "vload" and scratch[op[2]].values == expected for op in bundle.get("load", ()))
            if shape:
                all_d5_loads[header] += shape
                if not got_first:
                    got_first = True
                    first_d5[header] = tick
                    snapshot[header] = scratch[:]
            event = bundle_effect(bundle, scratch, memory, tick=tick)
            if not got_first:
                for word, result in event.scratch_writes.items():
                    if result.const is not None:
                        defined[tick, word] = result.const - header
            commit(event, scratch, memory)
        ready[header] = defined

    launch = first_d5[7]
    if first_d5[8] != launch or all_d5_loads != {7: 256, 8: 256}:
        raise ValueError("D5 unexpectedly has a different shape or deadline")
    choices = {first_row + 6 * i for i in range(64)}
    possible = {v for k, v in ready[7].items() if ready[8].get(k) == v}
    instant = {
        w7.const - 7
        for w7, w8 in zip(snapshot[7], snapshot[8], strict=True)
        if w7.const is not None and w8.const == w7.const + 1
    }
    slack = {
        "load": sum(2 - len(b.get("load", ())) for b in tape[:launch]),
        "flow": sum(1 - len(b.get("flow", ())) for b in tape[:launch]),
        "arithmetic_lanes": sum(60 - len(b.get("alu", ())) - 8 * len(b.get("valu", ())) for b in tape[:launch]),
    }

    return {
        "first_D5_query_tick": launch,
        "D5_queries_per_ABI": all_d5_loads[7],
        "existing_D5_payload_words": 96,
        "new_anchor_fields": len(choices),
        "retained_old_Index_D5_table": [24, 120],
        "size_five_D5_table_candidate": [24, 184],
        "actual_post_overlay_Index_spill_interval": [184, 232],
        "ready_exact_early_anchor_offsets": sorted(choices & possible),
        "still_live_exact_anchor_offsets_at_first_query": sorted(choices & instant),
        "missing_exact_early_anchor_words": len(choices - possible),
        "prefix_issue_vacancies": slack,
        "full_kernel_possible_address_lane_removal_before_new_routing": 256,
        "scalar_stage_STOREs_if_no_wide_packing": 32 * 5,
        "total_prefix_STORE_slots_even_if_uncontested": 2 * launch,
        "max_net_lane_saving_vs_ordinary_given_only_new_scalar_anchors": 26 + 256 - len(choices - possible),
        "scope": "one FMA retired in each of 32 groups, with a paid selected-anchor supply",
    }


if __name__ == "__main__":
    data = json.loads(Path(sys.argv[1]).read_text())
    digest = sha256(json.dumps(data, separators=(",", ":")).encode()).hexdigest()
    if digest != PIN:
        raise ValueError("expected the pinned affine 888 overlay")
    print(json.dumps(audit(data), indent=2, sort_keys=True))
