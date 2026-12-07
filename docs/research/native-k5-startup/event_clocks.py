"""Replace the exact startup projection's tick bins with cumulative unit intervals."""

from collections import defaultdict
from pathlib import Path
from hashlib import sha256
import argparse
import json
import gzip
import importlib.util

from ortools.sat import cp_model_pb2
from ortools.sat.python import cp_model

spec = importlib.util.spec_from_file_location("k5_startup_study", Path(__file__).with_name("study.py"))
startup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(startup)
from cpsat_lab._model import load_model, snapshot, validate_budget
from endpoint import require
from joint_flow import replay
from prefix import CAPACITY
from prefix_idle import check_assignment


def audit_events(proto, source, symbols, width):
    native, bounds, _, _, jobs = source
    clauses = {
        frozenset(r.bool_or.literals) for r in proto.constraints if r.HasField("bool_or") and not r.enforcement_literal
    }
    n = len(native.variables)
    observed = defaultdict(set)
    checked_clocks = set()
    for (i, t), var in symbols["issues"].items():
        observed[i].add(t)
        _, clock, guard = jobs[i]
        lo, hi = max(0, bounds[clock]), min(width, -bounds[n + clock])
        require(lo <= t <= hi and t < width, "issue membership outside date domain")
        bits = symbols["thresholds"]
        if clock not in checked_clocks:
            for s in range(lo, hi - 1):
                require(
                    frozenset([~bits[clock, s].index, bits[clock, s + 1].index]) in clauses,
                    "missing clock monotonicity",
                )
            checked_clocks.add(clock)
        terms = []
        if t < hi:
            terms.append(bits[clock, t].index)
        if t > lo:
            terms.append(~bits[clock, t - 1].index)
        if guard is not None:
            b = symbols["guards"][max(guard, ~guard)].index
            terms.append(b if guard >= 0 else ~b)
        y = var.index
        require(all(frozenset((~y, term)) in clauses for term in terms), "missing forward membership guard")
        require(frozenset([y, *(~term for term in terms)]) in clauses, "missing reverse membership guard")
    for i, (_, clock, _) in enumerate(jobs):
        ticks = range(max(0, bounds[clock]), min(width, 1 - bounds[n + clock]))
        require(observed.get(i, set()) == set(ticks), "source capacity membership incomplete")


def translate(original, source, symbols, width, intervals):
    native, bounds, _, _, tasks = source
    proto = cp_model_pb2.CpModelProto.FromString(snapshot(original))
    audit_events(proto, source, symbols, width)
    require(
        all(r.WhichOneof("constraint") in ("bool_or", "linear") for r in proto.constraints),
        "expected source without constraint-index references",
    )
    bins, job_indices = defaultdict(list), set()
    for (i, t), v in symbols["issues"].items():
        bins[tasks[i][0], t].append(v.index)
        job_indices.add(i)
    expected = {(tuple(sorted(ids)), CAPACITY[e]) for (e, _), ids in bins.items()}
    require(len(expected) == len(bins), "ambiguous capacity bins")
    if intervals:
        retained = []
        found = set()
        for row in proto.constraints:
            lin = row.linear
            if (
                row.HasField("linear")
                and not row.enforcement_literal
                and set(lin.coeffs) == {1}
                and len(lin.domain) == 2
                and lin.domain[0] == -(1 << 63)
            ):
                key = tuple(sorted(lin.vars)), lin.domain[1]
                if key in expected:
                    require(key not in found, "capacity bin repeated")
                    found.add(key)
                    continue
            retained.append(row)
        require(found == expected, "missing an original bin")
        del proto.constraints[:]
        proto.constraints.extend(retained)
    model = load_model(proto)
    date, conjunction, derivations, engines = {}, {}, [], defaultdict(list)

    def lit(i):
        b = model.get_int_var_from_proto_index(max(i, ~i))
        return b if i >= 0 else ~b

    for i in sorted(job_indices):
        engine, clock, guard = tasks[i]
        lo, hi = max(0, bounds[clock]), min(width, -bounds[len(native.variables) + clock])
        require(0 <= lo <= hi <= width and lo < width, "invalid retained issue window")
        if clock not in date:
            d = model.new_int_var(lo, hi, f"date_{clock}")
            bits = [symbols["thresholds"][clock, t].index for t in range(lo, hi)]
            for t, b in zip(range(lo, hi), bits, strict=True):
                model.add(d <= t).only_enforce_if(lit(b))
                model.add(d >= t + 1).only_enforce_if(~lit(b))
            date[clock] = d
            derivations.append((d.index, hi, bits))
        guards = []
        if hi == width:
            guards.append(symbols["thresholds"][clock, width - 1].index)
        if guard is not None:
            b = symbols["guards"][max(guard, ~guard)].index
            guards.append(b if guard >= 0 else ~b)
        key = tuple(guards)
        if len(key) == 2 and key not in conjunction:
            bit = model.new_bool_var(f"present_{i}")
            model.add_bool_and([lit(b) for b in key]).only_enforce_if(bit)
            model.add_bool_or([bit, *(~lit(b) for b in key)])
            derivations.append((bit.index, None, key))
            conjunction[key] = bit
        if intervals:
            if guards:
                p = conjunction[key] if len(key) == 2 else lit(key[0])
                itv = model.new_optional_fixed_size_interval_var(date[clock], 1, p, "")
            else:
                itv = model.new_fixed_size_interval_var(date[clock], 1, "")
            engines[engine].append(itv)
    for engine, members in engines.items():
        model.add_cumulative(members, [1] * len(members), CAPACITY[engine])
    require(not model.validate(), "invalid event formulation")
    return (
        model,
        derivations,
        dict(
            dates=len(date),
            conjunctions=len(conjunction),
            removed_bins=len(bins) if intervals else 0,
            intervals={e: len(js) for e, js in engines.items()},
        ),
    )


def extend(values, derivations):
    full = list(values)
    for i, hi, refs in derivations:
        require(len(full) == i, "unexpected extension order")
        full.append(
            hi - sum(full[b] for b in refs) if hi is not None else int(all(full[max(b, ~b)] == (b >= 0) for b in refs))
        )
    return full


def run(width, budget, outdir, witness_path=None):
    validate_budget(budget)
    original, source, symbols, *_ = startup.build(width, True, True)
    here = Path(__file__).parent
    old, vals = startup.read_hint(here / f"w{width - 1}-witness.json.gz", width)
    hints = {
        v.index: vals[old[f][k].index]
        for f in ("thresholds", "guards", "issues")
        for k, v in symbols[f].items()
        if k in old[f]
    }
    witness = None
    if witness_path is not None or width == 6:
        _, witness = startup.read_hint(witness_path or here / "w6-witness.json.gz", width)
        check_assignment(original, witness)
    if outdir:
        outdir.mkdir()
    for arm in ("bins", "channels", "intervals"):
        model, derivations, extra = original.clone(), [], {}
        if arm != "bins":
            model, derivations, extra = translate(original, source, symbols, width, arm == "intervals")
        if witness is not None:
            proto = cp_model_pb2.CpModelProto.FromString(snapshot(model))
            require(not replay(proto, extend(witness, derivations))["violations"], "witness failed extended model")
            if witness_path is not None:
                extra["replayed_assignment_sha256"] = sha256(witness).hexdigest()
        for i, b in sorted(hints.items()):
            model.add_hint(model.get_int_var_from_proto_index(i), b)
        stats = dict(
            arm=arm,
            width=width,
            source_sha256=startup.SHA,
            query_sha256=sha256(snapshot(model)).hexdigest(),
            hints=len(hints),
            w6_replayed=width == 6 and witness is not None,
            **extra,
        )
        if outdir:
            solver = cp_model.CpSolver()
            p = solver.parameters
            p.max_deterministic_time = budget
            p.num_workers = 1
            p.random_seed = 0
            p.linearization_level = 2
            status = solver.solve(model)
            r = solver.response_proto
            require(status != cp_model.MODEL_INVALID, r.solution_info)
            stats.update(
                status=solver.status_name(status),
                budget=budget,
                deterministic_time=r.deterministic_time,
                branches=r.num_branches,
                conflicts=r.num_conflicts,
                lp_iterations=r.num_lp_iterations,
            )
            if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                full = list(r.solution)
                base = full[: len(original.proto.variables)]
                check_assignment(original, base)
                require(full == extend(base, derivations), "solution differs from unique extension")
                stats["assignment_hex"] = bytes(base).hex()
            with (outdir / f"{arm}.json.gz").open("xb") as f:
                f.write(gzip.compress(json.dumps(stats, sort_keys=True).encode(), mtime=0))
        print(json.dumps({k: v for k, v in stats.items() if k != "assignment_hex"}), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--width", type=int, required=True, choices=[6, 7])
    parser.add_argument("--budget", type=float, default=12)
    parser.add_argument("--replay", type=Path, help="check a complete original witness of the requested width")
    parser.add_argument("--run", type=Path, help="solve into a new directory; omit for static checks")
    args = parser.parse_args()
    run(args.width, args.budget, args.run, args.replay)
