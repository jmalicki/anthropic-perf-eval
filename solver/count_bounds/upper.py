"""Feasible upper bound U from the instance alone: a validated schedule's makespan.

``greedy``: per site, the alternative with the shortest static path (ties by name); list scheduling
cycle by cycle in order of latest start (from reader deadlines and the horizon), then tail; a
shiftable op takes VALU or, if VALU is full, 8 ALU slots; first-fit scratch addresses. ``exact``:
the first solution of the unrestricted Stage 2 model within a budget (no optimality needed).
Either way the schedule must pass ``validate.validate``; otherwise there is no U and nothing is
pruned (fail open). U is never a measured or remembered constant.
"""

from __future__ import annotations

import collections

from .instance import VEC, check_projection_domain, site_id
from .stage1 import analyse
from .validate import required, validate


def greedy_schedule(inst):
    an = analyse(inst)
    encoding = {}
    for site in inst["sites"]:
        sid = site_id(site)
        alts = an["sites"][sid]["alts"]
        ok = [a for a in sorted(alts) if alts[a]["ok"]] or sorted(alts)
        encoding[sid] = min(ok, key=lambda a: (alts[a]["path"], a))
    need = required(inst, encoding)
    T = inst["horizon"]
    caps = inst["resources"]
    inputs = inst.get("inputs", {})
    succ = collections.defaultdict(list)
    for n, spec in need.items():
        for kind, p in spec["preds"]:
            if kind != "input":
                succ[f"setup_{p}" if kind == "setup" else p].append(n)
    latest, tail = {}, {}

    def ls(n):
        if n not in latest:
            v = need[n].get("deadline")
            v = T - 1 if v is None else min(v, T - 1)
            for s in succ[n]:
                v = min(v, ls(s) - 1)
            latest[n] = v
        return latest[n]

    def tl(n):
        if n not in tail:
            tail[n] = max((1 + tl(s) for s in succ[n]), default=0)
        return tail[n]

    used = collections.Counter()
    for e, per in inst.get("background", {}).get("usage", {}).items():
        for c, k in per.items():
            used[e, int(c)] += k
    cyc, shifted = {}, {}
    pending = set(need)
    for c in range(T):
        if not pending:
            break

        def ready(n):
            spec = need[n]
            if spec["release"] > c:
                return False
            for kind, p in spec["preds"]:
                if kind == "input":
                    if inputs[p].get("ready", 0) > c:
                        return False
                else:
                    pc = cyc.get(f"setup_{p}" if kind == "setup" else p)
                    if pc is None or pc >= c:
                        return False
            return True

        for n in sorted((n for n in pending if ready(n)), key=lambda n: (ls(n), -tl(n), n)):
            e = need[n]["engine"]
            if e not in caps:  # engine "none": no slot
                cyc[n], shifted[n] = c, False
            elif used[e, c] < caps[e]:
                used[e, c] += 1
                cyc[n], shifted[n] = c, False
            elif need[n]["shiftable"] and used["alu", c] + VEC <= caps.get("alu", 0):
                used["alu", c] += VEC
                cyc[n], shifted[n] = c, True
            else:
                continue
            pending.discard(n)
    if pending:
        return None
    sched = dict(encoding=encoding, ops={n: dict(cycle=cyc[n], shifted=shifted[n]) for n in need})
    addrs = first_fit(inst, sched)
    if addrs is None:
        return None
    return dict(sched, addrs=addrs)


def first_fit(inst, sched):
    """Scratch addresses for a placed schedule: first fit in order of write cycle over the lifetimes
    ``validate`` charges. None if some value does not fit."""
    need = required(inst, sched["encoding"])
    cyc = {n: o["cycle"] for n, o in sched["ops"].items()}
    inputs = inst.get("inputs", {})
    # scratch: first fit by start time over the lifetimes validate() charges
    reads = collections.defaultdict(list)
    for n, spec in need.items():
        for kind, p in spec["preds"]:
            reads[p].append(cyc[n])
    blocks = [
        (b["start"], b["end"], b["addr"], b["words"]) for b in inst.get("background", {}).get("scratch_blocks", [])
    ]
    vals = []
    for name, d in inputs.items():
        if reads.get(name):
            if d.get("addr") is not None:
                blocks.append((0, max(reads[name]), d["addr"], d.get("words", VEC)))
            else:
                vals.append((0, max(reads[name]), d.get("words", VEC), name))
    for n, spec in need.items():
        if spec.get("value"):
            vname = spec.get("setup", n)
            w = cyc[n]
            vals.append((w, max(max(reads.get(vname, []), default=0), w + 1), spec["words"], vname))
    S = inst.get("scratch_words", 1536)
    addrs = {}
    placed = [b for b in blocks if b[0] < b[1]]
    for lo, hi, words, name in sorted(vals):
        busy = sorted((a, a + w) for l2, h2, a, w in placed if l2 < hi and lo < h2)
        a = 0
        for b0, b1 in busy:
            if a + words <= b0:
                break
            a = max(a, b1)
        if a + words > S:
            return None
        addrs[name] = a
        if lo < hi:
            placed.append((lo, hi, a, words))
    return addrs


def reuse_setup_schedule(source, target, schedule):
    """Construct a witness on the same graph under different capacity budgets.

    Pin the encoding and non-setup issues. Optional shared setups can move
    later before their first fixed reader. Address packing is rebuilt against
    the target. Failure leaves the target upper bound unknown.
    """
    ignored = {"name", "_sha256", "_source_schedule", "resources", "scratch_words", "background"}

    def shape(instance):
        return {k: v for k, v in instance.items() if k not in ignored}

    if shape(source) != shape(target) or source["resources"].keys() != target["resources"].keys():
        raise ValueError("setup witness reuse needs the same scheduling graph and engines")
    check_projection_domain(source)
    check_projection_domain(target)
    if (
        any(type(op.get("cycle")) is not int for op in schedule["ops"].values())
        or any(type(addr) is not int for addr in schedule["addrs"].values())
        or not validate(source, schedule)["ok"]
    ):
        raise ValueError("setup witness reuse needs a validated source schedule")

    encoding = dict(schedule["encoding"])
    ops = {name: dict(op) for name, op in schedule["ops"].items()}
    need = required(target, encoding)
    users = collections.defaultdict(list)
    for name, spec in need.items():
        for kind, predecessor in spec["preds"]:
            if kind == "setup":
                users[predecessor].append(ops[name]["cycle"])

    loads = collections.Counter()
    for engine, per_cycle in target.get("background", {}).get("usage", {}).items():
        for cycle, units in per_cycle.items():
            loads[engine, int(cycle)] += units
    capacities = target["resources"]
    movable = []
    for name, spec in need.items():
        op = ops[name]
        setup = spec.get("setup")
        if setup in users and not target["setup"][setup].get("external_readers"):
            movable.append((op["cycle"], min(users[setup]) - 1, name, spec["engine"]))
        elif op.get("shifted"):
            loads["alu", op["cycle"]] += VEC
        elif spec["engine"] in capacities:
            loads[spec["engine"], op["cycle"]] += 1

    def pack(placed, moved):
        proposed = {"encoding": encoding, "ops": placed}
        addrs = first_fit(target, proposed)
        if addrs is not None:
            proposed["addrs"] = addrs
            checked = validate(target, proposed)
            if checked["ok"]:
                return {"U": checked["makespan"], "schedule": proposed, "moved_setups": moved}
        return None

    # Put the highest-release setup at its latest available cycle first.
    # Later setup writes shorten their scratch lives while the readers stay fixed.
    moved = {}
    for first, last, name, engine in sorted(movable, reverse=True):
        cycle = next((t for t in range(last, first - 1, -1) if loads[engine, t] < capacities.get(engine, 0)), None)
        if cycle is None:
            break
        loads[engine, cycle] += 1
        if cycle != first:
            moved[name] = [first, cycle]
            ops[name]["cycle"] = cycle
    else:
        candidate = pack(ops, moved)
        if candidate is not None:
            return candidate
    checked = validate(target, schedule)
    if checked["ok"]:
        return {"U": checked["makespan"], "schedule": schedule, "moved_setups": {}}
    return pack(schedule["ops"], {}) or {"U": None, "schedule": None, "moved_setups": {}}


def upper_bound(inst, method="greedy", time_limit=10.0, det_time=None, *, setup_source=None) -> dict:
    """Return a checked U and schedule, or an unknown bound.

    A supplied ``(source_instance, source_schedule)`` selects constructive
    reuse. Failure in this scope leaves U unknown without an exact solve.
    """
    if setup_source is not None:
        source, schedule = setup_source
        result = reuse_setup_schedule(source, inst, schedule)
        result["source"] = (
            "compatible setup placement, validated"
            if result["U"] is not None
            else "compatible setup placement supplied no validated target witness"
        )
        return result
    tried = []
    if method in ("greedy", "greedy-then-exact"):
        sched = greedy_schedule(inst)
        if sched is not None:
            span = max(o["cycle"] for o in sched["ops"].values()) + 1
            v = validate(inst, sched, span)
            if v["ok"]:
                return dict(U=span, source="greedy list schedule, validated", schedule=sched)
            tried.append(f"greedy invalid: {v['errors'][:3]}")
        else:
            tried.append("greedy found no schedule within the horizon")
    if method in ("exact", "greedy-then-exact"):
        from . import stage2

        r = stage2.solve(inst, time_limit=time_limit, det_time=det_time, first_solution=method == "greedy-then-exact")
        if r.get("validation", {}).get("ok"):
            return dict(U=r["value"], source=f"exact Stage 2 {r['status']} schedule, validated", schedule=r["schedule"])
        tried.append(f"exact Stage 2: {r['status']}")
    return dict(U=None, source="; ".join(tried), schedule=None)
