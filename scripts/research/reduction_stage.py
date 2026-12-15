"""Prepare and replay a K1 experiment on a valid native makespan export.

Run in a standalone Python process. No solver is invoked. A target is an explicit
condition on the base, dates, windows and joint arms. A proved
contradiction additionally produces an uncapped model with a certified floor.
Check the input hint independently as a witness for the original export.
"""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from scripts.research.cpsat_incumbent_neighborhood import hint_values
from scripts.research.cpsat_schedule_crossover import makespan_objective, verify_assignment
from scripts.research.reduction_joint import combine, joint
from scripts.research.reduction_metrics import measure
from scripts.research.reduction_windows import census, derive
from scripts.research.temporal_domain_closure import close_temporal_domains


def _append(model, rows, label):
    for n, (terms, upper) in enumerate(rows):
        if sum(map(abs, terms.values())) >= 1 << 62 or not -(1 << 62) < upper < 1 << 62:
            raise ValueError("unsafe integer activity")
        row = model.constraints.add(name=f"k1_{label}_{n}").linear
        for i, coefficient in sorted(terms.items()):
            row.vars.append(i)
            row.coeffs.append(coefficient)
        row.domain.extend([-(1 << 63), upper])


def _effects(rows):
    """Direct unit implications at the Boolean box, before solver propagation."""
    forced = {}
    for terms, upper in rows:
        slack = upper - sum(min(0, c) for c in terms.values())
        if slack < 0:
            return {"contradiction": True}
        for v, c in terms.items():
            if abs(c) > slack:
                if forced.setdefault(v, int(c < 0)) != int(c < 0):
                    return {"contradiction": True}
    return {"contradiction": False, "fixed": sorted(forced.items())}


def prepare(raw, *, target=None, emit=None):
    """Reconstruct all arms from the same source, without trusting a recipe or a hint.

    The input is a valid native CpModelProto with a complete feasible hint
    (fixed variables may be omitted). Sparse domains stay sparse. The two
    models with added rows keep the closed domains used in the proof.
    """
    model = cp_model_pb2.CpModelProto.FromString(raw)
    clock = makespan_objective(model)
    witness = hint_values(model)
    verify_assignment(model, witness)
    incumbent = witness[clock]
    report = {
        "source_sha256": sha256(raw).hexdigest(),
        "target": target,
        "source_hint_makespan": incumbent,
        "source": measure(model),
        "raw_windows": census(model)[1],
        "arms": {},
    }

    def record(name, candidate):
        data = candidate.SerializeToString(deterministic=True)
        report["arms"][name] = sha256(data).hexdigest()
        if emit:
            emit(name, data)

    # Stage 1 uses the hint solely as a checked shortest-path potential.
    # Apply the cutoff to a private copy of the original hint-bearing model.
    closed = cp_model_pb2.CpModelProto()
    closed.CopyFrom(model)
    if target is not None:
        if type(target) is not int or not -(1 << 62) < target < 1 << 62:
            raise ValueError("expected an integer makespan cutoff")
        for arm in (model, closed):
            arm.ClearField("symmetry")
        model.constraints.add(name="decision_target").linear.CopyFrom(
            cp_model_pb2.LinearConstraintProto(vars=[clock], coeffs=[1], domain=[-(1 << 63), target])
        )
        if target < incumbent:
            model.ClearField("solution_hint")
    record("base", model)
    report["closure"] = close_temporal_domains(closed, makespan_limit=target)
    if target is not None:
        closed.constraints.add().CopyFrom(model.constraints[-1])
        if target < incumbent:
            closed.ClearField("solution_hint")
    if closed.solution_hint != model.solution_hint:
        raise ValueError("different hints across arms")
    del model
    report["closed"] = measure(closed)
    record("dates", closed)

    windows, report["census"] = census(closed)
    rows = []
    for window in windows:
        row = derive(closed, *window)
        if row is None:
            raise ValueError("discovered window failed source replay")
        rows.append(row)
    pairs = joint(rows, [index for index, _, _ in windows])
    aggregates = [combine(rows[i], p, rows[j], q) for i, p, j, q in pairs]
    report.update(
        windows=windows,
        pairs=pairs,
        terms=sum(len(terms) for terms, _ in rows + aggregates),
        effects=_effects(rows + aggregates),
    )
    _append(closed, rows, "window")
    record("windows", closed)
    _append(closed, aggregates, "joint")
    record("joint", closed)
    if target is None or target >= incumbent:
        verify_assignment(closed, witness)
    if report["effects"]["contradiction"]:
        if target is None or target >= incumbent:
            raise ValueError("contradiction inconsistent with the source witness")
        # Discharge the cutoff. No window or date from the conditional model
        # may be copied back to the source. Its original hint remains valid.
        del closed
        lifted = cp_model_pb2.CpModelProto.FromString(raw)
        floor = lifted.constraints.add(name="k1_certified_floor").linear
        floor.vars.append(clock)
        floor.coeffs.append(1)
        floor.domain.extend([target + 1, (1 << 63) - 1])
        report["certified_floor"] = target + 1
        record("lifted", lifted)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--target", type=int)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--check", action="store_true", help="rederive and compare the manifest and all models")
    args = parser.parse_args()
    if not args.check:
        args.out.mkdir(parents=True, exist_ok=False)

    def publish(filename, data):
        path = args.out / filename
        if args.check:
            if path.read_bytes() != data:
                raise ValueError(f"replay mismatch for {path}")
        else:
            with path.open("xb") as f:
                f.write(data)

    report = prepare(args.source.read_bytes(), target=args.target, emit=lambda name, data: publish(name + ".pb", data))
    publish("receipt.json", (json.dumps(report, indent=2, sort_keys=True) + "\n").encode())
    print(args.out, report["census"], "joint", len(report["pairs"]), "effects", report["effects"])


if __name__ == "__main__":
    main()
