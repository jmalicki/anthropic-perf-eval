import sys, json, itertools
from pathlib import Path

root = Path.cwd()
sys.path.insert(0, str(root / "docs/research/coupled-child-continuation"))
import measure

base = measure.workload


def fixture(name, mask, separate):
    opts, packets, depth = base("anchored", 0, False)
    users = [g for g in (0, 1) if mask & (1 << g)]
    packets[0]["anchor_banks"] = [{"offset": 0, "users": users}] if users else []
    opts["packet_strided_selects"] = [[4, 2, 2]]
    return opts, packets, depth


measure.workload = fixture
for label, mask, dt in [("register", 0, 1.0), ("bank", 3, 1.0)] + [(f"open-{k}", k, 0.25) for k in range(4)]:
    try:
        r = measure.measure("anchored", mask, dt, Path("..") / "controls" / label, False, True)
    except RuntimeError as exc:
        r = {"unavailable": str(exc)}
    print("RECEIPT", label, json.dumps(r), flush=True)
