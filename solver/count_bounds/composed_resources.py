"""Resource accounting for optional rewrites of the same physical kernel.

The adapter supplies the physical operations a rewrite replaces and a lower
priced replacement. Matching a rewrite's semantics belongs to the adapter.
Certificates here cover the supplied grammar and one nonnegative resource price.
"""

from dataclasses import dataclass
import hashlib
import json

from .providers import Port, Problem, Provider, Work, _by_id, _check_work


_CAPACITY = (60, 2, 2, 1)
_ENGINES = ("alu", "valu", "load", "store", "flow")


@dataclass(frozen=True)
class Alternative:
    id: str
    family: str
    owns: tuple[str, ...]
    work: Work
    setup: tuple[str, ...] = ()
    conflicts: tuple[str, ...] = ()


def kernel_atoms(kernel):
    """Identify physical issue slots by bundle, engine and position."""
    return {
        f"{cycle}:{engine}:{slot}": Work(**{engine: 1})
        for cycle, bundle in enumerate(kernel)
        for engine in _ENGINES
        for slot in range(len(bundle.get(engine, ())))
    }


def _sum(work):
    return Work(**{engine: sum(getattr(row, engine) for row in work) for engine in _ENGINES})


def _check(atoms, alternatives, setups):
    alternatives = _by_id(alternatives)
    setups = _by_id(setups)
    for value in (
        *atoms.values(),
        *(row.work for row in alternatives.values()),
        *(row.work for row in setups.values()),
    ):
        _check_work(value)
    for row in alternatives.values():
        if (
            not row.family
            or not row.owns
            or len(set(row.owns)) != len(row.owns)
            or set(row.owns) - atoms.keys()
            or len(set(row.setup)) != len(row.setup)
            or set(row.setup) - setups.keys()
            or row.id in row.conflicts
            or len(set(row.conflicts)) != len(row.conflicts)
            or set(row.conflicts) - alternatives.keys()
        ):
            raise ValueError(f"invalid ownership or dependency for {row.id!r}")
    return alternatives, setups


def cover_problem(atoms, alternatives, setups=()):
    """Use native typed covers. One demanded port represents each owned issue."""
    choices, _ = _check(atoms, alternatives, setups)
    owned = {atom for row in alternatives for atom in row.owns}
    ports = {atom: Port(f"issue:{atom}", "physical-resource-ownership") for atom in sorted(owned)}
    baseline = tuple(f"keep:{atom}" for atom in ports)
    direct = tuple(Provider(f"keep:{atom}", (), (port,), atoms[atom]) for atom, port in ports.items())
    pairs = {tuple(sorted((row.id, other))) for row in alternatives for other in row.conflicts}
    exclusions = {pair: Port(f"exclusive:{pair}", "mutually-exclusive-rewrites") for pair in sorted(pairs)}
    replacements = tuple(
        Provider(
            f"replace:{row.id}",
            (),
            tuple(ports[atom] for atom in row.owns)
            + tuple(port for pair, port in exclusions.items() if row.id in pair),
            row.work,
            row.setup,
        )
        for row in choices.values()
    )
    return Problem(
        (),
        tuple(ports.values()),
        direct + replacements,
        baseline,
        tuple(setups),
        _sum([work for atom, work in atoms.items() if atom not in owned]),
    )


def _price(work, price):
    return sum(a * b for a, b in zip(work.resources(), price))


def _digest(atoms, alternatives, setups):
    data = (
        sorted((a, w.resources()) for a, w in atoms.items()),
        sorted((a.id, a.family, a.owns, a.work.resources(), a.setup, a.conflicts) for a in alternatives),
        sorted((s.id, s.work.resources()) for s in setups),
    )
    return hashlib.sha256(json.dumps(data, separators=(",", ":")).encode()).hexdigest()


def verify_credit(atoms, alternatives, setups, certificate, *, horizon):
    """Verify an integer upper credit without importing a solver.

    Atom prices can be paid once because selected owners are disjoint. A
    conflict price can be paid once because at most one member of its pair
    can be selected. Setup allowances across all its readers cannot exceed
    that setup's nonnegative price, even when all readers are selected.
    """
    if type(horizon) is not int or horizon < 0:
        raise ValueError("horizon must be a nonnegative integer")
    choices, setup_by_id = _check(atoms, alternatives, setups)
    if certificate["digest"] != _digest(atoms, alternatives, setups):
        raise ValueError("certificate names a different resource grammar")
    price = certificate["price"]
    if len(price) != len(_CAPACITY) or not any(price) or any(type(x) is not int or x < 0 for x in price):
        raise ValueError("resource price must be nonzero and nonnegative")
    weights = certificate["atom_prices"]
    if set(weights) - atoms.keys():
        raise ValueError("unknown priced atom")
    credits = {row: 0 for row in choices}
    used_setups = {name: 0 for name in setup_by_id}
    for row, setup, amount in certificate["allowances"]:
        if row not in choices or setup not in choices[row].setup:
            raise ValueError("setup allowance without a reader")
        credits[row] += amount
        used_setups[setup] += amount
    conflicts = set()
    for a, b, amount in certificate["conflict_prices"]:
        if (
            a not in choices
            or b not in choices
            or a >= b
            or (a, b) in conflicts
            or b not in choices[a].conflicts
            and a not in choices[b].conflicts
        ):
            raise ValueError("invalid conflict price")
        conflicts.add((a, b))
        credits[a] += amount
        credits[b] += amount
    all_amounts = (
        *weights.values(),
        *(row[-1] for row in certificate["allowances"]),
        *(row[-1] for row in certificate["conflict_prices"]),
    )
    if any(type(x) is not int or x < 0 for x in all_amounts):
        raise ValueError("prices and allowances must be nonnegative integers")
    for setup, amount in used_setups.items():
        if amount > _price(setup_by_id[setup].work, price):
            raise ValueError("setup allowance exceeds its price")
    for row in choices.values():
        gross = sum(_price(atoms[atom], price) for atom in row.owns) - _price(row.work, price)
        if gross > credits[row.id] + sum(weights.get(atom, 0) for atom in row.owns):
            raise ValueError(f"uncovered optimistic credit for {row.id}")
    upper = sum(weights.values()) + sum(row[-1] for row in certificate["conflict_prices"])
    work = _price(_sum(list(atoms.values())), price)
    capacity = sum(a * b for a, b in zip(_CAPACITY, price))
    return {
        "base_work": work,
        "capacity_per_cycle": capacity,
        "credit_upper": upper,
        "min_remaining_work": work - upper,
        "uncovered_at_horizon": max(0, work - upper - capacity * horizon),
    }


def derive_credit(atoms, alternatives, setups=(), *, price=(1, 0, 0, 0)):
    """Generate an exact-checkable dual price using integer optimization."""
    from ortools.sat.python import cp_model

    choices, setup_by_id = _check(atoms, alternatives, setups)
    if len(price) != 4 or not any(price) or any(type(x) is not int or x < 0 for x in price):
        raise ValueError("resource price must be nonzero and nonnegative")
    model = cp_model.CpModel()
    max_price = max((_price(_sum([atoms[a] for a in row.owns]), price) for row in alternatives), default=0)
    priced = {a: model.new_int_var(0, max_price, a) for a in sorted({a for row in alternatives for a in row.owns})}
    pairs = sorted({tuple(sorted((row.id, other))) for row in alternatives for other in row.conflicts})
    conflicts = {pair: model.new_int_var(0, max_price, f"conflict:{pair}") for pair in pairs}
    allowances = {
        (row.id, name): model.new_int_var(0, _price(setup_by_id[name].work, price), f"{row.id}:{name}")
        for row in alternatives
        for name in row.setup
    }
    for name, spec in setup_by_id.items():
        model.add(sum(var for (_, setup), var in allowances.items() if setup == name) <= _price(spec.work, price))
    for row in alternatives:
        gross = sum(_price(atoms[a], price) for a in row.owns) - _price(row.work, price)
        model.add(
            sum(priced[a] for a in row.owns)
            + sum(var for pair, var in conflicts.items() if row.id in pair)
            + sum(allowances[row.id, name] for name in row.setup)
            >= gross
        )
    model.minimize(sum(priced.values()) + sum(conflicts.values()))
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = 1.0
    if solver.solve(model) not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise ValueError("no priced certificate found within the search budget")
    return {
        "digest": _digest(atoms, alternatives, setups),
        "price": list(price),
        "atom_prices": {a: solver.value(v) for a, v in priced.items() if solver.value(v)},
        "conflict_prices": [[*pair, solver.value(v)] for pair, v in conflicts.items() if solver.value(v)],
        "allowances": [[*pair, solver.value(v)] for pair, v in allowances.items() if solver.value(v)],
    }
