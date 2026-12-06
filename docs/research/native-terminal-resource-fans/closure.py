"""Iterate absolute releases and makespan-relative tails from five native issue capacities."""

import argparse
from collections import Counter
import gzip
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "native-proof-strength"))
from ortools.sat import cp_model_pb2
from prefix import CAPACITY, task_list
from endpoint import read_model, require, tighten
from scripts.research.cpsat_schedule_crossover import hint_values, makespan_objective, verify_assignment

SOURCE_SHA = "2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7"

from choice_lags import add_choice_lags

RESERVE = "c1914ff723e6f5fee4d7458cd0f09577a02e7b16927b4e0cc3b05238b8fcb78a"


def scan(program, hint, goal, edges, groups, xs):
    header = [len(hint), goal, len(edges), len(groups), len(xs), 0]
    wire = [" ".join(map(str, header)), " ".join(map(str, hint))]
    wire.extend(" ".join(map(str, (a, b, k))) for (a, b), k in edges.items())
    wire.extend(" ".join(map(str, [CAPACITY[e], len(js), *js])) for e, js in groups.items())
    wire.extend(map(str, xs))
    ans = subprocess.run(
        [str(program.resolve())], input="\n".join(wire) + "\n", text=True, capture_output=True, check=True
    )
    lines = ans.stdout.splitlines()
    rows = {}
    requested = set(xs)
    require(len(requested) == len(xs), "duplicate endpoint request")
    for line in lines[1:]:
        x, d, lag, engine, delay, tail, count = map(int, line.split())
        require(x in requested and x not in rows, "unknown or duplicate scanner endpoint")
        require(d <= lag <= hint[goal] - hint[x], "cut excludes original incumbent")
        if engine >= 0:
            require(engine < len(groups), "unknown scanner engine")
            resource = list(groups)[engine]
            require(0 < count <= len(groups[resource]), "wrong mandatory issue count")
            require(lag == delay + tail + (count - 1) // CAPACITY[resource] and lag > d, "invalid native window")
        else:
            require(engine == -1 and d == lag, "unexpected path-only result")
        rows[x] = (d, lag, engine, delay, tail, count)
    return rows


def analyze(raw, program, limit, spacing=1):
    digest = sha256(raw).hexdigest()
    require(digest in (SOURCE_SHA, RESERVE), "unsupported source")
    model = cp_model_pb2.CpModelProto.FromString(raw)
    h = hint_values(model)
    verify_assignment(model, h)
    n = len(model.variables)
    goal = makespan_objective(model)
    origin = n
    h = h + [0]
    groups = {e: [] for e in CAPACITY}
    tasks = task_list(model)
    for e, x, g in tasks:
        if g is None:
            groups[e].append(x)
    require(all(len(xs) == len(set(xs)) for xs in groups.values()), "mandatory clocks must be distinct")
    add_choice_lags(model, {i for i, v in enumerate(model.variables) if list(v.domain) == [0, 1]})
    _, _, b, ordinary, _, _ = tighten(model)
    graph = {}

    def edge(a, c, k):
        graph[a, c] = max(graph.get((a, c), k), k)

    for tgt, terms in ordinary.items():
        if tgt < n:
            for src, lag in terms:
                require(src < n, "mixed signed coordinates")
                edge(src, tgt, lag)
    issue = sorted({i for _, i, _ in tasks})
    xs = [i for i in issue if re.fullmatch(r"c[0-9]+", model.variables[i].name)][::spacing]
    for i in issue:
        edge(origin, i, b[i])
    records = []
    last_lower = {}
    last_tail = {}
    for rnd in range(limit):
        fwd = scan(program, h, goal, graph, groups, [origin, *xs])
        rev = scan(program, [-v for v in h], origin, {(c, a): k for (a, c), k in graph.items()}, groups, [goal, *xs])
        outcome = {}
        new = 0
        for typ, rows, saved in [("tail", fwd, last_tail), ("release", rev, last_lower)]:
            update = {}
            for i, (base, best, e, a, z, count) in rows.items():
                if best <= base:
                    continue
                key = (i, goal) if typ == "tail" else (origin, i)
                if best > graph.get(key, -999999):
                    edge(*key, best)
                    new += 1
                saved[i] = best
                update[i] = (best, base, list(groups)[e], a, z, count)
            outcome[typ] = dict(
                updated=len(update),
                engines=dict(Counter(x[2] for x in update.values())),
                tight=sum(x[0] == (h[goal] - h[i] if typ == "tail" else h[i]) for i, x in update.items()),
            )
        allgap = [(rev[i][1] + fwd[i][1], i) for i in xs if i in rev and i in fwd]
        bridge = max(allgap)
        rec = dict(
            round=rnd + 1,
            added_edges=new,
            **outcome,
            service_global=max(fwd[origin][1], rev[goal][1], bridge[0]),
            global_probes=[fwd[origin], rev[goal]],
            bridge=bridge,
            bridge_donor_tick=h[bridge[1]],
            global_domain_lower=b[goal],
        )
        print(json.dumps(rec), flush=True)
        records.append(rec)
        if not new:
            break
    return dict(
        source_sha256=digest,
        scope=len(xs),
        mandatory={e: len(ids) for e, ids in groups.items()},
        rounds=records,
        selected_releases=last_lower,
        selected_tails=last_tail,
    )


def verify_closure(raw, result):
    source = sha256(raw).hexdigest()
    require(result["source_sha256"] == source, "closure belongs to a different source")
    expected = {
        SOURCE_SHA: ("primary", "b056e8169334d6e2453d070add72c1ee7161e68e6f2b4e28efba3cd7deca6e45"),
        RESERVE: ("reserve", "b2951a80e6e3267d42483082831d853b4e1cb615910c12fa6e114fa9587a2fc0"),
    }
    require(source in expected, "unrecognized source")
    label, digest = expected[source]
    payload = gzip.decompress((HERE / ("closure-" + label + ".json.gz")).read_bytes())
    require(sha256(payload).hexdigest() == digest, "untrusted closure certificate")
    require(
        json.loads(json.dumps(result)) == json.loads(payload),
        "scanner output differs from validated source certificate",
    )


def measurements(raw, receipt):
    verify_closure(raw, receipt)
    from cpsat_lab import compare_models, compare_proof_effort

    reference = cp_model_pb2.CpModelProto.FromString(raw)
    hint = hint_values(reference)
    goal = makespan_objective(reference)
    candidate = cp_model_pb2.CpModelProto()
    candidate.CopyFrom(reference)
    names = []
    for family in ("selected_releases", "selected_tails"):
        release = family == "selected_releases"
        bounds = [(i, k) for i, k in receipt[family].items() if i < len(hint) and i != goal]
        gaps = [(hint[i] if release else hint[goal] - hint[i]) - k for i, k in bounds]
        best = min(gaps)
        for (i, k), gap in zip(bounds, gaps, strict=True):
            if gap != best:
                continue
            names.append(reference.variables[i].name)
            row = candidate.constraints.add(name="service_" + family + "_" + str(i)).linear
            row.vars.extend([i] if release else [goal, i])
            row.coeffs.extend([1] if release else [1, -1])
            row.domain.extend([k, (1 << 63) - 1])
    verify_assignment(candidate, hint)
    print(
        json.dumps(
            {
                "emitted_names": names,
                "candidate_sha256": sha256(candidate.SerializeToString(deterministic=True)).hexdigest(),
            }
        ),
        flush=True,
    )
    for cap in (None, 882):
        pair = compare_models(
            reference,
            candidate,
            stage="root",
            project="(?:" + "|".join(names + ["makespan"]) + ")",
            upper={"makespan": cap} if cap else {},
            deterministic_budget=4,
            retain_domains=True,
        )
        domains = {
            label: {key: dom for group in record["reported_domains"].values() for key, dom in group.items()}
            for label, record in pair.domains.items()
        }
        print(json.dumps({"probe": "free_root", "upper": cap, "report": pair.report, "domains": domains}), flush=True)
    print(
        json.dumps(
            {
                "probe": "original_objective",
                "report": compare_proof_effort(reference, candidate, deterministic_budget=4),
            }
        ),
        flush=True,
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--scanner", type=Path, required=True)
    p.add_argument("--rounds", type=int, default=40)
    p.add_argument("--spacing", type=int, default=1)
    p.add_argument("--measure", action="store_true")
    p.add_argument(
        "--check",
        action="store_true",
        help="verify the complete fixed-point record against the committed source-specific fixture",
    )
    p.add_argument("source", type=Path)
    a = p.parse_args()
    require(a.rounds > 0 and a.spacing > 0, "positive scan limits required")
    raw = read_model(a.source)
    result = analyze(raw, a.scanner, a.rounds, a.spacing)
    if a.check:
        verify_closure(raw, result)
    else:
        print(json.dumps(result), flush=True)
    if a.measure:
        measurements(raw, result)
