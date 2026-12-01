"""Solver-free certificates for a subset of the existing Stage 1 implications.

The row provider uses the Stage 1 timing and resource projection at a fixed,
inclusive cutoff. Independent schedule validation supplies that cutoff. An
unproved exclusion or lower bound remains unknown.
"""

import hashlib
import itertools
import json

from solver import row_proof

from . import stage1
from .instance import check_format, site_pred
from .validate import validate


SCHEMA = "count-bounds-offline/1"


def _id(*parts):
    return json.dumps(parts, separators=(",", ":"))


def _digest(instance):
    data = {key: value for key, value in instance.items() if key not in ("_sha256", "_source_schedule")}
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _check_projection_domain(instance):
    horizon = instance["horizon"]
    if type(horizon) is not int or horizon < 1:
        raise ValueError("offline proof requires a positive integer horizon")
    bounds = [*instance["resources"].values()]
    bounds.extend(value.get("ready", 0) for value in instance.get("inputs", {}).values())
    bounds.extend(setup.get("release", 0) for setup in instance.get("setup", {}).values())
    bounds.extend(units for usage in instance.get("background", {}).get("usage", {}).values()
                  for units in usage.values())
    inputs = instance.get("inputs", {})
    setups = instance.get("setup", {})
    if inputs.keys() & setups.keys():
        raise ValueError("offline proof requires disjoint setup and input IDs")
    external = inputs.keys() | setups.keys()
    if any(site_pred(name) is not None for name in external):
        raise ValueError("offline proof reserves the cross-site dependency namespace")
    issue_ids = {f"setup_{name}" for name in setups}

    def check_issue_id(name):
        if name in issue_ids or name in external:
            raise ValueError("offline proof requires unambiguous issue and value IDs")
        issue_ids.add(name)

    site_ids = set()
    for site in instance["sites"]:
        sid = str(site["id"])
        if not sid or sid in site_ids or not site["alts"]:
            raise ValueError("offline proof requires unique site IDs and nonempty alternative groups")
        site_ids.add(sid)
        for reader in site.get("readers", ()):
            check_issue_id(f"{sid}.r.{reader['id']}")
            bounds.append(reader.get("release", 0))
            if "deadline" in reader:
                bounds.append(reader["deadline"])
        for alt, alternative in site["alts"].items():
            for op in alternative["ops"]:
                check_issue_id(f"{sid}.{alt}.{op['id']}")
                bounds.append(op.get("release", 0))
    if any(type(n) is not int or n < 0 for n in bounds):
        raise ValueError("offline proof requires nonnegative integer releases, deadlines and resource budgets")


def _upper(instance, schedule):
    check_format(instance)
    _check_projection_domain(instance)
    if not isinstance(schedule, dict) or any(
        not isinstance(schedule.get(key), dict) for key in ("ops", "encoding", "addrs")
    ):
        raise ValueError("offline cutoff requires a feasible schedule")
    if any(not isinstance(name, str) or not isinstance(op, dict) or type(op.get("cycle")) is not int
           or op["cycle"] < 0
           for name, op in schedule["ops"].items()) or any(type(a) is not int for a in schedule["addrs"].values()):
        raise ValueError("offline cutoff requires integer issue cycles and scratch addresses")
    result = validate(instance, schedule)
    if not result["ok"]:
        raise ValueError("offline cutoff requires a feasible schedule")
    return result["makespan"]


def _energy_windows(an, requested):
    heads, tails = stage1.energy_windows(an)
    if requested is None:
        yield from itertools.product(an["free"], heads, tails)
        return
    for name in requested:
        if not name.startswith('["energy",'):
            continue
        try:
            kind, resource, head, tail = json.loads(name)
        except (TypeError, ValueError):
            continue
        if kind == "energy" and isinstance(resource, str) and resource in an["free"] \
                and type(head) is int and head in heads and type(tail) is int and tail in tails:
            yield resource, head, tail


def _row_names(proofs):
    names = set()
    for proof in proofs:
        terms = proof.get("terms") if isinstance(proof, dict) else None
        if not isinstance(terms, list):
            continue
        for term in terms:
            if isinstance(term, (tuple, list)) and len(term) == 2 and isinstance(term[0], str):
                names.add(term[0])
    return names


def _rows(an, cutoff, requested=None):
    rows, variables, groups = {}, set(), {}
    for sid, site in an["sites"].items():
        group = []
        for alt, record in site["alts"].items():
            var = ("choice", sid, alt)
            group.append(var)
            variables.add(var)
            rows[_id("nonnegative", *var)] = ({var: -1}, 0)
            if not record["ok"] or record["path"] > cutoff:
                rows[_id("path", sid, alt)] = ({var: 1}, 0)
        groups[sid] = group
        rows[_id("one-of-lower", sid)] = ({var: -1 for var in group}, -1)
    for name, setup in an["setup"].items():
        if not setup["external"]:
            var = ("setup", name)
            variables.add(var)
            rows[_id("nonnegative", *var)] = ({var: -1}, 0)
        elif setup["path"] > cutoff:
            rows[_id("external-path", name)] = ({}, -1)
    prefixes = {}
    for resource, head, tail in _energy_windows(an, requested):
        if resource not in prefixes:
            prefixes[resource] = [0, *itertools.accumulate(an["free"][resource])]
        demand, setup_demand, constant = stage1.energy_terms(an, resource, head, tail)
        if demand or setup_demand or constant:
            coeff = {("choice", *key): weight for key, weight in demand.items()}
            coeff.update({("setup", name): weight for name, weight in setup_demand.items()})
            cap = stage1.energy_capacity(prefixes[resource], head, tail, cutoff)
            rows[_id("energy", resource, head, tail)] = (coeff, cap - constant)
    return rows, variables, groups


def _combination(terms, divisor=1):
    return {"schema": row_proof.SCHEMA, "terms": terms, "divisor": divisor}


def _resource_candidates(rows, groups):
    """Project each resource row using a minimum charge per exactly-one group."""
    for name, (demand, cap) in rows.items():
        if not name.startswith('["energy",'):
            continue
        left = dict(demand)
        terms = [[name, 1]]
        for sid, variables in groups.items():
            minimum = min(left.get(var, 0) for var in variables)
            if minimum:
                terms.append([_id("one-of-lower", sid), minimum])
                cap -= minimum
                for var in variables:
                    left[var] -= minimum
        yield left, cap, terms


def _project(left, terms, keep=None):
    return terms + [[_id("nonnegative", *var), weight] for var, weight in left.items() if var != keep and weight]


def _lower(rows, groups):
    for left, cap, terms in _resource_candidates(rows, groups):
        if cap < 0:
            return _combination(_project(left, terms))
    for name in rows:
        if name.startswith('["external-path",'):
            return _combination([[name, 1]])
    for sid, variables in groups.items():
        paths = [_id("path", var[1], var[2]) for var in variables]
        if all(path in rows for path in paths):
            return _combination([[_id("one-of-lower", sid), 1], *[[path, 1] for path in paths]])
    return None


def derive(instance, schedule, *, lower_horizon=None):
    """Construct sparse proofs using static paths and individual resource rows."""
    upper = _upper(instance, schedule)
    an = stage1.analyse(instance)
    rows, _, groups = _rows(an, upper)
    excludes = {}
    for sid, variables in groups.items():
        for var in variables:
            path = _id("path", sid, var[2])
            if path in rows:
                excludes[var] = _combination([[path, 1]])
    for left, cap, terms in _resource_candidates(rows, groups):
        for var, coefficient in left.items():
            if var[0] == "choice" and var not in excludes and 0 <= cap < coefficient:
                excludes[var] = _combination(_project(left, terms, var), coefficient)
    lower = None
    if lower_horizon is None and upper:
        lower_horizon = upper - 1
    if lower_horizon is not None:
        if type(lower_horizon) is not int or not 0 <= lower_horizon < upper:
            raise ValueError("lower-bound query must be below the feasible upper cutoff")
        low_rows, _, low_groups = _rows(an, lower_horizon)
        proof = _lower(low_rows, low_groups)
        if proof is not None:
            lower = [lower_horizon, proof]
    return {"schema": SCHEMA, "instance_sha256": _digest(instance), "upper": upper,
            "excludes": [[sid, alt, proof] for (_, sid, alt), proof in excludes.items()], "lower_proof": lower}


def assess(instance, schedule, certificate):
    """Check queried claims and return restrictions and a proved lower bound, if any."""
    upper = _upper(instance, schedule)
    keys = {"schema", "instance_sha256", "upper", "excludes", "lower_proof"}
    if not isinstance(certificate, dict) or set(certificate) != keys or certificate["schema"] != SCHEMA:
        raise ValueError("invalid offline count-bound schema")
    if certificate["instance_sha256"] != _digest(instance) or type(certificate["upper"]) is not int \
            or certificate["upper"] != upper:
        raise ValueError("offline proof is for another instance or cutoff")
    an = stage1.analyse(instance)
    excludes = certificate["excludes"]
    if not isinstance(excludes, list):
        raise ValueError("excludes must be a list")
    for claim in excludes:
        if not isinstance(claim, (list, tuple)) or len(claim) != 3:
            raise ValueError("expected excluded site, encoding, and proof")
    rows, variables, _ = _rows(an, upper, _row_names(proof for _, _, proof in excludes))
    fix_not = {}
    for sid, alt, proof in excludes:
        if not isinstance(sid, str) or not isinstance(alt, str):
            raise ValueError("expected string site and encoding")
        var = ("choice", sid, alt)
        if row_proof.verify(rows, variables, proof, {var: 1}) != 0:
            raise ValueError("exclusion must prove a Boolean choice has upper bound zero")
        if schedule["encoding"][sid] == alt:
            raise ValueError("exclusion contradicts verified incumbent")
        alternatives = fix_not.setdefault(sid, [])
        if alt in alternatives:
            raise ValueError("duplicate exclusion")
        alternatives.append(alt)
    lower = None
    claim = certificate["lower_proof"]
    if claim is not None:
        if not isinstance(claim, (tuple, list)) or len(claim) != 2:
            raise ValueError("expected strict cutoff and lower-bound proof")
        cutoff, proof = claim
        if type(cutoff) is not int or not 0 <= cutoff < upper:
            raise ValueError("lower-bound query must be below the feasible upper cutoff")
        low_rows, low_variables, _ = _rows(an, cutoff, _row_names([proof]))
        if row_proof.verify(low_rows, low_variables, proof, {}) >= 0:
            raise ValueError("lower bound must prove a contradiction at the strict cutoff")
        lower = cutoff + 1
    return {"upper": upper, "lower_bound": lower, "restrictions": {"fix_not": fix_not} if fix_not else {}}


def verify(instance, schedule, certificate):
    """Return only Stage 2 restrictions checked against the original instance."""
    return assess(instance, schedule, certificate)["restrictions"]
