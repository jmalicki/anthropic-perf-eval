"""Empirical CP-SAT choices within compiler-discovered pure expression classes."""

import json


RULE = "pure-cse"
CLASSES = "pure_cse_classes"
SIGNATURE = "pure_cse_signature"


def _context(options):
    # Match the no-share control across an omitted option and its default.
    defaults = {"packet_groups": 0, "raw_root_groups": 0, "packet_levels": 2,
                "packet_layout": "packed"}
    comparable = {k: v for k, v in options.items() if k not in (CLASSES, SIGNATURE, "transform")
                  and v is not None and (k not in defaults or defaults[k] != v)}
    if not any(comparable.get("shallow_packet_groups", [])):
        comparable.pop("shallow_packet_groups", None)
    rules = [r for r in options.get("transform") or [] if r != RULE]
    return json.dumps(comparable | {"transform": rules}, sort_keys=True)


def _observed_subset(row, ids):
    options = row["build_options"]
    if RULE not in (options.get("transform") or []):
        return ()
    selected = row.get("pure_cse_selected")
    if selected is None:
        return tuple(ids) if options.get(CLASSES) is None else None
    return tuple(sorted(selected))


def propose(history, strategy="rank"):
    """Choose an unmeasured sharing mask in one exact measured configuration."""
    import numpy as np
    from ortools.sat.python import cp_model

    contexts = {}
    for row in history:
        opts = row["build_options"]
        if (opts.get("route_lane_site") is not None or opts.get("route_lane_sites") is not None
                or opts.get("pack_xor_prefix") is not None
                or not row.get("pure_cse_signature") or not row.get("pure_cse_candidates")):
            continue
        key = (_context(opts), row["pure_cse_signature"])
        contexts.setdefault(key, row)
    if not contexts:
        return None

    model = cp_model.CpModel()
    alternatives = []
    score = 0
    for (key, signature), discovery in contexts.items():
        entries = discovery["pure_cse_candidates"]
        ids = tuple(item[0] for item in entries)
        if len(ids) < 2:
            continue
        samples = []
        seen = set()
        for row in history:
            if _context(row["build_options"]) != key:
                continue
            if RULE in (row["build_options"].get("transform") or []) and row.get("pure_cse_signature") != signature:
                continue
            selected = _observed_subset(row, ids)
            if selected is None:
                continue
            seen.add(selected)
            if "simulator_cycles" in row and not row.get("route_lane_refused"):
                samples.append((selected, row["simulator_cycles"]))
        if not samples:
            continue

        # Equal arithmetic saves issue work while a wide representative or a
        # long reuse span can raise pressure. Normalize within the discovered
        # graph and keep this prior small relative to actual cycle feedback.
        alu = np.array([item[1] for item in entries], dtype=float)
        pressure = np.array([item[2] * item[3] for item in entries], dtype=float)
        prior = 0.25 * (pressure / max(1, max(pressure)) - alu / max(1, max(alu)))
        x = np.array([[int(i in subset) for i in ids] for subset, _ in samples])
        y = np.array([cycles for _, cycles in samples])
        reference = next((j for j, (subset, _) in enumerate(samples) if not subset), 0)
        dx = x - x[reference]
        dy = y - y[reference]
        weights = prior + dx.T @ np.linalg.solve(dx @ dx.T + 1.0 * np.eye(len(samples)), dy - dx @ prior)
        base = y[reference] - x[reference] @ weights

        enabled = model.NewBoolVar(f"cse_context_{len(alternatives)}")
        shared = [model.NewBoolVar(f"cse_{len(alternatives)}_{i}") for i in ids]
        sharing_count = sum(shared)
        quarter = {"sparse": 1, "balanced": 2, "dense": 3}.get(strategy)
        if quarter is None:
            model.Add(sharing_count >= enabled)
            model.Add(sharing_count <= (len(ids) - 1) * enabled)
        else:
            target = min(len(ids) - 1, max(1, (quarter * len(ids) + 2) // 4))
            model.Add(sharing_count == target * enabled)
        for subset in seen:
            if subset and len(subset) != len(ids):
                model.AddBoolOr([enabled.Not(), *(flag.Not() if i in subset else flag
                                                 for i, flag in zip(ids, shared))])
        score += round(1000 * base) * enabled
        score += sum(round(1000 * cost) * flag for cost, flag in zip(weights, shared))
        alternatives.append((enabled, shared, ids, discovery, signature))

    if not alternatives:
        return None
    model.AddExactlyOne([entry[0] for entry in alternatives])
    model.Minimize(score)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = 1
    status = solver.Solve(model)
    if status in (cp_model.INFEASIBLE, cp_model.UNKNOWN):
        return None
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise RuntimeError(f"pure CSE choice solver: {solver.StatusName(status)}")
    _, shared, ids, discovery, signature = next(entry for entry in alternatives if solver.Value(entry[0]))
    selected = [i for i, flag in zip(ids, shared) if solver.Value(flag)]
    options = discovery["build_options"] | {CLASSES: selected, SIGNATURE: signature}
    return tuple(discovery["point"]), options, solver.ObjectiveValue() / 1000, solver.StatusName(status)
