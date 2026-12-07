"""Add source-timed ALU/VALU availability counts to an unfrozen native model."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path

from ortools.sat import cp_model_pb2

from central_decision import models, solve
from central_windows import SOURCE
from choice_lags import strengthened_middle_issues
from endpoint import WEIGHT, read_model, require, tighten
from joint_flow import hint_values, replay
from optimizer import MAX, MIN, interior_optional_work, linear, new_var
from prefix import CAPACITY, task_list
from terminal_ancestry_cut import equality_flag

WINDOWS = ((7, 8), (7, 9), (7, 10))


def definitions(model, raw, windows=WINDOWS, explicit_slots=False):
    certificate = json.loads(SOURCE.with_name("global-service-certificate.json").read_text())
    require(
        certificate["source_sha256"] == sha256(raw).hexdigest()
        and certificate["weighted_prefix"]["upper"] == 74
        and certificate["drain"]["three_clock_arithmetic_upper"] == 64
        and certificate["drain"]["required_arithmetic_lanes"] == 52655,
        "missing exact source service capacity certificate",
    )
    slack = 74 + 64 + (882 - 6) * 60 - 52655
    source, issues, _ = strengthened_middle_issues(raw, 882)
    options = interior_optional_work(issues, 3, 879)
    require(len(options) == 323 and set(options.values()) == {8}, "changed optional service ledger")
    _, _, bounds, ordinary, guarded, conditional = tighten(source)
    n = len(source.variables)
    hint = dict(enumerate(hint_values(model))) if model.solution_hint.vars else {}
    original = cp_model_pb2.CpModelProto.FromString(raw)
    goal = original.objective.vars[0]
    if hint:
        short = equality_flag(model, "availability_h882", [(goal, 1)], 882, hint)
    else:
        short = new_var(model, "availability_h882", 0, 1)
        linear(model, "availability_h882_true", [(goal, 1)], 882, 882, short)
        model.constraints.add(name="availability_h882_false", enforcement_literal=[~short]).linear.CopyFrom(
            cp_model_pb2.LinearConstraintProto(vars=[goal], coeffs=[1], domain=[MIN, 881, 883, MAX])
        )
    channels = {}

    def before(clock, tick):
        key = (clock, tick)
        if key not in channels:
            event = new_var(
                model,
                f"availability_c{clock}_le_{tick}",
                0,
                1,
                hint[clock] <= tick if hint else None,
            )
            linear(model, "availability_date_true", [(clock, 1)], MIN, tick, event)
            linear(model, "availability_date_false", [(clock, 1)], tick + 1, MAX, ~event)
            channels[key] = event
            if hint:
                hint[event] = int(hint[clock] <= tick)
        return channels[key]

    if explicit_slots:
        tasks = task_list(source)
        slots = [(engine, tick) for tick in range(6) for engine in ("cumul_load", "cumul_flow")]
        slots.append(("cumul_alu", 6))
        for engine, tick in slots:
            terms = []
            for i, (resource, clock, guard) in enumerate(tasks):
                if resource != engine:
                    continue
                arm = conditional.get(guard, {})
                low = max(bounds[clock], arm.get(clock, bounds[clock]))
                latest = -max(bounds[n + clock], arm.get(n + clock, bounds[n + clock]))
                if not low <= tick <= latest:
                    continue
                conditions = [before(clock, tick), ~before(clock, tick - 1)]
                if guard is not None:
                    conditions.append(guard)
                event = new_var(
                    model,
                    f"local_slot_{i}_is_{tick}",
                    0,
                    1,
                    all(hint[max(j, ~j)] == (j >= 0) for j in conditions) if hint else None,
                )
                for j in conditions:
                    model.constraints.add(name="slot_implies_date").bool_or.literals.extend([~event, j])
                model.constraints.add(name="date_implies_slot").bool_or.literals.extend(
                    [event, *(~j for j in conditions)]
                )
                terms.append((event, 1))
            linear(model, f"explicit_{engine}_slot_{tick}", terms, 0, CAPACITY[engine])
    rows = []
    report = []
    for first, stop in windows:
        work = defaultdict(Counter)
        for issue in issues:
            if issue.resource not in WEIGHT or issue.release >= stop or issue.deadline < first:
                continue
            anchors = {}
            for clock, lag in ordinary.get(issue.start, set()) | guarded.get(issue.start, {}).get(issue.guard, set()):
                if clock < n and clock != issue.start and lag >= 0:
                    deadline = stop - 1 - lag
                    anchors[clock] = min(deadline, anchors.get(clock, deadline))
            if any(bounds[clock] > deadline for clock, deadline in anchors.items()):
                continue
            conditions = []
            if issue.guard is not None:
                conditions.append(issue.guard)
            if bounds[issue.start] < first:
                conditions.append(~before(issue.start, first - 1))
            for clock, deadline in sorted(anchors.items()):
                if -bounds[n + clock] > deadline:
                    conditions.append(before(clock, deadline))
            contribution = WEIGHT[issue.resource]
            if not conditions:
                work[issue.resource][None] += contribution
                continue
            event = new_var(
                model,
                f"available_{issue.interval}_{first}_{stop}",
                0,
                1,
                all(hint[max(i, ~i)] == (i >= 0) for i in conditions) if hint else None,
            )
            for i in conditions:
                model.constraints.add(name="available_implies_prerequisite").bool_or.literals.extend([~event, i])
            model.constraints.add(name="prerequisites_imply_available").bool_or.literals.extend(
                [event, *(~i for i in conditions)]
            )
            work[issue.resource][event] += contribution
        width = stop - first
        required = 60 * width - slack
        for resources in (("cumul_alu",), ("cumul_valu",), ("cumul_alu", "cumul_valu")):
            threshold = required
            terms = [(i, -8) for i in sorted(options)]
            for engine, capacity in (("cumul_alu", 12), ("cumul_valu", 48)):
                if engine in resources:
                    threshold -= work[engine].get(None, 0)
                    terms.extend((i, value) for i, value in work[engine].items() if i is not None)
                else:
                    threshold -= width * capacity
            rows.append((f"availability_{first}_{stop}_{'_'.join(resources)}", terms, threshold, short))
        report.append(
            {
                "window": [first, stop],
                "eligible_alu_terms": len(work["cumul_alu"]),
                "eligible_valu_terms": len(work["cumul_valu"]),
            }
        )
    return rows, report, len(channels)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--budget", type=float, default=2)
    parser.add_argument("--check", action="store_true", help="check source binding and the 883 hint without solving")
    parser.add_argument("--write-model", type=Path, help="export a new unrestricted original-objective proto")
    parser.add_argument("--first-window-only", action="store_true")
    parser.add_argument(
        "--explicit-slots", action="store_true", help="share exact early per-tick issue rows in both arms"
    )
    args = parser.parse_args()
    require(isfinite(args.budget) and args.budget > 0, "need a finite deterministic budget")
    raw = read_model(SOURCE)
    original = cp_model_pb2.CpModelProto.FromString(raw)
    windows = WINDOWS[:1] if args.first_window_only else WINDOWS
    rows, report, channels = definitions(original, raw, windows, args.explicit_slots)
    for name, terms, minimum, guard in rows:
        linear(original, name, terms, minimum, MAX, guard)
    require(not replay(original, hint_values(original))["violations"], "native 883 assignment cannot extend")
    construction = {
        "source_sha256": sha256(raw).hexdigest(),
        "short_windows": report,
        "exact_clock_channels": channels,
        "new_count_rows": len(rows),
        "original_883_hint_replayed": True,
        "explicit_early_slot_rows": args.explicit_slots,
    }
    if args.write_model:
        payload = original.SerializeToString(deterministic=True)
        with args.write_model.open("xb") as stream:
            stream.write(payload)
        construction["exported_model_sha256"] = sha256(payload).hexdigest()
    if args.check or args.write_model:
        print(json.dumps(construction), flush=True)
        return
    support = json.loads(
        SOURCE.parent.parent.joinpath("native-suffix-projection", "central-reduced-startup.json").read_text()
    )
    baseline, _, evidence = models(0, True, support)
    rows, _, _ = definitions(baseline, raw, windows, args.explicit_slots)
    candidate = cp_model_pb2.CpModelProto()
    candidate.CopyFrom(baseline)
    for name, terms, minimum, guard in rows:
        linear(candidate, name, terms, minimum, MAX, guard)
    print(json.dumps(construction | {"probe": evidence}), flush=True)
    for label, model in (("common_availability_definitions", baseline), ("plus_window_service_counts", candidate)):
        print(json.dumps({"arm": label, **solve(model, args.budget)}), flush=True)


if __name__ == "__main__":
    main()
