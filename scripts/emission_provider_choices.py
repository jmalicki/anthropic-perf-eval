"""Bridge native address provider covers into the normal refine workflow."""

from collections import Counter

from scripts.address_forms_producer import address_forms_by_dest, implements, match_sites, materialise
from scripts.search_address_forms import project
from solver.count_bounds.providers import Port, Problem, Provider, Work


def control(options):
    return options | {"address_forms": None}


def discover(schedule, *, rows, options):
    """Turn disjoint native address covers into typed Stage 1 producers."""
    projected = project(schedule)
    ops = {op["id"]: op for op in schedule["ssa_ops"]}
    inputs, demanded, providers, baseline, recipes = set(), [], [], [], {}
    for address, (_, alternatives, _) in sorted(projected["sites"].items()):
        output = Port(str(address), "v8:u32:address")
        demanded.append(output)
        for form, (body, _) in alternatives.items():
            name = f"address:{address}:{form}"
            local = {op["id"] for op in body}
            operands = {
                Port(str(pred), "v8:u32" if (ops[pred].get("dest") or "").endswith("_v") else "u32")
                for op in body
                for pred in op["preds"]
                if pred not in local
            }
            inputs.update(operands)
            providers.append(
                Provider(name, tuple(sorted(operands)), (output,), Work(**Counter(op["engine"] for op in body)))
            )
            recipes[name] = address, form
            if form == "a":
                baseline.append(name)
    # Fixed issue outside the cover can change on a rebuild, so it is not
    # counted as an invariant part of the Stage 1 lower-bound model.
    problem = Problem(tuple(sorted(inputs)), tuple(demanded), tuple(providers), tuple(baseline))
    return problem, recipes, {}


def candidate(cover, recipes, source, options):
    selected = dict(recipes[name] for name in cover)
    sites = match_sites(source)
    by_dest = address_forms_by_dest(options.get("address_forms"), sites)
    previous = {site["address"]: by_dest[site["dest"]] for site in sites if site["dest"] in by_dest}
    if not any(previous.get(site, "a") != form for site, form in selected.items()):
        return options, selected
    return options | materialise(previous | selected, source), selected


def verify(schedule, source, choices, instrs, ctx, options):
    from solver.count_bounds.replay import simulate_samples

    implements(schedule, choices, source)
    return simulate_samples(
        {
            "instrs": instrs,
            "forest_height": ctx.forest_height,
            "batch_size": 8 * ctx.n_groups,
            "rounds": ctx.rounds,
            "values_only": options.get("values_only", True),
        }
    )
