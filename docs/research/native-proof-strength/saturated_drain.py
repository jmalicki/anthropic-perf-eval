"""Expose the vector choices required by a fully occupied native drain."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from choice_lags import add_choice_lags
from drain import store_paths
from endpoint import WEIGHT, read_model, require, resource_issues, tighten
from global_service import relative_bounds
from joint_flow import hint_values
from optimizer import MAX, MIN, linear, new_var
from startup_compare import unique_variable

HERE = Path(__file__).parent


def owner_choices(source, proof):
    goal = unique_variable(source, "makespan")
    strengthened = cp_model_pb2.CpModelProto()
    strengthened.CopyFrom(source)
    add_choice_lags(strengthened, {i for i, v in enumerate(source.variables) if list(v.domain) == [0, 1]})
    end, bounds, ordinary, guards, conditional = relative_bounds(strengthened, goal)
    issues = resource_issues(source, bounds, conditional)
    weights = Counter()
    for x in issues:
        if x.guard is not None and x.resource in WEIGHT:
            weights[x.guard] += WEIGHT[x.resource]
    drain = proof["drain"]
    excluded = {r["clock"] for r in drain["conditional_exclusions"]}
    vectors = [
        x
        for x in issues
        if x.resource == "cumul_valu"
        and x.deadline >= end - 3
        and x.start not in excluded
        and (x.guard is None or weights[x.guard] == weights[~x.guard])
    ]
    stores = [x for x in issues if x.resource == "cumul_store"]
    require(all(x.guard is None and x.deadline < end for x in stores), "expected mandatory in-horizon stores")
    owners = store_paths(vectors, stores, ordinary, guards, end)
    store = {x.start: x for x in stores}
    candidates = defaultdict(lambda: (set(), set()))
    for x in vectors:
        require(
            x.guard is not None and x.guard < 0 and len(owners[x.interval]) == 1,
            "expected a single store owner and negative vector guard",
        )
        ((s, lag),) = owners[x.interval].items()
        for d in (1, 2):
            tick = end - d
            if store[s].release <= tick <= store[s].deadline and max(x.release, end - 3) <= min(x.deadline, tick - lag):
                candidates[s][d - 1].add(~x.guard)
    require(
        all(len(last) == 3 and len(previous) == 1 and previous <= last for last, previous in candidates.values()),
        "unexpected per-store vector opportunity counts",
    )
    # Each element here is one distinct source interval: a mode switch cannot stand
    # for two simultaneously eligible vector issues in these per-store cardinalities.
    require(len({x.guard for x in vectors}) == len(vectors), "duplicate shift presence among vector opportunities")
    return [(s, bit, 2 if bit in prev else 1) for s, (last, prev) in sorted(candidates.items()) for bit in sorted(last)]


def add_individual_rows(model, goal, slack, choices):
    for store, shift, distance in choices:
        linear(
            model, "vector_drain_store_shift", [(goal, 1), (store, -1), (slack, distance), (shift, -distance)], 1, MAX
        )


def add_pooled_rows(model, goal, slack, choices, hint):
    per_store = defaultdict(list)
    for store, shift, distance in choices:
        per_store[store].append((shift, distance))
    losses = []
    for store, options in sorted(per_store.items()):
        shifts = [bit for bit, _ in options]
        (previous,) = [bit for bit, ticks in options if ticks == 2]
        distance = hint[goal] - 1 - hint[store]
        lost = sum(hint[bit] for bit, ticks in options if distance < ticks)
        loss = new_var(model, f"missed_vector_drain_{store}", 0, len(shifts), lost)
        losses.append(loss)
        # For the final store tick charge every absent vector option. For a
        # store one tick earlier only the single shortest dependency can count.
        linear(
            model,
            "last_store_vector_losses",
            [(loss, 1), (goal, 3), (store, -3), *((bit, -1) for bit in shifts)],
            3,
            MAX,
        )
        linear(model, "penultimate_store_vector_loss", [(loss, 2), (goal, 1), (store, -1), (previous, -2)], 1, MAX)
    linear(model, "total_missed_drain_vectors", [(slack, 1), *((v, -1) for v in losses)], 0, MAX)


def add_launch_count(model, source, hint):
    _, _, bounds, _, _, conditional = tighten(source)
    issues = resource_issues(source, bounds, conditional)
    weights = Counter()
    for x in issues:
        if x.guard is not None:
            weights[x.guard] += WEIGHT.get(x.resource, 0)
    events = []
    total = 0
    for x in issues:
        if x.resource != "cumul_valu" or x.release >= 4:
            continue
        if x.guard is not None and weights[x.guard] != weights[~x.guard]:
            continue
        selected = x.guard is None or hint[max(x.guard, ~x.guard)] == (x.guard >= 0)
        early = selected and hint[x.start] < 4
        event = new_var(model, f"early_vector_{x.interval}", 0, 1, early)
        linear(model, "vector_issued_in_startup", [(x.start, 1)], MIN, 3, event)
        after = model.constraints.add(name="no_selected_early_vector")
        after.enforcement_literal.append(~event)
        if x.guard is not None:
            model.constraints.add().bool_or.literals.extend([~event, x.guard])
            after.enforcement_literal.append(x.guard)
        after.linear.vars.append(x.start)
        after.linear.coeffs.append(1)
        after.linear.domain.extend([4, MAX])
        events.append(event)
        total += early
    # The same source-bound W4 maximum used to derive both total-service rows.
    count = new_var(model, "compulsory_vectors_in_first_four", 0, 14, total)
    linear(model, "count_first_four_vectors", [(count, 1), *((v, -1) for v in events)], 0, 0)
    return count


def couple_launch_and_drain(pool, source):
    model = cp_model_pb2.CpModelProto()
    model.CopyFrom(pool)
    summed = pool.constraints[-1]
    require(summed.name == "total_missed_drain_vectors", "expected summed drain losses")
    terms = list(zip(summed.linear.vars, summed.linear.coeffs, strict=True))
    prefix = add_launch_count(model, source, hint_values(source))
    reference = cp_model_pb2.CpModelProto()
    reference.CopyFrom(model)
    linear(model, "charge_launch_and_drain_vacancies", [*terms, (prefix, 1)], 14, MAX)
    return reference, model


def build(raw, original_two_rows):
    proof = json.loads((HERE / "global-service-certificate.json").read_bytes())
    require(
        sha256(raw).hexdigest() == proof["source_sha256"]
        and sha256(original_two_rows).hexdigest() == proof["candidate_sha256"],
        "expected checked all-horizon models",
    )
    source = cp_model_pb2.CpModelProto.FromString(raw)
    model = cp_model_pb2.CpModelProto.FromString(original_two_rows)
    goal = unique_variable(source, "makespan")
    choices = owner_choices(source, proof)
    last = model.constraints[-1]
    require(
        last.name == "relative_global_vector_service"
        and not last.enforcement_literal
        and list(last.linear.domain) == [proof["vector_rhs"], MAX],
        "expected unconditional vector inequality",
    )
    hints = hint_values(source)
    terms = list(zip(last.linear.vars, last.linear.coeffs, strict=True))
    rhs = last.linear.domain[0]
    qmax = sum(a * model.variables[i].domain[-1 if a > 0 else 0] for i, a in terms) - rhs
    qhint = sum(a * hints[i] for i, a in terms) - rhs
    slack = new_var(model, "vector_service_slack", 0, qmax, qhint)
    linear(model, "define_vector_service_slack", [*terms, (slack, -1)], rhs, rhs)
    control = cp_model_pb2.CpModelProto()
    control.CopyFrom(model)
    separate = cp_model_pb2.CpModelProto()
    separate.CopyFrom(control)
    add_individual_rows(separate, goal, slack, choices)
    add_pooled_rows(model, goal, slack, choices, hints)
    return control, separate, model, choices


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("two_rows", type=Path)
    p.add_argument("--probe", action="store_true")
    p.add_argument("--cross", action="store_true")
    p.add_argument("--budget", type=float, default=2)
    args = p.parse_args()
    raw = read_model(args.source)
    control, separate, model, choices = build(raw, args.two_rows.read_bytes())
    source = cp_model_pb2.CpModelProto.FromString(raw)
    hint = hint_values(source)
    goal = unique_variable(source, "makespan")
    terminal = [(s, b, t) for s, b, t in choices if hint[goal] - hint[s] <= t]
    info = dict(
        source_sha256=sha256(raw).hexdigest(),
        choices=len(choices),
        owners=len({s for s, _, _ in choices}),
        distances=dict(Counter(d for _, _, d in choices)),
        terminal_in_hint=[[source.variables[s].name, source.variables[b].name, t, hint[b]] for s, b, t in terminal],
        candidate_sha256=sha256(model.SerializeToString(deterministic=True)).hexdigest(),
    )
    print(json.dumps(info), flush=True)
    if args.probe or args.cross:
        from cpsat_lab import compare_models
        import re

        # Choose the four actual terminal store identities from the verified native hint.
        # Translate their dates to 882 and keep the original modes free in both arms.
        stores = {source.variables[s].name: 882 - (hint[goal] - hint[s]) for s, _, _ in terminal}
        modes = [source.variables[b].name for _, b, _ in terminal]
        pattern = "(?:" + "|".join(map(re.escape, modes)) + ")"
        settings = dict(stage="root", deterministic_budget=args.budget, project=pattern)
        if args.cross:
            left, right = couple_launch_and_drain(model, source)
            query = {"makespan": 882, "vector_service_slack": 1, "compulsory_vectors_in_first_four": 13, **stores}
            print(json.dumps(compare_models(left, right, fix=query, **settings).report), flush=True)
        for q in (0, 1) if args.probe else ():
            query = {"makespan": 882, "vector_service_slack": q, **stores}
            if q:
                query[modes[0]] = 1
            result = compare_models(separate if q else control, model, fix=query, **settings)
            print(json.dumps(result.report), flush=True)


if __name__ == "__main__":
    main()
