"""Measure priority completion on stock, reduced and full native sources."""

import gzip
from hashlib import sha256
import json

from ortools.sat import cp_model_pb2

from cpsat_lab import prepare_priority_hint
from compare import ARCHIVE, ENGINES, assignment_hash

SOURCES = {
    "stock": "issue-hint-preparation/stock.pb.gz",
    "five": "cpsat-lab-reduced/native-model.pb.gz",
    "full": "native-affine-expanded/model.pb.gz",
}


def main():
    for label, path in SOURCES.items():
        data = gzip.decompress((ARCHIVE.parent / path).read_bytes())
        proto = cp_model_pb2.CpModelProto.FromString(data)
        resources = [i for i, row in enumerate(proto.constraints) if row.name in ENGINES]
        if len(resources) != len(ENGINES):
            raise ValueError(f"unexpected compiler resource count for {label}")
        result = prepare_priority_hint(data, cumulatives=resources, completion_budget=0.25)
        record = {"label": label, "source_sha256": sha256(data).hexdigest(), "completion_budget": 0.25, **result.report}
        if result.assignment:
            record["assignment_sha256"] = assignment_hash(result.assignment)
        print(json.dumps(record), flush=True)


if __name__ == "__main__":
    main()
