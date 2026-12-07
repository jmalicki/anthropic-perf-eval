"""Check the actual chooser hook against independently scheduled, placed component DAGs."""

from itertools import product

from ortools.sat.python import cp_model

from store_window_choice import add_service_price, check_placed, profile_sources


def fixture(forms, routes):
    n = len(forms)
    body = []
    observed = 0
    expected = {(0, group): arm for group, arm in enumerate(forms)}
    picked = {(1, group) for group, on in enumerate(routes) if on}
    model = cp_model.CpModel()
    clocks = []
    end = model.new_int_var(1, 30, "end")
    stores = []

    def issue(group, engine, opcode, date, *, parents=(), memory=()):
        uid = len(body)
        clock = model.new_int_var(0, 29, "")
        model.add(end >= clock + 1)
        for j in (*parents, *memory):
            model.add(clock >= clocks[j] + 1)
        if engine == "store":
            stores.append(model.new_fixed_size_interval_var(clock, 1, ""))
        body.append(
            dict(
                id=uid,
                engine=engine,
                opcode=opcode,
                dep_ids=list(parents),
                cycle=date,
                mem_deps=[dict(source=j, kind="raw", latency=1) for j in memory],
                region=dict(group=group),
                source_info=dict(round=None),
            )
        )
        clocks.append(clock)
        return uid

    for group in range(n):
        start = issue(group, "load", "const", 0)
        addr = issue(group, "alu", "+", 1, parents=(start,))
        # Both the form and the route change costs. At odd group indices the
        # *false* route is the more expensive one.
        count = (1 if forms[group] == "a" else 2) + 2 * (routes[group] != bool(group % 2))
        for _ in range(count):
            t = 2 + observed // 2
            observed += 1
            s = issue(group, "store", "store", t, parents=(addr,))
            issue(group, "load", "load", t + 1, memory=(s,))
    model.add_cumulative(stores, [1] * len(stores), 2)
    model.minimize(end)
    makespan = optimum(model, end)
    options = dict(
        address_forms={f"r0.g{g}": arm for g, arm in enumerate(forms)},
        packet_child_shared_bank_sites=sorted(picked) or None,
        packet_child_dedicated_bank=bool(picked),
    )
    return expected, picked, dict(ssa_ops=body, ops=body, run_options=options, total_cycles=makespan)


def optimum(model, end):
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = 0.125
    if solver.solve(model) != cp_model.OPTIMAL:
        raise ValueError("reduced optimum not proved")
    return solver.value(end)


def priced(profiles, forms, routes):
    model = cp_model.CpModel()
    choices = {}
    selected = {}
    for g, arm in enumerate(forms):
        menu = {name: model.new_bool_var("") for name in ("a", "b")}
        model.add_exactly_one(menu.values())
        model.add(menu[arm] == 1)
        choices[0, g] = menu
        active = model.new_bool_var("")
        model.add(active == routes[g])
        selected[1, g] = active
    end = model.new_int_var(0, 30, "")
    add_service_price(model, end, choices, selected, profiles)
    model.minimize(end)
    return optimum(model, end)


def main():
    templates = [fixture((arm, arm), (route, route)) for arm in ("a", "b") for route in (False, True)]
    profiles = profile_sources(templates, (2, 1))
    for forms in product(("a", "b"), repeat=2):
        for routes in product((False, True), repeat=2):
            labels, picked, source = fixture(forms, routes)
            check_placed(source, labels, picked, profiles)
            assert priced(profiles, forms, routes) == source["total_cycles"]
    incomplete = profile_sources(templates[:1], (2, 1))
    assert priced(incomplete, ("b", "b"), (True, True)) == 0
    labels, picked, source = templates[-1]
    try:
        check_placed(source, labels, set(), profiles)
    except ValueError:
        pass
    else:
        raise AssertionError("accepted mismatched component labels")
    print("16 fixed product combinations exactly match direct scheduling; unseen and mismatched source controls pass")


if __name__ == "__main__":
    main()
