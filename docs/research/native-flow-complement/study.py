"""Propagate the occupied FLOW window to active outside clocks and their successors."""

import argparse
from collections import Counter, defaultdict, deque
from hashlib import sha256
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
PROOF = HERE.parent / "native-proof-strength"
sys.path.insert(0, str(PROOF))

from choice_lags import add_choice_lags
from cpsat_lab import compare_models
from endpoint import read_model, require, signed_precedences
from flow_shifted_window import (
    CHOICES_NAME,
    DEADLINE,
    SHIFT_NAME,
    construct,
    inspect_source,
    model_copy,
    root_arms,
    wire_digest,
)
from optimizer import MAX, linear, new_var
from prefix import CAPACITY, task_list
from scripts.research.cpsat_schedule_crossover import enabled, verify_assignment

TIGHT = "flow_window_full"
ANCHORS_SHA = "7d7a2dbae8bd35cee3fcf3d0c982edb036c26409076ae15a7e3b5829c60fab5d"


def distances(seeds, edges, values, backwards=False):
    result = dict.fromkeys(seeds, 0)
    queue = deque(result)
    queued = set(result)
    while queue:
        i = queue.popleft()
        queued.remove(i)
        for j, lag in edges.get(i, ()):
            slack = values[i] - values[j] if backwards else values[j] - values[i]
            require(slack >= lag, "positive cycle or invalid unconditional lag")
            candidate = result[i] + lag
            if candidate > result.get(j, -MAX):
                result[j] = candidate
                if j not in queued:
                    queue.append(j)
                    queued.add(j)
    return result


def transfer(source, donor, outsiders):
    """For each other engine, count mandatory successors between the shifted window and M."""
    work = model_copy(source)
    add_choice_lags(work, {i for i, v in enumerate(work.variables) if list(v.domain) == [0, 1]})
    _, _, ordinary, _ = signed_precedences(work)
    edges, reverse = defaultdict(list), defaultdict(list)
    n = len(work.variables)
    for j, terms in ordinary.items():
        if j >= n:
            continue
        for i, lag in terms:
            require(i < n, "mixed signed edge")
            edges[i].append((j, lag))
            reverse[j].append((i, lag))
    goal = source.objective.vars[0]
    opening = distances([i for i, g in outsiders if g is None], edges, donor)
    tail = distances([goal], reverse, donor, backwards=True)
    output = {}
    for engine, capacity in CAPACITY.items():
        if engine == "cumul_flow":
            continue
        jobs = [i for e, i, g in task_list(source) if e == engine and g is None and i in opening and i in tail]
        if not jobs:
            continue
        best = None
        for a in sorted({opening[i] for i in jobs}):
            ends = Counter(tail[i] for i in jobs if opening[i] >= a)
            count = 0
            for b in sorted(ends, reverse=True):
                count += ends[b]
                difference = DEADLINE + a + b + (count + capacity - 1) // capacity
                key = (difference, count, a, b)
                if best is None or key > best:
                    best = key
        difference, count, a, b = best
        members = [i for i in jobs if opening[i] >= a and tail[i] >= b]
        require(len(members) == count and len(set(members)) == count, "unexpected transfer membership")
        output[engine] = dict(
            difference=difference, count=count, from_outside=a, to_makespan=b, first=min(members), total=len(jobs)
        )
    return output


def build():
    raw = read_model(PROOF / "native-control.pb.gz")
    seed = read_model(HERE.parent / "native-middle-shifts/donor-905.json.gz")
    dates = (PROOF / "flow-shifted-window-dates.json").read_bytes()
    require(sha256(dates).hexdigest() == ANCHORS_SHA, "wrong anchor file")
    source, donor, anchors, constants, fmas, eligible, _ = inspect_source(raw, seed, dates)
    _, prior, hint, _, _, binding = construct(raw, seed, dates)
    baseline, _ = root_arms(prior, prior, hint, constants, fmas)
    d = next(i for i, v in enumerate(baseline.variables) if v.name == SHIFT_NAME)
    g = next(i for i, v in enumerate(baseline.variables) if v.name == CHOICES_NAME)
    flows = [(i, h) for e, i, h in task_list(source) if e == "cumul_flow"]
    require(len(flows) == len({i for i, _ in flows}), "multiple unit issues share an original FLOW clock")
    certified = {(i, h) for i, h, _, _ in eligible}
    require(certified <= set(flows), "source FLOW guards differ")
    outside = sorted((i, h) for i, h in flows if (i, h) not in certified)
    require(
        sum(h is None for _, h in outside) == 134
        and sum(h is not None and h < 0 for _, h in outside) == 55
        and len(outside) == 189,
        "unexpected FLOW complement",
    )
    tight = new_var(baseline, TIGHT, 0, 1, 1)
    linear(baseline, "flow_window_zero_slack", [(d, 1), (g, -1)], -11, -11, tight)
    linear(baseline, "flow_window_spare_capacity", [(d, 1), (g, -1)], -10, MAX, ~tight)
    candidate = model_copy(baseline)
    for i, h in outside:
        linear(candidate, "outside_full_flow_window", [(i, 1), (d, -1)], DEADLINE + 1, MAX, tight)
        if h is not None:
            candidate.constraints[-1].enforcement_literal.append(h)
    for values in (hint, donor):
        offset = max(values[i] - limit for i, limit in anchors.items())
        net = sum(values[i] for i in constants) - sum(values[i] for i in fmas)
        flag = int(offset - net == -11)
        require(
            flag == 1
            and min(values[i] - offset for i, h in outside if h is None or enabled([h], values)) >= DEADLINE + 1,
            "active donor FLOW overlaps tight window",
        )
        verify_assignment(candidate, [*values, offset, net, flag])
    bridges = transfer(source, donor, outside)
    names = {
        k: [source.variables[i].name for i, h in outside if (h is None) == mandatory]
        for k, mandatory in (("compulsory", True), ("optional", False))
    }
    return (
        baseline,
        candidate,
        names,
        dict(
            source_sha256=binding["source_sha256"],
            proof_paths_sha256=binding["paths_sha256"],
            outside_sha256=sha256(json.dumps(outside, separators=(",", ":")).encode()).hexdigest(),
            compulsory=134,
            optional=55,
            transfer=bridges,
            baseline_sha256=wire_digest(baseline),
            candidate_sha256=wire_digest(candidate),
        ),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", action="store_true")
    parser.add_argument(
        "--check", action="store_true", help="verify the archived source construction and paired measurement"
    )
    args = parser.parse_args()
    baseline, candidate, names, data = build()
    projections = ["|".join(clocks) for clocks in names.values()]
    if args.check:
        receipt = read_model(HERE / "root-receipt.json.gz")
        require(
            sha256(receipt).hexdigest() == "46621c58156dedc1a8383822ec9ef10e4232c4340eca0baebb56873e7f3b8b36",
            "different archived measurement",
        )
        historical = json.loads(receipt)
        paired = historical.pop("root")
        require(data == historical, "different source reconstruction")
        report = paired["report"]
        require(
            report["projections"] == projections
            and report["fixes"] == {SHIFT_NAME: 0, CHOICES_NAME: 11}
            and report["upper"] == {"makespan": 882}
            and report["stage"] == "root"
            and report["deterministic_budget_per_arm"] == 2,
            "different paired assumptions",
        )
        for arm in ("baseline", "candidate"):
            require(report[arm]["sha256"] == data[arm + "_sha256"], "different measured candidate")
    if args.root:
        trial = compare_models(
            baseline,
            candidate,
            fix={SHIFT_NAME: 0, CHOICES_NAME: 11},
            upper={"makespan": 882},
            project=projections,
            stage="root",
            deterministic_budget=2,
            retain_domains=True,
        )
        data["root"] = dict(report=trial.report, domains=trial.domains)
    print(json.dumps(data, indent=2))


if __name__ == "__main__":
    main()
