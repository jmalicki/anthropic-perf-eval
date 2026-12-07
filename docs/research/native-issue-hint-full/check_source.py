"""Check physical-model equivalence after eliminating the new shift-count variable."""

import argparse
from collections import Counter
import gzip
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2


ARCHIVE_SHA = "befbf7937d193dfe39320970f157440fdcd6308e884c62c48e2da91e6a7574e0"
CURRENT_SHA = "ef502c987c432457e1b2f676d18f2b86905951070e0beb2ecee50f79cc794835"


def read(path, expected_sha):
    raw = path.read_bytes()
    if raw.startswith(b"\x1f\x8b"):
        raw = gzip.decompress(raw)
    model_sha = sha256(raw).hexdigest()
    if model_sha != expected_sha:
        raise ValueError(f"{path}: expected model SHA-256 {expected_sha}, got {model_sha}")
    return cp_model_pb2.CpModelProto.FromString(raw)


def terms(row, rename, extra, extra_terms):
    assert row.HasField("linear")
    normalized = Counter()
    for v, coeff in zip(row.linear.vars, row.linear.coeffs, strict=True):
        if v == extra:
            for term, weight in extra_terms.items():
                normalized[rename(term)] += coeff * weight
        else:
            normalized[rename(v)] += coeff
    return (
        row.name,
        tuple(row.enforcement_literal),
        tuple(row.linear.domain),
        tuple(sorted((i, k) for i, k in normalized.items() if k)),
    )


def check(archive, current):
    old = read(archive, ARCHIVE_SHA)
    new = read(current, CURRENT_SHA)
    (extra,) = [i for i, v in enumerate(new.variables) if v.name == "total_shifted_ops"]
    assert list(new.variables[:extra]) + list(new.variables[extra + 1 :]) == list(old.variables)
    rename = lambda i: i - (i > extra)
    assert all(
        getattr(old, k) == getattr(new, k) for k in ("name", "objective", "search_strategy", "assumptions", "symmetry")
    )
    old_hint = dict(zip(old.solution_hint.vars, old.solution_hint.values, strict=True))
    new_hint = dict(zip(new.solution_hint.vars, new.solution_hint.values, strict=True))
    assert {rename(i): v for i, v in new_hint.items() if i != extra} == old_hint
    base_hints = dict(zip(old.solution_hint.vars, old.solution_hint.values, strict=True))

    original_rows = Counter(row.SerializeToString() for row in old.constraints)
    new_rows = Counter(row.SerializeToString() for row in new.constraints)
    old_only = list((original_rows - new_rows).elements())
    new_only = list((new_rows - original_rows).elements())
    added = [cp_model_pb2.ConstraintProto.FromString(row) for row in new_only]
    (definition,) = [r for r in added if r.name == "total_shifted_ops_definition"]
    assert not definition.enforcement_literal and list(definition.linear.domain) == [0, 0]
    coefficients = dict(zip(definition.linear.vars, definition.linear.coeffs, strict=True))
    assert len(coefficients) == len(definition.linear.vars)
    aggregate_coeff = coefficients.pop(extra)
    assert abs(aggregate_coeff) == 1
    weights = {i: -c * aggregate_coeff for i, c in coefficients.items()}
    assert set(weights) == {
        i for i, var in enumerate(new.variables) if var.name.startswith("shift_") and var.domain == [0, 1]
    }
    assert len(weights) == 3816
    assert all(
        c == 1 and new.variables[i].name.startswith("shift_") and list(new.variables[i].domain) == [0, 1]
        for i, c in weights.items()
    )
    assert list(new.variables[extra].domain) == [0, len(weights)]
    assert new_hint[extra] == sum(new_hint[i] for i in weights) == 904
    baseline = Counter(terms(cp_model_pb2.ConstraintProto.FromString(r), lambda i: i, None, {}) for r in old_only)
    actual = Counter(terms(r, rename, extra, weights) for r in added if r is not definition)
    assert actual == baseline, (list((actual - baseline).keys())[:1], list((baseline - actual).keys())[:1])
    (definition_index,) = [i for i, row in enumerate(new.constraints) if row == definition]
    for model in (old, new):
        for row in model.constraints:
            for kind in ("cumulative", "no_overlap"):
                if row.HasField(kind):
                    assert all(i < definition_index for i in getattr(row, kind).intervals)
    for i, original in enumerate(old.constraints):
        updated = new.constraints[i + (i >= definition_index)]
        if original != updated:
            assert terms(original, lambda k: k, None, {}) == terms(updated, rename, extra, weights)
    (goal,) = old.objective.vars
    assert base_hints[goal] == 883
    groups = [row for row in old.constraints if row.name.startswith("alt_one_")]
    assert len(groups) == 124 and all(row.HasField("exactly_one") for row in groups)
    return {
        "archive_sha256": ARCHIVE_SHA,
        "current_sha256": CURRENT_SHA,
        "same_projected_feasible_set": True,
        "archive_objective_unchanged": True,
        "initial_hint_on_all_original_variables_equal": True,
        "ordinary_hint_makespan": old_hint[goal],
        "independent_source_floor": 882,
        "alternative_groups": len(groups),
        "extra_variable": {"index": extra, "name": new.variables[extra].name, "hint_value": new_hint[extra]},
        "substituted_shift_guards": len(weights),
        "definition_row_index": definition_index,
        "interval_row_indices_preserved": True,
        "capacity_rows": dict(Counter(r.name for r in added if r is not definition)),
        "archive_size": [len(old.variables), len(old.constraints)],
        "current_size": [len(new.variables), len(new.constraints)],
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("archive", type=Path)
    ap.add_argument("current", type=Path)
    args = ap.parse_args()
    print(json.dumps(check(args.archive, args.current), indent=2))


if __name__ == "__main__":
    main()
