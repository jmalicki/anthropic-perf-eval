"""Separate violated VALU windows from exact free LOAD-order candidates."""

from argparse import ArgumentParser
import gzip
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
from runpy import run_path
import sys

from ortools.sat.python import cp_model
from scripts.research.issue_capacity_windows import _overload


class ValuWindows:
    def __init__(self, study, source, loads):
        proof = run_path(str(study / "late-bit-load-precedence/check.py"))
        self.source = source
        (self.goal,) = source.objective.vars
        self.zero = len(source.variables)
        self.close = proof["close"]
        self.edges = proof["differences"](source)[()]
        self.jobs, self.capacity = proof["jobs"](source, "cumul_valu")
        self.flow_jobs, self.flow_capacity = proof["jobs"](source, "cumul_flow")
        self.reverse = [(v, u, lag) for u, v, lag in self.edges]
        self.by_job = {i: {} for i in self.jobs}
        for load in loads:
            path = self.close(self.zero + 1, self.reverse, load)
            for job in self.jobs:
                if job in path:
                    self.by_job[job][load] = path[job]

    def bounds(self, horizon):
        early = self.close(self.zero + 1, self.edges + [(self.goal, self.zero, -horizon)], self.zero)
        backward = self.close(self.zero + 1, self.reverse + [(self.zero, self.goal, -horizon)], self.zero)
        return {i: (early[i], -backward[i]) for i in self.jobs}

    def dated_jobs(self, domains, order):
        eligible = []
        for i, (lo, hi) in domains.items():
            upper = min([hi] + [order[load] - lag for load, lag in self.by_job[i].items()])
            if upper < lo:
                raise ValueError("candidate has inconsistent source time bounds")
            eligible.append((lo, upper, i))
        return eligible

    def violated(self, domains, order):
        conflict = _overload(self.dated_jobs(domains, order), self.capacity)
        if conflict is None:
            return None
        first, last, instances = conflict
        slots = self.capacity * (last - first + 1)
        if len(instances) <= slots:
            raise ValueError("separation did not prove a capacity violation")
        return {
            "window": [first, last],
            "slots": slots,
            "count": len(instances),
            "issue_intervals": [self.jobs[i] for i in instances],
        }

    def fixed_order_flow(self, horizon, order):
        edges = self.edges + [(self.goal, self.zero, -horizon)]
        for clock, tick in order.items():
            edges.extend(((self.zero, clock, tick), (clock, self.zero, -tick)))
        early = self.close(self.zero + 1, edges, self.zero)
        late = self.close(self.zero + 1, [(v, u, d) for u, v, d in edges], self.zero)
        cases = [(early[i], -late[i], interval) for i, interval in self.flow_jobs.items()]
        bad = _overload(cases, self.flow_capacity)
        if bad is None:
            return None
        first, last, intervals = bad
        return {
            "window": [first, last],
            "count": len(intervals),
            "slots": self.flow_capacity * (last - first + 1),
            "intervals": intervals,
        }

    def cut(self, model, domains, load_domains, load_lags, conflict, order):
        first, last = conflict["window"]
        constant = 0
        charges = []
        forced = 0
        labels = {var.name: index for index, var in enumerate(model.proto.variables)}
        for i, (lo, base_hi) in domains.items():
            if lo < first:
                continue
            supports = {}
            here = base_hi <= last
            if not here:
                for load, lag in self.by_job[i].items():
                    cutoff = last + lag
                    release, latest = load_domains[load]
                    if cutoff >= latest:
                        here = True
                        break
                    if cutoff >= release:
                        supports[load] = cutoff
            if here:
                constant += 1
                forced += 1
                continue
            terms = {
                a: t
                for a, t in supports.items()
                if not any(
                    a != b
                    and load_lags.get((b, a), -(10**9)) >= t - u
                    and (load_lags.get((a, b), -(10**9)) < u - t or b < a)
                    for b, u in supports.items()
                )
            }
            if supports and not terms:
                raise ValueError("all source triggers were pruned")
            if terms:
                why = [model.get_bool_var_from_proto_index(labels[f"load_{a}_by_{t}"]) for a, t in terms.items()]
                due = model.new_bool_var(f"valu_{i}_at_{first}_through_{last}")
                for antecedent in why:
                    model.add_implication(antecedent, due)
                model.add_bool_or(why).only_enforce_if(due)
                charges.append(due)
                forced += any(order[a] <= t for a, t in terms.items())
        if forced != conflict["count"]:
            raise ValueError("projected cut did not reproduce its witness")
        model.add(sum(charges) + constant <= conflict["slots"])


def trial(base, data, donor, windows, limit, iterative):
    model, dates, hint, stats = base["build"](data, donor, True)
    source, _, loads, bounds, lags, _, _ = data
    domains = windows.bounds(123)
    remaining = limit
    history = []
    reference = None
    learned = set()
    while remaining > 0:
        solver = cp_model.CpSolver()
        p = solver.parameters
        p.num_workers = 1
        p.random_seed = 0
        p.max_deterministic_time = remaining
        p.max_time_in_seconds = 100
        p.linearization_level = 2
        status = solver.solve(model)
        if status == cp_model.MODEL_INVALID:
            raise ValueError(solver.response_proto.solution_info)
        used = solver.response_proto.deterministic_time
        remaining -= used
        row = {
            "status": solver.status_name(status),
            "spent": used,
            "rows": len(model.proto.constraints),
            "branches": solver.num_branches,
        }
        history.append(row)
        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            print(json.dumps(row), flush=True)
            break
        order = {i: solver.value(dates[i]) for i in loads}
        base["check_assignment"](loads, bounds, lags, order)
        reference = order
        row["calendar"] = {source.variables[i].name: t for i, t in order.items()}
        conflict = windows.violated(domains, order)
        if conflict:
            row["overload"] = conflict
        print(
            json.dumps(
                {
                    **{k: v for k, v in row.items() if k != "calendar"},
                    "overload": {k: v for k, v in conflict.items() if k != "issue_intervals"} if conflict else None,
                }
            ),
            flush=True,
        )
        if not iterative or not conflict:
            break
        which = tuple(conflict["window"])
        if which in learned:
            raise ValueError("candidate violated previously added VALU cut")
        learned.add(which)
        if remaining <= 0:
            break
        windows.cut(model, domains, bounds, lags, conflict, order)
    if reference is not None:
        calendar = {source.variables[i].name: t for i, t in reference.items()}
        relaxed = {str(h): windows.violated(windows.bounds(h), reference) for h in (124, 125)}
    else:
        calendar = None
        relaxed = {}
    return {
        "iterative": iterative,
        "limit": limit,
        "consumed": limit - remaining,
        "history": history,
        "last_calendar": calendar,
        "later_horizon_window_checks": relaxed,
    }


def verify(base, cover_module, data, donor, windows, study, report, archive):
    if report != archive["cover"] or len(archive["arms"]) != 2:
        raise ValueError("unexpected cover or comparison")
    source, _, loads, domains, lags, _, _ = data
    names = {v.name: i for i, v in enumerate(source.variables)}
    window_bounds = windows.bounds(123)
    for iterative, arm in zip((False, True), archive["arms"], strict=True):
        if arm["iterative"] is not iterative or arm["limit"] != 3.0:
            raise ValueError("unexpected separation arm")
        model, *_ = base["build"](data, donor, True)
        history = arm["history"]
        if not history or (not iterative and len(history) != 1):
            raise ValueError("unexpected solver history length")
        if any(not isfinite(row["spent"]) or row["spent"] < 0 for row in history):
            raise ValueError("invalid deterministic work")
        elapsed = sum(record["spent"] for record in history)
        if not isfinite(arm["consumed"]) or abs(elapsed - arm["consumed"]) > 1e-9:
            raise ValueError("deterministic work accounting mismatch")
        used = 0
        learned = [(3, 43)]
        last_calendar = None
        for position, row in enumerate(history):
            if used >= arm["limit"]:
                raise ValueError("solver resumed after exhausting its budget")
            used += row["spent"]
            if row["rows"] != len(model.proto.constraints):
                raise ValueError("recorded row count differs from the rebuilt model")
            if row["status"] not in ("OPTIMAL", "FEASIBLE"):
                if row["status"] not in ("INFEASIBLE", "UNKNOWN") or position != len(history) - 1:
                    raise ValueError("unexpected terminal solver status")
                if "calendar" in row or "overload" in row:
                    raise ValueError("terminal failure must not carry a projected calendar")
                break
            last_calendar = row["calendar"]
            calendar = {names[i]: t for i, t in last_calendar.items()}
            base["check_assignment"](loads, domains, lags, calendar)
            dated = windows.dated_jobs(window_bounds, calendar)
            for first, last in learned:
                if sum(lo >= first and hi <= last for lo, hi, _ in dated) > windows.capacity * (last - first + 1):
                    raise ValueError("candidate exceeds a previously imposed VALU capacity")
            failure = windows.violated(window_bounds, calendar)
            if failure != row.get("overload"):
                raise ValueError("projected order has a different VALU window")
            if position < len(history) - 1:
                if not iterative or failure is None:
                    raise ValueError("unexpected re-solve without a separated VALU conflict")
                learned.append(tuple(failure["window"]))
                windows.cut(model, window_bounds, domains, lags, failure, calendar)
        if last_calendar != arm["last_calendar"]:
            raise ValueError("last calendar does not match the history")
        audits = {str(h): windows.violated(windows.bounds(h), calendar) for h in (124, 125)} if last_calendar else {}
        if audits != arm["later_horizon_window_checks"]:
            raise ValueError("later-horizon VALU checks did not reproduce")
    last = archive["arms"][-1]["last_calendar"]
    order = {names[i]: t for i, t in last.items()}
    flows = {str(h): windows.fixed_order_flow(h, order) for h in (123, 124, 125)}
    if flows != archive["two_sided_flow_checks"]:
        raise ValueError("recorded fixed-order FLOW overload did not reproduce")
    modes = [list(mode) for mode in cover_module["source_difference_extensions"](study, last)]
    if modes != archive["difference_mode_vectors"]:
        raise ValueError("recorded difference modes did not reproduce")
    return {"verified_arms": 2, "final_difference_modes": len(modes), "flow_overload_h123": flows["123"]}


def main():
    args = ArgumentParser(description=__doc__)
    args.add_argument("study", type=Path)
    args.add_argument("hint", type=Path)
    args.add_argument("output", type=Path)
    args.add_argument("--verify", action="store_true")
    config = args.parse_args()
    if not config.verify and (
        not config.output.parent.is_dir() or config.output.exists() or config.output.is_symlink()
    ):
        args.error("expected fresh output path")
    base = run_path(str(config.study / "late-bit-free-load-order/rank.py"))
    raw = config.hint.read_bytes()
    if sha256(raw).hexdigest() != base["DONOR_SHA"]:
        raise ValueError("unexpected archived hint")
    donor = json.loads(gzip.decompress(raw))["original"]
    sys.path.insert(0, str(config.study / "late-bit-load-choice-cover"))
    cover_module = run_path(str(config.study / "late-bit-load-choice-cover/run.py"))
    data, report = cover_module["compile_cover"](config.study, base["geometry"](config.study))
    windows = ValuWindows(config.study, data[0], data[2])
    if config.verify:
        raw_receipt = config.output.read_bytes()
        if raw_receipt.startswith(b"\x1f\x8b"):
            raw_receipt = gzip.decompress(raw_receipt)
        archive = json.loads(raw_receipt)
        print(json.dumps(verify(base, cover_module, data, donor, windows, config.study, report, archive)))
        return
    measured = {"cover": report, "arms": []}
    for iterative in (False, True):
        measured["arms"].append(trial(base, data, donor, windows, 3.0, iterative))
    last = measured["arms"][-1]["last_calendar"]
    if last is not None:
        names = {v.name: i for i, v in enumerate(data[0].variables)}
        order = {names[i]: t for i, t in last.items()}
        measured["two_sided_flow_checks"] = {str(h): windows.fixed_order_flow(h, order) for h in (123, 124, 125)}
        measured["difference_mode_vectors"] = cover_module["source_difference_extensions"](config.study, last)
    with config.output.open("x") as handle:
        json.dump(measured, handle)


if __name__ == "__main__":
    main()
