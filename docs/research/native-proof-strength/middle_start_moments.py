"""Replay a rational point for five engine start-time sums and active clock precedences."""

import gzip
import json
from collections import defaultdict
from hashlib import sha256

from ortools.sat import cp_model_pb2

from choice_lags import add_choice_lags
from endpoint import close_bounds, objective_cap, read_model, require
from prefix import CAPACITY, task_list
from startup_service import active
from startup_static_lp import NATIVE_SOURCE_SHA
from unconditioned_startup_service import H, HERE, WIDTH, endpoint_network

POINT_SHA = "b73372b7aa82a7a878039fc6a61f0ec3f4d2adc55dd74c49f48a0ba492b1228e"
# Nonnegative weights for six feasible clock potentials, sharing one denominator.
WEIGHTS = (
    ("early", None, 1519833275364290085026332),
    ("late", None, 2166483911029541574943833),
    ("early", "cumul_alu", 3088312910873522387006590),
    ("late", "cumul_alu", 321091016982289512393232),
    ("late", "cumul_flow", 1394291717718861539300551),
    ("late", "cumul_load", 966365901792571421927406),
)


def potential(bounds, edges, clocks, direction, engine):
    n = len(bounds) // 2
    if engine is None:
        return bounds[:n] if direction == "early" else [-v for v in bounds[n:]]
    adjusted = bounds.copy()
    for i in clocks[engine]:
        if direction == "early":
            adjusted[n + i] = -bounds[i]
        else:
            adjusted[i] = -bounds[n + i]
    adjusted = close_bounds(adjusted, edges, {})
    # Select the opposite extreme after pinning this engine.
    return [-v for v in adjusted[n:]] if direction == "early" else adjusted[:n]


def replay(directory):
    raw = read_model(directory / "native-control.pb.gz")
    payload = gzip.decompress((directory / "unconditioned-startup-point.json.gz").read_bytes())
    require(sha256(raw).hexdigest() == NATIVE_SOURCE_SHA and sha256(payload).hexdigest() == POINT_SHA, "input changed")
    model = cp_model_pb2.CpModelProto.FromString(raw)
    point = json.loads(payload)
    n = len(model.variables)
    values = point["original_values"]
    require(
        len(values) == point["original_variable_count"] == n and point["source_sha256"] == NATIVE_SOURCE_SHA,
        "wrong source layout",
    )
    binary = {i for i, var in enumerate(model.variables) if list(var.domain) == [0, 1]}
    require(sorted(binary) == point["binary_source_ids"], "mode coordinates differ")
    add_choice_lags(model, binary)
    objective_cap(model, H)
    tasks = task_list(model)
    dates = {i: values[i] for i in point["active_issue_clock_ids"]}
    bounds, edges = endpoint_network(model, tasks, values, dates)
    middle = defaultdict(list)
    for key, clock, guard in tasks:
        if active(guard, values) and WIDTH <= dates[clock] < H - 3:
            middle[key].append(clock)
    denominator = sum(weight for _, _, weight in WEIGHTS)
    combined = [0] * n
    for direction, engine, weight in WEIGHTS:
        require(weight > 0, "expected a convex combination")
        x = potential(bounds, edges, middle, direction, engine)
        for i, value in enumerate(x):
            combined[i] += weight * value
    signed = combined + [-v for v in combined]
    require(all(v >= lo * denominator for v, lo in zip(signed, bounds, strict=True)), "violated clock bound")
    for target, terms in edges.items():
        require(
            all(signed[target] >= signed[origin] + lag * denominator for origin, lag in terms), "violated precedence"
        )
    require(all(combined[i] == values[i] * denominator for i in binary), "mode changed")
    width = H - 3 - WIDTH
    require(width % 2 == 1 and set(middle) == set(CAPACITY), "unexpected middle calendar")
    center = WIDTH + width // 2
    totals = {}
    for engine, clocks in middle.items():
        require(len(clocks) <= width * CAPACITY[engine], "resource overload")
        target = len(clocks) * center
        require(sum(combined[i] for i in clocks) == target * denominator, "wrong first moment")
        totals[engine] = target
    return totals


if __name__ == "__main__":
    print(json.dumps(replay(HERE), sort_keys=True))
