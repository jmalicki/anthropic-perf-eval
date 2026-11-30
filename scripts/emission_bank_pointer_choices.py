"""Calibrated CP-SAT proposals for packed-packet banks and carried pointers."""

import hashlib
import json
import multiprocessing
import tempfile
from dataclasses import asdict
from pathlib import Path

from scripts.study_bank_pointer import BANK, Trial, measure, trial_options
from solver.emission_plan import expand_plan, plan_document

CALIBRATION = Path(__file__).resolve().parents[1] / "docs/studies/stage1-bank-pointer-trials.json"
MODES = ("off", "scalar", "window", "window-flow")
VARIED_OPTIONS = frozenset((
    "packet_levels", "packet_third_level_groups", "packet_grandchild_bank_limit",
    "deep_pointer_mode", "deep_pointer_prefix", "pure_cse_classes", "pure_cse_signature", "transform",
))


def point(trial):
    return (trial.third_level_groups, trial.bank_limit, MODES.index(trial.pointer_mode),
            -1 if trial.pointer_start is None else trial.pointer_start, trial.pointer_limit)


def calibration_tables(rows, packet_groups):
    """Read the shape controls and single-axis arms. Leave combinations out of the fit."""
    controls, banks, pointers = {}, {}, {}
    for row in rows:
        if "cycles" not in row or row["third_level_groups"] > packet_groups:
            continue
        trial = Trial(*(row[name] for name in Trial.__dataclass_fields__))
        shape, bank, mode, start, quota = point(trial)
        score = row["cycles"], row["peak"]
        if not bank and not mode and (shape or trial.unsigned_cse):
            controls[shape] = score
            banks[shape, 0] = score
            pointers[shape, 0, -1, 0] = score
        elif bank and not mode and row["applied"].get(BANK):
            banks[shape, bank] = score
        elif mode and not bank and row.get("pointer_selected"):
            pointers[shape, mode, start, quota] = score
    return [(k, *v) for k, v in controls.items()], [(*k, *v) for k, v in banks.items()], [
        (*k, *v) for k, v in pointers.items()
    ]


def propose(tables, seen, require_both=False):
    """Solve the shared shape, bank cap and pointer policy under matched single-axis costs."""
    from ortools.sat.python import cp_model

    model = cp_model.CpModel()
    shape = model.NewIntVar(0, 32, "third_level_groups")
    bank = model.NewIntVar(0, 64, "bank_cap")
    mode = model.NewIntVar(0, len(MODES) - 1, "pointer_mode")
    start = model.NewIntVar(-1, 15, "pointer_start")
    quota = model.NewIntVar(0, 32, "pointer_quota")
    knobs = [shape, bank, mode, start, quota]
    scores = []
    for axes, rows, name in zip(([shape], [shape, bank], [shape, mode, start, quota]),
                                tables, ("control", "bank", "pointer")):
        cycles = model.NewIntVar(0, max(row[-2] for row in rows), f"{name}_cycles")
        peak = model.NewIntVar(0, max(row[-1] for row in rows), f"{name}_peak")
        model.AddAllowedAssignments([*axes, cycles, peak], rows)
        scores.append((cycles, peak))
    if seen:
        model.AddForbiddenAssignments(knobs, seen)
    if require_both:
        model.Add(bank > 0)
        model.Add(mode > 0)
    control, bank_cost, pointer_cost = scores
    cycles = bank_cost[0] + pointer_cost[0] - control[0]
    peak = bank_cost[1] + pointer_cost[1] - control[1]
    # The secondary rank cannot displace a point with a better cycle estimate.
    model.Minimize(10_000 * cycles + 2 * peak + shape)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    status = solver.Solve(model)
    if status == cp_model.INFEASIBLE:
        return None
    if status != cp_model.OPTIMAL:
        raise RuntimeError(f"bank/pointer choice solver: {solver.StatusName(status)}")
    return dict(point=tuple(solver.Value(var) for var in knobs),
                predicted_cycles=solver.Value(cycles), predicted_peak=solver.Value(peak),
                solver_status=solver.StatusName(status))


def seed_point(options):
    groups = options.get("packet_groups", 0)
    shape = (options.get("packet_third_level_groups") if options.get("packet_levels") == 3 else 0)
    shape = groups if shape is None else shape
    bank = (options.get("packet_grandchild_bank_limit")
            if BANK in (options.get("transform") or ()) else 0)
    mode = (options.get("deep_pointer_mode") or "off")
    prefix = options.get("deep_pointer_prefix")
    if mode == "off":
        start, quota = -1, 0
    elif not prefix or len(set(prefix)) == 1:
        start, quota = -1, 32 if prefix is None else prefix[0]
    else:
        active = [(r, n) for r, n in enumerate(prefix) if n]
        if len(active) != 1:
            return None
        start, quota = active[0]
    return shape, bank, MODES.index(mode), start, quota


def calibration_matches(rows, options):
    anchor = json.loads(CALIBRATION.with_name("stage1-packet-935-plan.json").read_text())
    fixed = anchor["build_options"]
    transforms = [rule for rule in options.get("transform") or () if rule != BANK]
    return (rows == expand_plan(anchor, 16, 32, 10)
            and transforms == fixed["transform"]
            and all(options.get(key) == value for key, value in fixed.items() if key not in VARIED_OPTIONS))


def measured_rank(measurement, seed):
    """Keep the seed on equal cycles, then favor less scratch among improvements."""
    return measurement["cycles"], measurement is not seed, measurement["peak"]


def search(rows, options, budget):
    """Return the best simulator-checked options and the bounded proposal trace."""
    calibration = CALIBRATION.read_bytes()
    tables = calibration_tables(json.loads(calibration), options["packet_groups"])
    if not all(tables):
        raise ValueError("bank/pointer calibration must include matched controls and both choice tables")
    initial_point = seed_point(options)
    seen = [initial_point] if initial_point is not None and None not in initial_point else []
    history = []

    def score(tmp, opts):
        return measure(Path(tmp), plan_document(rows, 10, build_options=opts))

    with tempfile.TemporaryDirectory() as tmp:
        seed = score(tmp, options)
        if "cycles" not in seed:
            raise RuntimeError(f"bank/pointer seed did not validate: {seed}")
        best, winner = seed, options
        # Keep Python OR-Tools outside the native scheduler process.
        with multiprocessing.get_context("spawn").Pool(1) as pool:
            for i in range(budget):
                require_both = i % 2 == 1
                result = pool.apply(propose, (tables, seen, require_both))
                if result is None and require_both:
                    require_both = False
                    result = pool.apply(propose, (tables, seen, require_both))
                if result is None:
                    break
                shape, bank, mode, start, quota = result["point"]
                seen.append(result["point"])
                trial = Trial(shape, bank, MODES[mode], quota, None if start == -1 else start, bool(mode))
                opts = trial_options(options, trial)
                actual = score(tmp, opts)
                applied = actual.get("applied", {})
                if "cycles" in actual and ((bank > 0 and not applied.get(BANK))
                                           or (mode > 0 and not actual.get("pointer_selected"))):
                    actual["refused"] = "a selected representation found no legal sites"
                history.append(dict(result, selection=asdict(trial), requested_joint=require_both, plan=plan_document(
                    rows, 10, build_options=opts), measured=actual))
                if ("cycles" in actual and "refused" not in actual
                        and measured_rank(actual, seed) < measured_rank(best, seed)):
                    best, winner = actual, opts
    return winner, {"seed_cycles": seed["cycles"], "best_cycles": best["cycles"],
                    "calibration": CALIBRATION.name, "calibration_sha256": hashlib.sha256(calibration).hexdigest(),
                    "calibration_matches": calibration_matches(rows, options),
                    "proposals": history}
