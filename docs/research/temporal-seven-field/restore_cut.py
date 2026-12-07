"""Price scratch words at fixed source dates under raw-pack and address recovery."""

import json
from collections import Counter
from itertools import groupby
from ortools.sat.python import cp_model
from lifetime import pressure
from scripts.research.scratch_version_layout import ScratchLayout
from scripts.inspect_schedule import slot_effects
from restore_address import restores
from replay_temporal import archive, locations


def prices(n, code):
    layout = ScratchLayout(code, n)
    base = pressure(layout, n, len(code))
    eligible = locations(n, code, 7)
    if eligible != locations(n, code, 8):
        raise ValueError("recovery depends on ABI")
    restore = restores(code, n, 7)
    if restore != restores(code, n, 8):
        raise ValueError("different restore addresses")
    active = list(range(n))
    ordinary = list(layout.born)
    erased = {}

    def mark(v, mode):
        if v in erased and erased[v] != mode:
            raise ValueError("shared recovery support")
        erased[v] = mode

    for tick, group in groupby(layout.slots, key=lambda s: s[0]):
        pending = []
        index = -1
        for _, engine, sl, operands in group:
            if engine == "store":
                index += 1
            offset = restore.get((tick, index)) if engine == "store" else None
            w, r = slot_effects(engine, sl)
            for f, (a, nwords) in enumerate(r):
                key = (
                    (offset, "address")
                    if offset is not None and f == 0
                    else (offset, "payload")
                    if (tick, index, offset) in eligible and engine == "store" and f == 1
                    else None
                )
                for v in active[a : a + nwords]:
                    if key is None:
                        ordinary[v] = max(ordinary[v], 2 * tick)
                    else:
                        mark(v, key)
            for (a, nwords), (_, v, _) in zip(w, operands):
                pending.append((a, nwords, v))
        for a, nwords, v in pending:
            active[a : a + nwords] = range(v, v + nwords)
    rows = {}
    for t, total in enumerate(base):
        if total <= 1536:
            continue
        vector = Counter(key for v, key in erased.items() if ordinary[v] < t <= layout.last_read[v])
        key = tuple(sorted(vector.items()))
        rows[key] = max(rows.get(key, 0), total - 1536)
    return rows, max(base)


def run(rows, mode):
    model = cp_model.CpModel()
    keys = sorted({k for options in rows for k, _ in options if mode == "both" or mode == k[1]})
    choices = {k: model.new_bool_var(str(k)) for k in keys}
    for weights, deficit in rows.items():
        model.add(sum(n * choices[k] for k, n in weights if k in choices) >= deficit)
    payload = sum(v for (_, role), v in choices.items() if role == "payload")
    if mode == "both":
        model.minimize((len(keys) + 1) * payload + sum(choices.values()))
    else:
        model.minimize(sum(choices.values()))
    s = cp_model.CpSolver()
    s.parameters.num_workers = 1
    s.parameters.max_deterministic_time = 0.1
    status = s.solve(model)
    if status != cp_model.OPTIMAL:
        raise ValueError(s.status_name(status))
    return {
        "status": s.status_name(status),
        "chosen": dict(Counter(k[1] for k, v in choices.items() if s.value(v))),
        "dtime": s.response_proto.deterministic_time,
        "lower": s.best_objective_bound,
    }


if __name__ == "__main__":
    n, code = archive("logical.json.gz", "596db0bda422ece01f24a57fb5c2928cf9948ad5d4d64090ce145deb30531cf7")
    rows, peak = prices(n, code)
    histogram = [{"deficit": d, "coefficients": [list(k) + [n] for k, n in row]} for row, d in rows.items()]
    print(
        json.dumps(
            {
                "peak": peak,
                "rows": histogram,
                "cases": {mode: run(rows, mode) for mode in ("payload", "address", "both")},
            },
            sort_keys=True,
        )
    )
