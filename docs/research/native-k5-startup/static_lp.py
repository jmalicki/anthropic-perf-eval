"""Rebuild and replay free-choice K5 startup LP bounds without the target floor."""

import argparse
import gzip
import hashlib
import importlib.util
import json
from fractions import Fraction
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "packages/cpsat_lab"), str(ROOT / "docs/research/native-proof-strength"), str(ROOT)]
from ortools.sat import cp_model_pb2
from cpsat_lab import build_boolean_lp, check_boolean_lp_bound, check_boolean_lp_point
from cpsat_lab._model import load_model, snapshot
from startup_static_lp import channels, strengthen
from startup_shared_clock_lp import shared_clock_rows

spec = importlib.util.spec_from_file_location("k5_static_study", Path(__file__).with_name("study.py"))
study = importlib.util.module_from_spec(spec)
spec.loader.exec_module(study)


def build(width):
    model, source, symbols, by, v4, *_ = study.build(width, False)
    proto, bounds, _, _, tasks = source
    core = sum(x for tick in range(4) for x in by[tick])
    issue = sum(x for tick in range(width) for x in by[tick])
    for task, tick in symbols["issues"]:
        engine, _, guard = tasks[task]
        if tick < 4 and engine == "cumul_valu" and guard is not None:
            name = proto.variables[max(guard, ~guard)].name
            study.require(not name.startswith(("select_choice_", "cse_sub_active_")), "unexpected early optional")
    count = len(model.proto.constraints)
    model.add(core >= 131)
    model.add(core <= 134)
    model.add(sum(v4) >= 12)
    model.add(sum(v4) <= 14)
    model.add(issue >= 60 * width - 109)
    model.maximize(issue)
    serialized = cp_model_pb2.CpModelProto.FromString(snapshot(model))
    for i in range(5):
        study.require(
            serialized.constraints[count - 5 + i].SerializeToString(deterministic=True)
            == serialized.constraints[count + i].SerializeToString(deterministic=True),
            "target-related rows changed",
        )
    del serialized.constraints[count - 5 :]
    model = load_model(serialized)
    symbols.update(tasks=tasks, clock_bounds=bounds, clock_count=len(proto.variables))
    grouped = channels(model, symbols, width=width)
    added = strengthen(model, grouped, "joint")
    raw = study.read_model(ROOT / "docs/research/native-proof-strength/native-control.pb.gz")
    study.require(hashlib.sha256(raw).hexdigest() == study.SHA, "shared-clock source mismatch")
    original = cp_model_pb2.CpModelProto.FromString(raw)
    audit, _ = shared_clock_rows(original, model, symbols, grouped)
    return model, added, audit


def replay(width, receipt):
    study.require(type(width) is int and width in (6, 7), "expected width 6 or 7")
    model, added, audit = build(width)
    lp = build_boolean_lp(model)
    study.require(receipt["source_sha256"] == study.SHA and receipt["width"] == width, "source mismatch")
    study.require(receipt["target_not_assumed"] and receipt["original_target"] == 60 * width - 109, "target mismatch")
    study.require(receipt["local_rows"] == added and receipt["shared_clock_families"] == len(audit), "row mismatch")
    study.require(receipt["shared_clock_rows"] == sum(len(x["dates"]) for x in audit), "shared row mismatch")
    result = receipt["lp"]
    study.require(result["source_sha256"] == lp.source_sha256, "LP model digest mismatch")
    bound = check_boolean_lp_bound(lp, result["bound_multipliers"])
    study.require(bound == Fraction(result["exact_directional_bound"]), "upper bound mismatch")
    point = None
    if result["point"] is not None:
        point = check_boolean_lp_point(lp, result["point"])
        study.require(point == Fraction(result["exact_point_objective"]), "point mismatch")
    if width == 6:
        witness = json.loads(gzip.decompress((Path(__file__).with_name("w6-witness.json.gz")).read_bytes()))
        study.require(witness["source_sha256"] == study.SHA, "witness source mismatch")
        value = check_boolean_lp_point(lp, bytes.fromhex(witness["assignment_hex"]))
        study.require(value == 251 and point == bound == 254, "W6 calibration mismatch")
    return {
        "width": width,
        "source_sha256": lp.source_sha256,
        "point": str(point) if point is not None else None,
        "upper_bound": str(bound),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("receipt", type=Path)
    args = parser.parse_args()
    receipt = json.loads(gzip.decompress(args.receipt.read_bytes()))
    print(json.dumps(replay(receipt["width"], receipt), sort_keys=True))


if __name__ == "__main__":
    main()
