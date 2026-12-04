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
from optimizer import add_prefix_work  # noqa: E402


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


def prefix_form(model, raw, width, *, optimistic):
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
    if optimistic:
        issues, grouping = replace_groups(source, issues, width, bounds, ordinary, guarded)
    old_variables, old_rows = len(model.variables), len(model.constraints)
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
    for label, optimistic in (("exact", False), ("optimistic", True)):
        model = pb.CpModelProto.FromString(raw)
        _, forms[label] = prefix_form(model, raw, args.width, optimistic=optimistic)
    print(json.dumps(forms, indent=2))


if __name__ == "__main__":
    main()
