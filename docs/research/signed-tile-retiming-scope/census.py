"""Compare fixed physical paths and resource floors under scratch-order relaxation."""

import hashlib
import json
from dataclasses import replace
from pathlib import Path
import sys

from scripts.kernel_lift import asap, condense, heights
from scripts.research.core_guided_retiming import ExtendedHeader, lift_tape
from scripts.research.retiming_windows import mandatory_window_floor
from scripts.reschedule_kernel import capacity_window_floor
from verification.memory_alias import MemLayout

path = Path(sys.argv[1])
record = json.loads((path / "receipt.json").read_bytes())
code = json.loads((path / "kernel.json").read_bytes())
assert hashlib.sha256(json.dumps(code, separators=(",", ":")).encode()).hexdigest() == record["digest"]
kwargs = {
    "forest_height": record["shape"]["height"],
    "batch_size": record["shape"]["batch"],
    "rounds": record["shape"]["rounds"],
}
g = lift_tape(code, [MemLayout(**kwargs), ExtendedHeader(**kwargs)])
summary = {}
for mode, graph in [
    ("fixed_scratch", g),
    (
        "released_scratch_order",
        replace(g, edges={edge: lag for edge, lag in g.edges.items() if edge in g.raw or edge in g.memory}),
    ),
    ("data_only", replace(g, edges={edge: lag for edge, lag in g.edges.items() if edge in g.raw})),
]:
    condensed = condense(graph)
    lo = asap(graph, condensed)
    hi = heights(graph, condensed)
    path_floor = max(l + h for l, h in zip(lo, hi, strict=True))
    floor = capacity_window_floor(graph, lo, hi, set())
    window = mandatory_window_floor(
        graph, condensed, lo, hi, set(), set(), lower=max(path_floor, floor["bound"]), horizon=len(code), propagate=True
    )
    summary[mode] = {
        "edges": len(graph.edges),
        "path": path_floor,
        "engine_window": floor,
        "two_sided_window_bound": window["bound"] if window else None,
    }
print(json.dumps({"source_sha256": record["digest"], "shape": record["shape"], "modes": summary}, indent=2))
