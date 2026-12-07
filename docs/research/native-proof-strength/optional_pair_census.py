"""Count clock-relative pair conflicts in the archived compiler ALU cumulative."""

import gzip
import hashlib
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from cpsat_lab.optional_lags import find_optional_pair_lags


def census(path):
    data = gzip.decompress(path.read_bytes())
    source = cp_model_pb2.CpModelProto.FromString(data)
    (resource,) = (i for i, c in enumerate(source.constraints) if c.name == "cumul_alu")
    pairs = find_optional_pair_lags(data, cumulative=resource)
    rows = [(p.before, p.after, *p.literals) for p in pairs]
    sample = next(
        (
            p
            for p in pairs
            if source.variables[p.before].name in ("c11001", "c165")
            and source.variables[p.after].name in ("completion_c11095", "completion_c169")
        ),
        None,
    )
    return {
        "file": f"{path.parent.name}/{path.name}",
        "source_sha256": hashlib.sha256(data).hexdigest(),
        "ordered_row_keys_sha256": hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest(),
        "implied_rows": len(rows),
        "distinct_literal_pairs": len({p.literals for p in pairs}),
        "distinct_window_endpoints": len({(p.before, p.after) for p in pairs}),
        "named_example": None
        if sample is None
        else {
            "before": source.variables[sample.before].name,
            "after": source.variables[sample.after].name,
            "literals": [source.variables[i if i >= 0 else ~i].name for i in sample.literals],
            "lane_counts": [len(group) for group in sample.paths],
        },
    }


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    for filename in (
        "cpsat-lab-lane-channel/sorted-3r-b16.pb.gz",
        "cpsat-lab-reduced/native-model.pb.gz",
        "cpsat-lab-three-round/native-model.pb.gz",
        "native-proof-strength/native-control.pb.gz",
    ):
        print(json.dumps(census(root / filename)), flush=True)
