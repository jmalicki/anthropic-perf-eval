"""Count compulsory vector/scalar alternatives between selected native landmarks."""

from collections import Counter, defaultdict
from hashlib import sha256
import gzip
import json
from pathlib import Path

from closure import HERE, SOURCE_SHA, add_choice_lags, cp_model_pb2, read_model, require, task_list, tighten
from endpoint import WEIGHT
from global_service import relative_bounds
from prefix import CAPACITY

CLOSURE_SHA = "b056e8169334d6e2453d070add72c1ee7161e68e6f2b4e28efba3cd7deca6e45"
CREDIT_SHA = "51cdfb825f7e919db4989ef9426611ea98cf3a0ba3eec2cab4ad78dff5b74bf7"


def read_credit():
    path = HERE.parent / "native-proof-strength/global-service-certificate.json"
    payload = path.read_bytes()
    require(sha256(payload).hexdigest() == CREDIT_SHA, "unexpected endpoint certificate")
    prior = json.loads(payload)
    require(
        prior["source_sha256"] == SOURCE_SHA and prior["weighted_prefix"]["status"] == "OPTIMAL", "uncertified startup"
    )
    return prior["weighted_prefix"]["upper"], prior["drain"]["three_clock_arithmetic_upper"]


def coord(model, anchor, reverse):
    n = len(model.variables)
    if anchor is None:
        _, _, closed, _, _, cond = tighten(model)
        offset = 0
    else:
        offset, closed, _, _, cond = relative_bounds(model, anchor)

    def value(t):
        _, i, g = t
        j = n + i if reverse else i
        return max(closed[j], cond.get(g, {}).get(j, closed[j])) + (offset if reverse else -offset)

    return value


def engine_credits(events, start, width):
    ready = Counter()
    scores = [0]
    for tick in range(start, start + width):
        weight = 0
        for e, counts in events.items():
            ready[e] += counts[tick]
            issued = min(ready[e], CAPACITY[e])
            ready[e] -= issued
            weight += issued * WEIGHT[e]
        scores.append(scores[-1] + weight)
    return scores


def window(source_name, target_name, mandatory, groups, early, late, global_head, global_tail, credits):
    best = None
    for delay in range(6):
        for tail in (1, 2, 3):
            left = defaultdict(Counter)
            right = defaultdict(Counter)
            mass = 0

            def included(t):
                return early[t] >= delay and late[t] >= tail

            def admit(t):
                left[t[0]][early[t]] += 1
                right[t[0]][late[t]] += 1

            for t in mandatory:
                if included(t):
                    admit(t)
                    mass += WEIGHT[t[0]]
            for v, ss in groups:
                if included(v):
                    lanes = [t for t in ss if included(t)]
                    if lanes:
                        admit(v)
                        mass += len(lanes)
                        for t in lanes:
                            admit(t)
            if not mass:
                continue
            basic = (mass + 59) // 60
            heads = engine_credits(left, delay, 24)
            tails = engine_credits(right, tail, 24)
            for u, head in enumerate(heads):
                if global_head and delay == 0 and u >= 3:
                    head = min(head, credits[0] + 60 * (u - 3))
                for v, drain in enumerate(tails):
                    if u + v > basic:
                        continue
                    if global_tail:
                        drain = min(drain, credits[1] + 60 * max(0, tail + v - 4))
                    score = delay + tail - 1 + u + v + (max(0, mass - head - drain) + 59) // 60
                    if best is None or score > best["lag"]:
                        best = dict(
                            source=source_name,
                            target=target_name,
                            lag=score,
                            guaranteed_lanes=mass,
                            delay=delay,
                            tail=tail,
                            head_width=u,
                            tail_width=v,
                            head_credit=head,
                            tail_credit=drain,
                        )
    return best


def replay():
    raw = read_model(HERE.parent / "native-proof-strength/native-control.pb.gz")
    require(sha256(raw).hexdigest() == SOURCE_SHA, "unexpected source")
    cert = gzip.decompress((HERE / "closure-primary.json.gz").read_bytes())
    require(sha256(cert).hexdigest() == CLOSURE_SHA, "unexpected closure certificate")
    bounds = json.loads(cert)
    model = cp_model_pb2.CpModelProto.FromString(raw)
    n = len(model.variables)
    goal = model.objective.vars[0]
    add_choice_lags(model, {i for i, v in enumerate(model.variables) if list(v.domain) == [0, 1]})
    for side in ("selected_releases", "selected_tails"):
        for idx, k in bounds[side].items():
            i = int(idx)
            if i >= n:
                continue
            r = model.constraints.add().linear
            r.vars.extend([i] if side == "selected_releases" else [goal, i])
            r.coeffs.extend([1] if side == "selected_releases" else [1, -1])
            r.domain.extend([k, (1 << 63) - 1])
    tasks = [t for t in task_list(model) if t[0] in WEIGHT]
    mandatory = [t for t in tasks if t[2] is None]
    by = defaultdict(list)
    for t in tasks:
        if t[2] is not None:
            by[t[2]].append(t)
    groups = [
        (by[~bit][0], ss)
        for bit, ss in by.items()
        if bit >= 0
        and len(ss) == 8
        and all(t[0] == "cumul_alu" for t in ss)
        and len(by.get(~bit, ())) == 1
        and by[~bit][0][0] == "cumul_valu"
    ]
    require(
        len(groups) == 3816 and sum(WEIGHT[t[0]] for t in mandatory) + 8 * len(groups) == 52655,
        "unexpected virtual workload",
    )

    def dates(anchor, reverse):
        f = coord(model, anchor, reverse)
        return {t: f(t) for t in tasks}

    left = dates(None, False)
    right = dates(goal, True)
    credits = read_credit()
    out = []
    for a in [None, 1, 0, 2, 155, 404]:
        early = left if a is None else dates(a, False)
        out.append(
            window(
                "start" if a is None else model.variables[a].name,
                "makespan",
                mandatory,
                groups,
                early,
                right,
                a is None,
                True,
                credits,
            )
        )
    for b in [11002, 11096, 11322, 12025, 12026, 11937]:
        out.append(
            window("start", model.variables[b].name, mandatory, groups, left, dates(b, True), True, False, credits)
        )
    return dict(source_sha256=SOURCE_SHA, virtual_lanes=8 * len(groups), rows=out)


if __name__ == "__main__":
    print(json.dumps(replay(), indent=2))
