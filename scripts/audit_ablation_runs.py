"""Triage project logs and paired *.result.json files without executing any run.

python3 scripts/audit_ablation_runs.py DIR [FILE.log ...] [--json]
Exit 1 when some evidence is incomplete, inconsistent or unparsed. Rankings
are leads for review, never independent proofs or permission to delete.
"""

import argparse
import json
import math
import re
from collections import Counter
from pathlib import Path


def launch_proof_dtime(log: str) -> float:
    """Extra work outside the last OR-Tools response. Native stats already include it."""
    solve = log.rpartition("Starting CP-SAT solver")[2]
    match = re.search(r"^[ \t]*CP-SAT launch proof: (\d+\.\d+) deterministic units", solve, re.MULTILINE)
    return float(match[1]) if match else 0.0


def stop_reason(log):
    match = re.search(r"WARNING: CP-SAT [^\n]*?incomplete at (\S+) deterministic time \(([^)]+)\)", log)
    if match:
        return f"incomplete at {match[1]} deterministic units ({match[2]})"
    if "WARNING: CP-SAT stopped on the wall-clock limit" in log:
        return "incomplete (legacy wall-clock backstop)"
    return None


def number(x):
    return type(x) in (int, float) and math.isfinite(x) and x >= 0


def assess(row):
    """Compare against the same solve's starting schedule, never another workload."""
    flags = row["flags"]
    used, budget = row.get("consumed"), row.get("budget")
    status = row.get("status")
    if row["kind"] == "summary":
        return "summary only"
    if row["kind"] != "greedy":
        if status not in ("FEASIBLE", "OPTIMAL", "INFEASIBLE"):
            flags.append("no conclusive solver result")
        if not all(number(x) for x in (used, budget)) or not budget:
            flags.append("missing or invalid deterministic accounting")
        elif status == "FEASIBLE" and used < budget:
            flags.append("unproved stop below budget")
    start, finish, bound = row.get("hint"), row.get("schedule"), row.get("bound")
    if number(finish) and number(start):
        row["saved_ticks"] = start - finish
    if number(finish) and number(bound):
        row["schedule_gap"] = finish - bound
        if finish < bound:
            flags.append("bound exceeds schedule")
    cycles = row.get("simulator")
    if number(used) and number(budget) and budget > 0:
        row["effort_ratio"] = round(used / budget, 4)
        if used > 1.25 * budget:
            flags.append("budget overshoot >25%")
    if flags:
        return "review evidence"
    if row["kind"] == "model":
        return "model proof only" if status in ("INFEASIBLE", "OPTIMAL") else "model observation"
    if not number(cycles) or not cycles:
        flags.append("ambiguous simulator count")
        return "review evidence"
    if (row.get("height"), row.get("rounds"), row.get("batch")) == (10, 16, 256):
        if row.get("execution") == "graded" and row.get("frame_pass") and row.get("memory") == "frame-preserving":
            if cycles <= 880:
                return "replay record candidate"
            if cycles <= 888:
                return "replay competitive kernel"
        return "historical benchmark"
    if row.get("saved_ticks", 0) > 0:
        return "reduced schedule improvement"
    return "control or reference"


def parse_run(log, saved):
    def last(pattern, convert=str):
        values = re.findall(pattern, log, re.MULTILINE)
        return convert(values[-1]) if values else None

    flags = []
    stop = stop_reason(log)
    if stop:
        flags.append(stop)
    if saved is not None:
        if saved.get("cycle_format", 1) not in (1, 2):
            raise ValueError("unknown ablation cycle format")
        if saved.get("incomplete_stop") and not stop:
            flags.append(str(saved["incomplete_stop"]))
        if saved.get("wall_clock_limit_hit"):
            flags.append("cached wall stop")
        if saved.get("returncode") != 0 or not saved.get("proved") or not saved.get("passed"):
            flags.append("exit or cached validation")
        if not saved.get("deterministic"):
            flags.append("determinism unconfirmed")
    saved = saved or {}
    if not re.search(
        r"^\s*PROVED - (?:every store matches|final stored words match) the SSA program", log, re.MULTILINE
    ):
        flags.append("missing dataflow proof")
    if not re.search(
        r"^\s*PASSED(?: \([^\n]*?\))? - (?:kernel produces correct output|output .*?match)", log, re.MULTILINE
    ):
        flags.append("missing numeric validation")
    if re.search(r"^\s*(?:FAILED|DISPROVED|Traceback|CYCLE COUNT MISMATCH)|Budget exceeded: True", log, re.MULTILINE):
        flags.append("failure in log")
    if len(re.findall(r"^Results:", log, re.MULTILINE)) > 1:
        flags.append("multiple results in one run")
    execution = last(r"(?:execution_contract=|Contract: execution )([\w-]+)")
    memory = last(r"(?:memory_contract=|Contract: execution [\w-]+, memory )([\w-]+)")
    frame = bool(re.search(r"PASSED - memory contract frame-preserving holds .*?\(2 layouts", log))
    if memory == "frame-preserving" and not frame:
        flags.append("frame on both layouts unconfirmed")
    # Old generator logs used Cycles for schedule length. New ones label the contract.
    simulator = last(r"^\s*Simulator cycles: (\d+)", int)
    if simulator is None and "Contract: execution " in log:
        simulator = last(r"^\s*Cycles: (\d+)", int)
    schedule = last(r"SSA kernel: schedule length (\d+)", int)
    if schedule is None:
        schedule = last(r"SSA CP-SAT result: (\d+) cycles", int)
    if schedule is None and "Simulator cycles:" in log:
        schedule = last(r"^\s*Cycles: (\d+)", int)
    raw_status = last(r"^status:\s*([A-Z_]+)")
    used = last(r"^deterministic_time:\s*(\S+)", float)
    budget = last(r"max_deterministic_time: ([\d.eE+-]+)", float)
    # The main search gets the original budget minus the proof work. Cached
    # values and the generator command use the original budget.
    launch = launch_proof_dtime(log)
    row: dict = {
        "kind": "solver" if saved or raw_status or "Building SSA kernel with CP-SAT" in log else "greedy",
        "height": last(r"forest_height=(\d+)", int),
        "batch": last(r"batch_size=(\d+)", int),
        "rounds": last(r"rounds=(\d+)", int),
        "sha": last(r"sha=([0-9a-f]{7,40})"),
        "execution": execution,
        "memory": memory,
        "frame_pass": frame,
        "simulator": simulator,
        "schedule": schedule,
        "hint": last(r"\(greedy was (\d+)\)", int),
        "bound": last(r"SSA CP-SAT result: \d+ cycles \(best_bound: ([\d.]+)\)", float),
        "status": saved.get("status", raw_status),
        "consumed": used + launch if used is not None else None,
        "budget": budget + launch if budget is not None else None,
        "config": saved.get("config"),
        "seed": last(r"random_seed: (\d+)", int),
        "workers": last(r"num_workers: (\d+)", int),
        "flags": flags,
    }
    current = saved.get("cycle_format") == 2
    for field, source in [
        ("rounds", "rounds"),
        ("batch", "batch_size"),
        ("schedule", "scheduled_cycles" if current else "cycles"),
        ("simulator", "cycles" if current else "simulator_cycles"),
        ("hint", "greedy_cycles"),
        ("consumed", "deterministic_time"),
        ("budget", "budget"),
    ]:
        value = saved.get(source)
        if value is None:
            continue
        if row[field] is None:
            row[field] = value
        elif not math.isclose(row[field], value, rel_tol=1e-5):
            flags.append(f"log/cache disagree on {field}")
    # Raw CP-SAT objectives can encode a secondary objective in the low digits.
    scale = last(r"Objective: scale=(\d+)", int) or saved.get("objective_scale") or 1
    lb = last(r"\(lb_cycles\): (\d+)", int)
    if lb is None:
        lb = saved.get("lb_cycles")
    if lb is not None:
        row["bound"] = lb
    elif row["bound"] is not None and scale > 1:
        row["bound"] = math.floor(row["bound"] / scale)
    for field in ("execution", "memory"):
        cached = saved.get(field + "_contract")
        if cached and row[field] != cached:
            flags.append(f"log/cache disagree on {field} contract")
    if not all(row[k] for k in ("height", "batch", "rounds")):
        flags.append("missing workload")
    if saved.get("disabled_cpsat_constraints"):
        flags.append("disabled constraints")
    if saved.get("status") and raw_status and saved["status"] != raw_status:
        flags.append("log/cache disagree on status")
    if len(re.findall(r"^status:", log, re.MULTILINE)) > 1:
        flags.append("multiple solves, effort needs attribution")
    return row


def explain_cycles(row, path):
    """Only attribute the difference to wrappers after checking the companion tape."""
    score, schedule = row["simulator"], row["schedule"]
    if not number(score) or not number(schedule):
        return
    row["cycle_delta"] = score - schedule
    tape = path.with_suffix(".kernel.json")
    if not tape.is_file() or tape.is_symlink():
        return
    kernel = json.loads(tape.read_text())
    if not isinstance(kernel, dict) or "instrs" not in kernel:
        return
    if any(
        kernel.get(k) != row[v] for k, v in (("rounds", "rounds"), ("batch_size", "batch"), ("forest_height", "height"))
    ):
        row["flags"].append("kernel workload mismatch")
        return
    bundles = kernel["instrs"]
    pause = {"flow": [["pause"]]}
    wrapped = len(bundles) >= 2 and bundles[0] == bundles[-1] == pause
    body = bundles[1:-1] if wrapped else bundles
    control = {"pause", "halt", "jump", "cond_jump", "cond_jump_rel", "jump_indirect"}
    if any(slot[0] in control for bundle in body for slot in bundle.get("flow", [])):
        row["accounting"] = "control flow, use measured simulator count"
        return
    empty = sum(not (bundle.keys() - {"debug"}) for bundle in body)
    if len(body) != schedule or len(bundles) - empty != score:
        row["flags"].append("log and companion tape counts disagree")
        return
    if wrapped and row["execution"] == "graded":
        row["flags"].append("graded kernel has standalone pauses")
    row["accounting"] = f"{schedule} scheduled + {2 if wrapped else 0} standalone pauses - {empty} empty"
    row["pause_bundles"] = 2 if wrapped else 0
    row["empty_bundles"] = empty


def read_rows(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("missing local log or symlink")
    text = path.read_text(errors="replace")
    side = path.with_suffix(".result.json")
    if side.is_symlink():
        raise ValueError("symlinked cache")
    saved = json.loads(side.read_text()) if side.exists() else None
    chunks = re.split(r"(?=^Building SSA kernel with )", text, flags=re.MULTILINE)
    if len(chunks) > 2 and saved is not None:
        raise ValueError("ambiguous cache with multiple runs")
    if saved is not None or len(chunks) > 1 or "Results:" in text:
        for i, chunk in enumerate(chunks[1:] if len(chunks) > 2 else [text], 1):
            row = parse_run(chunk, saved)
            if len(chunks) <= 2:
                explain_cycles(row, path)
            yield {"run": i, **row}
        return
    section = None
    for n, line in enumerate(text.splitlines(), 1):
        if line.startswith("=== "):
            section = line[4:].strip()
        summary = re.match(
            r"\s*(\d+)r_b(\d+)\s+(\S+)\s+run \d+: (?:simulator_)?cycles=(\d+|None) "
            r"(?:scheduled_ticks=\S+ )?status=(.*?) lb=(\S+) (?:scope=\S+ )?dtime=(\S+) ",
            line,
        )
        if summary:
            rounds, batch, config, count, status, bound, used = summary.groups()
            yield {
                "kind": "summary",
                "rounds": int(rounds),
                "batch": int(batch),
                "config": config,
                "line": n,
                "reported_cycles": count,
                "status": status,
                "bound": bound,
                "consumed": used,
                "flags": ["summary lacks independent validation"],
            }
            continue
        if not line.startswith("{") or '"hint_makespan"' not in line:
            continue
        data = json.loads(line)
        flags = []
        if data.get("stopped_on") not in ("dtime", "optimal", "infeasible"):
            flags.append("incomplete or unknown stop")
        yield {
            "kind": "model",
            "line": n,
            "model": data.get("model") or section,
            "seed": data.get("seed"),
            "workers": data.get("workers"),
            "stopped_on": data.get("stopped_on"),
            "hint": data.get("hint_makespan"),
            "schedule": data.get("makespan"),
            "bound": data.get("bound"),
            "status": data.get("status"),
            "consumed": data.get("dtime"),
            "budget": data.get("dtime_budget"),
            "flags": flags,
        }


def scan(path):
    try:
        rows = list(read_rows(path))
        if not rows:
            raise ValueError("unrecognized log")
        for row in rows:
            row["path"] = str(path)
            row["priority"] = assess(row)
        return rows
    except (ValueError, TypeError, OSError, AttributeError, IndexError, KeyError) as exc:
        return [{"path": str(path), "priority": "unparsed", "flags": [str(exc)]}]


def report(rows):
    print(len(rows), "entries", dict(Counter(r["priority"] for r in rows)))
    print(sum(r.get("pause_bundles") == 2 for r in rows), "paired tapes with standalone pause wrappers")
    print("Most common concerns", Counter(flag for r in rows for flag in r["flags"]).most_common(5))
    for label in [
        "replay record candidate",
        "replay competitive kernel",
        "reduced schedule improvement",
        "model proof only",
        "historical benchmark",
        "review evidence",
        "unparsed",
    ]:
        group = [r for r in rows if r["priority"] == label]
        if label in ("historical benchmark", "replay competitive kernel", "replay record candidate"):
            group.sort(key=lambda r: r["simulator"])
        else:
            group.sort(key=lambda r: -r.get("saved_ticks", 0))
        for row in group[:3]:
            print(
                label,
                row["path"],
                row.get("model") or (str(row.get("rounds")) + "r/" + str(row.get("batch"))),
                "line" if "line" in row else "run",
                row.get("line", row.get("run", "-")),
                f"simulator={row.get('simulator')} execution={row.get('execution') or 'unknown'}",
                row.get("accounting", f"schedule={row.get('schedule')}"),
                f"hint={row.get('hint')} schedule_bound={row.get('bound')}",
                f"dtime={row.get('consumed')}/{row.get('budget')}",
                *row["flags"],
            )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="+", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    files = set()
    for p in args.paths:
        matches = [f for f in p.rglob("*") if f.name.endswith((".result.json", ".log"))] if p.is_dir() else [p]
        if not matches:
            parser.error(f"No logs or *.result.json under {p}")
        for f in matches:
            if f.name.endswith(".result.json"):
                files.add(f.with_name(f.name.removesuffix(".result.json") + ".log"))
            elif f.name.endswith(".log"):
                files.add(f)
            else:
                parser.error(f"Expected a directory, .log or *.result.json: {f}")
    rows = [row for path in sorted(files) for row in scan(path)]
    if args.json:
        print(json.dumps(rows, sort_keys=True, indent=2))
    else:
        report(rows)
    return int(any(row["flags"] for row in rows))


if __name__ == "__main__":
    raise SystemExit(main())
