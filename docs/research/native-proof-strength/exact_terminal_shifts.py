"""Channel the original terminal store dates and scalar shift modes exactly."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import re

from ortools.sat import cp_model_pb2

from choice_lags import add_choice_lags
from drain import store_paths
from endpoint import CAPACITY, WEIGHT, read_model, require, resource_issues
from global_service import geometry, relative_bounds
from joint_flow import hint_values, replay
from optimizer import MAX, MIN, linear, new_var
from startup_compare import unique_variable

HERE = Path(__file__).parent


def audit(source, goal, shifts):
    strengthened = cp_model_pb2.CpModelProto()
    strengthened.CopyFrom(source)
    booleans = {i for i, variable in enumerate(source.variables) if list(variable.domain) == [0, 1]}
    add_choice_lags(strengthened, booleans)
    end, bounds, ordinary, guards, conditional = relative_bounds(strengthened, goal)
    issues = resource_issues(source, bounds, conditional)
    weights = Counter()
    for issue in issues:
        if issue.resource in WEIGHT and issue.guard is not None:
            weights[issue.guard] += WEIGHT[issue.resource]
    core = [x for x in issues if x.resource in WEIGHT and (x.guard is None or weights[x.guard] == weights[~x.guard])]
    alu = [x for x in core if x.resource == "cumul_alu"]
    scalar_lanes = WEIGHT["cumul_valu"]
    fixed = sum(x.guard is None for x in alu)
    shift_alu = Counter(x.guard for x in alu if x.guard is not None)
    require(
        fixed == 3239 and all(bit in booleans and n == scalar_lanes for bit, n in shift_alu.items()),
        "unexpected core ALU modes",
    )
    expected = Counter({bit: 1 for bit in shift_alu})
    expected[shifts] = -1
    (definition,) = [row for row in source.constraints if row.name == "total_shifted_ops_definition"]
    terms = Counter()
    for variable, coefficient in zip(definition.linear.vars, definition.linear.coeffs, strict=True):
        terms[variable] += coefficient
    require(
        definition.HasField("linear")
        and not definition.enforcement_literal
        and list(definition.linear.domain) == [0, 0]
        and terms == expected,
        "core ALU guard groups differ from the native shift count",
    )

    require(all(x.deadline <= end - 2 for x in core), "core issue at/past final tick")
    terminal = [x for x in core if x.deadline >= end - 3]
    stores = {x.start: x for x in issues if x.resource == "cumul_store"}
    require(all(x.guard is None and x.deadline < end for x in stores.values()), "terminal owner must be mandatory")
    owner_paths = store_paths(terminal, stores.values(), ordinary, guards, end)
    vectors = Counter()
    scalars = Counter()
    for issue in terminal:
        paths = owner_paths[issue.interval]
        require(len(paths) == 1 and issue.guard is not None, "terminal issue lacks one confirmed owner and a mode")
        ((owner, lag),) = paths.items()
        last = max(stores[owner].release, max(issue.release, end - 3) + lag)
        possible = min(stores[owner].deadline, end - 1)
        # Positive lag means the owner is at one of the two last ticks. The
        # looser issue test deliberately retains any doubtful boundary issue.
        dates = range(last, possible + 1)
        if issue.resource == "cumul_alu":
            require(issue.guard in shift_alu, "terminal ALU is not a native positive shift lane")
            scalars.update((owner, end - tick, issue.guard) for tick in dates)
        else:
            require(~issue.guard in shift_alu, "terminal VALU has no matching negative shift mode")
            vectors.update((owner, end - tick, ~issue.guard) for tick in dates)
    require(
        set(vectors) == set(scalars) and all(n == 1 and scalars[key] == scalar_lanes for key, n in vectors.items()),
        "terminal scalar/vector owners, dates or lane multiplicities differ",
    )
    calendar = Counter((s, d) for s, d, _ in vectors)
    require(
        set(calendar.values()) == {1, 3}
        and all(calendar[s, d] == {1: 3, 2: 1}[d] for s, d in calendar)
        and all(calendar[s, 1] and calendar[s, 2] for s, _ in calendar)
        and len({bit for _, d, bit in vectors if d == 1}) == sum(d == 1 for _, d, _ in vectors)
        and all((s, 1, bit) in vectors for s, d, bit in vectors if d == 2),
        "unexpected terminal store calendar",
    )
    return sorted(vectors), fixed, Counter(x.resource for x in terminal)


def date_event(model, owner, goal, distance, hint):
    event = new_var(model, f"terminal_store_{owner}_distance_{distance}", 0, 1, hint[goal] - hint[owner] == distance)
    terms = [(goal, 1), (owner, -1)]
    linear(model, "terminal_store_date", terms, distance, distance, event)
    complement = model.constraints.add(name="other_store_date", enforcement_literal=[~event]).linear
    complement.vars.extend(variable for variable, _ in terms)
    complement.coeffs.extend(coefficient for _, coefficient in terms)
    complement.domain.extend([MIN, distance - 1, distance + 1, MAX])
    return event


def conjunction(model, name, event, shift, value):
    joined = new_var(model, name, 0, 1, value)
    for clause in ([~joined, event], [~joined, shift], [joined, ~event, ~shift]):
        model.constraints.add().bool_or.literals.extend(clause)
    return joined


def channel(source, model, goal, choices):
    hint = hint_values(source)
    owners = sorted({(s, d) for s, d, _ in choices})
    events = {(s, d): date_event(model, s, goal, d, hint) for s, d in owners}
    active = {
        (s, d, bit): conjunction(
            model,
            f"terminal_shift_{s}_{d}_{bit}",
            events[s, d],
            bit,
            hint[goal] - hint[s] == d and hint[bit] == 1,
        )
        for s, d, bit in choices
    }
    # Use a loose bound in both root arms so any reported narrowing comes
    # from the consequences, not from declaring a stronger diagnostic domain.
    count = new_var(
        model,
        "exact_terminal_shifts",
        0,
        len(active),
        sum(hint[goal] - hint[s] == d and hint[bit] == 1 for s, d, bit in choices),
    )
    linear(model, "count_exact_terminal_shifts", [(count, 1), *((v, -1) for v in active.values())], 0, 0)
    return count, events


def build(raw):
    proof = json.loads((HERE / "global-service-certificate.json").read_bytes())
    require(sha256(raw).hexdigest() == proof["source_sha256"], "expected checked native source")
    source = cp_model_pb2.CpModelProto.FromString(raw)
    goal, shifts, option_bits, drain, vector = geometry(raw)
    require(not drain["conditional_exclusions"], "this audit requires complete source paths to drain owners")
    choices, fixed, sizes = audit(source, goal, shifts)
    require(
        len(choices) == 128 and len({s for s, _, _ in choices}) == 32 and sizes == {"cumul_alu": 768, "cumul_valu": 96},
        "unexpected archived terminal geometry",
    )
    left = cp_model_pb2.CpModelProto.FromString(raw)
    options = sorted(option_bits)
    weighted = CAPACITY["cumul_alu"] + WEIGHT["cumul_valu"] * CAPACITY["cumul_valu"]
    linear(
        left,
        "relative_global_arithmetic_service",
        [(goal, weighted), *((bit, -8) for bit in options)],
        proof["arithmetic_rhs"],
        MAX,
    )
    linear(
        left,
        "relative_global_vector_service",
        [(goal, CAPACITY["cumul_valu"]), (shifts, 1), *((bit, -1) for bit in options)],
        proof["vector_rhs"],
        MAX,
    )
    require(
        sha256(left.SerializeToString(deterministic=True)).hexdigest() == proof["candidate_sha256"],
        "could not reconstruct original two-row candidate",
    )
    count, events = channel(source, left, goal, choices)
    # Keep the owner-date capacity exact. Every shifted eligible vector
    # opportunity is subtracted, regardless of actual vector issue clocks.
    vcap = CAPACITY["cumul_valu"]
    rhs = vector + 7 * vcap - proof["vector_prefix"]["bound"]
    linear(
        left,
        "vector_service_with_terminal_shifts",
        [
            (goal, vcap),
            (shifts, 1),
            (count, -1),
            *((bit, -1) for bit in options),
            *((event, 3 if d == 1 else 1) for (_, d), event in events.items()),
        ],
        rhs,
        MAX,
    )
    right = cp_model_pb2.CpModelProto()
    right.CopyFrom(left)
    # Each ALU group has exactly eight opportunities and contributes nothing
    # when the owner is elsewhere or the grouped mode is vector.
    acap = CAPACITY["cumul_alu"]
    lanes = WEIGHT["cumul_valu"]
    linear(
        right,
        "alu_service_with_terminal_shifts",
        [(goal, acap), (count, lanes), (shifts, -lanes)],
        fixed + 3 * acap,
        MAX,
    )
    return source, left, right, goal, count, options, choices


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("--probe", action="store_true")
    p.add_argument("--budget", type=float, default=4)
    args = p.parse_args()
    raw = read_model(args.source)
    source, left, right, goal, count, options, choices = build(raw)
    hint = hint_values(source)
    selected = [(s, d, bit) for s, d, bit in choices if hint[goal] - hint[s] == d]
    extended = hint_values(right)
    require(not replay(right, extended)["violations"], "augmented incumbent failed native replay")
    # Replay the separate 883 donor by its two-entry delta from the source
    # hint. The changed middle operation is disjoint from every terminal mode.
    middle_shift = unique_variable(source, "shift_878")
    shifts = unique_variable(source, "total_shifted_ops")
    require(extended[middle_shift] == 0 and all(bit != middle_shift for _, _, bit in choices), "unexpected donor mode")
    extended[middle_shift] = 1
    extended[shifts] += 1
    require(not replay(right, extended)["violations"], "883 donor failed native replay")
    print(
        json.dumps(
            dict(
                source_sha256=sha256(raw).hexdigest(),
                models_sha256=[
                    sha256(model.SerializeToString(deterministic=True)).hexdigest() for model in (left, right)
                ],
                opportunities_by_distance=dict(Counter(d for _, d, _ in choices)),
                owners=len({s for s, _, _ in choices}),
                hint_makespan=hint[goal],
                hint_terminal_opportunities=len(selected),
                hint_terminal_shifts=sum(hint[bit] for _, _, bit in selected),
                donor_shifts=extended[shifts],
                donor_terminal_shifts=extended[count],
            )
        ),
        flush=True,
    )
    if args.probe:
        from cpsat_lab import compare_models

        for model in (left, right):
            linear(model, "calibration_k5", [(bit, 1) for bit in options], 5, 5)
        # Use the incumbent owner's actual relative dates, but leave the
        # original instruction choices for those owners free in both arms.
        dates = {source.variables[s].name: 882 - d for s, d, _ in selected}
        bits = sorted({source.variables[b].name for _, _, b in selected})
        project = "|".join(re.escape(name) for name in ["exact_terminal_shifts", *bits])
        result = compare_models(
            left,
            right,
            stage="root",
            deterministic_budget=args.budget,
            fix={"makespan": 882, "total_shifted_ops": 915, **dates},
            project=f"^(?:{project})$",
            retain_domains=True,
        )
        print(json.dumps(result.report | {"domains": result.domains}), flush=True)


if __name__ == "__main__":
    main()
