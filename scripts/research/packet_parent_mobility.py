"""Classify packet parent-read schedules as surrounding fixed resources are relaxed."""

import argparse
from collections import defaultdict
import json
from pathlib import Path

from ortools.sat.python import cp_model

from solver.count_bounds.child_arm_layouts import discover
from solver.count_bounds.packet_half_select import Calendar, Unresolved


def occupied(cal, t, engine, ignored):
    return sum((t, engine, i) not in ignored for i in range(len(cal.tape[t].get(engine, ()))))


def local_parent_schedule(cal, site, margin, free_alu=False, rebind_parent=False):
    """Movement is restricted to an unchanged pointer definition and store epoch.

    This model checks parent availability and capacity. Caller must still bind
    fresh packet windows, keep the final child inputs alive and check full effects.
    """
    if site.fields != (0, 1) or margin < 0:
        raise Unresolved("requires child-first fields and a nonnegative window")
    loads = [cal.location(cal.defs[v]["id"]) for v in site.records]
    parents = []
    for load in loads:
        readers = cal.uses[load, 2]
        if len(readers) != 1:
            raise Unresolved("parent field has more or fewer than one reader")
        key, operand, width = readers[0]
        if width != 1 or key[1] != "alu" or cal.slots[key][0] != "^":
            raise Unresolved("unexpected parent consumer")
        parents.append((key, operand))
    ignored = set(loads) | {key for key, _ in parents} | {cal.location(op) for op in site.arm_ops}
    lower = max(0, min(k[0] for k in loads) - margin)
    upper = min(len(cal.tape) - 2, max(k[0] for k, _ in parents) + margin)
    model = cp_model.CpModel()
    terms = {"alu": defaultdict(list), "load": defaultdict(list)}

    def at_one(engine, lane, times):
        choices = {t: model.NewBoolVar(f"{engine}_{lane}_{t}") for t in times}
        model.AddExactlyOne(choices.values())
        for time, variable in choices.items():
            terms[engine][time].append(variable)
        return sum(t * x for t, x in choices.items())

    load_times, parent_times = [], []
    for lane, (load, (parent, arg)) in enumerate(zip(loads, parents)):
        t0, p0 = load[0], parent[0]
        pointer = cal.slots[load][2]
        load_choices = [
            t
            for t in range(lower, upper + 1)
            if cal.old[t][pointer] == cal.old[t0][pointer]
            and not any(cal.tape[u].get("store") for u in range(min(t, t0), max(t, t0)))
        ]
        op = cal.slots[parent]
        dest, incoming = op[1], op[5 - arg]
        times = []
        for t in range(lower + 1, upper + 2):
            if cal.old[t][incoming] != cal.old[p0][incoming]:
                continue
            conflict = False
            if not rebind_parent:
                for u in range(min(t, p0), max(t, p0) + 1):
                    for e, ops in cal.tape[u].items():
                        for i in range(len(ops)):
                            k = u, e, i
                            if k in ignored:
                                continue
                            crosses_write = t <= u < p0 if t <= p0 else p0 < u <= t
                            crosses_read = min(t, p0) < u <= max(t, p0)
                            if (
                                crosses_write
                                and dest in cal.writes[k]
                                or crosses_read
                                and dest in cal.reads[k]
                            ):
                                conflict = True
            if not conflict:
                times.append(t)
        lt = at_one("load", lane, load_choices)
        pt = at_one("alu", lane, times)
        model.Add(lt < pt)
        load_times.append(lt)
        parent_times.append(pt)
    for i in range(6):
        model.Add(load_times[i] < load_times[i + 2])
        model.Add(parent_times[i] <= load_times[i + 2])
    for engine, count in (("load", 2), ("alu", 12)):
        if engine == "alu" and free_alu:
            continue
        for t, variables in terms[engine].items():
            model.Add(sum(variables) <= count - occupied(cal, t, engine, ignored))
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    status = solver.Solve(model)
    if status != cp_model.OPTIMAL:
        return {"status": solver.StatusName(status)}
    return {
        "status": "WITNESS",
        "loads": [solver.Value(t) for t in load_times],
        "parents": [solver.Value(t) for t in parent_times],
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("kernel", type=Path)
    p.add_argument("ssa", type=Path)
    p.add_argument("--round", type=int, required=True)
    p.add_argument("--margin", type=int, default=12)
    a = p.parse_args()
    ssa = json.loads(a.ssa.read_text())
    cal = Calendar(ssa, json.loads(a.kernel.read_text())["instrs"])
    result = {}
    for site in discover(ssa):
        if site.round == a.round:
            result[site.group] = {
                name: local_parent_schedule(cal, site, a.margin, slack, rebind)
                for name, slack, rebind in (
                    ("fixed", False, False),
                    ("extra_alu", True, False),
                    ("rebind_only", False, True),
                    ("both", True, True),
                )
            }
    print(json.dumps(result))


if __name__ == "__main__":
    main()
