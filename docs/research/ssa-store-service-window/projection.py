"""Reconstruct the fixed layout chooser projection and compile its selected plans through the normal native entry."""

from collections import Counter
import json

from kernel_build_args import args_to_build_kwargs
from problem import SLOT_LIMITS, VLEN
from solver.count_bounds.replay import replay

ENGINES = ("alu", "valu", "load", "store", "flow")
PAID = (*ENGINES, "lanes")


def read(path):
    return json.loads(path.read_text())


def cost(issues):
    return {name: issues[name] for name in ENGINES} | {"lanes": issues["alu"] + VLEN * issues["valu"]}


def tape_work(kernel):
    return cost(Counter(engine for bundle in kernel for engine, slots in bundle.items() for _ in slots))


def build(options, directory, *, place=False):
    import scheduler_rs

    directory.mkdir(exist_ok=True)
    controls = dict(options, speculative_build=True, export_error_json=False)
    for name in (
        "verbose",
        "output_json",
        "use_git_sha",
        "emit_only",
        "use_cpsat",
        "auto_packet_band",
        "packet_bank_selection",
        "pressure_warm",
    ):
        controls.pop(name, None)
    source = directory / "ssa.json"
    args = args_to_build_kwargs(use_git_sha=False, output_json=str(source), use_greedy=True, **controls)
    args.update(emit_only=not place, verbose=False, speculative_build=True)
    instructions, stats = scheduler_rs.build_tick_tock_kernel_ssa(**args)
    record = read(source)
    if not place:
        return record
    kernel = directory / "kernel.json"
    shape = {name: controls[name] for name in ("forest_height", "batch_size", "rounds", "values_only")}
    kernel.write_text(json.dumps(shape | {"instrs": instructions}) + "\n")
    checked = replay(kernel, source)
    return {
        "cycles": stats["cycles"],
        "scratch": stats["peak_live"],
        "work": tape_work(instructions),
        "replay": checked,
    }


def plan_for(base, addresses, children):
    result = dict(base, address_forms={f"r{r}.g{g}": arm for (r, g), arm in addresses.items()})
    result["packet_child_dedicated_bank"] = bool(children)
    result["packet_child_shared_bank_sites"] = sorted(children) or None
    return result


def shortlist(base_work, addresses, children, credit, budget, policy, *, store_profiles=None, pressure_only=False):
    from ortools.sat.python import cp_model

    model = cp_model.CpModel()
    expressions = dict(base_work)
    choices = {}
    for site, arms in addresses.items():
        candidates = {"a": dict.fromkeys(PAID, 0)} | arms
        group = {arm: model.new_bool_var(f"address_{site}_{arm}") for arm in candidates}
        model.add_exactly_one(list(group.values()))
        choices[site] = group
        for arm, active in group.items():
            for name in PAID:
                expressions[name] += active * candidates[arm][name]
    selected = {}
    intervals = []
    delays = []
    horizon = (
        max(child["due"] for child in children.values()) + sum(child["duration"] for child in children.values())
        if children
        else 0
    )
    any_child = model.new_bool_var("private-window-live")
    for site, child in children.items():
        active = selected[site] = model.new_bool_var(f"dedicated_{site}")
        start = model.new_int_var(child["ready"], horizon, f"epoch_{site}")
        duration = child["duration"]
        intervals.append(model.new_optional_fixed_size_interval_var(start, duration, active, "private_child_bank"))
        late = model.new_int_var(0, horizon + duration, f"lateness_{site}")
        model.add(late >= start + duration - child["due"]).only_enforce_if(active)
        model.add(late == 0).only_enforce_if(~active)
        if policy == "fixed-window":
            model.add(late == 0)
        delays.append(late)
        for name in PAID:
            expressions[name] += active * (child["work"][name] - credit[name])
    if selected:
        model.add_max_equality(any_child, list(selected.values()))
        # One dedicated home lives across all children; its scratch address
        # route lasts over one child epoch. These intervals serialize the
        # possible last writer of each bank word before a guarded reload.
        model.add_no_overlap(intervals)
        for name in PAID:
            expressions[name] += any_child * credit[name]
    else:
        model.add(any_child == 0)
    pressure = model.new_int_var(0, 100 + sum(base_work.values()), "issue_work")
    for name, capacity in (
        ("lanes", SLOT_LIMITS["alu"] + VLEN * SLOT_LIMITS["valu"]),
        ("alu", SLOT_LIMITS["alu"]),
        ("load", SLOT_LIMITS["load"]),
        ("store", SLOT_LIMITS["store"]),
        ("flow", SLOT_LIMITS["flow"]),
    ):
        model.add(expressions[name] <= pressure * capacity)
    if store_profiles:
        from store_window_choice import add_service_price

        add_service_price(model, pressure, choices, selected, store_profiles)
    model.minimize(pressure if pressure_only else 100000 * pressure + expressions["lanes"] + VLEN * sum(delays))
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(model)
    if status not in (cp_model.FEASIBLE, cp_model.OPTIMAL):
        raise ValueError(f"Stage1 projection returned {solver.status_name(status)}")
    forms = {
        site: next(arm for arm, literal in group.items() if solver.boolean_value(literal))
        for site, group in choices.items()
    }
    routes = [site for site, literal in selected.items() if solver.boolean_value(literal)]
    return (
        forms,
        routes,
        dict(
            status=solver.status_name(status),
            pressure=solver.value(pressure),
            objective_lower_bound=solver.best_objective_bound,
            deterministic_time=solver.response_proto.deterministic_time,
            work={name: solver.value(expr) for name, expr in expressions.items()},
            child_sites=routes,
            address_forms=Counter(forms.values()),
        ),
    )
