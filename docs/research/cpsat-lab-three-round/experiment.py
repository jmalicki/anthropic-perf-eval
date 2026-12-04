"""Compare the unchanged native optimization with implied mode-precedence rows."""

import gzip
import hashlib
import json
from pathlib import Path

from cpsat_lab import compare_proof_effort
from ortools.sat import cp_model_pb2
from ternary import add_mode_precedences
from scripts.research.temporal_domain_closure import temporal_bounds


def main():
    raw = gzip.decompress((Path(__file__).parent / "native-model.pb.gz").read_bytes())
    proto = cp_model_pb2.CpModelProto.FromString(raw)
    makespan = next(i for i, v in enumerate(proto.variables) if v.name == "makespan")
    before_lo, before_hi, before_edges = temporal_bounds(proto, (makespan, 53))
    stats = add_mode_precedences(proto)
    after_lo, after_hi, after_edges = temporal_bounds(proto, (makespan, 53))
    tightened = sum(a > b for a, b in zip(after_lo, before_lo, strict=True)) + sum(
        a < b for a, b in zip(after_hi, before_hi, strict=True)
    )
    candidate = proto.SerializeToString(deterministic=True)
    result = compare_proof_effort(raw, candidate, deterministic_budget=4)
    print(
        json.dumps(
            {
                "source_sha256": hashlib.sha256(raw).hexdigest(),
                "rows": stats,
                "h53_temporal": {
                    "before_edges": before_edges,
                    "after_edges": after_edges,
                    "tightened_domain_endpoints": tightened,
                    "before_makespan": [before_lo[makespan], before_hi[makespan]],
                    "after_makespan": [after_lo[makespan], after_hi[makespan]],
                },
                "comparison": result,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
