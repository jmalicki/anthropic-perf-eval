"""Price only STOREs with witnessed release and drain in an arm-specific local DAG."""

from collections import defaultdict
from hashlib import sha256
import json

from problem import SLOT_LIMITS

from measure import service


def local_costs(source, window):
    return service(source, {"raw", "war", "waw"}, local=True, window=window)["by_group"]


def add_service_price(model, horizon, forms, routes, profiles):
    release, tail = profiles["window"]
    sites = {}
    for name, decisions in (("form", forms), ("route", routes)):
        for (_, group), value in decisions.items():
            if name in sites.setdefault(group, {}):
                raise ValueError("ambiguous group for component price")
            sites[group][name] = value
    terms = []
    fixed = 0
    for group, menu in sites.items():
        if set(menu) != {"form", "route"}:
            continue
        prices = profiles["groups"].get(str(group), {})
        for route in (False, True):
            key = str(int(route))
            charges = {form: prices.get(form, {}).get(key, 0) for form in menu["form"]}
            common = min(charges.values())
            enabled = menu["route"] if route else ~menu["route"]
            terms.append((enabled, common))
            for form, charge in charges.items():
                if charge == common:
                    continue
                chosen = menu["form"][form]
                both = model.new_bool_var("")
                model.add_bool_and([chosen, enabled]).only_enforce_if(both)
                model.add_bool_or([~chosen, ~enabled, both])
                terms.append((both, charge - common))
        # Positive prices for both route choices guarantee a nonempty window.
        fixed += min(prices.get(form, {}).get(key, 0) for form in menu["form"] for key in ("0", "1"))
    terms = [(lit, cost) for lit, cost in terms if cost]
    if not terms:
        return
    row = model.add(sum(lit * cost for lit, cost in terms) <= SLOT_LIMITS["store"] * (horizon - release - tail))
    if not fixed:
        # An empty charged window may have negative span.
        active = model.new_bool_var("")
        model.add_max_equality(active, [lit for lit, _ in terms])
        row.only_enforce_if(active)


def source_context(source, forms, routes):
    options = dict(source["run_options"])
    if len({g for _, g in forms}) != len(forms) or len({g for _, g in routes}) != len(routes):
        raise ValueError("ambiguous local component label")
    expected = {f"r{r}.g{g}": arm for (r, g), arm in forms.items()}
    if options.pop("address_forms", None) != expected:
        raise ValueError("placed source uses different address choices")
    selected = {tuple(site) for site in options.pop("packet_child_shared_bank_sites", None) or ()}
    if selected != set(routes) or bool(routes) != options.pop("packet_child_dedicated_bank", False):
        raise ValueError("placed source uses different child choices")
    return sha256(json.dumps(options, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def profile_sources(witnesses, window):
    groups = defaultdict(lambda: defaultdict(dict))
    context = None
    for forms, routes, source in witnesses:
        digest = source_context(source, forms, routes)
        if context is not None and digest != context:
            raise ValueError("source options differ outside the priced choices")
        context = digest
        counts = local_costs(source, window)
        routed = {g for _, g in routes}
        for (_, group), form in forms.items():
            key = str(int(group in routed))
            menu = groups[str(group)][form]
            cost = counts.get(str(group), 0)
            menu[key] = min(cost, menu.get(key, cost))
    return {"window": window, "groups": groups, "context": context}


def check_placed(source, forms, routes, profiles):
    if profiles["context"] is None:
        return
    if source_context(source, forms, routes) != profiles["context"]:
        raise ValueError("placed source has a different option context")
    costs = local_costs(source, profiles["window"])
    routed = {g for _, g in routes}
    for (_, group), form in forms.items():
        option = str(int(group in routed))
        price = profiles["groups"].get(str(group), {}).get(form, {}).get(option, 0)
        if costs.get(str(group), 0) < price:
            raise ValueError("placed group no longer supports its projected STORE charge")
