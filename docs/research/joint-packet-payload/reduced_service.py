"""Check all three service cases against the archived reduced native controls."""

import gzip
import json
from pathlib import Path

from cpsat_lab.case_floor import case_issue_floor
from ortools.sat import cp_model_pb2

HERE = Path(__file__).resolve().parent


def controls():
    result = {}
    for name, optimum, incumbent in (("ordinary", 36, [45, 47, 36]), ("spread", 58, [76, 60, 58])):
        raw = gzip.decompress((HERE / (name + ".pb.gz")).read_bytes())
        source = cp_model_pb2.CpModelProto.FromString(raw)
        (end,) = source.objective.vars
        (group,) = (i for i, row in enumerate(source.constraints) if row.name.startswith("alt_one_"))
        resources = [i for i, row in enumerate(source.constraints) if row.HasField("cumulative")]
        resources = [i for i in resources if source.constraints[i].name != "cumul_scratch"]
        baseline = case_issue_floor(raw, end=end, exactly_one=group, cumulatives=resources)
        derived = case_issue_floor(raw, end=end, exactly_one=group, cumulatives=resources, implied_clocks=True)
        floors = [a["floor"] for a in derived["arms"]]
        if derived["floor"] != optimum or any(f > w for f, w in zip(floors, incumbent, strict=True)):
            raise ValueError("reduced service disagrees with the native checked incumbents")
        result[name] = {
            "source_sha256": derived["source_sha256"],
            "without_presence_implications": [a["floor"] for a in baseline["arms"]],
            "with_presence_implications": floors,
            "open_floor": derived["floor"],
            "known_incumbents": incumbent,
        }
    return result


if __name__ == "__main__":
    print(json.dumps(controls(), indent=2))
