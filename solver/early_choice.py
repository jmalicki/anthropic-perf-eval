"""Compact implementation selection. Run in a child to isolate Python and Rust OR-Tools."""

import json
import sys

from problem import SLOT_LIMITS, VLEN


def shortlist(rows, limit, budget):
    """Choose complete compatible covers jointly with aggregate engine counts.

    Each row is one real unplaced SSA, so common setup is counted once. The
    engine split and carry prices are estimates, never scheduling constraints.
    """
    from ortools.sat.python import cp_model

    report = {"proposals": [], "deterministic_time": 0.0, "budget": budget}
    model = cp_model.CpModel()
    active = [model.new_bool_var(f"cover_{i}") for i in range(len(rows))]
    model.add_exactly_one(active)

    def total(key):
        return sum(on * row[key] for on, row in zip(active, rows))

    upper = max(sum(row.values()) for row in rows)
    horizon = model.new_int_var(0, upper, "horizon")
    model.add(horizon >= total("endpoint"))
    # A full bias trades a tail FMA for two FLOW selects. Each affected
    # round also needs the two additional shared bias broadcasts.
    full = model.new_int_var(0, upper, "full_bias")
    rounds = model.new_int_var(0, upper, "bias_rounds")
    model.add(full <= total("bias_sites"))
    for on, row in zip(active, rows):
        model.add(full <= rounds * row["groups"]).only_enforce_if(on)
    model.add(rounds <= full)
    const_load = model.new_int_var(0, upper, "const_load")
    model.add(const_load <= total("constants"))
    # SelectChoice can use the FLOW port or one/two vector operations.
    vector_selects = []
    for cost in (1, 2):
        count = model.new_int_var(0, upper, f"select_{cost}")
        model.add(count <= total(f"select{cost}"))
        vector_selects.append(count)
    extra = vector_selects[0] + 2 * vector_selects[1] + 2 * rounds - full
    flow = total("flow") + total("select1") + total("select2") - sum(vector_selects)
    flow += total("constants") - const_load + 2 * full
    lanes = total("lanes") + VLEN * extra
    model.add(lanes <= (SLOT_LIMITS["alu"] + VLEN * SLOT_LIMITS["valu"]) * horizon)
    model.add(total("valu") + extra <= SLOT_LIMITS["valu"] * horizon)
    model.add(total("alu") <= SLOT_LIMITS["alu"] * horizon)
    model.add(total("load") + const_load <= SLOT_LIMITS["load"] * horizon)
    model.add(total("store") <= SLOT_LIMITS["store"] * horizon)
    model.add(flow <= SLOT_LIMITS["flow"] * horizon)
    # Prefer lower arithmetic work, then stable catalogue order at equal pressure.
    index = sum(i * on for i, on in enumerate(active))
    model.minimize(((upper * (VLEN + 1) + 1) * horizon + lanes) * len(rows) + index)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    for _ in range(min(limit, len(rows))):
        remaining = budget - report["deterministic_time"]
        if remaining <= 0:
            break
        solver.parameters.max_deterministic_time = remaining
        status = solver.solve(model)
        report["deterministic_time"] += solver.response_proto.deterministic_time
        report["status"] = solver.status_name(status)
        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            break
        picked = solver.value(index)
        report["proposals"].append(
            dict(index=picked, estimate=solver.value(horizon), full_bias=solver.value(full), status=report["status"])
        )
        model.add(active[picked] == 0)
    return report


if __name__ == "__main__":
    print(json.dumps(shortlist(**json.load(sys.stdin))))
