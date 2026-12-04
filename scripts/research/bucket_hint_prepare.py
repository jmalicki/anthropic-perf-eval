"""Prepare fixed packed 4/4 and 8/8 bucket models for the hint experiment."""

import json, pickle, sys
from pathlib import Path
from scripts.research.retiming_price_certificate import Graph
from scripts.research.retiming_calendar import interval_ends
from scripts.research.retiming_buckets import build_bucket_model

out = Path(sys.argv[2])
out.mkdir(parents=True, exist_ok=True)
raw = Path(sys.argv[1]).read_bytes()
graph = Graph.from_tape(json.loads(raw), project_valu_shift=True)
for size in (4, 8):
    b = build_bucket_model(graph, 880, interval_ends(880, size, size, None), count_interchangeable=True)
    error = b.model.validate()
    if error:
        raise ValueError(f"invalid {size}/{size} model: {error}")
    if not b.model.export_to_file(str(out / f"model-{size}.pb")):
        raise OSError(f"failed to export {size}/{size} model")
    info = {
        "ends": b.ends,
        "lower": b.lower,
        "upper": b.upper,
        "members": b.counted.members,
        "indices": [x.index for x in b.counted.counts],
    }
    with open(out / f"meta-{size}.pkl", "wb") as f:
        pickle.dump(info, f)
    print(size, len(b.groups.members), len(info["indices"]), len(b.model.proto.constraints), flush=True)
