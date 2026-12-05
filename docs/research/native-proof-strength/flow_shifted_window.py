"""Lift source-open FLOW deadlines into an all-horizon shifted window row."""

import argparse
from collections import defaultdict
from hashlib import sha256
import heapq
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from choice_lags import add_choice_lags
from cpsat_lab import compare_models
from cpsat_lab._model import validate_budget
from endpoint import read_model, require, signed_precedences
from optimizer import MAX, linear, new_var
from prefix import CAPACITY, task_list
from scripts.research.cpsat_schedule_crossover import enabled, hint_values, verify_assignment

HERE = Path(__file__).resolve().parent
SOURCE_SHA = "2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7"
DONOR_SHA = "176c2acc802369222a73c66c611b72a63f19e958bee7281c74bb723811093e47"
DEADLINE = 670
SHIFT_NAME = "flow_window_max_offset"
CHOICES_NAME = "flow_window_net_choices"
ROOT_STAGE = "root"
ROOT_UPPER = {"makespan": 882, SHIFT_NAME: 0}
ROOT_PROJECTIONS = ("makespan", SHIFT_NAME, CHOICES_NAME)
ROOT_FIXES = {}


def wire_digest(model):
    return sha256(model.SerializeToString(deterministic=True)).hexdigest()


def model_copy(model):
    copied = cp_model_pb2.CpModelProto()
    copied.CopyFrom(model)
    return copied


def source_paths(model, donor, anchors):
    """Traverse unconditional signed rows using donor slack as nonnegative edge costs."""
    work = model_copy(model)
    boolean = {i for i, variable in enumerate(work.variables) if list(variable.domain) == [0, 1]}
    add_choice_lags(work, boolean)
    _, _, ordinary, _ = signed_precedences(work)
    n = len(work.variables)
    reverse = defaultdict(list)
    for target, edges in sorted(ordinary.items()):
        if target < n:
            continue
        for origin, lag in sorted(edges):
            require(origin >= n, "mixed signed coordinates")
            later, earlier = origin - n, target - n
            slack = donor[later] - donor[earlier] - lag
            require(slack >= 0, "verified donor violates unconditional edge")
            reverse[later].append((earlier, slack, lag))

    priority = [(0, i) for i in sorted(anchors)]
    heapq.heapify(priority)
    distances = {i: 0 for i in anchors}
    steps = {}
    while priority:
        cost, current = heapq.heappop(priority)
        if distances[current] != cost:
            continue
        for predecessor, slack, lag in reverse[current]:
            trial = cost + slack
            if predecessor not in distances or trial < distances[predecessor]:
                distances[predecessor] = trial
                steps[predecessor] = current, lag
                heapq.heappush(priority, (trial, predecessor))
    return distances, steps, ordinary


def inspect_source(raw, donor_bytes, anchor_bytes):
    require(sha256(raw).hexdigest() == SOURCE_SHA, "wrong native source digest")
    require(sha256(donor_bytes).hexdigest() == DONOR_SHA, "wrong S905 witness digest")
    source = cp_model_pb2.CpModelProto.FromString(raw)
    donor = json.loads(donor_bytes)
    verify_assignment(source, donor)
    anchor_rows = json.loads(anchor_bytes)["dates"]
    anchors = dict(anchor_rows)
    require(len(anchors) == len(anchor_rows) == 34, "wrong anchor identities")
    original_tasks = task_list(source)
    active_vectors = {
        i for e, i, guard in original_tasks if e == "cumul_valu" and (guard is None or enabled([guard], donor))
    }
    require(
        all(i in active_vectors and 151 <= donor[i] < 879 and upper == donor[i] - 1 for i, upper in anchors.items()),
        "anchor is not a one-tick advance of a donor VALU clock",
    )
    flows = [(i, guard) for engine, i, guard in original_tasks if engine == "cumul_flow"]
    require(
        CAPACITY["cumul_flow"] == 1 and all(source.variables[i].domain[0] >= 0 for i, _ in flows),
        "FLOW intervals must start nonnegatively and use capacity one",
    )

    distances, steps, ordinary = source_paths(source, donor, anchors)
    n = len(source.variables)
    eligible = []
    longest_path = 0
    for i, guard in flows:
        if i not in distances or donor[i] - 1 + distances[i] > DEADLINE:
            continue
        clock, lag, length = i, 0, 0
        while clock in steps:
            parent, edge_lag = steps[clock]
            require((n + parent, edge_lag) in ordinary[n + clock], "path uses an unknown or guarded edge")
            clock, lag, length = parent, lag + edge_lag, length + 1
            require(length <= n, "cyclic FLOW path")
        require(
            clock in anchors
            and anchors[clock] - lag == donor[i] - 1 + distances[i]
            and anchors[clock] - lag <= DEADLINE,
            "invalid anchor-to-FLOW proof",
        )
        eligible.append((i, guard, clock, lag))
        longest_path = max(longest_path, length)

    compulsory = sum(guard is None for _, guard, _, _ in eligible)
    constant = sorted(guard for _, guard, _, _ in eligible if guard is not None and guard >= 0)
    fma = sorted(~guard for _, guard, _, _ in eligible if guard is not None and guard < 0)
    source_constant_flow = {
        g for _, g in flows if g is not None and g >= 0 and source.variables[g].name.startswith("const_choice_")
    }
    require(len({i for i, _, _, _ in eligible}) == len(eligible), "FLOW clock would be counted twice")
    require((compulsory, len(constant), len(fma)) == (459, 33, 201), "wrong FLOW cohort sizes")
    require(
        set(constant) == source_constant_flow
        and len(set(fma)) == len(fma)
        and all(source.variables[i].name.startswith("select_choice_") for i in fma),
        "wrong source FLOW presence guards",
    )
    require(
        all(list(source.variables[i].domain) == [0, 1] for i in (*constant, *fma)),
        "FLOW choices must be source Booleans",
    )
    require(compulsory + len(fma) - (DEADLINE + 1) == -11, "wrong shifted window constant")
    return source, donor, anchors, constant, fma, sorted(eligible), longest_path


def add_offset(model, anchors, hint):
    lower = max(model.variables[i].domain[0] - limit for i, limit in anchors.items())
    upper = max(model.variables[i].domain[-1] - limit for i, limit in anchors.items())
    value = max(hint[i] - limit for i, limit in anchors.items())
    offset = new_var(model, SHIFT_NAME, lower, upper, value)
    row = model.constraints.add(name="flow_window_offset_maximum").lin_max
    row.target.vars.append(offset)
    row.target.coeffs.append(1)
    for clock, limit in sorted(anchors.items()):
        expr = row.exprs.add(offset=-limit)
        expr.vars.append(clock)
        expr.coeffs.append(1)
    return offset


def construct(raw, donor_bytes, anchor_bytes):
    source, donor, anchors, constant, fma, eligible, longest_path = inspect_source(raw, donor_bytes, anchor_bytes)
    hint = hint_values(source)
    baseline = model_copy(source)
    offset = add_offset(baseline, anchors, hint)
    candidate = model_copy(baseline)
    linear(
        candidate,
        "flow_shifted_window_capacity",
        [(offset, 1), *((i, -1) for i in constant), *((i, 1) for i in fma)],
        -11,
        MAX,
    )
    replays = {}
    for name, values in (("source_hint", hint), ("S905", donor)):
        verify_assignment(source, values)
        d = max(values[i] - upper for i, upper in anchors.items())
        g = sum(values[i] for i in constant) - sum(values[i] for i in fma)
        verify_assignment(baseline, [*values, d])
        verify_assignment(candidate, [*values, d])
        replays[name] = dict(offset=d, net_choices=g, makespan=values[source.objective.vars[0]])
    proof = dict(
        source_sha256=SOURCE_SHA,
        donor_sha256=DONOR_SHA,
        anchors_sha256=sha256(anchor_bytes).hexdigest(),
        longest_path=longest_path,
        paths_sha256=sha256(json.dumps(eligible, separators=(",", ":")).encode()).hexdigest(),
        num_anchors=len(anchors),
        num_path_clocks=len(eligible),
        compulsory_flow=459,
        constant_guard_indices=constant,
        select_guard_indices=fma,
        deadline=DEADLINE,
        baseline_sha256=wire_digest(baseline),
        candidate_sha256=wire_digest(candidate),
        verified_donors=replays,
    )
    return baseline, candidate, hint, constant, fma, proof


def root_arms(baseline, candidate, hint, constant, fma):
    # G is a reporting channel added identically in both arms. The native
    # capacity row itself uses the original choice indices directly.
    arms = [model_copy(m) for m in (baseline, candidate)]
    for arm in arms:
        g = new_var(
            arm, CHOICES_NAME, -len(fma), len(constant), sum(hint[i] for i in constant) - sum(hint[i] for i in fma)
        )
        linear(
            arm,
            "flow_window_net_choice_definition",
            [(g, 1), *((i, -1) for i in constant), *((i, 1) for i in fma)],
            0,
            0,
        )
    return arms


def check_root_receipt(root, expected_digests):
    require(isinstance(root, dict), "missing matched root receipt")
    report, domains = root.get("report"), root.get("domains")
    require(isinstance(report, dict) and isinstance(domains, dict), "incomplete matched root receipt")
    require(
        report.get("schema_version") == 1
        and report.get("stage") == ROOT_STAGE
        and report.get("upper") == ROOT_UPPER
        and report.get("fixes") == ROOT_FIXES
        and report.get("projections") == list(ROOT_PROJECTIONS),
        "root query metadata changed",
    )
    validate_budget(report.get("deterministic_budget_per_arm"))
    for label in ("baseline", "candidate"):
        arm_report, arm_domains = report.get(label), domains.get(label)
        require(
            isinstance(arm_report, dict)
            and isinstance(arm_domains, dict)
            and {"input_domains", "reported_domains"} <= arm_domains.keys(),
            f"missing {label} root arm",
        )
        require(arm_report.get("sha256") == expected_digests[label], "root input digest changed")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("donor", type=Path)
    parser.add_argument("--root-budget", type=float, help="run one matched full feasibility root pair")
    parser.add_argument("--check", action="store_true", help="rebuild the archived proof and root input digests")
    args = parser.parse_args(argv)
    if args.root_budget is not None:
        try:
            validate_budget(args.root_budget)
        except ValueError as exc:
            parser.error(str(exc))
    raw, donor_bytes = read_model(args.source), read_model(args.donor)
    anchors = (HERE / "flow-shifted-window-dates.json").read_bytes()
    baseline, candidate, hint, constant, fma, proof = construct(raw, donor_bytes, anchors)
    arms = root_arms(baseline, candidate, hint, constant, fma)
    if args.check:
        receipt = json.loads((HERE / "flow-shifted-window-receipt.json").read_bytes())
        require(proof == receipt["construction"], "reconstructed proof changed")
        expected = {label: wire_digest(arm) for label, arm in zip(("baseline", "candidate"), arms, strict=True)}
        check_root_receipt(receipt.get("root"), expected)
    result = {"construction": proof}
    if args.root_budget is not None:
        paired = compare_models(
            *arms,
            upper=ROOT_UPPER,
            fix=ROOT_FIXES,
            project=ROOT_PROJECTIONS,
            stage=ROOT_STAGE,
            deterministic_budget=args.root_budget,
            retain_domains=True,
        )
        result["root"] = {"report": paired.report, "domains": paired.domains}
    print(json.dumps(result, indent=2), flush=True)


if __name__ == "__main__":
    main()
