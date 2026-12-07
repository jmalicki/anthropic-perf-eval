"""Reconstruct the eleven constant alternatives and their shared original-model query."""

from hashlib import sha256

from google.protobuf import text_format
import numpy as np
from ortools.sat import cp_model_pb2

from choice_lags import add_choice_lags
from endpoint import close_bounds, require, signed_precedences
from mandatory_calendar import fixed_projection
from prefix import CAPACITY, project, task_list
from scripts.research.cpsat_schedule_crossover import enabled, makespan_objective

FRAME = 151
HORIZON = 882
ARITHMETIC = {"cumul_alu", "cumul_valu"}


def resource_bounds(bounds, jobs, n):
    """Tight Hall intervals forbid other jobs from using their occupied ticks."""
    release_index, deadline_index = np.indices((HORIZON, HORIZON))
    changes = {}
    for engine, capacity in CAPACITY.items():
        windows = [
            (max(0, bounds[clock]), min(HORIZON - 1, -bounds[n + clock]), clock)
            for resource, clock in jobs
            if resource == engine
        ]
        histogram = np.zeros((HORIZON, HORIZON), dtype=int)
        for release, deadline, _ in windows:
            require(0 <= release <= deadline < HORIZON, "empty job window")
            histogram[release, deadline] += 1
        counts = histogram[::-1].cumsum(0)[::-1].cumsum(1)
        capacity_by_window = capacity * (deadline_index - release_index + 1)
        valid = release_index <= deadline_index
        require(not np.any(valid & (counts > capacity_by_window)), "overloaded Hall interval")
        tight = valid & (counts == capacity_by_window)

        # For a job with window [r,d], a tight [l,h] containing r with h<d
        # raises its release to h+1. The symmetric case lowers its deadline.
        earliest_left = np.min(np.where(tight, release_index, HORIZON), axis=0)
        latest_right = np.max(np.where(tight, deadline_index, -1), axis=1)
        lower = np.maximum.accumulate(
            np.where((earliest_left[None, :] <= release_index) & valid, deadline_index + 1, 0), axis=1
        )
        upper = np.minimum.accumulate(
            np.where((latest_right[:, None] >= deadline_index) & valid, release_index - 1, HORIZON)[::-1], axis=0
        )[::-1]
        for release, deadline, clock in windows:
            if release < deadline:
                new_release = int(lower[release, deadline - 1])
                new_deadline = int(upper[release + 1, deadline])
                if new_release > release:
                    changes[clock] = max(changes.get(clock, 0), new_release)
                if new_deadline < deadline:
                    changes[n + clock] = max(changes.get(n + clock, -HORIZON), -new_deadline)
    return changes


def prefixes(projected, bounds, edges, jobs, first_load):
    n = len(projected.variables)
    bounds = bounds.copy()
    require(bounds[first_load] <= 0 <= -bounds[n + first_load], "first LOAD cannot issue at zero")
    bounds[first_load] = bounds[first_load + n] = 0
    bounds = close_bounds(bounds, edges, {})
    tasks = [(engine, clock, None) for engine, clock in jobs]
    for width in (4, 5):
        symbols = {}
        model = project(projected, bounds, edges, {}, tasks, width, {}, artifacts=symbols)
        model.clear_objective()
        vectors = [event for (i, _), event in symbols["issues"].items() if tasks[i][0] == "cumul_valu"]
        model.add(sum(vectors) >= 14 + 6 * (width - 4))
        wire = text_format.Parse(str(model.proto), cp_model_pb2.CpModelProto()).SerializeToString(deterministic=True)
        yield width, model, sha256(wire).hexdigest()


def build_constant(raw, donor, screen=None):
    original = cp_model_pb2.CpModelProto.FromString(raw)
    proof = cp_model_pb2.CpModelProto.FromString(raw)
    n = len(proof.variables)
    goal = makespan_objective(proof)
    first_load = next(i for i, v in enumerate(proof.variables) if v.name == "c1")
    bits = {i for i, v in enumerate(proof.variables) if set(v.domain) <= {0, 1}}
    add_choice_lags(proof, {i for i, v in enumerate(proof.variables) if list(v.domain) == [0, 1]})
    tasks = task_list(proof)
    flips = sorted(
        {
            g
            for engine, _, g in tasks
            if engine == "cumul_flow"
            and g is not None
            and g >= 0
            and donor[g]
            and proof.variables[g].name.startswith("const_choice_")
            and not proof.variables[g].name.startswith("const_choice_enc")
        }
    )
    require(len(flips) == 11, "unexpected stock constant FLOW alternatives")
    for flip in flips:
        roles = [(engine, guard) for engine, _, guard in tasks if guard in (flip, ~flip)]
        require(sorted(roles) == [("cumul_flow", flip), ("cumul_load", ~flip)], "unexpected constant resource roles")

    union = None
    screen_hashes = {}
    for flip in flips:
        modes = donor.copy()
        modes[flip] = 0
        jobs = [(engine, clock) for engine, clock, g in tasks if g is None or enabled([g], modes)]
        projected, _ = fixed_projection(proof, bits, modes)
        _, direct, edges, guarded = signed_precedences(projected)
        require(not guarded, "unspecialized constraint guard")
        direct[goal], direct[n + goal] = HORIZON, -HORIZON
        for engine, clock in jobs:
            if engine in ARITHMETIC:
                if donor[clock] < FRAME:
                    direct[n + clock] = max(direct[n + clock], 2 - FRAME)
                else:
                    direct[clock] = max(direct[clock], donor[clock] - 1)
                    direct[n + clock] = max(direct[n + clock], 1 - donor[clock])
        bounds = close_bounds(direct, edges, {})
        hashes = {}
        for width, model, digest in prefixes(projected, bounds, edges, jobs, first_load):
            hashes[str(width)] = digest
            if screen is not None:
                screen(flip, width, model)
        screen_hashes[str(flip)] = hashes
        for _ in range(32):
            updates = resource_bounds(bounds, jobs, n)
            if not updates:
                break
            for i, value in updates.items():
                bounds[i] = max(bounds[i], value)
            require(all(bounds[i] <= -bounds[n + i] for i in range(n)), "inconsistent signed bounds")
            bounds = close_bounds(bounds, edges, {})
        else:
            raise ValueError("resource bounds did not stabilize")
        union = bounds if union is None else [min(x, y) for x, y in zip(union, bounds, strict=True)]

    for i, var in enumerate(original.variables):
        require(len(var.domain) == 2, "expected contiguous original variable domain")
        lower, upper = max(var.domain[0], union[i]), min(var.domain[-1], -union[n + i])
        require(lower <= upper, "empty union domain")
        var.domain[:] = [lower, upper]
    row = original.constraints.add()
    row.name = "one_stock_flow_constant_changes_to_load"
    row.linear.vars.extend(flips)
    row.linear.coeffs.extend([1] * len(flips))
    row.linear.domain.extend([len(flips) - 1] * 2)
    original.ClearField("objective")
    original.ClearField("solution_hint")
    guess = donor.copy()
    guess[flips[0]] = 0
    for i, var in enumerate(original.variables):
        value = guess[i]
        if i == goal:
            value = HORIZON
        elif i not in bits and value >= FRAME:
            value -= 1
        original.solution_hint.vars.append(i)
        original.solution_hint.values.append(min(max(value, var.domain[0]), var.domain[1]))
    return original, {
        "flip_indices": flips,
        "singleton_domains": sum(v.domain[0] == v.domain[1] for v in original.variables),
        "prefix_model_sha256": screen_hashes,
    }
