"""Count projected compiler choice lags and print one original-row explanation per family."""

import argparse
import gzip
import hashlib
import json
import re
from collections import Counter
from pathlib import Path

from ortools.sat import cp_model_pb2

from cpsat_lab import project_bounded_lags


def study(raw):
    model = cp_model_pb2.CpModelProto.FromString(raw)
    clocks = [
        i for i, var in enumerate(model.variables) if re.fullmatch(r"c\d+|alu_c\d+_\d+|cse_sub_cycle_\d+", var.name)
    ]
    counts = Counter()
    examples = {}
    seen = set()
    for lag in project_bounded_lags(raw, clocks=clocks):
        row = model.constraints[lag.source_row]
        family = next(
            (prefix for prefix in ("select_prec_", "cse_sub_after_producer_") if row.name.startswith(prefix)), None
        )
        if family is None:
            continue
        if lag.source_row not in seen:
            counts[family] += 1
            seen.add(lag.source_row)
        family_example = examples.setdefault(family, {"row": lag.source_row, "name": row.name, "implications": []})
        if family_example["row"] == lag.source_row:
            family_example["implications"].append(
                {
                    "before": model.variables[lag.before].name,
                    "after": model.variables[lag.after].name,
                    "minimum_delay": lag.minimum_delay,
                    "guards": [("" if g >= 0 else "!") + model.variables[g if g >= 0 else ~g].name for g in lag.guards],
                }
            )
    return {"source_sha256": hashlib.sha256(raw).hexdigest(), "source_rows_by_family": counts, "examples": examples}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    args = parser.parse_args()
    raw = args.source.read_bytes()
    if args.source.suffix == ".gz":
        raw = gzip.decompress(raw)
    print(json.dumps(study(raw), indent=2, sort_keys=True))
