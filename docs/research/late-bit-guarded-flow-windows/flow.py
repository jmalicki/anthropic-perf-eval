"""Separate bidirectional capacity conflicts in a guarded LOAD calendar."""

from argparse import ArgumentParser
from collections import defaultdict, deque
import gzip
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
from runpy import run_path
import sys

from ortools.sat.python import cp_model
from scripts.research.issue_capacity_windows import _overload

HORIZON = 123
OLD_HINT_SHA = "d8532baf56f42fc58f2cc0b8a77a955cc071427411053e495132b9f1c5791a86"
NEW_HINT_SHA = "40defc5c698b6da0adfd6ea93b8cb23947480348ec179169b187a23724e4c4f7"


class GuardedWindows:
    def __init__(self, source, checker, anchors):
        self.source = source
        self.zero = len(source.variables)
        (self.goal,) = source.objective.vars
        self.facts = checker["differences"](source)
        self.groups = checker["alternatives"](source, 7)
        self.anchors = anchors
        self.engines = {}
        for resource in source.constraints:
            if resource.name not in {"cumul_flow", "cumul_valu"}:
                continue
            row = resource.cumulative
            if not resource.HasField("cumulative") or resource.enforcement_literal or row.capacity.vars:
                raise ValueError("expected constant capacity on an unconditional resource")
            capacity = row.capacity.offset
            jobs = {}
            for index, demand in zip(row.intervals, row.demands, strict=True):
                event = source.constraints[index]
                iv = event.interval
                if (
                    index in jobs
                    or not event.HasField("interval")
                    or demand.vars
                    or demand.offset != 1
                    or list(iv.start.coeffs) != [1]
                    or iv.start.offset != 0
                    or iv.end.vars != iv.start.vars
                    or iv.end.coeffs != iv.start.coeffs
                    or iv.end.offset != 1
                    or iv.size.vars
                    or iv.size.offset != 1
                ):
                    raise ValueError("expected distinct unit issue intervals")
                (clock,) = iv.start.vars
                jobs[index] = (clock, frozenset(event.enforcement_literal))
            self.engines[resource.name] = capacity, jobs
        if set(self.engines) != {"cumul_valu", "cumul_flow"}:
            raise ValueError("missing selected resource")

    @staticmethod
    def mode_requirements(guards):
        return frozenset((0, literal, 0) for literal in guards)

    def graph(self, order, bits):
        known = {v if b == j else ~v for pair, b in zip(self.groups, bits, strict=True) for j, v in enumerate(pair)}
        edges = [
            (u, v, d, self.mode_requirements(guards))
            for guards, facts in self.facts.items()
            if set(guards) <= known
            for u, v, d in facts
        ]
        edges.extend((u, v, d, frozenset()) for u, v, d in self.anchors + [(self.goal, self.zero, -HORIZON)])
        for literal in known:
            clock, value = (literal, 1) if literal >= 0 else (~literal, 0)
            reason = self.mode_requirements([literal])
            edges.extend(((self.zero, clock, value, reason), (clock, self.zero, -value, reason)))
        for load, tick in order.items():
            edges.extend(
                (
                    (self.zero, load, tick, frozenset({(2, load, tick - 1)})),
                    (load, self.zero, -tick, frozenset({(1, load, tick)})),
                )
            )
        return edges, known

    def closure(self, edges, reverse):
        adjacent = defaultdict(list)
        for u, v, d, flags in edges:
            if reverse:
                u, v = v, u
            adjacent[u].append((v, d, flags))
        bound = {self.zero: 0}
        reasons = {self.zero: frozenset()}
        queue = deque([self.zero])
        in_queue = {self.zero}
        while queue:
            a = queue.popleft()
            in_queue.remove(a)
            for b, delay, guard in adjacent[a]:
                value = bound[a] + delay
                if b in bound and value <= bound[b]:
                    continue
                new_reasons = reasons[a] | guard
                if b == self.zero:
                    return None, None, new_reasons
                bound[b] = value
                reasons[b] = new_reasons
                if b not in in_queue:
                    in_queue.add(b)
                    queue.append(b)
        return bound, reasons, None

    @staticmethod
    def relax_load_test(proof, kind, slack):
        relevant = [p for p in proof if p[0] == kind]
        if len(relevant) != 1 or slack == 0:
            return proof
        (original,) = relevant
        _, clock, tick = original
        adjusted = tick + slack if kind == 1 else tick - slack
        return (proof - {original}) | {(kind, clock, adjusted)}

    def check(self, order, modes, selected):
        edges, known = self.graph(order, modes)
        early, lower, contradiction = self.closure(edges, False)
        if contradiction is None:
            neg_late, upper, contradiction = self.closure(edges, True)
        if contradiction is not None:
            return {"kind": "difference_conflict", "requires": sorted(contradiction)}
        for name in selected:
            capacity, jobs = self.engines[name]
            eligible = [(early[i], -neg_late[i], member) for member, (i, guard) in jobs.items() if guard <= known]
            bad = _overload(eligible, capacity)
            if bad is None:
                continue
            first, last, refs = bad
            charges = []
            for member in refs:
                clock, guard = jobs[member]
                r = self.relax_load_test(lower[clock], 2, early[clock] - first)
                d = self.relax_load_test(upper[clock], 1, last + neg_late[clock])
                charges.append(
                    {
                        "interval": member,
                        "earliest": early[clock],
                        "latest": -neg_late[clock],
                        "requires": sorted(r | d | self.mode_requirements(guard)),
                    }
                )
            slots = capacity * (last - first + 1)
            if len(charges) <= slots:
                raise ValueError("not an overloaded mandatory window")
            return {
                "kind": "resource_window",
                "engine": name,
                "window": [first, last],
                "slots": slots,
                "demand": len(charges),
                "charges": charges,
            }
        return None


class RankCutModel:
    def __init__(self, base, data, donor, windows, seed, preloaded, mode_ceiling):
        self.model, self.dates, self.hint, _ = base["build"](data, donor, True)
        self.source, _, self.loads, self.domains, self.lags, _, _ = data
        self.windows = windows
        separator, earlier = preloaded
        known_valu = separator.bounds(HORIZON)
        for row in earlier:
            order = {int(clock[1:]): t for clock, t in row["calendar"].items()}
            proof = separator.violated(known_valu, order)
            if proof != row["overload"]:
                raise ValueError("prior VALU cut did not reproduce from source")
            separator.cut(self.model, known_valu, self.domains, self.lags, proof, order)
        self.vars = {v.name: i for i, v in enumerate(self.model.proto.variables)}
        self.modes = []
        self.presence = {}
        for old, alt in windows.groups:
            b = self.model.new_bool_var(f"physical_mode_{alt}")
            self.modes.append(b)
            self.presence.update({old: ~b, ~old: b, alt: b, ~alt: ~b})
        self.model.add(sum(self.modes) <= mode_ceiling)
        if seed is not None:
            self.model.clear_hints()
            for load, tick in seed.items():
                lo, hi = self.domains[load]
                for cutoff in range(lo, hi):
                    self.model.add_hint(self.load_gate(load, cutoff), int(tick <= cutoff))
        for b in self.modes:
            self.model.add_hint(b, 0)

    def load_gate(self, clock, cutoff):
        lo, hi = self.domains[clock]
        if cutoff < lo:
            return False
        if cutoff >= hi:
            return True
        return self.model.get_bool_var_from_proto_index(self.vars[f"load_{clock}_by_{cutoff}"])

    def required(self, conditions):
        result = {}
        for kind, i, cutoff in conditions:
            if kind == 0:
                bit = self.presence[i]
            else:
                bit = self.load_gate(i, cutoff)
                if kind == 2:
                    bit = not bit if isinstance(bit, bool) else ~bit
            if bit is False:
                raise ValueError("certificate relied on an impossible predicate")
            if bit is not True:
                result[bit.index] = bit
        return [result[k] for k in sorted(result)]

    def add_cut(self, conflict):
        if conflict["kind"] == "difference_conflict":
            self.model.add_bool_or([~lit for lit in self.required(conflict["requires"])])
            return
        first, last = conflict["window"]
        charges = []
        for row in conflict["charges"]:
            terms = self.required(row["requires"])
            if not terms:
                charges.append(1)
            elif len(terms) == 1:
                charges.append(terms[0])
            else:
                due = self.model.new_bool_var(
                    f"certified_{row['interval']}_{first}_{last}_{len(self.model.proto.variables)}"
                )
                self.model.add_bool_and(terms).only_enforce_if(due)
                self.model.add_bool_or([due, *[~lit for lit in terms]])
                charges.append(due)
        self.model.add(sum(charges) <= conflict["slots"])


def validate_seed(base, data, archive):
    envelope = json.loads(gzip.decompress(archive.read_bytes()))
    assignment = envelope["positive_work"]
    source, goal, loads, domains, lags, _, _ = data
    if len(assignment) != len(source.variables) or assignment[goal] != 127:
        raise ValueError("expected the complete original-choice 127 assignment")
    order = {i: 37 + rank // 2 for rank, i in enumerate(sorted(loads, key=lambda i: (assignment[i], i)))}
    try:
        base["check_assignment"](loads, domains, lags, order)
    except ValueError as exc:
        return None, str(exc)
    return order, "127 LOAD ranks satisfy the projected clock hulls"


def measure(base, data, donor, windows, seed, enable_flow, preloaded, mode_ceiling):
    project = RankCutModel(base, data, donor, windows, seed, preloaded, mode_ceiling)
    engines = ("cumul_flow", "cumul_valu") if enable_flow else ("cumul_valu",)
    budget = 4.0
    used = 0.0
    history = []
    last = None
    while used < budget:
        solver = cp_model.CpSolver()
        params = solver.parameters
        params.num_workers = 1
        params.random_seed = 0
        params.linearization_level = 2
        params.max_deterministic_time = budget - used
        params.max_time_in_seconds = 90
        status = solver.solve(project.model)
        if status == cp_model.MODEL_INVALID:
            raise ValueError(solver.response_proto.solution_info)
        spent = solver.response_proto.deterministic_time
        used += spent
        row = {
            "status": solver.status_name(status),
            "spent": spent,
            "branches": solver.num_branches,
            "variables": len(project.model.proto.variables),
            "rows": len(project.model.proto.constraints),
        }
        history.append(row)
        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            print(json.dumps(row), flush=True)
            break
        order = {i: solver.value(project.dates[i]) for i in project.loads}
        base["check_assignment"](project.loads, project.domains, project.lags, order)
        modes = [solver.value(b) for b in project.modes]
        failure = windows.check(order, modes, engines)
        row["calendar"] = {project.source.variables[i].name: t for i, t in order.items()}
        row["modes"] = modes
        row["conflict"] = failure
        last = row
        print(
            json.dumps(
                {
                    **{k: v for k, v in row.items() if k not in ("calendar", "conflict")},
                    "conflict": {k: v for k, v in failure.items() if k != "charges"} if failure else None,
                }
            ),
            flush=True,
        )
        if failure is None or used >= budget:
            break
        project.add_cut(failure)
    diagnostic = None
    if last:
        names = {v.name: i for i, v in enumerate(project.source.variables)}
        candidate = {names[k]: v for k, v in last["calendar"].items()}
        diagnostic = windows.check(candidate, last["modes"], ("cumul_valu", "cumul_flow"))
    return {
        "bidirectional_flow": enable_flow,
        "budget": budget,
        "consumed": used,
        "history": history,
        "final_both_engines": diagnostic,
    }


def canonical(value):
    return json.loads(json.dumps(value))


def respects(conflict, order, known):
    def active(requirements):
        return all(
            i in known if kind == 0 else order[i] <= t if kind == 1 else order[i] > t for kind, i, t in requirements
        )

    if conflict["kind"] == "difference_conflict":
        return not active(conflict["requires"])
    return sum(active(row["requires"]) for row in conflict["charges"]) <= conflict["slots"]


def verify(base, data, donor, windows, seed, preloaded, ceiling, record):
    if len(record["arms"]) != 2:
        raise ValueError("expected two matched separation arms")
    names = {v.name: i for i, v in enumerate(windows.source.variables)}
    stop = []
    for enable_flow, arm in zip((False, True), record["arms"], strict=True):
        if arm["bidirectional_flow"] is not enable_flow or arm["budget"] != 4.0:
            raise ValueError("unexpected budget or ablation arm")
        project = RankCutModel(base, data, donor, windows, seed, preloaded, ceiling)
        engines = ("cumul_flow", "cumul_valu") if enable_flow else ("cumul_valu",)
        used = 0.0
        remembered = []
        latest = None
        for position, row in enumerate(arm["history"]):
            if used >= arm["budget"] or not isfinite(row["spent"]) or row["spent"] < 0:
                raise ValueError("invalid aggregate deterministic work")
            used += row["spent"]
            if row["variables"] != len(project.model.proto.variables) or row["rows"] != len(
                project.model.proto.constraints
            ):
                raise ValueError("recorded model size differs")
            last = position == len(arm["history"]) - 1
            if row["status"] not in ("OPTIMAL", "FEASIBLE"):
                if row["status"] not in ("INFEASIBLE", "UNKNOWN") or not last or "calendar" in row or "conflict" in row:
                    raise ValueError("unexpected terminal status")
                break
            order = {names[k]: v for k, v in row["calendar"].items()}
            base["check_assignment"](project.loads, project.domains, project.lags, order)
            modes = row["modes"]
            if (
                len(modes) != len(windows.groups)
                or any(type(x) is not int or x not in (0, 1) for x in modes)
                or sum(modes) > ceiling
            ):
                raise ValueError("unexpected implementation modes")
            known = {
                lit if bit == i else ~lit
                for pair, bit in zip(windows.groups, modes, strict=True)
                for i, lit in enumerate(pair)
            }
            separator, earlier = preloaded
            dated = separator.dated_jobs(separator.bounds(HORIZON), order)
            for start, end in [(3, 43), *(r["overload"]["window"] for r in earlier)]:
                if sum(lo >= start and hi <= end for lo, hi, _ in dated) > separator.capacity * (end - start + 1):
                    raise ValueError("proposal violates a preloaded VALU cut")
            if any(not respects(cut, order, known) for cut in remembered):
                raise ValueError("proposal violates a previously derived cut")
            conflict = windows.check(order, modes, engines)
            if canonical(conflict) != row["conflict"]:
                raise ValueError("source conflict does not reproduce")
            latest = (order, modes)
            if not last:
                if conflict is None:
                    raise ValueError("continued after a candidate passed all selected checks")
                project.add_cut(conflict)
                remembered.append(conflict)
        if not isfinite(arm["consumed"]) or abs(used - arm["consumed"]) > 1e-9:
            raise ValueError("recorded deterministic work differs")
        final = windows.check(*latest, ("cumul_valu", "cumul_flow")) if latest is not None else None
        if canonical(final) != arm["final_both_engines"]:
            raise ValueError("final two-port audit differs")
        stop.append(arm["history"][-1]["status"])
    example = record.get("optional_flow_example")
    if example is not None:
        first = record["arms"][1]["history"][0]["calendar"]
        order = {names[k]: v for k, v in first.items()}
        bits = [int(k == example["mode"]) for k in range(len(windows.groups))]
        edges, known = windows.graph(order, bits)
        lo, low, conflict = windows.closure(edges, False)
        hi, high, reverse_conflict = windows.closure(edges, True)
        if conflict is not None or reverse_conflict is not None:
            raise ValueError("optional FLOW example is not in a consistent timing graph")
        clock, guards = windows.engines["cumul_flow"][1][example["interval"]]
        actual = {
            "mode": example["mode"],
            "interval": example["interval"],
            "clock": windows.source.variables[clock].name,
            "window": [lo[clock], -hi[clock]],
            "requires": sorted(low[clock] | high[clock] | windows.mode_requirements(guards)),
        }
        if not guards or not guards <= known or canonical(actual) != example:
            raise ValueError("optional FLOW example did not reproduce")
    return {"verified_arms": len(stop), "terminal_statuses": stop, "optional_flow_example": example}


def main():
    a = ArgumentParser(description=__doc__)
    a.add_argument("study", type=Path)
    a.add_argument("hint129", type=Path)
    a.add_argument("hint127", type=Path)
    a.add_argument("output", type=Path)
    a.add_argument("--verify", action="store_true")
    args = a.parse_args()
    if not args.verify and (not args.output.parent.is_dir() or args.output.exists() or args.output.is_symlink()):
        a.error("fresh output required")
    base = run_path(str(args.study / "late-bit-free-load-order/rank.py"))
    raw = args.hint129.read_bytes()
    if sha256(raw).hexdigest() != OLD_HINT_SHA:
        raise ValueError("unexpected hint archive")
    donor = json.loads(gzip.decompress(raw))["original"]
    sys.path.insert(0, str(args.study / "late-bit-load-choice-cover"))
    cover = run_path(str(args.study / "late-bit-load-choice-cover/run.py"))
    data, counts = cover["compile_cover"](args.study, base["geometry"](args.study))
    prior = args.study / "late-bit-load-precedence"
    helper = run_path(str(prior / "check.py"))
    source, anchors, _ = helper["prove"](
        gzip.decompress((args.study / "late-bit-affine-join/open.pb.gz").read_bytes()),
        "open",
        json.loads((prior / "load-122.json").read_text()),
    )
    windows = GuardedWindows(source, helper, anchors)
    mode_study = run_path(str(args.study / "late-bit-flow-mode-price/check.py"))
    archive_loads = json.loads((prior / "load-122.json").read_text())
    _, _, load_proof = helper["prove"](
        gzip.decompress((args.study / "late-bit-affine-join/open.pb.gz").read_bytes()), "open", archive_loads
    )
    pressure = mode_study["pressure_calendar"](source, anchors, load_proof, helper)
    mode_ceiling = (HORIZON - pressure["makespan_intercept"]) // pressure["alternate_cost"]
    prior_windows = args.study / "late-bit-iterative-valu-windows"
    parent = json.loads(gzip.decompress((prior_windows / "receipt.json.gz").read_bytes()))
    if parent["cover"] != counts:
        raise ValueError("prior cover differs from the current model")
    separator = run_path(str(prior_windows / "separate.py"))["ValuWindows"](args.study, source, data[2])
    preloaded = (separator, parent["arms"][1]["history"][:-1])
    hint127 = args.hint127.read_bytes()
    if sha256(hint127).hexdigest() != NEW_HINT_SHA:
        raise ValueError("unexpected 127 hint archive")
    seed, note = validate_seed(base, data, args.hint127)
    if args.verify:
        data_receipt = args.output.read_bytes()
        if data_receipt.startswith(bytes.fromhex("1f8b")):
            data_receipt = gzip.decompress(data_receipt)
        record = json.loads(data_receipt)
        if record["seed"] != note or record["cover"] != counts or record["raw_127_archive_sha"] != NEW_HINT_SHA:
            raise ValueError("receipt input mismatch")
        print(json.dumps(verify(base, data, donor, windows, seed, preloaded, mode_ceiling, record)))
        return
    print(note, flush=True)
    result = {
        "cover": counts,
        "raw_127_archive_sha": sha256(args.hint127.read_bytes()).hexdigest(),
        "seed": note,
        "arms": [],
    }
    for flow in (False, True):
        result["arms"].append(measure(base, data, donor, windows, seed, flow, preloaded, mode_ceiling))
    with args.output.open("x") as handle:
        json.dump(result, handle)


if __name__ == "__main__":
    main()
