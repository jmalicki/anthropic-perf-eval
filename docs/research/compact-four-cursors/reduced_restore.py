from tests.test_coupled_child_continuation import coupled_records
from tests.test_packet_records import _options
from tests.test_paired_anchor_stores import run
from pathlib import Path
from collections import Counter

for name, users in [("reg", []), ("bank", [0, 1])]:
    p = coupled_records(False, users)
    p[1].update(
        offset=0, tree_resident=31, tree_resident_restore=True, restore_after_lookup=True, restore_from_fields=True
    )
    p[1].pop("users")
    p[0].pop("users")
    p[1]["anchor_users"] = list(range(10))
    o = _options(3, 80)
    o["forest_height"] = 7
    o["memory_contract"] = "frame-preserving"
    o["packet_strided_selects"] = [[4, 2, 2]]
    tape, stats, graph = run(o, p, Path("../smallrestore-" + name + ".json"))
    print(name, len(tape), Counter(e for b in tape for e, ss in b.items() for _ in ss), flush=True)
