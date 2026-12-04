"""Replace balanced early-issue groups by a certified optimistic clock count."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import sys

from ortools.sat import cp_model_pb2 as pb

NATIVE = Path(__file__).resolve().parent.parent / "native-proof-strength"
sys.path.insert(0, str(NATIVE))
from endpoint import Issue, WEIGHT, read_model, require, resource_issues, tighten  # noqa: E402
from optimizer import MAX, MIN, add_prefix_work, linear, new_var  # noqa: E402


def representative(issues, ordinary, guarded, hint, variables):
    """Intersect the source-certified lower-bound predecessors of both modes."""
    common = None
    witnesses = {}
    for issue in issues:
        incoming = {source: (lag, None) for source, lag in ordinary.get(issue.start, ()) if lag >= 0}
        incoming.update(
            (source, (lag, issue.guard))
            for source, lag in guarded.get(issue.start, {}).get(issue.guard, ())
            if lag >= 0
        )
        incoming[issue.start] = (0, None)
        common = set(incoming) if common is None else common & incoming.keys()
        witnesses[issue.interval] = incoming
    if not common:
        return None
    # Selection breaks ties by the verified origin of the clock, not by a
    # name-based assumption that it precedes the two modes.
    chosen = max(common, key=lambda i: (hint.get(i, -1), variables[i].name.startswith("shifted_dest_start_"), i))
    return chosen, {index: predecessors[chosen] for index, predecessors in witnesses.items()}


def replace_groups(source, issues, width, bounds, ordinary, guarded):
    candidates = defaultdict(list)
    for issue in issues:
        if issue.resource in WEIGHT and issue.guard is not None:
            key = max(issue.guard, ~issue.guard)
            candidates[key].append(issue)
    hint = dict(zip(source.solution_hint.vars, source.solution_hint.values, strict=True))
    replaced, synthetic, examples = set(), [], []
    eligible_groups = 0
    size_histogram = Counter()
    n = len(source.variables)
    for choice, group in sorted(candidates.items()):
        cost = Counter()
        for issue in group:
            cost[issue.guard] += WEIGHT[issue.resource]
        if cost[choice] != 8 or cost[~choice] != 8 or not any(issue.release < width for issue in group):
            continue
        eligible_groups += 1
        pick = representative(group, ordinary, guarded, hint, source.variables)
        if pick is None:
            continue
        clock, proof = pick
        replaced.update(item.interval for item in group)
        synthetic.append(Issue(-choice - 1, "cumul_valu", clock, None, bounds[clock], -bounds[n + clock]))
        family = source.variables[clock].name
        size_histogram["first_write" if family.startswith("shifted_dest_start_") else "other"] += 1
        if len(examples) < 4:
            examples.append(
                {
                    "choice": source.variables[choice].name,
                    "clock": family,
                    "hint_clock": hint.get(clock),
                    "all_arm_edges": [
                        [source.variables[issue.start].name, lag, guard]
                        for issue in group
                        for lag, guard in [proof[issue.interval]]
                    ],
                }
            )
    return [item for item in issues if item.interval not in replaced] + synthetic, {
        "eligible_balanced_groups": eligible_groups,
        "represented_groups": len(synthetic),
        "exact_fallback_groups": eligible_groups - len(synthetic),
        "representative_families": dict(size_histogram),
        "replaced_potential_intervals": len(replaced),
        "examples": examples,
    }


def add_earliest_work(model, source, issues, width):
    """Count each structurally balanced octet if its actual first issue is early."""
    groups = defaultdict(list)
    for issue in issues:
        if issue.resource in WEIGHT and issue.guard is not None:
            groups[max(issue.guard, ~issue.guard)].append(issue)
    hint = dict(zip(model.solution_hint.vars, model.solution_hint.values, strict=True))
    removed = set()
    early_events = []
    straddles = 0
    overcount = 0
    for choice, group in sorted(groups.items()):
        alu = [issue for issue in group if issue.resource == "cumul_alu"]
        valu = [issue for issue in group if issue.resource == "cumul_valu"]
        if len(alu) != 8 or len(valu) != 1 or not any(issue.release < width for issue in group):
            continue
        shift = alu[0].guard
        if any(issue.guard != shift for issue in alu) or valu[0].guard != ~shift:
            continue
        lanes = [issue.start for issue in alu]
        vector = valu[0].start
        all_hinted = all(i in hint for i in (*lanes, vector, choice))
        shifted = hint[choice] == int(shift >= 0) if all_hinted else None
        neg_min = -min(hint[i] for i in lanes) if all_hinted else None
        lo = -min(source.variables[i].domain[-1] for i in lanes)
        hi = -min(source.variables[i].domain[0] for i in lanes)
        first = new_var(model, f"negative_first_alu_{choice}", lo, hi, neg_min)
        maximum = model.constraints.add(name="negative_first_alu").lin_max
        maximum.target.vars.append(first)
        maximum.target.coeffs.append(1)
        for lane in lanes:
            maximum.exprs.add(vars=[lane], coeffs=[-1])
        early_hint = None
        if all_hinted:
            active = lanes if shifted else [vector]
            count = sum(hint[i] < width for i in active)
            early_hint = count > 0
            if shifted and 0 < count < 8:
                straddles += 1
                overcount += 8 - count
        e = new_var(model, f"active_first_issue_{choice}_lt_{width}", 0, 1, early_hint)
        for lit, event, clock, lower, upper in (
            (shift, e, first, 1 - width, MAX),
            (shift, ~e, first, MIN, -width),
            (~shift, e, vector, MIN, width - 1),
            (~shift, ~e, vector, width, MAX),
        ):
            row = model.constraints.add(name="active_first_issue", enforcement_literal=[lit, event]).linear
            row.vars.append(clock)
            row.coeffs.append(1)
            row.domain.extend((lower, upper))
        early_events.append((e, early_hint))
        removed.update(issue.interval for issue in group)
    subtotal, stats = add_prefix_work(model, [issue for issue in issues if issue.interval not in removed], width)
    model.variables[subtotal].name = f"ungrouped_prefix_core_work_{width}"
    total_hint = stats["hinted_lanes"]
    if total_hint is not None and all(early is not None for _, early in early_events):
        total_hint += 8 * sum(bool(early) for _, early in early_events)
    else:
        total_hint = None
    possible = stats["potential_lanes"] + 8 * len(early_events)
    prefix = new_var(model, f"earliest_prefix_core_work_{width}", 0, possible, total_hint)
    linear(
        model, "total_earliest_prefix_work", [(prefix, 1), (subtotal, -1), *((i, -8) for i, _ in early_events)], 0, 0
    )
    return prefix, {
        "width": width,
        "represented_groups": len(early_events),
        "replaced_potential_intervals": len(removed),
        "potential_lanes": possible,
        "hinted_lanes": total_hint,
        "hint_straddled_alu_groups": straddles,
        "hint_straddle_overcount_lanes": overcount,
        "ungrouped": stats,
    }


def add_direct_work(model, issues, width, *, ports=None):
    """Count exact guarded issues and optionally expose their original per-engine terms."""
    weights = Counter()
    for item in issues:
        if item.resource in WEIGHT and item.guard is not None:
            weights[item.guard] += WEIGHT[item.resource]
    grouped = Counter()
    engine_counts = defaultdict(Counter)
    for item in issues:
        if item.resource not in WEIGHT or item.release >= width:
            continue
        guard = item.guard
        if guard is None or weights[guard] == weights[~guard]:
            key = item.start, guard
            grouped[key] += WEIGHT[item.resource]
            if ports is not None:
                engine_counts[key][item.resource] += 1

    hint = dict(zip(model.solution_hint.vars, model.solution_hint.values, strict=True))
    terms = []
    hinted = 0
    complete = True
    for (clock, guard), weight in sorted(
        grouped.items(), key=lambda item: (item[0][0], item[0][1] is not None, item[0][1] or 0)
    ):
        bit = max(guard, ~guard) if guard is not None else None
        known = clock in hint and (bit is None or bit in hint)
        early = hint[clock] < width and (bit is None or hint[bit] == int(guard >= 0)) if known else None
        e = new_var(model, f"direct_prefix_issue_{clock}_{guard}_lt_{width}", 0, 1, early)
        linear(model, "early_issue_clock", [(clock, 1)], MIN, width - 1, e)
        if guard is None:
            linear(model, "late_mandatory_issue", [(clock, 1)], width, MAX, ~e)
        else:
            model.constraints.add(name="early_issue_requires_presence").bool_or.literals.extend((~e, guard))
            row = model.constraints.add(name="late_active_issue", enforcement_literal=[guard, ~e]).linear
            row.vars.append(clock)
            row.coeffs.append(1)
            row.domain.extend((width, MAX))
        terms.append((e, -weight))
        if ports is not None:
            for engine, issues in engine_counts[clock, guard].items():
                ports.setdefault(engine, []).append((e, issues))
        complete &= known
        if early:
            hinted += weight
    total = new_var(model, f"direct_prefix_core_work_{width}", 0, sum(grouped.values()), hinted if complete else None)
    linear(model, "total_direct_prefix_work", [(total, 1), *terms], 0, 0)
    return total, {
        "width": width,
        "issue_terms": len(terms),
        "guarded_issues": sum(guard is not None for _, guard in grouped),
        "potential_lanes": sum(grouped.values()),
        "hinted_lanes": hinted if complete else None,
    }


def prefix_form(model, raw, width, *, form, ports=None):
    source = pb.CpModelProto.FromString(raw)
    n, rows = len(source.variables), len(source.constraints)
    require(
        model.objective == source.objective
        and len(model.variables) >= n
        and len(model.constraints) >= rows
        and all(source.variables[i] == model.variables[i] for i in range(n))
        and all(source.constraints[i] == model.constraints[i] for i in range(rows)),
        "prefix target differs from the certified source",
    )
    _, _, bounds, ordinary, guarded, conditional = tighten(source)
    issues = resource_issues(source, bounds, conditional)
    grouping = {}
    if form == "first-write":
        issues, grouping = replace_groups(source, issues, width, bounds, ordinary, guarded)
    elif form not in ("exact", "earliest", "direct"):
        raise ValueError(f"invalid prefix form {form}")
    if ports is not None and form != "direct":
        raise ValueError("only direct exact accounting exposes per-engine terms")
    old_variables, old_rows = len(model.variables), len(model.constraints)
    if form == "earliest":
        prefix, stats = add_earliest_work(model, source, issues, width)
    elif form == "direct":
        prefix, stats = add_direct_work(model, issues, width, ports=ports)
    else:
        prefix, stats = add_prefix_work(model, issues, width)
    return prefix, stats | grouping | {
        "new_variables": len(model.variables) - old_variables,
        "new_rows": len(model.constraints) - old_rows,
        "source_sha256": sha256(raw).hexdigest(),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("--width", type=int, default=14)
    args = parser.parse_args()
    raw = read_model(args.model)
    forms = {}
    for form in ("exact", "first-write", "earliest", "direct"):
        model = pb.CpModelProto.FromString(raw)
        _, forms[form] = prefix_form(model, raw, args.width, form=form)
    print(json.dumps(forms, indent=2))


if __name__ == "__main__":
    main()
