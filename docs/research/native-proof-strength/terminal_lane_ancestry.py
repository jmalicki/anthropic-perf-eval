"""Certify native terminal scalar lane paths from the vector siblings of a shifted job."""

from collections import defaultdict, deque

from ortools.sat import cp_model_pb2

from choice_lags import add_choice_lags
from drain import store_paths
from endpoint import WEIGHT, require, resource_issues, signed_precedences
from global_service import relative_bounds


def predecessor_paths(start, targets, ordinary, guarded, modes):
    """Find a positive-lag path to each input through unguarded or selected local mode edges."""
    queue = deque([(start, False)])
    seen = set(queue)
    reached = set()
    while queue and reached != targets:
        clock, positive = queue.popleft()
        if positive and clock in targets:
            reached.add(clock)
        rows = [ordinary.get(clock, ())]
        for literal, edges in guarded.get(clock, {}).items():
            if modes.get(max(literal, ~literal)) == int(literal >= 0):
                rows.append(edges)
        for edges in rows:
            for ancestor, lag in edges:
                state = ancestor, positive or lag > 0
                if lag >= 0 and state not in seen:
                    seen.add(state)
                    queue.append(state)
    return reached


def audit_ancestry(source, goal, choices):
    """Validate relative owner roles and all scalar lane paths under the original source choices."""
    model = cp_model_pb2.CpModelProto()
    model.CopyFrom(source)
    booleans = {i for i, v in enumerate(model.variables) if list(v.domain) == [0, 1]}
    add_choice_lags(model, booleans)
    end, bounds, ordinary, guarded, conditional = relative_bounds(model, goal)
    issues = resource_issues(model, bounds, conditional)
    loads = defaultdict(int)
    for issue in issues:
        if issue.guard is not None:
            loads[issue.guard] += WEIGHT.get(issue.resource, 0)
    core = [i for i in issues if i.resource in WEIGHT and (i.guard is None or loads[i.guard] == loads[~i.guard])]
    require(all(i.deadline <= end - 2 for i in core), "a core clock might issue at the last tick")
    terminal = [i for i in core if i.deadline >= end - 3]
    stores = [i for i in issues if i.resource == "cumul_store"]
    require(all(i.guard is None and i.deadline < end for i in stores), "unsupported conditional or late store")
    paths = store_paths(terminal, stores, ordinary, guarded, end)
    grouped = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    for issue in terminal:
        require(len(paths[issue.interval]) == 1 and issue.guard is not None, "expected one terminal mode and owner")
        ((owner, lag),) = paths[issue.interval].items()
        bit = max(issue.guard, ~issue.guard)
        require((issue.guard >= 0) == (issue.resource == "cumul_alu"), "unexpected terminal mode polarity")
        grouped[owner][bit][issue.resource].append((issue.start, lag))
    expected = set()
    roles = {}
    _, _, raw_ordinary, raw_guarded = signed_precedences(source)
    path_checks = 0
    for owner, groups in sorted(grouped.items()):
        flexible, early = [], []
        for bit, resources in sorted(groups.items()):
            vector = resources["cumul_valu"]
            lanes = resources["cumul_alu"]
            require(len(vector) == 1 and len(lanes) == 8 and len({v for v, _ in lanes}) == 8, "unexpected mode size")
            lag = vector[0][1]
            require(lag in (1, 2) and all(distance == lag for _, distance in lanes), "inconsistent terminal lane lags")
            expected.add((owner, 1, bit))
            if lag == 1:
                flexible.append(bit)
                expected.add((owner, 2, bit))
            else:
                early.append(bit)
        require(len(flexible) == 1 and len(early) == 2, "unexpected terminal group roles")
        bit = flexible[0]
        roles[owner] = {"flexible": bit, "early": early}
        for first, second in ((0, 0), (0, 1), (1, 0)):
            modes = {bit: 1, early[0]: first, early[1]: second}
            inputs = {groups[i]["cumul_valu"][0][0] for i in early if not modes[i]}
            for lane, _ in groups[bit]["cumul_alu"]:
                require(
                    predecessor_paths(lane, inputs, raw_ordinary, raw_guarded, modes) == inputs,
                    "missing positive-lag path from an unshifted sibling to a scalar lane",
                )
                path_checks += len(inputs)
    require(set(choices) == expected, "terminal roles disagree with the original date/shift channel")
    require(len({i for _, _, i in choices}) == 3 * len(roles), "mode shared between terminal owners")
    return roles, path_checks
