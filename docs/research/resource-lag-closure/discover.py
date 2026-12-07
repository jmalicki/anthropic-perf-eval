"""Discover resource lag proofs between program boundaries and individual issue clocks."""

from dataclasses import dataclass
import gzip
import json
import sys
from types import SimpleNamespace

import numpy as np
from ortools.sat import cp_model_pb2 as pb

from cpsat_lab.choice_windows import _best_window
from cpsat_lab.window_cover import _unit_start
from scripts.kernel_lift import condense

from native_input import HERE, SOURCE, assumptions, choices

sys.path.insert(0, str(HERE.parent / "late-bit-load-precedence"))
from check import differences, selected_edges

ABSENT = -1_000_000_000


def resources(model, guards):
    result = {}
    for index, row in enumerate(model.constraints):
        if row.enforcement_literal or not row.HasField("cumulative"):
            continue
        cumulative = row.cumulative
        if cumulative.capacity.vars or cumulative.capacity.offset <= 0:
            continue
        clocks = []
        for member, demand in zip(cumulative.intervals, cumulative.demands, strict=True):
            slot = model.constraints[member]
            if not set(slot.enforcement_literal) <= guards or demand.vars or demand.offset != 1:
                continue
            if slot.interval.size.vars or slot.interval.size.offset != 1:
                continue
            start, _ = _unit_start(model, member)
            if list(start.coeffs) == [1] and start.offset == 0:
                clocks.append(start.vars[0])
        if clocks:
            result[index] = clocks, cumulative.capacity.offset
    return result


def distances(model, guards, resources):
    # Restrict discovery to forward, nonnegative lags. Relaxing other sides
    # can only weaken its predictions. The independent verifier checks the proto.
    zero = len(model.variables)
    (goal,) = model.objective.vars
    edges = {}
    for a, b, d in selected_edges(differences(model), guards):
        if d >= 0:
            edges[a, b] = max(d, edges.get((a, b), 0))
    graph = condense(SimpleNamespace(n=zero + 1, edges=edges))
    anchors = sorted({zero, goal}.union(*(clocks for clocks, _ in resources.values())))
    groups = np.array([graph.group[v] for v in anchors])
    matrix = np.full((len(graph.members), len(anchors)), ABSENT, dtype=np.int32)
    matrix[groups, np.arange(len(anchors))] = 0
    for dest in graph.order:
        for src, lag in graph.preds[dest]:
            np.maximum(matrix[dest], matrix[src] + lag, out=matrix[dest])
    D = matrix[groups].T.copy()
    # A path with an unreachable prefix still carries a negative sentinel.
    D[D < 0] = ABSENT
    return [v if v != zero else -1 for v in anchors], D, anchors.index(zero), anchors.index(goal)


def lag_windows(local, fixed, cap):
    """Compute each anchor's strongest resource lag over all head/tail thresholds."""
    n = local.shape[0]
    top = int(local.max())
    best = np.full(n, ABSENT, dtype=np.int32)
    if top < 0:
        return best
    coords = np.arange(top + 1, dtype=np.int32)
    counts = np.zeros((n, top + 1), dtype=np.int32)
    # Accumulate jobs in order of decreasing fixed lag. Each suffix count
    # then gives the number of jobs crossing this pair of thresholds.
    for threshold in np.unique(fixed[fixed >= 0])[::-1]:
        for j in np.flatnonzero(fixed == threshold):
            column = local[:, j]
            rows = np.flatnonzero(column >= 0)
            counts[rows, column[rows]] += 1
        active = np.cumsum(counts[:, ::-1], axis=1, dtype=np.int32)[:, ::-1]
        spans = np.where(active > 0, coords + threshold + (active - 1) // cap, ABSENT)
        np.maximum(best, spans.max(axis=1), out=best)
    return best


@dataclass
class Step:
    epoch: int
    a: int
    b: int
    resource: int
    lag: int


def discover(model, mask):
    guards = set(assumptions(choices(model), mask))
    sets = resources(model, guards)
    labels, D, zero, end = distances(model, guards, sets)
    indices = {v: i for i, v in enumerate(labels)}
    engines = {k: (np.array([indices[j] for j in jobs]), cap) for k, (jobs, cap) in sets.items()}
    n = len(labels)
    heads, tails = D[zero].copy(), D[:, end].copy()
    head_reason = np.full(n, -1, dtype=np.int32)
    tail_reason = head_reason.copy()
    steps = []
    epochs = []

    def learn(proposed, dates, parent, k, forward, epoch):
        for u in np.flatnonzero(proposed > dates):
            a, b = (zero, u) if forward else (u, end)
            parent[u] = len(steps)
            steps.append(Step(epoch, a, b, k, int(proposed[u])))
            dates[u] = proposed[u]

    for epoch in range(n):
        epochs.append((heads, tails, head_reason, tail_reason))
        h, t = heads.copy(), tails.copy()
        hp, tp = head_reason.copy(), tail_reason.copy()
        for k, (ix, cap) in engines.items():
            learn(lag_windows(D[ix, :].T, heads[ix], cap), h, hp, k, True, epoch)
            learn(lag_windows(D[:, ix], tails[ix], cap), t, tp, k, False, epoch)
        h_paths = h[:, None] + D
        t_paths = t[None, :] + D
        h = h_paths.max(axis=0)
        t = t_paths.max(axis=1)
        hp = hp[h_paths.argmax(axis=0)]
        tp = tp[t_paths.argmax(axis=1)]
        if np.array_equal(h, heads) and np.array_equal(t, tails):
            break
        heads, tails, head_reason, tail_reason = h, t, hp, tp
    else:
        raise ValueError("resource lags did not stabilize")

    # A final boundary-to-boundary resource proof can cite the learned bounds.
    final = max(
        (
            (
                _best_window([(int(heads[j]), int(tails[j])) for j in ix if heads[j] >= 0 and tails[j] >= 0], cap)
                or (ABSENT, 0, 0, 0)
            )[0],
            k,
        )
        for k, (ix, cap) in engines.items()
    )
    bound, k = final
    if bound != max(heads[end], tails[zero]):
        raise ValueError("source model needs a final ordinary path proof")
    steps.append(Step(len(epochs) - 1, zero, end, k, bound))
    used = {}

    def collect(i):
        if i < 0 or i in used:
            return
        s = steps[i]
        hh, tt, hr, tr = epochs[s.epoch]
        ix, cap = engines[s.resource]
        before = hh if s.a == zero else D[s.a]
        after = tt if s.b == end else D[:, s.b]
        best = _best_window([(int(before[j]), int(after[j])) for j in ix if before[j] >= 0 and after[j] >= 0], cap)
        if best is None or best[0] < s.lag:
            raise ValueError("missing window")
        _, _, release, tail = best
        candidates = []
        for j in ix:
            if before[j] < release or after[j] < tail:
                continue
            deps = set()
            if D[s.a, j] < release:
                deps.add(int(hr[j]))
            if D[j, s.b] < tail:
                deps.add(int(tr[j]))
            if -1 in deps:
                raise ValueError("unexplained strengthened dependency")
            candidates.append(deps)
        needed = max(1, cap * (s.lag - release - tail) + 1)
        if len(candidates) < needed:
            raise ValueError("insufficient witness cohort")
        for deps in sorted(candidates, key=lambda x: (len(x), sorted(x)))[:needed]:
            for dep in sorted(deps):
                collect(dep)
        used[i] = (labels[s.a], labels[s.b], s.resource, int(s.lag), int(release), int(tail))

    collect(len(steps) - 1)
    return {"mask": mask, "bound": int(bound), "rounds": len(epochs), "steps": [used[i] for i in sorted(used)]}


if __name__ == "__main__":
    model = pb.CpModelProto.FromString(gzip.decompress(SOURCE.read_bytes()))
    for mask in map(int, sys.argv[1:]):
        print(json.dumps(discover(model, mask), separators=(",", ":")), flush=True)
