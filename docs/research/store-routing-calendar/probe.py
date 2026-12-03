"""Screen packet-address bank alternatives on one fixed native calendar."""

import argparse
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
import json
from pathlib import Path

from ortools.sat.python import cp_model
from problem import SLOT_LIMITS, VLEN
from scripts.research.solver_budget import budget_stop


def slot_ids(op):
    return [operand["VReg"]["id"] for operand in op["srcs"] if "VReg" in operand]


@dataclass(frozen=True)
class Site:
    group: int
    packets: tuple[int, ...]
    first_bit: int
    last_bit: int
    old_bias: int
    final_fma: int
    first_consumer: int


def identify_sites(tape, schedule):
    machine = Counter((t, e, tuple(slot)) for t, b in enumerate(tape) for e, slots in b.items() for slot in slots)
    exported = Counter((o["cycle"], o["engine"], (o["slot"][0], *map(int, o["slot"][1:]))) for o in schedule["ops"])
    assert machine == exported, "the SSA schedule must match every issued slot"
    ssa = schedule["ssa_ops"]
    def_by_reg = {int(o["dest"][1:-2]): o for o in ssa if o["dest"]}
    readers = defaultdict(set)
    for op in ssa:
        for reg in slot_ids(op):
            readers[reg].add(op["id"])
    grouped = defaultdict(lambda: defaultdict(list))
    for op in ssa:
        src = op["source_info"]
        if src.get("phase") == "tree_access":
            grouped[src.get("round"), src.get("group")][op["opcode"]].append(op)
    sites = []
    for (rnd, group), ops in sorted((key, row) for key, row in grouped.items() if key[0] == 7 and key[1] is not None):
        (bias,) = ops["vselect"]
        first, final = sorted(ops["multiply_add"], key=lambda op: op["id"])
        if not (slot_ids(first)[-1] == int(bias["dest"][1:-2]) and slot_ids(final)[-1] == int(first["dest"][1:-2])):
            raise ValueError(f"group {group}: no exclusive two-FMA packet address")
        assert readers[int(bias["dest"][1:-2])] == {first["id"]}
        assert readers[int(first["dest"][1:-2])] == {final["id"]}
        assert len(ops["vload"]) == VLEN
        d5 = grouped[5, group]["vload"]
        assert len(d5) == VLEN
        sites.append(
            Site(
                group,
                tuple(o["cycle"] for o in sorted(d5, key=lambda o: o["id"])),
                def_by_reg[slot_ids(bias)[0]]["cycle"] + 1,
                def_by_reg[slot_ids(final)[0]]["cycle"] + 1,
                bias["cycle"],
                final["cycle"],
                min(o["cycle"] for o in ops["vload"]),
            )
        )
    if not sites:
        raise ValueError("no matched R7 packet address sites")
    return sites


def screen(tape, sites, modes, banks, budget, *, grant=(), slack=0, place_incumbent_loads=None):
    model = cp_model.CpModel()
    pools = defaultdict(list)
    active = {}
    details = {}
    legacy = {}
    length = len(tape)
    for s in sites:
        base = model.new_bool_var(f"g{s.group}/old")
        modes_for_site = [base]
        legacy[s.old_bias] = base
        for mode in modes:
            key = (s.group, mode)
            flag = model.new_bool_var(f"g{s.group}/{mode}")
            active[key] = flag
            modes_for_site.append(flag)
            names = {}

            def issue(engine, name, lo, hi):
                if lo > hi:
                    model.add(flag == 0)
                    lo = hi = max(0, min(hi, length - 1))
                v = model.new_int_var(lo, hi, f"g{s.group}/{mode}/{name}")
                pools[engine].append((model.new_optional_fixed_size_interval_var(v, 1, flag, f"g{s.group}/{name}"), 1))
                names[name] = (v, engine)
                return v

            # Supply extra packet fields, address setup, and scratch lifetimes
            # without charging slots. The result is a relaxed capacity bound.
            if mode == "half":
                deadline = min(length - 1, s.final_fma - 1 + slack)
                route = issue("flow", "address", s.first_bit, deadline)
                reload = issue("load", "reload", s.first_bit + 2, deadline)
                stamps = []
                wide = []
                for i, available in enumerate(s.packets):
                    if i % 2 == 0:
                        v = issue("store", f"wide{i}", available + 1, deadline - 1)
                        model.add(v > route).only_enforce_if(flag)
                        wide.append(v)
                        stamps.append(v)
                    else:
                        a = issue("store", f"default{i}", available + 1, deadline - 1)
                        b = issue("store", f"override{i}", available + 1, deadline - 1)
                        model.add(b > route).only_enforce_if(flag)
                        model.add(b > a).only_enforce_if(flag)
                        stamps.extend([a, b])
                for a, b in zip(wide, wide[1:]):
                    model.add(b > a).only_enforce_if(flag)
                for tick in stamps:
                    model.add(reload > tick).only_enforce_if(flag)
                if banks is not None:
                    begin = model.new_int_var(0, length - 1, f"g{s.group}/begin")
                    width = model.new_int_var(1, length, f"g{s.group}/width")
                    model.add_min_equality(begin, stamps).only_enforce_if(flag)
                    # A new owner can write in the same bundle that reads the old one.
                    iv = model.new_optional_interval_var(begin, width, reload, flag, f"g{s.group}/owner")
                    pools["bank"].append((iv, 1))
            elif mode == "late":
                deadline = min(length - 1, s.first_consumer - 1 + slack)
                reload = issue("load", "reload", s.last_bit + 1, deadline)
                for i in range(VLEN):
                    tick = issue("store", f"override{i}", s.last_bit, deadline - 1)
                    model.add(reload > tick).only_enforce_if(flag)
            details[key] = names
        model.add_exactly_one(modes_for_site)
    assert len(legacy) == len(sites), "legacy address flows must occupy distinct slots"
    movable = {} if place_incumbent_loads is None else place_incumbent_loads(model, pools["load"])
    for tick, bundle in enumerate(tape):
        for engine in ("load", "store", "flow"):
            if engine in grant or (engine == "load" and place_incumbent_loads is not None):
                continue
            work = len(bundle.get(engine, ()))
            if engine == "flow" and tick in legacy:
                assert work == 1
                iv = model.new_optional_fixed_size_interval_var(tick, 1, legacy[tick], f"legacy-{tick}")
                pools[engine].append((iv, 1))
                work -= 1
            if work:
                pools[engine].append((model.new_fixed_size_interval_var(tick, 1, f"{engine}{tick}"), work))
    for engine, jobs in pools.items():
        i, d = zip(*jobs)
        model.add_cumulative(i, d, banks if engine == "bank" else SLOT_LIMITS[engine])
    weights = {"half": VLEN, "late": 2 * VLEN}
    model.maximize(sum(weights[mode] * var for (_, mode), var in active.items()))
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    solver.parameters.max_time_in_seconds = 90
    status = solver.solve(model)
    status_name = solver.status_name(status)
    used = solver.response_proto.deterministic_time
    chose = []
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        for (group, mode), var in active.items():
            if solver.value(var):
                chose.append(
                    (group, mode, {k: (solver.value(v), engine) for k, (v, engine) in details[group, mode].items()})
                )
    return {
        "status": status_name,
        "budget": budget,
        "deterministic_time": used,
        "stop": budget_stop(status_name, used, budget, solver.wall_time, 90),
        "bound": solver.best_objective_bound,
        "credits": sum(weights[m] for _, m, _ in chose),
        "branches": solver.num_branches,
        "counts": Counter(m for _, m, _ in chose),
        "solutions": chose,
        **(
            {"load_cycles": {i: solver.value(v) for i, v in movable.items()}}
            if status in (cp_model.OPTIMAL, cp_model.FEASIBLE) and movable
            else {}
        ),
    }


def late_deadline_audit(tape, sites):
    """Explain isolated failures of the optimistic late eight-store provider."""
    result = Counter()
    store_cap, load_cap = SLOT_LIMITS["store"], SLOT_LIMITS["load"]
    store_ticks = (VLEN + store_cap - 1) // store_cap
    for site in sites:
        first = site.last_bit + store_ticks
        last = site.first_consumer - 1
        if first > last:
            result["dependency_chain"] += 1
            continue
        reloads = [t for t in range(first, last + 1) if len(tape[t].get("load", ())) < load_cap]
        if not reloads:
            result["load_full"] += 1
            continue
        if any(
            sum(store_cap - len(tape[t].get("store", ())) for t in range(site.last_bit, end)) >= VLEN for end in reloads
        ):
            result["capacity_fit"] += 1
        else:
            result["store_full"] += 1
    return dict(result)


def run(tape, sites, ablations):
    arms = [
        ((), None, (), 0),
        (("late",), None, (), 0),
        (("half",), None, (), 0),
        (("half",), 1, (), 0),
        (("half",), 2, (), 0),
        (("half", "late"), None, (), 0),
    ]
    if ablations:
        arms += [((mode,), None, (engine,), 0) for mode in ("half", "late") for engine in ("load", "flow", "store")]
        arms += [((mode,), None, (), slack) for mode in ("half", "late") for slack in (1, 2, 4)]
    rows = []
    for modes, banks, grant, slack in arms:
        result = screen(tape, sites, modes, banks, 3, grant=grant, slack=slack)
        rows.append(
            {
                "modes": modes,
                "banks": banks,
                "grant_fixed_occupancy": grant,
                "optimistic_deadline_slack": slack,
                **result,
            }
        )
        print({k: v for k, v in rows[-1].items() if k != "solutions"}, flush=True)
    audit = late_deadline_audit(tape, sites)
    print({"late_deadline_audit": audit}, flush=True)
    return {"sites": [asdict(s) for s in sites], "rows": rows, "late_deadline_audit": audit}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("schedule", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--ablations", action="store_true")
    args = parser.parse_args()
    tape = json.loads(args.kernel.read_bytes())["instrs"]
    sites = identify_sites(tape, json.loads(args.schedule.read_bytes()))
    args.out.write_text(json.dumps(run(tape, sites, args.ablations), indent=2) + "\n")


if __name__ == "__main__":
    main()
