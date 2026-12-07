"""Extract unconditional native terminal resource windows and scan exact lag thresholds."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import sys

from ortools.sat import cp_model_pb2

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "native-proof-strength"))
from endpoint import read_model, require, signed_precedences
from prefix import CAPACITY, task_list
from scripts.research.cpsat_schedule_crossover import (
    hint_values,
    makespan_objective,
    verify_assignment,
)

SOURCE_SHA = "2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7"
RESERVE_SHA = "c1914ff723e6f5fee4d7458cd0f09577a02e7b16927b4e0cc3b05238b8fcb78a"


def analyze(raw, scanner, clocks=()):
    source_sha = sha256(raw).hexdigest()
    require(source_sha in (SOURCE_SHA, RESERVE_SHA), "wrong native source protobuf")
    model = cp_model_pb2.CpModelProto.FromString(raw)
    hint = hint_values(model)
    verify_assignment(model, hint)
    goal = makespan_objective(model)
    n = len(model.variables)
    names = [var.name for var in model.variables]
    _, _, ordinary, _ = signed_precedences(model)
    edges = sorted((origin, target, lag) for target, terms in ordinary.items() if target < n for origin, lag in terms)
    require(all(origin < n for origin, _, _ in edges), "mixed signed coordinates")
    tasks = task_list(model)
    issue = {clock for _, clock, _ in tasks}
    selected = [i for i in sorted(issue) if re.fullmatch(r"c[0-9]+", names[i])]
    if clocks:
        require(len(clocks) == len(set(clocks)), "duplicate requested clock")
        index = {name: i for i, name in enumerate(names) if name}
        require(
            all(clock in index and index[clock] in issue for clock in clocks),
            "requested clock is not an original resource issue",
        )
        selected = [index[name] for name in clocks]

    engines = list(CAPACITY)
    jobs = {engine: sorted(i for e, i, guard in tasks if e == engine and guard is None) for engine in engines}
    require(all(len(set(ids)) == len(ids) for ids in jobs.values()), "duplicate mandatory issue")
    header = [n, goal, len(edges), len(engines), len(selected), int(bool(clocks))]
    wire = [" ".join(map(str, header)), " ".join(map(str, hint))]
    wire.extend(" ".join(map(str, e)) for e in edges)
    wire.extend(" ".join(map(str, [CAPACITY[e], len(jobs[e]), *jobs[e]])) for e in engines)
    wire.extend(map(str, selected))
    output = subprocess.run(
        [str(scanner.resolve())], input="\n".join(wire) + "\n", text=True, check=True, capture_output=True
    ).stdout.splitlines()
    tail_jobs, *rows = output
    terminal_counts = dict(zip(engines, map(int, tail_jobs.split()), strict=True))
    cuts = []
    path_lags = {}
    selected_ids = set(selected)
    for row in rows:
        values = list(map(int, row.split()))
        x, direct, lag, engine, delay, tail, count = values[:7]
        require(x in selected_ids and names[x] not in path_lags, "unexpected scanner clock")
        path_lags[names[x]] = direct
        if engine < 0:
            require(direct == lag, "wrong no-fan bound")
            continue
        e, cap = engines[engine], CAPACITY[engines[engine]]
        require(
            delay + tail + (count - 1) // cap == lag and direct < lag <= hint[goal] - hint[x],
            "native hint or terminal arithmetic rejected a candidate",
        )
        record = dict(
            clock=names[x],
            index=x,
            path_lag=direct,
            lag=lag,
            engine=e,
            delay=delay,
            tail=tail,
            count=count,
            capacity=cap,
            incumbent_latest=hint[goal] - lag,
            incumbent_start=hint[x],
        )
        if clocks:
            details = values[7:]
            triples = list(zip(details[::3], details[1::3], details[2::3], strict=True))
            require(len(triples) == count and len({job for job, _, _ in triples}) == count, "wrong witness issue count")
            for job, dj, tj in triples:
                require(
                    job in jobs[e] and delay <= dj <= hint[job] - hint[x] and tail <= tj <= hint[goal] - hint[job],
                    "wrong terminal window witness",
                )
            record["jobs"] = [dict(clock=names[job], index=job, delay=dj, tail=tj) for job, dj, tj in triples]
        cuts.append(record)

    return dict(
        source_sha256=source_sha,
        source_constraints=len(model.constraints),
        unconditional_edges=len(edges),
        horizon=hint[goal],
        selected_clocks=len(selected),
        clocks_with_path=len(path_lags),
        mandatory_jobs={e: len(ids) for e, ids in jobs.items()},
        tail_proven_jobs=terminal_counts,
        improved_by_engine=dict(sorted(Counter(row["engine"] for row in cuts).items())),
        greatest_gain=max((row["lag"] - row["path_lag"] for row in cuts), default=0),
        requested_path_lags={name: path_lags.get(name) for name in clocks},
        cuts=cuts,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--scanner", type=Path, required=True)
    parser.add_argument("--clock", action="append", default=[])
    args = parser.parse_args()
    print(json.dumps(analyze(read_model(args.source), args.scanner, args.clock), indent=2))
