#!/usr/bin/env python3
"""Ablate CP-SAT configuration and modelling switches over a benchmark set.

Runs every configuration on every instance with the same deterministic-time budget
(--cpsat-deterministic-time, not wall clock), validates every kernel, and writes a results
table as JSON and Markdown. Defaults to graded execution and frame-preserving memory.
Use --shared-args="--execution-contract per-yield" for a debug study. The primary metric is
simulator cycles. Solver bounds, greedy hints and incumbents are in scheduled ticks. See .cursor/skills/use-cpsat-ablation/SKILL.md.

    # The standard study: every switch alone, on the standard instances
    uv run python -m scripts.run_cpsat_ablation --out-dir build/cpsat_ablation

    # Own configurations ("name:generate_ssa_kernel.py options"; the first is the baseline)
    uv run python -m scripts.run_cpsat_ablation --instances 2x256,4x64 --budget 10 \\
        --config "baseline:" --config "makespan:--cpsat-objective makespan"

    # Rebuild the tables from finished runs without solving again
    uv run python -m scripts.run_cpsat_ablation --out-dir build/cpsat_ablation --report-only

An instance is ROUNDSxBATCH, optionally with its own budget: 16x256@60.

Finished cells are kept in the output directory and reused on the next invocation (same
instance, configuration options, input file contents, budget and scheduler_rs build), so a study can be extended
or resumed. Rebuilding scheduler_rs invalidates them: the key includes a hash of the installed
extension.
Configurations that switch interleaved search off with more than one worker are not
reproducible; they are run --nondeterministic-repeats times and the spread is reported.

For comparing arbitrary generate_ssa_kernel.py options on one instance with a wall-clock
limit, use scripts/run_ablation.py instead.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import math
import re
import shlex
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.ablation_proof import verified_bound  # noqa: E402
from scripts import cycle_metric, schedule_report  # noqa: E402
from scripts.audit_ablation_runs import launch_proof_dtime, parse_run, stop_reason  # noqa: E402
from scripts.run_ablation import _parse_validation, parse_arm  # noqa: E402

DEFAULT_INSTANCES = "2x256,3x256,4x64,4x256,6x64"
DEFAULT_BUDGET = 20.0
BENCHMARK_DEFAULTS = [
    "--execution-contract",
    "graded",
    "--memory-contract",
    "frame-preserving",
    "--cpsat-random-seed",
    "1",
]

# One switch per configuration, baseline first. "best" combinations belong on the command
# line (--config), since which switches combine well is what a study finds out.
STANDARD_CONFIGS = [
    ("baseline", ""),
    # 1. Search mode / workers
    ("workers-16", "--cpsat-workers 16"),
    ("no-interleave", "--no-cpsat-interleave"),
    ("no-interleave-w12", "--no-cpsat-interleave --cpsat-workers 12"),
    (
        "no-interleave-w12-lb",
        "--no-cpsat-interleave --cpsat-workers 12 --cpsat-extra-subsolvers objective_lb_search,objective_shaving",
    ),
    # 2. Objective
    ("makespan-only", "--cpsat-objective makespan"),
    # 3. Greedy ALAP cap and horizon
    ("alap-slack-5", "--cpsat-greedy-alap-slack 5"),
    ("alap-slack-50", "--cpsat-greedy-alap-slack 50"),
    ("alap-slack-none", "--cpsat-greedy-alap-slack none"),
    ("tight-horizon", "--no-cpsat-horizon-num-ops --no-cpsat-horizon-max-latency"),
    (
        "alap-slack-none-tight-horizon",
        "--cpsat-greedy-alap-slack none --no-cpsat-horizon-num-ops --no-cpsat-horizon-max-latency",
    ),
    # 4. Makespan interval
    ("makespan-interval", "--cpsat-makespan-interval"),
    ("push-toward-start", "--cpsat-push-tasks-toward-start"),
    # 5. Cumulative propagators
    ("propagators-all", "--cpsat-cumulative-propagators all --cpsat-ttef-max-intervals 1000000"),
    # 6. Redundant rows
    ("no-redundant-rows", "--disable-cpsat-constraints conditional_makespan,flow_cumulative"),
    # 7. LP and presolve levels, makespan rows (section 9 of docs/CPSAT_CONFIG_ABLATION.md)
    ("linearization-1", "--cpsat-linearization-level 1"),
    ("probing-0", "--cpsat-probing-level 0"),
    ("no-makespan-floor", "--debug-ablation disable-makespan-floor"),
    ("no-launch-bound", "--debug-ablation disable-launch-bound"),
    ("no-pooled-issue", "--debug-ablation disable-pooled-issue"),
    ("no-makespan-bounds", "--debug-ablation disable-makespan-bounds"),
    ("makespan-rows-static", "--cpsat-makespan-rows static"),
    ("makespan-rows-bucketed", "--cpsat-makespan-rows bucketed"),
    # 8. Lane model of shiftable ops
    ("lane-sorted", "--cpsat-lane-model sorted"),
    ("lane-pinned", "--cpsat-lane-model pinned"),
    ("lane-sorted-pinned", "--cpsat-lane-model sorted-pinned"),
]


# ----------------------------------------------------------------------------
# Instances and configurations
# ----------------------------------------------------------------------------


def parse_instance(text: str, default_budget: float) -> dict:
    """'4x64' or '16x256@60' -> {'rounds': 4, 'batch_size': 64, 'budget': 20.0, 'name': '4r_b64'}."""
    match = re.fullmatch(r"(\d+)x(\d+)(?:@([\d.]+))?", text.strip())
    if not match:
        raise argparse.ArgumentTypeError(f"instance must be ROUNDSxBATCH[@BUDGET], got {text!r}")
    rounds, batch = int(match.group(1)), int(match.group(2))
    if batch % 8 != 0 or batch == 0:
        raise argparse.ArgumentTypeError(f"batch size must be a positive multiple of 8, got {batch}")
    budget = float(match.group(3)) if match.group(3) else default_budget
    return {"rounds": rounds, "batch_size": batch, "budget": budget, "name": f"{rounds}r_b{batch}"}


def is_nondeterministic(options: str) -> bool:
    """Parallel CP-SAT without interleaved search depends on thread timing (one worker does not).

    Uses the effective settings: argparse keeps the last occurrence of an option, so a
    configuration appended after --shared-args overrides it.
    """
    args = shlex.split(options)
    interleave, workers = True, "8"
    for i, arg in enumerate(args):
        if arg == "--no-cpsat-interleave":
            interleave = False
        elif arg == "--cpsat-interleave":
            interleave = True
        elif arg == "--cpsat-workers" and i + 1 < len(args):
            workers = args[i + 1]
        elif arg.startswith("--cpsat-workers="):
            workers = arg.split("=", 1)[1]
    return not interleave and workers != "1"


# Options the runner sets itself; a configuration may not override them (the budget it records
# would then not be the one the solver used, and the outputs would go elsewhere).
RUNNER_OWNED_OPTIONS = [
    "--cpsat-deterministic-time",
    "--cpsat-time-limit",
    "--rounds",
    "--batch-size",
    "--output-json",
    "--save-kernel",
    "--validate",
    "--no-validate",
]


def runner_owned_options(options: str) -> list:
    """The runner-owned options a configuration string sets (empty when it sets none).

    argparse accepts unambiguous abbreviations (`--cpsat-deterministic-t 5`), so any long
    option that is a prefix of a runner-owned one counts as setting it.
    """
    found = []
    for arg in shlex.split(options):
        name = arg.split("=", 1)[0]
        if not name.startswith("--") or len(name) <= 2:
            continue
        for owned in RUNNER_OWNED_OPTIONS:
            if owned.startswith(name) and owned not in found:
                found.append(owned)
    return found


def is_valid_measurement(result: dict) -> bool:
    """A run counts as a measurement only if it exited cleanly, its kernel was PROVED and
    PASSED, has both counts, and completed without a backstop or unexplained early stop."""
    return bool(
        result.get("returncode") == 0
        and result.get("proved")
        and result.get("passed")
        and not result.get("wall_clock_limit_hit")
        and not result.get("incomplete_stop")
        and result.get("cycles") is not None
        and result.get("scheduled_cycles") is not None
    )


def cell_stem(instance: dict, config_name: str, repeat: int) -> str:
    """File stem of one run: instance, configuration and (for repeats after the first) the run number."""
    return f"{instance['name']}__{safe(config_name)}" + (f"__run{repeat}" if repeat else "")


def safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", name)


# ----------------------------------------------------------------------------
# One run
# ----------------------------------------------------------------------------


def extension_fingerprint() -> str:
    """SHA-256 prefix of the installed scheduler_rs extension (the code that builds the model).

    Part of the reuse key, so results saved with another build are solved again. Read from
    the environment the generator runs in (the same interpreter as this script).
    """
    code = (
        "import hashlib, pathlib, scheduler_rs; "
        "d = pathlib.Path(scheduler_rs.__file__).parent; "
        "h = hashlib.sha256(); "
        "[h.update(p.read_bytes()) for p in sorted(d.glob('*.so')) + sorted(d.glob('*.pyd'))]; "
        "print(h.hexdigest()[:16])"
    )
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, check=True)
    return out.stdout.strip()


def build_command(instance: dict, options: str, time_limit: float, paths: dict) -> list:
    return [
        sys.executable,
        str(ROOT / "generate_ssa_kernel.py"),
        "--rounds",
        str(instance["rounds"]),
        "--batch-size",
        str(instance["batch_size"]),
        "--cpsat-deterministic-time",
        str(instance["budget"]),
        "--cpsat-time-limit",
        str(time_limit),
        "--validate",
        "--output-json",
        str(paths["schedule"]),
        "--save-kernel",
        str(paths["kernel"]),
        *BENCHMARK_DEFAULTS,
        *shlex.split(options),
    ]


def last_solve(log: str) -> str:
    """The part of the log that belongs to the last CP-SAT solve (the full-kernel one)."""
    start = log.rfind("Starting CP-SAT solver")
    return log[start:] if start >= 0 else ""


def parse_response(solve_log: str) -> dict:
    """Fields of CP-SAT's 'CpSolverResponse summary' block."""
    out = {}
    block = solve_log[solve_log.rfind("CpSolverResponse summary") :] if "CpSolverResponse summary" in solve_log else ""
    for key, cast in [
        ("status", str),
        ("objective", float),
        ("best_bound", float),
        ("walltime", float),
        ("deterministic_time", float),
        ("conflicts", int),
        ("branches", int),
    ]:
        match = re.search(rf"^{key}: (\S+)$", block, re.MULTILINE)
        if match:
            try:
                out[key] = cast(match.group(1))
            except ValueError:
                pass
    return out


def parse_incumbents(solve_log: str, scale: int) -> list:
    """[(wall seconds, makespan)] each time the makespan of the incumbent improved.

    Solution lines look like '#3   5.88s best:1.93013167e+09 next:[...] rnd_var_lns'. The
    objective is scale * makespan + tie-breaker (scale 1 when the objective is the makespan).
    """
    trace = []
    for match in re.finditer(r"^#\d+\s+([\d.]+)s\s+best:([\d.e+]+)", solve_log, re.MULTILINE):
        makespan = int(float(match.group(2)) // scale)
        if not trace or makespan < trace[-1][1]:
            trace.append((float(match.group(1)), makespan))
    return trace


def parse_last_bound_time(solve_log: str) -> float | None:
    times = re.findall(r"^#Bound\s+([\d.]+)s", solve_log, re.MULTILINE)
    return float(times[-1]) if times else None


# Full-problem subsolvers that run the LP. Those in LP_SUBSOLVERS_OWN_LEVEL set a nonzero
# linearization level themselves; those in LP_SUBSOLVERS_INHERIT take the base
# linearization_level (OR-Tools 9.15, cp_model_search.cc), so they run no LP at level 0.
# "*_no_lp" variants are never LP workers. (pseudo_costs and reduced_costs are listed as
# setting their own level without having been checked against the source.)
LP_SUBSOLVERS_OWN_LEVEL = (
    "default_lp",
    "max_lp",
    "max_lp_sym",
    "reduced_costs",
    "pseudo_costs",
    "core_default_lp",
    "core_max_lp",
    "objective_lb_search",
    "objective_lb_search_max_lp",
    "objective_shaving",
    "objective_shaving_max_lp",
    "lb_tree_search",
    "probing",
    "probing_max_lp",
    "variables_shaving",
    "variables_shaving_max_lp",
    "fixed_max_lp",
    "quick_restart_max_lp",
)
LP_SUBSOLVERS_INHERIT = ("fixed", "quick_restart")


def lp_subsolvers(solve_log: str) -> tuple:
    """LP subsolvers of a solve, given its base linearization level (from the Parameters line)."""
    match = re.search(r"^Parameters:.*\blinearization_level: (\d+)", solve_log, re.MULTILINE)
    level = int(match.group(1)) if match else 1  # CP-SAT's own default when not printed
    return LP_SUBSOLVERS_OWN_LEVEL + (LP_SUBSOLVERS_INHERIT if level > 0 else ())


def parse_bounds(solve_log: str, scale: int) -> dict:
    """Makespan lower bounds from the '#Bound' lines: after presolve ('initial_domain'), the
    first one an LP subsolver proved, and the last one.

    Lines look like '#Bound  77.67s best:140054225 next:[94082342,140054224] max_lp_sym'. The
    lower end of 'next' is an objective bound, read as a makespan the way the scheduler does
    (floor(ceil(bound) / scale)).
    """
    out = {}
    lp = lp_subsolvers(solve_log)
    for match in re.finditer(
        r"^#Bound\s+([\d.]+)s\s+best:\S+\s+next:\[(-?[\d.e+]+),\S*\]\s+(\S+)", solve_log, re.MULTILINE
    ):
        wall, lower, worker = float(match.group(1)), float(match.group(2)), match.group(3)
        makespan = int(math.ceil(lower - 1e-6)) // scale
        if worker == "initial_domain":
            out.setdefault("bound_presolve", makespan)
        elif worker in lp and "bound_first_lp" not in out:
            out["bound_first_lp"] = makespan
            out["bound_first_lp_wall"] = wall
        out["bound_last"] = makespan
    return out


_DURATION = {"ns": 1e-9, "us": 1e-6, "ms": 1e-3, "s": 1.0, "m": 60.0, "h": 3600.0}


def _seconds(text: str) -> float:
    match = re.fullmatch(r"([\d.]+)(ns|us|ms|s|m|h)", text.strip())
    return float(match.group(1)) * _DURATION[match.group(2)] if match else float("nan")


def parse_task_dtime(solve_log: str) -> dict:
    """Per subsolver of the 'Task timing' table: (tasks, longest task's deterministic time)."""
    out = {}
    block = solve_log[solve_log.rfind("Task timing") :] if "Task timing" in solve_log else ""
    for match in re.finditer(
        r"^\s+'([\w]+)':\s+(\d+) \[.*?\]\s+\S+\s+\S+\s+\S+\s+(\d+) \[\s*(\S+),\s*(\S+)\]", block, re.MULTILINE
    ):
        out[match.group(1)] = (int(match.group(3)), _seconds(match.group(5)))
    return out


def parse_subsolvers(solve_log: str) -> list:
    match = re.search(r"^\d+ full problem subsolvers: \[(.*)\]$", solve_log, re.MULTILINE)
    return [name.strip() for name in match.group(1).split(",")] if match else []


def logged_metrics(log: str) -> dict:
    """Read scores only when the log identifies their meaning, including older dual-count logs."""
    contract = re.search(r"^\s*Contract: execution ([\w-]+), memory (\S+)", log, re.MULTILINE)
    legacy = re.search(r"^\s*Simulator cycles: (\d+)", log, re.MULTILINE)
    score = legacy or (contract and re.search(r"^\s*Cycles: (\d+)", log, re.MULTILINE))
    stop = stop_reason(log)
    version = re.search(r"Starting CP-SAT solver (\S+)", log)
    return {
        "cycles": int(score[1]) if score else None,
        "execution_contract": contract[1] if contract else None,
        "memory_contract": contract[2] if contract else None,
        "incomplete_stop": stop,
        "wall_clock_limit_hit": bool(stop and "wall-clock" in stop),
        "solver_version": version[1] if version else None,
    }


def analyse_run(log: str, schedule_path: Path, returncode: int, elapsed: float) -> dict:
    """Everything the tables need from one finished run."""
    solve_log = last_solve(log)
    response = parse_response(solve_log)
    launch = launch_proof_dtime(log)
    search_time = response.get("deterministic_time")
    # Printed after a solve whose objective has the tie-breaker; absent for makespan-only.
    scales = re.findall(r"Objective:\s*scale=(\d+)", solve_log)
    scale = int(scales[-1]) if scales else 1
    incumbents = parse_incumbents(solve_log, scale)
    tasks = parse_task_dtime(solve_log)
    lp_tasks = {name: dtime for name, (n, dtime) in tasks.items() if name in lp_subsolvers(solve_log)}
    result = {
        "returncode": returncode,
        "elapsed_secs": round(elapsed, 1),
        "status": response.get("status"),
        "solver_walltime": response.get("walltime"),
        "deterministic_time": search_time + launch if search_time is not None else None,
        "objective_scale": scale,
        "incumbents": incumbents,
        "last_bound_improvement_wall": parse_last_bound_time(solve_log),
        "full_subsolvers": parse_subsolvers(solve_log),
        "cycle_format": cycle_metric.CYCLE_FORMAT,
        **logged_metrics(log),
        "proved": bool(
            re.search(
                r"^[ \t]*PROVED - (?:every store matches|final stored words match) the SSA program\b",
                log,
                re.MULTILINE,
            )
        ),
        "passed": _parse_validation(log) is True,
        "hint_complete": "The solution hint is complete and is feasible" in solve_log,
        "first_incumbent_wall": incumbents[0][0] if incumbents else None,
        "first_improvement_wall": incumbents[1][0] if len(incumbents) > 1 else None,
        # Longest single task of an LP subsolver (deterministic time); with one task per LP
        # worker in a short solve this is its first task.
        "lp_longest_task_dtime": round(max(lp_tasks.values()), 2) if lp_tasks else None,
        "lp_longest_task_worker": max(lp_tasks, key=lp_tasks.__getitem__) if lp_tasks else None,
        **parse_bounds(solve_log, scale),
    }
    greedy = re.search(r"\(greedy was (\d+)\)", log)
    result["greedy_cycles"] = int(greedy.group(1)) if greedy else None
    if schedule_path.exists() and returncode == 0:
        with open(schedule_path) as f:
            data = json.load(f)
        report = schedule_report.analyze(data)
        options = data.get("run_options") or {}
        result.update(
            {
                "scheduled_cycles": report["run"]["cycles"],
                "git_sha": data.get("git_sha"),
                "ssa_sha256": hashlib.sha256(json.dumps(data["ssa_ops"], sort_keys=True).encode()).hexdigest()
                if "ssa_ops" in data
                else None,
                "config_sha256": hashlib.sha256(json.dumps(options, sort_keys=True).encode()).hexdigest(),
                "lb_cycles": data.get("lb_cycles"),
                "lb_scope": report["run"]["solver_bound_scope"],
                "lb_scope_version": data.get("lb_scope_version"),
                "capacity_floor": report["floor"]["cycles"],
                "peak_live_words": data.get("peak_live_words"),
                "valu_shifted": data.get("valu_shifted"),
                "cpsat_tuning": options.get("cpsat_tuning"),
                "disabled_cpsat_constraints": options.get("disabled_cpsat_constraints"),
            }
        )
    result["status"] = proved_status(result)
    # When the final makespan was first reached. Wall seconds come from the log; the solver
    # does not print deterministic time per solution, so that figure is an estimate that
    # assumes deterministic time advanced evenly over the solve.
    if incumbents and result.get("scheduled_cycles") is not None:
        reached = [t for t, makespan in incumbents if makespan <= result["scheduled_cycles"]]
        wall = min(reached) if reached else incumbents[-1][0]
        result["final_incumbent_wall"] = wall
        total_wall = response.get("walltime")
        if total_wall and search_time:
            result["final_incumbent_dtime_estimate"] = round(launch + search_time * min(1.0, wall / total_wall), 1)
    return result


def input_fingerprints(options: str) -> dict:
    """Resolve file-valued generator options in the subprocess working directory."""
    file_options = (
        "--emission-plan",
        "--transform-plan",
        "--choice-restrictions",
        "--cpsat-makespan-lower-bound",
        "--address-forms",
    )
    hashes = {}
    args = shlex.split(options)
    for i, arg in enumerate(args):
        name, sep, value = arg.partition("=")
        if not name.startswith("--") or not any(option.startswith(name) for option in file_options):
            continue
        if not sep and i + 1 < len(args):
            value = args[i + 1]
        if not value or value.lstrip().startswith("{"):  # inline --address-forms is already in options
            continue
        path = ROOT / value
        if path.is_file():
            hashes[value] = hashlib.sha256(path.read_bytes()).hexdigest()
    return hashes


def run_cell(
    instance: dict,
    config_name: str,
    options: str,
    repeat: int,
    out_dir: Path,
    time_limit: float,
    force: bool,
    build: str = "",
) -> dict:
    """Run one (instance, configuration, repeat), or reuse its saved result."""
    stem = cell_stem(instance, config_name, repeat)
    paths = {
        "schedule": out_dir / f"{stem}.schedule.json",
        "kernel": out_dir / f"{stem}.kernel.json",
        "log": out_dir / f"{stem}.log",
        "result": out_dir / f"{stem}.result.json",
    }
    fingerprints = input_fingerprints(options)
    inputs = [cycle_metric.CYCLE_FORMAT, BENCHMARK_DEFAULTS, instance, options, build, fingerprints]
    key = hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()[:16]
    if paths["result"].exists() and not force:
        with open(paths["result"]) as f:
            saved = json.load(f)
        # A run that stopped on the wall clock or did not validate is not a measurement:
        # solve it again rather than reuse it.
        same_cell = saved.get("key") == key and saved.get("config") == config_name and saved.get("repeat") == repeat
        if same_cell and cycle_metric.is_current(saved) and is_valid_measurement(saved):
            return saved
    cmd = build_command(instance, options, time_limit, paths)
    start = time.time()
    with open(paths["log"], "w") as log_file:
        log_file.write("Command: " + " ".join(shlex.quote(c) for c in cmd) + "\n\n")
        log_file.flush()
        proc = subprocess.run(cmd, cwd=ROOT, stdout=log_file, stderr=subprocess.STDOUT, text=True)
    elapsed = time.time() - start
    log = paths["log"].read_text(errors="replace")
    result = {
        "key": key,
        "input_sha256": fingerprints,
        "instance": instance["name"],
        "rounds": instance["rounds"],
        "batch_size": instance["batch_size"],
        "budget": instance["budget"],
        "config": config_name,
        "options": options,
        "repeat": repeat,
        "deterministic": not is_nondeterministic(options),
        "log": paths["log"].name,
        "schedule": paths["schedule"].name,
    }
    result.update(analyse_run(log, paths["schedule"], proc.returncode, elapsed))
    if proc.returncode == 0 and paths["kernel"].exists():
        kernel = paths["kernel"].read_bytes()
        result["kernel_sha256"] = hashlib.sha256(kernel).hexdigest()
        result["validation_seed"] = json.loads(kernel)["seed"]
    with open(paths["result"], "w") as f:
        json.dump(result, f, indent=1)
    return result


# ----------------------------------------------------------------------------
# Tables
# ----------------------------------------------------------------------------


def _spread(values: list, fmt: str = "{}", median: bool = False) -> str:
    """One value, or 'min..max' ('min / median / max' with median=True) over repeated runs."""
    values = [v for v in values if v is not None]
    if not values:
        return "-"
    if len(set(values)) == 1:
        return fmt.format(values[0])
    if median:
        return f"{fmt.format(min(values))} / {fmt.format(statistics.median(values))} / {fmt.format(max(values))}"
    return f"{fmt.format(min(values))}..{fmt.format(max(values))}"


def proved_status(result: dict):
    if result.get("status") != "OPTIMAL":
        return result.get("status")
    bound, cycles = result.get("lb_cycles"), result.get("scheduled_cycles")
    if cycles is None or not verified_bound(result, cycles):
        return "PROOF UNVERIFIED"
    return "FEASIBLE" if bound < cycles else "OPTIMAL"


def summarise(cells: list) -> dict:
    """Collapse the repeats of one (instance, configuration) into one table row."""
    contracts = {(c.get("execution_contract"), c.get("memory_contract")) for c in cells}
    mixed = len(contracts) > 1
    ok = [c for c in cells if is_valid_measurement(c)]
    first = cells[0]
    scoped_bounds = [bound for c in ok if (bound := verified_bound(c, c["scheduled_cycles"]))]
    return {
        "config": first["config"],
        "options": first["options"],
        "runs": len(cells),
        "deterministic": first["deterministic"],
        "cycles": [] if mixed else [c["cycles"] for c in ok],
        "scheduled_cycles": [c["scheduled_cycles"] for c in ok],
        "contract": (None, None) if mixed else next(iter(contracts)),
        "mixed": mixed,
        "incomplete": sorted({c["incomplete_stop"] for c in cells if c.get("incomplete_stop")}),
        "status": sorted({proved_status(c) or "?" for c in cells}),
        "lb_cycles": [bound for bound, _ in scoped_bounds],
        "lb_scope": sorted({scope for _, scope in scoped_bounds}),
        "capacity_floor": [c.get("capacity_floor") for c in ok],
        "greedy_cycles": first.get("greedy_cycles"),
        "final_incumbent_dtime_estimate": [c.get("final_incumbent_dtime_estimate") for c in ok],
        "final_incumbent_wall": [c.get("final_incumbent_wall") for c in ok],
        "deterministic_time": [c.get("deterministic_time") for c in cells],
        "solver_walltime": [c.get("solver_walltime") for c in cells],
        "peak_live_words": [c.get("peak_live_words") for c in ok],
        "all_valid": not mixed and len(ok) == len(cells),
        "failed_runs": len(cells) - len(ok),
        "invalid_runs": len(cells) - len(ok),
        "wall_clock_limit_hit": any(c.get("wall_clock_limit_hit") for c in cells),
    }


def summary_matrix(by_cell: dict, instances: list, configs: list) -> list:
    """Cycles of every configuration on every instance, as Markdown lines (one row per configuration)."""
    present = [i for i in instances if any((i["name"], name) in by_cell for name, _ in configs)]
    header = [f"{i['rounds']}r / b{i['batch_size']} (budget {i['budget']:g})" for i in present]
    lines = ["| Configuration | " + " | ".join(header) + " |", "|---|" + "---|" * len(present)]
    greedy, floor = [], []
    for instance in present:
        cells = [c for name, _ in configs for c in by_cell.get((instance["name"], name), [])]
        greedy.append(next((str(c["greedy_cycles"]) for c in cells if c.get("greedy_cycles")), "-"))
        floor.append(_spread([c.get("capacity_floor") for c in cells]))
    lines.append("| *greedy hint (ticks)* | " + " | ".join(greedy) + " |")
    for name, options in configs:
        if not any((i["name"], name) in by_cell for i in present):
            continue
        row = []
        for instance in present:
            cells = by_cell.get((instance["name"], name))
            if not cells:
                row.append("-")
                continue
            summary = summarise(cells)
            text = _spread(summary["cycles"], median=True)
            if summary["mixed"]:
                text = "MIXED CONTRACTS"
            elif not summary["all_valid"]:
                text += " INVALID"
            row.append(text)
        label = name + ("" if not is_nondeterministic(options) else " (not reproducible)")
        lines.append(f"| {label} | " + " | ".join(row) + " |")
    lines.append("| *capacity floor (ticks)* | " + " | ".join(floor) + " |")
    return lines


def markdown(results: list, instances: list, configs: list) -> str:
    """A summary matrix, then one table per instance; rows in configuration order, baseline first."""
    by_cell: dict = {}
    for cell in results:
        by_cell.setdefault((cell["instance"], cell["config"]), []).append(cell)
    lines = ["### Simulator cycles by configuration and instance", ""]
    lines += summary_matrix(by_cell, instances, configs)
    lines += [
        "",
        "Non-reproducible configurations show min / median / max over valid runs. "
        "OPTIMAL applies to the schedule for the emitted ops inside the model's domains.",
        "",
    ]
    for instance in instances:
        rows = [
            summarise(by_cell[(instance["name"], name)]) for name, _ in configs if (instance["name"], name) in by_cell
        ]
        if not rows:
            continue
        baseline = min(rows[0]["cycles"]) if rows[0]["all_valid"] and rows[0]["config"] == configs[0][0] else None
        greedy = next((r["greedy_cycles"] for r in rows if r["greedy_cycles"]), None)
        lines.append(
            f"### {instance['rounds']} rounds, batch {instance['batch_size']} "
            f"(budget {instance['budget']:g} deterministic time; greedy hint {greedy} ticks)"
        )
        lines.append("")
        lines.append(
            "| Configuration | Simulator cycles | vs baseline | Scheduled ticks | Execution / memory | Status | Bound (ticks) | Bound scope | Floor (ticks) | "
            "Final incumbent at: dtime (est) | wall s | Solver dtime | Solver wall s | Peak live | Valid |"
        )
        lines.append("|" + "---|" * 15)
        for row in rows:
            cycles = _spread(row["cycles"], median=True)
            if row["runs"] > 1 and row["all_valid"]:
                cycles += (
                    f" (min / median / max of {row['runs']} runs)"
                    if len(set(row["cycles"])) > 1
                    else f" (all {row['runs']} runs)"
                )
            delta = "-"
            if (
                baseline is not None
                and row["all_valid"]
                and row["contract"] == rows[0]["contract"]
                and all(row["contract"])
            ):
                deltas = [c - baseline for c in row["cycles"]]
                delta = "0" if set(deltas) == {0} else _spread(deltas, "{:+d}")
            valid = "PROVED, PASSED" if row["all_valid"] else f"NO ({row['invalid_runs']} of {row['runs']} not valid)"
            notes = " " + ", ".join(row["incomplete"]) if row["incomplete"] else ""
            contracts = " / ".join(name or "unknown" for name in row["contract"])
            if row["mixed"]:
                contracts = "mixed"
                valid = "NO (mixed contracts)"
            name = row["config"] + ("" if row["deterministic"] else " (not reproducible)")
            lines.append(
                f"| {name} | {cycles} | {delta} | {_spread(row['scheduled_cycles'])} | {contracts} "
                f"| {', '.join(row['status'])} | {_spread(row['lb_cycles'])} "
                f"| {', '.join(row['lb_scope']) or '-'} "
                f"| {_spread(row['capacity_floor'])} "
                f"| {_spread(row['final_incumbent_dtime_estimate'], '{:.1f}')} "
                f"| {_spread(row['final_incumbent_wall'], '{:.1f}')} "
                f"| {_spread(row['deterministic_time'], '{:.1f}')} | {_spread(row['solver_walltime'], '{:.1f}')} "
                f"| {_spread(row['peak_live_words'])} | {valid}{notes} |"
            )
        lines.append("")
    lines.append("Configurations:")
    lines.append("")
    for name, options in configs:
        lines.append(f"- `{name}`: `{options or '(defaults)'}`")
    lines.append("")
    lines.append(
        "Simulator cycles include standalone pause bundles and skip empty bundles. Only valid rows "
        "with matching known contracts get deltas. Scheduled ticks count the solver's makespan. "
        "*Bound* is the solver's "
        "lower bound for the ops this run emitted, inside the model's domains; it is not a bound on "
        "the problem. *Floor* is the capacity floor of scripts.schedule_report for the emitted ops. "
        "*Final incumbent at* is when the final makespan was first reached: wall seconds from the "
        "solver log, and a deterministic-time estimate (the log has no per-solution deterministic "
        "time and the estimate assumes it advanced evenly during search). *Solver dtime* includes "
        "the launch proof and the search summed over workers, so it can exceed the per-worker budget."
    )
    return "\n".join(lines) + "\n"


# ----------------------------------------------------------------------------
# Main
# ----------------------------------------------------------------------------


def legacy_result(saved: dict, path: Path, instance: dict) -> dict:
    """Old logs had no digest. Check the run identity and proof before using a score."""
    # Keep the schedule filename, which cycle_metric treats as a legacy count in other producers.
    result = {**saved, **cycle_metric.migrate(saved, legacy="scheduled"), "cycles": None}
    log_path = path.with_suffix("").with_suffix(".log")
    if not log_path.is_file():
        return dict(result, incomplete_stop="missing legacy log")
    log = log_path.read_text(errors="replace")
    evidence = parse_run(log, None)
    try:
        command = shlex.split(log.partition("\n")[0])
        kernel = command.index("--save-kernel") + 1
        expected_kernel = log_path.with_suffix(".kernel.json").name
        same_options = Path(command[kernel]).name == expected_kernel and command[kernel + 1 :] == shlex.split(
            saved["options"]
        )
    except (ValueError, IndexError):
        same_options = False
    if (
        not same_options
        or log_path.stat().st_mtime_ns > path.stat().st_mtime_ns
        or evidence["flags"]
        or evidence["rounds"] != instance["rounds"]
        or evidence["batch"] != instance["batch_size"]
        or evidence["budget"] != instance["budget"]
        or evidence["schedule"] != result.get("scheduled_cycles")
        or evidence["consumed"] is None
        or evidence["consumed"] != saved.get("deterministic_time")
        or evidence["simulator"] is None
    ):
        return dict(result, incomplete_stop=stop_reason(log) or "unverified legacy log")
    result.update(
        cycles=evidence["simulator"], execution_contract=evidence["execution"], memory_contract=evidence["memory"]
    )
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--instances",
        default=DEFAULT_INSTANCES,
        help=f"Comma-separated ROUNDSxBATCH[@BUDGET] (default: {DEFAULT_INSTANCES})",
    )
    parser.add_argument(
        "--budget",
        type=float,
        default=DEFAULT_BUDGET,
        help=f"Deterministic-time budget for instances without their own (default: {DEFAULT_BUDGET:g})",
    )
    parser.add_argument(
        "--config",
        action="append",
        default=[],
        metavar="NAME:OPTIONS",
        help="Configuration as 'name:generate_ssa_kernel.py options'. Repeatable; the first is the "
        "baseline. Without any, the standard list is run (--list-configs shows it).",
    )
    parser.add_argument(
        "--add-config",
        action="append",
        default=[],
        metavar="NAME:OPTIONS",
        help="Add a configuration to the standard list (e.g. a combination)",
    )
    parser.add_argument(
        "--only",
        default=None,
        metavar="NAME,...",
        help="Run only these configurations of the list (the baseline is always kept)",
    )
    parser.add_argument("--shared-args", default="", help="Options added to every configuration")
    parser.add_argument(
        "--time-limit",
        type=float,
        default=3600.0,
        help="Wall-clock backstop per run in seconds (default: 3600). A run that ends on it is flagged invalid.",
    )
    parser.add_argument(
        "--nondeterministic-repeats", type=int, default=3, help="Runs per non-reproducible configuration (default: 3)"
    )
    parser.add_argument(
        "--jobs",
        type=int,
        default=1,
        help="Runs in parallel (default: 1). Deterministic-time budgets make reproducible "
        "configurations independent of load; non-reproducible ones are not, so they always "
        "run one at a time, after the others.",
    )
    parser.add_argument(
        "--out-dir",
        default="build/cpsat_ablation",
        help="Directory for logs, schedules and results (default: build/cpsat_ablation, git-ignored)",
    )
    parser.add_argument("--name", default="cpsat_ablation", help="Basename of the result files (.json, .md)")
    parser.add_argument("--force", action="store_true", help="Rerun cells that already have a saved result")
    parser.add_argument("--report-only", action="store_true", help="Only rebuild the tables from saved results")
    parser.add_argument("--list-configs", action="store_true", help="Print the configurations and exit")
    args = parser.parse_args(argv)

    configs = [parse_arm(text) for text in args.config] if args.config else list(STANDARD_CONFIGS)
    configs += [parse_arm(text) for text in args.add_config]
    names = [name for name, _ in configs]
    if len(set(names)) != len(names):
        parser.error("configuration names must be unique")
    if args.only:
        wanted = {name.strip() for name in args.only.split(",")}
        unknown = wanted - set(names)
        if unknown:
            parser.error(f"--only names unknown configurations: {sorted(unknown)}")
        configs = [c for i, c in enumerate(configs) if i == 0 or c[0] in wanted]
    if args.shared_args:
        configs = [(name, f"{args.shared_args} {options}".strip()) for name, options in configs]
    for name, options in configs:
        owned = runner_owned_options(options)
        if owned:
            parser.error(
                f"configuration {name!r} sets {', '.join(owned)}, which the runner sets itself "
                "(use --instances ROUNDSxBATCH@BUDGET and --time-limit)"
            )
    if args.list_configs:
        for name, options in configs:
            print(f"{name}: {options or '(defaults)'}")
        return 0
    try:
        instances = [parse_instance(text, args.budget) for text in args.instances.split(",") if text.strip()]
    except argparse.ArgumentTypeError as err:
        parser.error(str(err))
    instance_names = [instance["name"] for instance in instances]
    if len(set(instance_names)) != len(instance_names):
        parser.error(
            "each ROUNDSxBATCH may appear once in --instances (results are filed by rounds and batch; "
            "use separate --out-dir for different budgets)"
        )

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    cells = []
    for instance in instances:
        for name, options in configs:
            repeats = args.nondeterministic_repeats if is_nondeterministic(options) else 1
            for repeat in range(repeats):
                cells.append((instance, name, options, repeat))
    stems = [cell_stem(instance, name, repeat) for instance, name, _, repeat in cells]
    if len(set(stems)) != len(stems):
        parser.error(
            "two runs would write the same output files: configuration names must stay distinct after "
            "replacing characters other than letters, digits, '.', '_' and '-', and must not end in "
            "'__runN' (the suffix of repeated runs)"
        )

    build = "" if args.report_only else extension_fingerprint()
    results = []
    if args.report_only:
        for instance, name, options, repeat in cells:
            path = out_dir / f"{cell_stem(instance, name, repeat)}.result.json"
            if path.exists():
                with open(path) as f:
                    saved = json.load(f)
                if (
                    saved.get("instance") != instance["name"]
                    or saved.get("repeat") != repeat
                    or saved.get("config") != name
                    or saved.get("options") != options
                    or saved.get("budget") != instance["budget"]
                ):
                    parser.error(
                        f"{path} holds configuration {saved.get('config')!r} with options "
                        f"{saved.get('options')!r} and budget {saved.get('budget')}, not {name!r} with "
                        f"{options!r} and {instance['budget']}; rerun it or use another --out-dir"
                    )
                if not cycle_metric.is_current(saved):
                    saved = legacy_result(saved, path, instance)
                results.append(saved)
    else:

        def run(cell):
            instance, name, options, repeat = cell
            result = run_cell(instance, name, options, repeat, out_dir, args.time_limit, args.force, build)
            valid = "ok" if is_valid_measurement(result) else "NOT A VALID MEASUREMENT"
            bound = verified_bound(result, result.get("scheduled_cycles"))
            print(
                f"{result['instance']:>9} {name:<32} run {repeat}: simulator_cycles={result.get('cycles')} "
                f"scheduled_ticks={result.get('scheduled_cycles')} status={proved_status(result)} lb={bound[0] if bound else '-'} "
                f"scope={bound[1] if bound else '-'} "
                f"dtime={result.get('deterministic_time')} wall={result.get('solver_walltime')} {valid}",
                flush=True,
            )
            return result

        reproducible = [c for c in cells if not is_nondeterministic(c[2])]
        timing_dependent = [c for c in cells if is_nondeterministic(c[2])]
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
            results.extend(pool.map(run, reproducible))
        results.extend(run(cell) for cell in timing_dependent)

    order = {(instance["name"], name, repeat): i for i, (instance, name, _, repeat) in enumerate(cells)}
    results.sort(key=lambda r: order.get((r["instance"], r["config"], r["repeat"]), len(order)))
    json_path, md_path = out_dir / f"{args.name}.json", out_dir / f"{args.name}.md"
    with open(json_path, "w") as f:
        json.dump(
            {"instances": instances, "configs": [{"name": n, "options": o} for n, o in configs], "results": results},
            f,
            indent=1,
        )
    table = markdown(results, instances, configs)
    md_path.write_text(table)
    print()
    print(table)
    print(f"Wrote {json_path} and {md_path}")
    invalid = [r for r in results if not is_valid_measurement(r)]
    if invalid:
        print(f"{len(invalid)} run(s) did not produce a valid measurement:")
        for r in invalid:
            print(f"  {r['instance']} {r['config']} run {r['repeat']}: see {out_dir / r.get('log', '')}")
    contracts = {}
    for row in results:
        key = (row["instance"], row["config"])
        contracts.setdefault(key, set()).add((row.get("execution_contract"), row.get("memory_contract")))
    mixed = [key for key, values in contracts.items() if len(values) > 1]
    for instance_name, config_name in mixed:
        print(f"{instance_name} {config_name}: mixed execution or memory contracts across repeats")
    return 1 if invalid or mixed else 0


if __name__ == "__main__":
    sys.exit(main())
