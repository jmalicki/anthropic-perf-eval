"""Spend the remaining calendar-study budget on the original open model and certified floor."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from endpoint import read_model, require
from h882_calendar import MAX, SOURCE_SHA, TARGET, TOTAL, replay_model, solve
from scripts.research.cpsat_schedule_crossover import hint_values, makespan_objective, verify_assignment

FLOOR_SHA = "2534e5916335e398bb9a5c4cd462ba976095d0d0e6fe132d2787b21d453b85d8"


def fallback(raw, floor, calendar, output):
    require(sha256(raw).hexdigest() == SOURCE_SHA == calendar["source_sha256"], "expanded source changed")
    require(sha256(floor).hexdigest() == FLOOR_SHA, "expected certified floor export")
    require(calendar["horizon"] == TARGET and calendar["budget"] == TOTAL, "calendar study settings changed")
    require(calendar["source_replayed_witness"] is None, "original hint fallback requires failed preparation")
    require(calendar["parameters"] == {"num_workers": 1, "random_seed": 0, "linearization_level": 2}, "settings differ")
    remaining = TOTAL - calendar["total_consumed"]
    require(remaining > 0, "no remaining solver budget")
    source = cp_model_pb2.CpModelProto.FromString(raw)
    model = cp_model_pb2.CpModelProto.FromString(floor)
    goal = makespan_objective(source)
    row = model.constraints[-1]
    require(
        row.HasField("linear")
        and not row.enforcement_literal
        and list(row.linear.vars) == [goal]
        and list(row.linear.coeffs) == [1]
        and list(row.linear.domain) == [TARGET, MAX],
        "unexpected floor row",
    )
    check = cp_model_pb2.CpModelProto()
    check.CopyFrom(model)
    del check.constraints[-1]
    require(check == source, "floor export differs beyond the single proved constraint")
    verifier = replay_model(source)
    hint = hint_values(source)
    verify_assignment(verifier, hint)
    require(hint[goal] == 883, "ordinary feasible hint changed")

    report, values = solve(model, remaining)
    witness = None
    if values:
        verify_assignment(verifier, values)
        require(values[goal] == report["incumbent"] and values[goal] >= TARGET, "invalid fallback incumbent")
        if values[goal] == TARGET:
            payload = json.dumps(values).encode()
            (output / "model.pb").write_bytes(raw)
            (output / "solution.json").write_bytes(payload)
            witness = {"makespan": TARGET, "sha256": sha256(payload).hexdigest()}
    return {
        "source_sha256": SOURCE_SHA,
        "floor_sha256": FLOOR_SHA,
        "static_floor": TARGET,
        "ordinary_hint_makespan": hint[goal],
        "projection_and_completion_dtime": calendar["total_consumed"],
        "fallback": report,
        "fallback_witness_replayed": bool(values),
        "source_replayed_target_witness": witness,
        "total_staged_dtime": calendar["total_consumed"] + report["consumed"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("floor", type=Path)
    parser.add_argument("calendar_receipt", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.mkdir()
    result = fallback(
        read_model(args.source), read_model(args.floor), json.loads(args.calendar_receipt.read_bytes()), args.output
    )
    (args.output / "receipt.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
