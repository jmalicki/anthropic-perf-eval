"""Expose vector issue demand separately from the weighted native startup service."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from endpoint import WEIGHT, read_model, require, resource_issues, tighten
from optimizer import MAX, linear, new_var
from startup_compare import check_guard, unique_variable

HERE = Path(__file__).parent


def vector_cut(model, prefix, shifts, credit, charges, floor, guard):
    linear(
        model,
        "vector_startup_shift_and_store_credit",
        [(prefix, 8), (shifts, 8), (credit, 1), *((g, -8) for g in sorted(charges))],
        8 * floor,
        MAX,
        guard,
    )


def build(raw, wire):
    receipt = json.loads((HERE / "prefix-service-receipt.json").read_text())
    proof = receipt["construction"]
    require(sha256(raw).hexdigest() == proof["source_sha256"], "expected original source")
    require(
        sha256(wire).hexdigest() == receipt["unrestricted"]["candidate"]["sha256"], "expected width-14 service model"
    )
    source = cp_model_pb2.CpModelProto.FromString(raw)
    model = cp_model_pb2.CpModelProto.FromString(wire)
    horizon, width = proof["horizon"], proof["width"]
    require((horizon, width) == (882, 14), "expected checked horizon and width")
    _, _, bound, _, _, conditional = tighten(source)
    issues = resource_issues(source, bound, conditional)
    weights = Counter()
    for issue in issues:
        if issue.guard is not None and issue.resource in WEIGHT:
            weights[issue.guard] += WEIGHT[issue.resource]
    vectors = [x for x in issues if x.resource == "cumul_valu"]
    core = [x for x in vectors if x.guard is None or weights[x.guard] == weights[~x.guard]]

    # Every optional core VALU interval here has literal ~shift; repeated literals and
    # missing or unrelated shifts would falsify the exact source equality below.
    shifts = unique_variable(source, "total_shifted_ops")
    totals = [r for r in source.constraints if r.name == "total_shifted_ops_definition"]
    require(
        len(totals) == 1 and totals[0].HasField("linear") and not totals[0].enforcement_literal,
        "expected unconditional total shift equality",
    )
    equality = totals[0].linear
    require(
        list(equality.domain) == [0, 0] and all(x.guard is None or x.guard < 0 for x in core),
        "unsupported core VALU representation",
    )
    expected = Counter(~x.guard for x in core if x.guard is not None)
    expected[shifts] -= 1
    observed = Counter()
    for v, a in zip(equality.vars, equality.coeffs, strict=True):
        observed[v] += a
    require(observed == expected, "shift count differs from core VALU count")

    guard = unique_variable(model, "makespan_le_882")
    credit = unique_variable(model, "arithmetic_drain_credit_882")
    weighted_prefix = unique_variable(model, "prefix_core_work_14")
    check_guard(model, guard, unique_variable(source, "makespan"))
    last = model.constraints[-1]
    require(
        last.name == "prefix_and_drain_cover_middle" and list(last.enforcement_literal) == [guard],
        "expected checked middle-window charges",
    )
    charges = set()
    for v, a in zip(last.linear.vars, last.linear.coeffs, strict=True):
        if v in (weighted_prefix, credit):
            require(a == 1, "invalid endpoint coefficient")
        else:
            require(v not in charges and a == -8, "expected one positive optional vector event")
            charges.add(v)
    optional_vecs = Counter(x.guard for x in vectors if x.guard is not None and weights[x.guard] != weights[~x.guard])
    require(all(optional_vecs[g] == 1 and weights[g] == 8 for g in charges), "charge must be a separate VALU issue")

    # These names and definitions are bound to the exact verified width-14 artifact digest.
    names = {v.name: i for i, v in enumerate(model.variables) if v.name.startswith(("prefix_clock_", "prefix_issue_"))}
    events = Counter()
    for x in core:
        if x.release < width:
            name = (
                f"prefix_clock_{x.start}_lt_{width}"
                if x.guard is None
                else f"prefix_issue_{x.start}_guard_{x.guard}_lt_{width}"
            )
            events[names[name]] += 1
    hint = dict(zip(model.solution_hint.vars, model.solution_hint.values, strict=True))
    hint_vectors = sum(hint[v] * n for v, n in events.items())
    prefix = new_var(model, "prefix_core_valu_14", 0, sum(events.values()), hint_vectors)
    linear(model, "count_core_startup_valu", [(prefix, 1), *((v, -n) for v, n in sorted(events.items()))], 0, 0)
    vector_capacity = 6
    resource = [r for r in source.constraints if r.name == "cumul_valu"]
    require(
        len(resource) == 1 and not resource[0].enforcement_literal and resource[0].HasField("cumulative"),
        "expected source VALU capacity",
    )
    cap = resource[0].cumulative.capacity
    require(
        not cap.vars and not cap.coeffs and cap.offset == vector_capacity and WEIGHT["cumul_valu"] == 8,
        "expected six vector issues of eight lanes",
    )
    middle = vector_capacity * (horizon - 3 - width)
    floor = len(core) - middle
    vector_cut(model, prefix, shifts, credit, charges, floor, guard)
    return model, dict(
        source_sha256=proof["source_sha256"],
        baseline_sha256=sha256(wire).hexdigest(),
        model_sha256=sha256(model.SerializeToString(deterministic=True)).hexdigest(),
        core_vector_issues_before_shifts=len(core),
        middle_slots=middle,
        credit_upper=proof["drain_credit_upper"],
        vector_floor_before_credit=floor,
        existing_vector_prefix_terms=len(events),
        charged_middle_vectors=len(charges),
        hint_startup_vectors=hint_vectors,
        hint_shifts=hint[shifts],
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("service_model", type=Path)
    p.add_argument("--diagnose", action="store_true")
    p.add_argument("--budget", type=float, default=2)
    args = p.parse_args()
    model, summary = build(read_model(args.source), args.service_model.read_bytes())
    print(json.dumps(summary), flush=True)
    if args.diagnose:
        from cpsat_lab import compare_models

        ref = cp_model_pb2.CpModelProto()
        ref.CopyFrom(model)
        del ref.constraints[-1]
        report = compare_models(
            ref,
            model,
            upper={"makespan": 882, "prefix_core_valu_14": 72},
            stage="root",
            project="^total_shifted_ops$",
            deterministic_budget=args.budget,
        )
        print(json.dumps(report.report), flush=True)


if __name__ == "__main__":
    main()
