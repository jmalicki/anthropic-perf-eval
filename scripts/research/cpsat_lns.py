"""Large-neighbourhood search around CP-SAT on an exported whole-program model.

Research prototype (docs/research/cpsat-search-diagnosis.md). It works on the exact model the
scheduler hands CP-SAT (``CPSAT_EXPORT_MODEL=path``), so every schedule it finds is a solution of
that model; it never needs the Rust extension.

Each step fixes most of the incumbent and lets CP-SAT re-solve a neighbourhood:

- ``window``: ops whose slots lie in [a, a+W) are free (cycles, shift, lanes, encodings); ops with
  a slot before a are pinned; ops after the window move as one block, ``cycle = incumbent - delta``
  with one ``delta`` in [0, W], shift pinned. Minimising the makespan maximises ``delta``, so a
  window that compacts moves the whole tail earlier (the window probe's construction,
  scheduler_rs/src/cpsat_scheduler/window.rs).
- ``suffix``: every op with a slot at or after a is free; ops before a are pinned.
- ``prefix``: ops in [0, b) free, the rest moves as one block by ``delta`` in [0, b].
- ``group``: every op of ``--group-k`` groups (all rounds) is free, everything else pinned
  (needs ``--ops-json``, a scheduler JSON whose ``ssa_ops`` positions are the model's op
  indices, e.g. the greedy JSON of the export). This moves groups relative to each other: the
  stagger decision that time windows cannot change.

Acceptance uses the potential (makespan, sum of op cycles), lexicographically; each neighbourhood
minimises ``M * makespan + sum of c`` (the model's own objective is replaced), so a move that
does not shorten the schedule but packs ops earlier is kept and can enable a later one.

Pinning means fixing the op's primary variables (cpsat_proto_ops.OpVars); auxiliary variables
(liveness, completion, choice literals of pinned ops) stay free, so the neighbourhood contains the
incumbent and every model constraint (precedence, capacities, scratch) is still checked across
the boundary.

What it can prove: a neighbourhood solved to OPTIMAL proves only that no better schedule exists
inside that neighbourhood. Nothing here is a bound on the whole model; and when the model has
heuristic restrictions (ALAP cap, declared symmetry rows), not on the problem either.

Usage:
  uv run python scripts/research/cpsat_lns.py MODEL.pb --budget 60 --step-dtime 5 \
      --kinds window --window 50 --workers 1 --report out.json
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))
from cpsat_proto_ops import index_ops, load_model, set_domain, solve, tagged_groups  # noqa: E402


def op_slots(ov, sol) -> list[int]:
    """Cycles at which the op occupies an engine slot in solution `sol`."""
    if ov.shift is not None and sol[ov.shift] == 1 and ov.lanes:
        return [sol[v] for v in ov.lanes]
    if ov.c is not None:
        return [sol[ov.c]]
    return []


def makespan_of(names, sol) -> int:
    return sol[names["makespan"]]


def initial_incumbent(model, names, dtime: float, workers: int):
    """Full assignment from the model's hint: fix hinted primary vars, solve for the rest."""
    m = type(model)()
    m.CopyFrom(model)
    hint = dict(zip(model.solution_hint.vars, model.solution_hint.values))
    ops, _ = index_ops(model)
    for ov in ops.values():
        for v in ov.primary():
            if v in hint:
                set_domain(m, v, hint[v], hint[v])
    t = time.time()
    st, obj, bound, resp, _ = solve(m, dtime=dtime, workers=workers)
    if st not in ("OPTIMAL", "FEASIBLE"):
        raise SystemExit(f"hint completion failed: {st}")
    sol = list(resp.solution)
    print(
        f"incumbent from hint: makespan {makespan_of(names, sol)}, objective {obj:.0f} ({st}, {time.time() - t:.1f}s)",
        flush=True,
    )
    return sol, obj


def potential(ops, names, sol) -> tuple[int, int]:
    return makespan_of(names, sol), sum(sol[ov.c] for ov in ops.values() if ov.c is not None)


def set_potential_objective(m, ops, names) -> None:
    cs = [ov.c for ov in ops.values() if ov.c is not None]
    big = len(cs) * (max(m.variables[names["makespan"]].domain) + 1)
    m.objective.Clear()
    m.objective.vars.append(names["makespan"])
    m.objective.coeffs.append(big)
    m.objective.vars.extend(cs)
    m.objective.coeffs.extend([1] * len(cs))


def build_neighbourhood(
    model, ops, names, sol, kind: str, a: int, w: int, free_groups=None, op_group=None, tail_start: int = 10**9
):
    """Copy of `model` restricted to a neighbourhood of `sol`; returns (model, n_free)."""
    m = type(model)()
    m.CopyFrom(model)
    set_potential_objective(m, ops, names)
    del m.solution_hint.vars[:]
    del m.solution_hint.values[:]
    m.solution_hint.vars.extend(range(len(sol)))
    m.solution_hint.values.extend(sol)
    del m.search_strategy[:]
    delta = None
    if kind in ("window", "prefix"):
        delta = len(m.variables)
        nv = m.variables.add()
        nv.name = "lns_delta"
        nv.domain.extend([0, w if kind == "window" else a + w])
        m.solution_hint.vars.append(delta)
        m.solution_hint.values.append(0)
    lo, hi = (a, a + w) if kind == "window" else ((0, a + w) if kind == "prefix" else (a, 10**9))
    if kind == "gsuffix":
        lo, hi = a, tail_start
    n_free = 0
    for ov in ops.values():
        slots = op_slots(ov, sol)
        if not slots:
            continue
        shifted = ov.shift is not None and sol[ov.shift] == 1
        if kind == "gsuffix":
            # free: ops of the chosen groups from cycle a on, and every op in the tail [hi, end)
            if (op_group.get(ov.idx) in free_groups and min(slots) >= a) or min(slots) >= hi:
                n_free += 1
            else:
                for v in [ov.c, ov.shift] + (ov.lanes if shifted else []):
                    if v is not None:
                        set_domain(m, v, sol[v], sol[v])
            continue
        if kind == "group":
            if op_group.get(ov.idx) in free_groups:
                n_free += 1
            else:
                for v in [ov.c, ov.shift] + (ov.lanes if shifted else []):
                    if v is not None:
                        set_domain(m, v, sol[v], sol[v])
            continue
        if min(slots) >= lo and max(slots) < hi:
            n_free += 1
            continue
        if kind == "suffix" or min(slots) < lo:
            # pinned
            for v in [ov.c, ov.shift] + (ov.lanes if shifted else []):
                if v is not None:
                    set_domain(m, v, sol[v], sol[v])
            continue
        # after the window: shift pinned, time vars move by -delta
        if ov.shift is not None:
            set_domain(m, ov.shift, sol[ov.shift], sol[ov.shift])
        for v in [ov.c] + (ov.lanes if shifted else []):
            if v is None:
                continue
            ct = m.constraints.add()
            ct.linear.vars.extend([v, delta])
            ct.linear.coeffs.extend([1, 1])
            ct.linear.domain.extend([sol[v], sol[v]])
    return m, n_free


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("model")
    ap.add_argument("--budget", type=float, default=60.0, help="total deterministic time (all steps)")
    ap.add_argument("--step-dtime", type=float, default=5.0)
    ap.add_argument("--kinds", default="window", help="comma list of window,suffix,prefix,group,gsuffix")
    ap.add_argument("--window", type=int, default=50)
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--sweep", action="store_true", help="windows in order a=0, W/2, W, ... instead of random")
    ap.add_argument("--ops-json", help="scheduler JSON with ssa_ops in model op order (for group)")
    ap.add_argument("--group-k", type=int, default=3)
    ap.add_argument("--report")
    ap.add_argument("--save-solution", help="write the final full assignment (JSON list) here")
    a = ap.parse_args()

    rng = random.Random(a.seed)
    model = load_model(a.model)
    ops, names = index_ops(model)
    print(f"{len(model.variables)} variables, {len(model.constraints)} constraints, {len(ops)} ops", flush=True)
    sol, _ = initial_incumbent(model, names, dtime=max(5.0, a.step_dtime), workers=a.workers)
    start_ms = makespan_of(names, sol)
    pot = potential(ops, names, sol)
    op_group, groups = {}, []
    if a.ops_json:
        with open(a.ops_json) as f:
            ssa = json.load(f)["ssa_ops"]
        op_group = {idx: g for idx, g in tagged_groups(ssa).items() if idx in ops}
        groups = sorted(set(op_group.values()))
    used = 0.0
    steps = []
    kinds = a.kinds.split(",")
    sweep_a = 0
    t0 = time.time()
    while used < a.budget:
        ms = makespan_of(names, sol)
        kind = kinds[len(steps) % len(kinds)]
        if a.sweep:
            start = sweep_a
            sweep_a = sweep_a + a.window // 2
            if sweep_a >= ms:
                sweep_a = 0
        else:
            start = rng.randrange(0, max(1, ms - (a.window if kind != "suffix" else 1)))
        if kind == "suffix":
            start = max(0, ms - a.window)
        free_groups = None
        tail_start = 10**9
        if kind == "gsuffix":
            if not groups:
                raise SystemExit("gsuffix neighbourhoods need --ops-json")
            free_groups = set(rng.sample(groups, min(a.group_k, len(groups))))
            start = rng.randrange(0, max(1, ms // 2))
            tail_start = ms - a.window
        if kind == "group":
            if not groups:
                raise SystemExit("group neighbourhoods need --ops-json")
            free_groups = set(rng.sample(groups, min(a.group_k, len(groups))))
            start = min(free_groups)
        sub, n_free = build_neighbourhood(
            model, ops, names, sol, kind, start, a.window, free_groups, op_group, tail_start
        )
        st, nobj, bound, resp, solver = solve(sub, dtime=min(a.step_dtime, a.budget - used), workers=a.workers)
        dt = resp.deterministic_time
        used += dt
        rec = dict(
            kind=kind,
            start=start,
            w=a.window,
            free=n_free,
            status=st,
            dtime=round(dt, 3),
            wall=round(resp.wall_time, 2),
            before=ms,
        )
        if st in ("OPTIMAL", "FEASIBLE"):
            cand = list(resp.solution)[: len(sol)]
            cpot = potential(ops, names, cand)
            if cpot < pot:
                sol, pot = cand, cpot
        if free_groups:
            rec["groups"] = sorted(free_groups)
        if kind == "gsuffix":
            rec["tail_start"] = tail_start
        rec["after"] = makespan_of(names, sol)
        rec["sum_c"] = pot[1]
        steps.append(rec)
        print(json.dumps(rec), flush=True)
    out = dict(
        model=a.model,
        start_makespan=start_ms,
        final_makespan=makespan_of(names, sol),
        final_potential=pot,
        dtime=round(used, 2),
        wall=round(time.time() - t0, 1),
        args=vars(a),
        steps=steps,
    )
    print(f"LNS: {start_ms} -> {out['final_makespan']} in {used:.1f} dtime, {out['wall']} s", flush=True)
    if a.report:
        with open(a.report, "w") as f:
            json.dump(out, f, indent=1)
    if a.save_solution:
        with open(a.save_solution, "w") as f:
            json.dump(sol, f)


if __name__ == "__main__":
    main()
