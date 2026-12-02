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
COVERAGE_CALIBRATION = CALIBRATION.with_name("stage1-packet-coverage-calibration.json")
MODES = ("off", "scalar", "window", "window-flow")
PROFILE_OPTIONS = ("raw_root_groups", "shallow_packet_groups", "pack_xor_prefix", "affine_packet_limit")
VARIED_OPTIONS = frozenset(
    (
        "packet_levels",
        "packet_third_level_groups",
        "packet_grandchild_bank_limit",
        "deep_pointer_mode",
        "deep_pointer_prefix",
        "pure_cse_classes",
        "pure_cse_signature",
        "transform",
    )
)


def point(trial):
    return (
        trial.third_level_groups,
        trial.bank_limit,
        MODES.index(trial.pointer_mode),
        -1 if trial.pointer_start is None else trial.pointer_start,
        trial.pointer_limit,
    )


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
    return (
        [(k, *v) for k, v in controls.items()],
        [(*k, *v) for k, v in banks.items()],
        [(*k, *v) for k, v in pointers.items()],
    )


def propose(tables, seen, require_both=False, profile_count=0):
    """Solve the shared shape, bank cap and pointer policy under matched single-axis costs."""
    from ortools.sat.python import cp_model

    model = cp_model.CpModel()
    shape = model.NewIntVar(0, 32, "third_level_groups")
    bank = model.NewIntVar(0, 64, "bank_cap")
    mode = model.NewIntVar(0, len(MODES) - 1, "pointer_mode")
    start = model.NewIntVar(-1, 15, "pointer_start")
    quota = model.NewIntVar(0, 32, "pointer_quota")
    profile = [model.NewIntVar(0, profile_count - 1, "coverage_profile")] if profile_count else []
    knobs = [*profile, shape, bank, mode, start, quota]
    scores = []
    for axes, rows, name in zip(
        ([shape], [shape, bank], [shape, mode, start, quota]), tables, ("control", "bank", "pointer")
    ):
        cycles = model.NewIntVar(0, max(row[-2] for row in rows), f"{name}_cycles")
        peak = model.NewIntVar(0, max(row[-1] for row in rows), f"{name}_peak")
        model.AddAllowedAssignments([*profile, *axes, cycles, peak], rows)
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
    return dict(
        point=tuple(solver.Value(var) for var in knobs),
        predicted_cycles=solver.Value(cycles),
        predicted_peak=solver.Value(peak),
        solver_status=solver.StatusName(status),
    )


def seed_point(options):
    groups = options.get("packet_groups", 0)
    shape = options.get("packet_third_level_groups") if options.get("packet_levels") == 3 else 0
    shape = groups if shape is None else shape
    bank = options.get("packet_grandchild_bank_limit") if BANK in (options.get("transform") or ()) else 0
    mode = options.get("deep_pointer_mode") or "off"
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
    return (
        rows == expand_plan(anchor, 16, 32, 10)
        and transforms == fixed["transform"]
        and not any(options.get("packet_address_reuse_prefix") or ())
        and not options.get("packet_address_flow_bias")
        and all(options.get(key) == value for key, value in fixed.items() if key not in VARIED_OPTIONS)
    )


def coverage_tables(rows, options):
    """Load only coverage profiles matched to the fixed access and scheduler configuration."""
    archive = COVERAGE_CALIBRATION.read_bytes()
    profiles = json.loads(archive)
    anchor = json.loads(CALIBRATION.with_name("stage1-packet-935-plan.json").read_text())["build_options"]
    fixed_options = {key: anchor[key] for key in PROFILE_OPTIONS}
    if not calibration_matches(rows, options | fixed_options):
        return None
    controls, banks, pointers = [], [], []
    for index, profile in enumerate(profiles):
        tables = calibration_tables(profile["trials"], options["packet_groups"])
        for output, table in zip((controls, banks, pointers), tables):
            output.extend((index, *row) for row in table)
    return archive, profiles, (controls, banks, pointers)


def measured_rank(measurement, seed):
    """Keep the seed on equal cycles, then favor less scratch among improvements."""
    return measurement["cycles"], measurement is not seed, measurement["peak"]


def search(rows, options, budget):
    """Return the best simulator-checked options and the bounded proposal trace."""
    coverage = coverage_tables(rows, options)
    if coverage is None:
        calibration = CALIBRATION.read_bytes()
        profiles = []
        tables = calibration_tables(json.loads(calibration), options["packet_groups"])
    else:
        calibration, profiles, tables = coverage
    if not all(tables):
        raise ValueError("bank/pointer calibration must include matched controls and both choice tables")
    initial_point = seed_point(options)
    if initial_point is not None and profiles:
        profile_id = next(
            (
                i
                for i, profile in enumerate(profiles)
                if all(options.get(k) == v for k, v in profile["options"].items())
            ),
            None,
        )
        initial_point = (profile_id, *initial_point)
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
                result = pool.apply(propose, (tables, seen, require_both, len(profiles)))
                if result is None and require_both:
                    require_both = False
                    result = pool.apply(propose, (tables, seen, require_both, len(profiles)))
                if result is None:
                    break
                seen.append(result["point"])
                point = result["point"]
                base = options
                if profiles:
                    profile_id, *point = point
                    profile = profiles[profile_id]
                    result["coverage"] = profile["options"]
                    if any(options.get(k) != v for k, v in profile["options"].items()):
                        base = options | profile["options"] | {"pure_cse_classes": None, "pure_cse_signature": None}
                        if "packet_address_reuse_prefix" in base:
                            base["packet_address_reuse_prefix"] = None
                            if "packet_address_flow_bias" in base:
                                base["packet_address_flow_bias"] = False
                shape, bank, mode, start, quota = point
                trial = Trial(shape, bank, MODES[mode], quota, None if start == -1 else start, bool(mode))
                opts = trial_options(base, trial)
                if opts.get("address_forms"):
                    opts["address_forms"] = None  # Re-discover on this proposed graph.
                actual = score(tmp, opts)
                applied = actual.get("applied", {})
                if "cycles" in actual and (
                    (bank > 0 and not applied.get(BANK)) or (mode > 0 and not actual.get("pointer_selected"))
                ):
                    actual["refused"] = "a selected representation found no legal sites"
                history.append(
                    dict(
                        result,
                        selection=asdict(trial),
                        requested_joint=require_both,
                        plan=plan_document(rows, 10, build_options=opts),
                        measured=actual,
                    )
                )
                if (
                    "cycles" in actual
                    and "refused" not in actual
                    and measured_rank(actual, seed) < measured_rank(best, seed)
                ):
                    best, winner = actual, opts
    return winner, {
        "seed_cycles": seed["cycles"],
        "best_cycles": best["cycles"],
        "calibration": (COVERAGE_CALIBRATION if profiles else CALIBRATION).name,
        "calibration_sha256": hashlib.sha256(calibration).hexdigest(),
        "calibration_matches": bool(profiles) or calibration_matches(rows, options),
        "proposals": history,
    }
