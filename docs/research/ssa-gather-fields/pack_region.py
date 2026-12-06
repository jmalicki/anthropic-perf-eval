"""Compare one packed gather use against its source on a shared regional clock."""

import argparse
from collections import Counter, defaultdict
from dataclasses import replace
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path

from packed_placement import KERNEL_SHA, SSA_SHA, Physical, require
from pack_gather_consumers import digest, realize, signatures
from problem import SCRATCH_SIZE, VLEN
from scripts.research.scratch_repack import repack
from solver.control_dispatch.boundary import bounds, check, longest, solve_region
from solver.gather_packing import discover

GROUP = 19961
START, STOP = 487, 503
FMA = "s498_valu_3"


def load_boundary_study():
    path = Path(__file__).resolve().parents[1] / "native-dispatch-boundary-schedule" / "study.py"
    spec = spec_from_file_location("dispatch_boundary_study", path)
    if spec is None or spec.loader is None:
        raise ValueError("cannot load boundary source checker")
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def build_alternative(source, source_tape, narrowed, narrowed_tape, receipt):
    ordinary = Physical(source, source_tape)
    rebound = []
    for op in source["ops"]:
        t, engine, i = ordinary.refs[op["id"]]
        rebound.append({**op, "slot": narrowed_tape[t][engine][i]})
    bound = Physical({**source, "ops": rebound}, narrowed_tape)
    (pack,) = [p for p in discover(narrowed["ssa_ops"], narrowed["vector_group_lanes"]) if p.group == GROUP]
    (row,) = [p for p in receipt["sites"] if p["group"] == GROUP]
    require(
        (receipt["source_sha256"], receipt["kernel_sha256"]) == (SSA_SHA, KERNEL_SHA),
        "packed receipt belongs to different native source",
    )
    require(GROUP in receipt["placements"]["open"]["groups"], "missing packed alternate in open donor")
    choice = row["arms"]["forced"]
    require(
        choice["status"] == "OPTIMAL" and choice["tick"] == 492 and choice["victim"] == [492, "valu", 4],
        "unexpected site witness",
    )
    refs = [ordinary.refs[i] for i in pack.scalars]
    identified_end = max(refs)
    mask = set()
    for ref in refs:
        d = bound.slot(ref)[1]
        mask.update(bound.users[d, ref])
    require(mask == {(498, "valu", 3)}, "packed word has unexpected consumers")
    require(identified_end[0] + 1 == row["source_ready"], "unexpected scalar donor readiness")
    virtual, origins = realize(bound, [(pack, choice)])
    # Exact all-instruction, all-lane check, including memory operand versions.
    expected = signatures(narrowed_tape)
    signatures(virtual, origins, expected)
    alternate, recolor = repack(virtual, source_words=SCRATCH_SIZE + VLEN, budget=SCRATCH_SIZE)
    require(len(alternate) == len(narrowed_tape), "packed source tick count differs")
    return alternate, origins, recolor, dict(group=GROUP, scalars=refs, packed_recipe=choice)


def issue_key(ref, origin):
    if isinstance(origin, tuple):
        return "s%d_%s_%d" % origin
    if len(origin) == 1:
        (old, lane) = origin[0]
        return ("s%d_%s_%d" % old) + f"_split{lane}"
    return "pack_%d_%s_%d" % ref


def stages(study, code, proof, origins):
    result = []
    for t, bundle in enumerate(code):
        stage = []
        for engine, i, slot in study.all_slots(bundle):
            ref = (t, engine, i)
            origin = origins.get(ref, ref)
            op = study.issue(issue_key(ref, origin), engine, slot, origin if isinstance(origin, tuple) else None)
            if study.is_memory(op):
                require(op.orig in proof and op.orig[0] == t and op.orig[1] == engine, "unproved memory origin")
                op = replace(op, memory=("write" if engine == "store" else "read", proof[op.orig]))
            stage.append(op)
        result.append(stage)
    return result


def scratch_hazards(stage_list):
    last = {}
    readers = defaultdict(set)
    hazards = set()
    local = {op.key for stage in stage_list[START:STOP] for op in stage}
    for stage in stage_list:
        pending = {}
        for op in stage:
            for word in op.reads:
                readers[word].add(op.key)
            for word in op.writes:
                pending[word] = op.key
        for word, writer in pending.items():
            if word in last:
                hazards.add(("WAW", last[word], writer))
            hazards.update(("WAR", reader, writer) for reader in readers.pop(word, ()) if reader != writer)
            last[word] = writer
    return {(kind, a, b) for kind, a, b in hazards if a in local or b in local}


def path_to(arm, operations, releases, target):
    incoming = defaultdict(list)
    for a, b, lag in arm.graph.edges:
        if releases[a] + lag == releases[b]:
            incoming[b].append((a, lag))
    path = []
    while releases[target] > arm.release[target]:
        parent, lag = max(incoming[target], key=lambda item: item[1])
        a, b = operations[parent], operations[target]
        path.append(
            {
                "source": a.key,
                "target": b.key,
                "lag": lag,
                "RAW": sorted(a.writes & b.reads),
                "WAR": sorted(a.reads & b.writes),
                "WAW": sorted(a.writes & b.writes),
            }
        )
        target = parent
        require(len(path) < len(operations), "cyclic tight path")
    return {
        "start": operations[target].key,
        "release": START + arm.release[target],
        "edges": list(reversed(path)),
    }


def graph_row(study, stage_list, name):
    arm, operations, exterior = study.graph(stage_list, begin=START, split_end=STOP, name=name)
    check(arm, arm.hint, STOP - START, study.CAPS)
    index = arm.names.index(FMA)
    releases = longest(arm.graph.edges, arm.release)
    tails = longest(arm.graph.edges, arm.tail, reverse=True)
    counts = Counter()
    for op in operations:
        counts.update(dict(op.demand))
    return (
        arm,
        operations,
        {
            "source_fma_tick": START + arm.hint[index],
            "fma_earliest_precedence_only": START + releases[index],
            "fma_tail": tails[index],
            "fma_path": path_to(arm, operations, releases, index),
            "counts": counts,
            "boundary_edges": exterior,
            "issue_edges": len(arm.graph.edges),
            "static_floors": bounds(arm, study.CAPS),
        },
    )


def emit(fixed_tape, operations, dates, finish):
    calendar = [defaultdict(list) for _ in range(finish)]
    for op, tick in zip(operations, dates, strict=True):
        calendar[tick][op.engine].append(op.slot)
    padding = sum(not bundle for bundle in calendar)
    # The machine skips empty dictionaries. Count a harmless self-add on
    # otherwise entirely idle dates if the retained constraints require one.
    concrete = [dict(bundle) if bundle else {"flow": [("add_imm", 0, 0, 0)]} for bundle in calendar]
    return fixed_tape[:START] + concrete + fixed_tape[STOP:], padding


def run(source, source_tape, narrowed, narrowed_tape, receipt, budget, solve):
    study = load_boundary_study()
    alternative, origins, recolor, focus = build_alternative(source, source_tape, narrowed, narrowed_tape, receipt)
    baseline, baseline_recolor = repack(narrowed_tape)
    memory = study.old_addresses(narrowed_tape)
    base_stages = stages(study, baseline, memory, {})
    alt_stages = stages(study, alternative, memory, origins)
    raw_stages = stages(study, narrowed_tape, memory, {})
    for a, b in zip(base_stages[:START] + base_stages[STOP:], alt_stages[:START] + alt_stages[STOP:], strict=True):
        require(
            sorted((o.key, o.engine) for o in a) == sorted((o.key, o.engine) for o in b),
            "a transformed operation crossed the regional cut",
        )
    arms, jobs, rows = {}, {}, {}
    for name, source_stages in (("original", base_stages), ("packed", alt_stages), ("original_raw_static", raw_stages)):
        arms[name], jobs[name], rows[name] = graph_row(study, source_stages, name)
    hazards = {
        "original": scratch_hazards(base_stages),
        "packed": scratch_hazards(alt_stages),
        "original_raw_static": scratch_hazards(raw_stages),
    }
    common = {op.key for stage in base_stages for op in stage} & {op.key for stage in alt_stages for op in stage}
    comparable = {
        name: {edge for edge in edges if edge[1] in common and edge[2] in common} for name, edges in hazards.items()
    }
    for name in rows:
        rows[name]["all_scratch_hazards"] = Counter(edge[0] for edge in hazards[name])
        rows[name]["common_scratch_hazards"] = Counter(edge[0] for edge in comparable[name])
    result = {
        "cut": [START, STOP],
        "budget": budget,
        "focus": focus,
        "graphs": rows,
        "input_tape_sha256": digest(narrowed_tape),
        "normalized_original_sha256": digest(baseline),
        "isolated_alternative_sha256": digest(alternative),
        "repack": {"original": baseline_recolor, "packed": recolor},
        "common_scratch_hazard_delta": {
            "packed_new": Counter(e[0] for e in comparable["packed"] - comparable["original"]),
            "packed_removed": Counter(e[0] for e in comparable["original"] - comparable["packed"]),
            "original_recolor_new": Counter(e[0] for e in comparable["original"] - comparable["original_raw_static"]),
            "original_recolor_removed": Counter(
                e[0] for e in comparable["original_raw_static"] - comparable["original"]
            ),
        },
    }
    if solve:
        output = {}
        for fixed in ("original", "packed", None):
            row, dates = solve_region(
                [arms["original"], arms["packed"]],
                study.CAPS,
                horizon=STOP - START,
                budget=budget,
                fixed=fixed,
                tie_issue=FMA,
            )
            if dates is not None:
                name = row["selected"]
                code, pad = emit(baseline if name == "original" else alternative, jobs[name], dates, row["cycles"])
                row["replays"] = study.replay(narrowed_tape, code)
                row["padding_flow"] = pad
                row["global_cycles"] = START + row["cycles"] + len(narrowed_tape) - STOP
                row["global_fma_tick"] = START + row["tie_tick"]
                mix = (
                    {issue_key(tuple(ref), tuple(ref)) for ref in focus["scalars"]}
                    if name == "original"
                    else {k for k in arms[name].names if k.startswith("pack_")}
                )
                row["witness_mix_ready"] = START + 1 + max(dates[i] for i, k in enumerate(arms[name].names) if k in mix)
                require(all(r["cycles"] == row["global_cycles"] for r in row["replays"]), "physical cycles differ")
                row["tape_sha256"] = digest(code)
                row["clock_sha256"] = digest(list(zip(arms[name].names, dates, strict=True)))
            output[fixed or "open"] = row
        result["physical"] = output
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("source", "kernel", "narrow_ssa", "narrow_tape", "pack_receipt"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--budget", type=float, default=2)
    parser.add_argument("--solve", action="store_true")
    args = parser.parse_args()
    raw_source, raw_kernel = args.source.read_bytes(), args.kernel.read_bytes()
    require(
        (sha256(raw_source).hexdigest(), sha256(raw_kernel).hexdigest()) == (SSA_SHA, KERNEL_SHA),
        "unmatched ordinary source",
    )
    narrow_tape = json.loads(args.narrow_tape.read_bytes())
    require(
        digest(narrow_tape) == "48f4bd6790aa1fb6b8fa4dff667a1d3d9dc13d0064b10435430c4b3f7484681c",
        "unmatched narrowed tape",
    )
    narrowed = json.loads(args.narrow_ssa.read_bytes())
    require(
        sha256(json.dumps(narrowed, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        == "f96e8bd42fc9ef7083f3662749d4544714538ea7e2cb5bb26c792d6a94b3a46b",
        "unmatched narrowed SSA",
    )
    result = run(
        json.loads(raw_source),
        json.loads(raw_kernel)["instrs"],
        narrowed,
        narrow_tape,
        json.loads(args.pack_receipt.read_bytes()),
        args.budget,
        args.solve,
    )
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
