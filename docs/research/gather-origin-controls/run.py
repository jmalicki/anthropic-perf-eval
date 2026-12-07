"""Small typed SSA fixtures for tracing gather origins through physical scheduling."""

from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import random

from ortools.sat.python import cp_model

import problem
from solver import gather_origins
from upstream.tests import frozen_problem


def reg(number):
    return {"VReg": {"id": number, "width": "scalar"}}


def op(ref, engine, code, dest, *srcs, **metadata):
    return dict(id=ref, opcode=code, engine=engine, dest=dest, srcs=list(srcs), **metadata)


def fixture(pressure):
    # Immutable live-ins give the output pointer and, for the busy variant,
    # distinct scalar input/output pointers. Every read precedes every write
    # to its own region because input and output regions are disjoint.
    ports = {100: 24}
    recipe = {"enc": "alu", "producers": [], "source": 100}
    recipes = [{"enc": "load"}, recipe] if pressure else [{"enc": "load"}]
    lane = 5 if pressure else 0
    ops = [
        op(1, "load", "const_choice", "v1_s", {"Imm": 0}, const_encodings=recipes),
        op(2, "load", "vload", "v30_v", reg(1)),
        op(3, "store", "store", None, reg(100), reg(31 + lane)),
    ]
    if pressure:
        for i in range(3):
            data, src_ptr, dst_ptr = 40 + i, 101 + i, 104 + i
            ports[src_ptr] = 8 + i
            ports[dst_ptr] = 25 + i
            ops.extend(
                [
                    op(4 + 2 * i, "load", "load", f"v{data}_s", reg(src_ptr)),
                    op(5 + 2 * i, "store", "store", None, reg(dst_ptr), reg(data)),
                ]
            )
    return ops, {"30": list(range(31, 39))}, ports


def ids(op):
    return tuple(s["VReg"]["id"] for s in op["srcs"] if "VReg" in s)


def solve(arms, ports, fixed, budget):
    model = cp_model.CpModel()
    modes = {name: model.new_bool_var(name) for name in arms}
    model.add_exactly_one(modes.values())
    if fixed is not None:
        model.add(modes[fixed] == 1)
    horizon = max(len(ops) for ops, _ in arms.values())
    # A fresh destination for every word proves this address cap is ample.
    reserve = len(ports)
    cap = reserve + max(sum(8 if o["dest"].endswith("_v") else 1 for o in ops if o["dest"]) for ops, _ in arms.values())
    finish = model.new_int_var(1, horizon, "finish")
    high_water = model.new_int_var(reserve, cap, "scratch")
    clocks = {
        ref: model.new_int_var(0, horizon - 1, f"tick{ref}")
        for ref in sorted({o["id"] for ops, _ in arms.values() for o in ops})
    }
    allocation = {}
    recipe_flags = {}
    static_ports = {reg: i for i, reg in enumerate(ports)}
    for name, (ops, groups) in arms.items():
        active = modes[name]
        places = {}
        writers = {}
        end_of_life = {}
        address_boxes, lifetimes = [], []
        engines = defaultdict(list)
        recipes = {}
        for operation in ops:
            ref = operation["id"]
            tick = clocks[ref]
            model.add(tick < finish).only_enforce_if(active)
            code = operation["opcode"]
            if code == "const_choice":
                alternatives = []
                for entry in operation["const_encodings"]:
                    engine = entry["enc"]
                    flag = model.new_bool_var(f"{name}:{ref}:{engine}")
                    alternatives.append(flag)
                    engines[engine].append(
                        model.new_optional_fixed_size_interval_var(tick, 1, flag, f"{name}:{ref}:{engine}")
                    )
                    recipes[ref, engine] = flag
                model.add(sum(alternatives) == active)
            else:
                engines[operation["engine"]].append(
                    model.new_optional_fixed_size_interval_var(tick, 1, active, f"{name}:{ref}")
                )
            for src in ids(operation):
                if src not in static_ports:
                    model.add(tick >= clocks[writers[src]] + 1).only_enforce_if(active)
                    model.add(end_of_life[src] >= 2 * tick + 1).only_enforce_if(active)
            dest = operation["dest"]
            if dest is None:
                continue
            dest_id = int(dest[1 : dest.index("_")])
            words = groups[str(dest_id)] if dest.endswith("_v") else [dest_id]
            start = model.new_int_var(reserve, cap - len(words), f"{name}:{ref}:address")
            model.add(start + len(words) <= high_water).only_enforce_if(active)
            for lane, word in enumerate(words):
                places[word] = start + lane
                writers[word] = ref
                end = model.new_int_var(2, 2 * horizon, f"{name}:{word}:last")
                duration = model.new_int_var(1, 2 * horizon, f"{name}:{word}:duration")
                # Every vector lane occupies the bundle write even when dead;
                # a last pre-bundle read can share a tick with the next writer.
                doubled = model.new_int_var(1, 2 * horizon - 1, f"{name}:{word}:birth")
                model.add(doubled == 2 * tick + 1)
                lifetimes.append(model.new_optional_interval_var(doubled, duration, end, active, f"{name}:{word}:live"))
                address_boxes.append(
                    model.new_optional_fixed_size_interval_var(start + lane, 1, active, f"{name}:{word}:space")
                )
                end_of_life[word] = end
        model.add_no_overlap_2d(address_boxes, lifetimes)
        for engine, jobs in engines.items():
            model.add_cumulative(jobs, [1] * len(jobs), problem.SLOT_LIMITS[engine])
        allocation[name] = places
        recipe_flags[name] = recipes
    weight = cap + 1
    model.minimize(weight * finish + high_water)
    solver = cp_model.CpSolver()
    solver.parameters.max_deterministic_time = budget
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    status = solver.solve(model)
    if status != cp_model.OPTIMAL or solver.objective_value != solver.best_objective_bound:
        raise RuntimeError(f"reduced model did not prove optimum: {solver.status_name(status)}")
    chosen = next(name for name, bit in modes.items() if solver.value(bit))
    dates = {o["id"]: solver.value(clocks[o["id"]]) for o in arms[chosen][0]}
    words = static_ports | {reg: solver.value(addr) for reg, addr in allocation[chosen].items()}
    selected_recipes = {ref: enc for (ref, enc), guard in recipe_flags[chosen].items() if solver.value(guard)}
    return {
        "status": solver.status_name(status),
        "arm": chosen,
        "cycles": solver.value(finish),
        "scratch_words": solver.value(high_water),
        "deterministic": solver.response_proto.deterministic_time,
        "weight": weight,
        "objective": solver.objective_value,
        "bound": solver.best_objective_bound,
        "dates": dates,
        "addresses": words,
        "constant_encodings": selected_recipes,
    }


def materialize(arms, result):
    ops, groups = arms[result["arm"]]
    code = [defaultdict(list) for _ in range(result["cycles"])]
    words = result["addresses"]
    for operation in ops:
        code_name, engine, ref = (operation[k] for k in ("opcode", "engine", "id"))
        dest = operation["dest"]
        args = tuple(words[reg] for reg in ids(operation))
        if dest is None:
            slot = (code_name, *args)
        else:
            reg = int(dest[1 : dest.index("_")])
            addr = words[groups[str(reg)][0] if dest.endswith("_v") else reg]
            if code_name == "const_choice":
                engine = result["constant_encodings"][ref]
                value = operation["srcs"][-1]["Imm"]
                if engine == "alu":
                    (recipe,) = [e for e in operation["const_encodings"] if e["enc"] == "alu"]
                    if value != 0:
                        raise ValueError("zero recipe cannot produce rewritten constant")
                    slot = ("^", addr, words[recipe["source"]], words[recipe["source"]])
                else:
                    slot = ("const", addr, value)
            else:
                slot = (code_name, addr, *args)
        code[result["dates"][ref]][engine].append(slot)
    if not all(code):
        raise ValueError("modeled calendar includes an unmaterialized idle tick")
    return [dict(bundle) for bundle in code]


def replay(code, ports):
    cases = []
    machine_factories = (
        (problem.__name__, lambda memory: problem.Machine(memory, code, problem.DebugInfo({}))),
        (frozen_problem.__name__, lambda memory: frozen_problem.Machine(memory, code, frozen_problem.DebugInfo({}))),
    )
    for abi, machine_factory in machine_factories:
        for seed in (0, 67, 123, 9241):
            rng = random.Random(seed)
            memory = [rng.getrandbits(32) for _ in range(32)]
            expected = memory.copy()
            expected[24] = memory[5 if len(ports) > 1 else 0]
            if len(ports) > 1:
                expected[25:28] = expected[8:11]
            machine = machine_factory(memory)
            core = machine.cores[0]
            core.scratch[: len(ports)] = list(ports.values())
            machine.run()
            if machine.mem != expected or machine.cycle != len(code):
                raise ValueError(f"whole-memory or cycle replay mismatch: {abi} seed {seed}")
            cases.append({"abi": abi, "seed": seed, "cycles": machine.cycle})
    return cases


def run():
    budget = 1
    pass_source = Path(gather_origins.__file__).read_bytes()
    rows = {}
    for label, pressure in (("scratch", False), ("load_pressure", True)):
        ops, groups, ports = fixture(pressure)
        forms, source_choices = {}, {}
        for name in ("original", "all", "open"):
            form, receipt = gather_origins.narrow_ssa(ops, groups, {2}, mode=name, budget=budget)
            if form is None or receipt["status"] != "OPTIMAL":
                raise RuntimeError(f"source analysis did not prove {name}: {receipt}")
            source_choices[name] = receipt
            if name != "open":
                forms[name] = form
        models = {}
        for name in ("original", "all", "open"):
            row = solve(forms, ports, None if name == "open" else name, budget)
            row["code"] = code = materialize(forms, row)
            count = Counter()
            for bundle in code:
                count.update({engine: len(slots) for engine, slots in bundle.items()})
            row["engine_issues"] = count
            row["replay"] = replay(code, ports)
            models[name] = row
        rows[label] = {"source": source_choices, "schedules": models}
    return {"pass_sha256": sha256(pass_source).hexdigest(), "budget": budget, "fixtures": rows}


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True, indent=2))
