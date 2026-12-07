"""Compare matched full-source feasibility probes at a proved interior service ceiling."""

import argparse
from collections import defaultdict
import json
import math
from pathlib import Path

from cpsat_lab import compare_models
from ortools.sat import cp_model_pb2

from endpoint import read_model, require
from interior_transfer import service_ceiling, source_matching
from optimizer import MAX, MIN, linear, new_var
from prefix import CAPACITY


def build(raw, horizon, producer, consumer, small):
    model, hull, _, _, edges, pairs = source_matching(raw, horizon, producer, consumer)
    if small:
        bands = defaultdict(list)
        for p, q, lag in pairs:
            bands[hull[p], hull[q]].append((p, q, lag))
        key = min(
            (pr, qr)
            for (pr, qr), members in bands.items()
            if qr == pr + 1 and len(members) >= CAPACITY[consumer] > CAPACITY[producer]
        )
        pairs = bands[key]
        boundary = key[1] + 1
    else:
        boundary = horizon // 2
    require(0 < boundary < horizon, "expected an interior boundary")
    preds = {p for p, _, _ in pairs}
    ceiling = service_ceiling(preds, hull, CAPACITY[producer], boundary - 1)
    events = []
    hints = dict(zip(model.solution_hint.vars, model.solution_hint.values, strict=True))
    for _, q, lag in pairs:
        require(lag == 1, "expected unit minimum lag")
        early = new_var(model, f"matched_{q}_before_{boundary}", 0, 1, hints[q] < boundary)
        linear(model, "early_if", [(q, 1)], MIN, boundary - 1, early)
        linear(model, "early_only_if", [(q, 1)], boundary, MAX, ~early)
        events.append(early)
    count = new_var(model, "matched_consumer_count", 0, len(pairs), sum(hints[q] < boundary for _, q, _ in pairs))
    linear(model, "matched_count", [(i, 1) for i in events] + [(count, -1)], 0, 0)
    candidate = cp_model_pb2.CpModelProto()
    candidate.CopyFrom(model)
    linear(candidate, "matched_producer_service_ceiling", [(count, 1)], MIN, ceiling)
    context = {
        "edges": len(edges),
        "pairs": len(pairs),
        "boundary_exclusive": boundary,
        "ceiling": ceiling,
        "common_new_variables": 1 + len(pairs),
        "common_new_rows_including_horizon": 2 * len(pairs) + 2,
        "candidate_extra_rows": 1,
        "candidate_extra_variables": 0,
    }
    return model, candidate, context


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--horizon", type=int, required=True)
    parser.add_argument("--budget", type=float, required=True)
    args = parser.parse_args()
    if not math.isfinite(args.budget) or args.budget <= 0:
        parser.error("budget must be positive and finite")
    raw = read_model(args.source)
    for small in (True, False):
        base, candidate, context = build(raw, args.horizon, "cumul_load", "cumul_alu", small)
        comparison = compare_models(
            base,
            candidate,
            stage="root",
            project="matched_consumer_count",
            fix={"matched_consumer_count": context["ceiling"] + 1},
            deterministic_budget=args.budget,
        )
        print(json.dumps({"context": context, "comparison": comparison.report}), flush=True)
