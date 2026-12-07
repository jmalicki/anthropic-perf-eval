"""Test a shared normalized rank with every original address output visible."""

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
import json
from pathlib import Path

from ortools.sat.python import cp_model
import z3

from census import discover
from study import MASK, SLOT_LIMITS, VLEN, destination, operands, signed


@dataclass(frozen=True)
class Job:
    engine: str
    width: int
    inputs: tuple


def extract_rank(family):
    # Authenticate the entire rank by its coefficients, without an index
    # convention or an assumption that successive array pointers are related.
    outputs = family["normalized_outputs"]
    private = sorted(((v, signed(c)) for v, c in outputs[-1][1] if c != 1), key=lambda item: item[1])
    bounds = [
        (v, offset, count, scale) for offset, terms in outputs for (v, count, scale) in [_endpoint(terms, private)]
    ]
    return [v for v, _ in private], bounds


def _endpoint(terms, private):
    (base,) = (v for v, c in terms if c == 1)
    coeffs = dict(terms)
    bits = [v for v, _ in private if v in coeffs]
    if not bits or bits != [v for v, _ in private[: len(bits)]]:
        raise ValueError("physical outputs do not share successive bit prefixes")
    factor = signed(coeffs[bits[-1]])
    if any(coeffs[v] != (factor << (len(bits) - k - 1)) & MASK for k, v in enumerate(bits)):
        raise ValueError("physical output does not have an affine rank scale")
    return base, len(bits), factor


def prove(family, bits, endpoints):
    terms = {v for _, affine in family["normalized_outputs"] for v, _ in affine}
    vars_ = {v: z3.BitVec(f"v{v}", 32) for v in terms}
    ranks = [vars_[bits[0]]]
    for bit in bits[1:]:
        ranks.append(2 * ranks[-1] + vars_[bit])
    alternatives = []
    for (old_offset, old_terms), (base, offset, size, factor) in zip(
        family["normalized_outputs"], endpoints, strict=True
    ):
        old = old_offset + sum(c * vars_[v] for v, c in old_terms)
        candidate = ranks[size - 1] * factor + vars_[base] + offset
        alternatives.append(old != candidate)
    solver = z3.Solver()
    solver.add(z3.Or(*alternatives))
    assert solver.check() == z3.unsat


def fixture(source, family):
    ssa = source["ssa_ops"]
    defs = {destination(op): op for op in ssa if op.get("dest")}
    op_by_id = {op["id"]: op for op in ssa}
    aliases = {
        lane: int(vec) for vec, lanes in source["vector_group_lanes"].items() if int(vec) in defs for lane in lanes
    }

    members = {destination(op_by_id[id_]) for id_ in family["members"]}
    output = {}
    for id_ in family["outputs"]:
        var = destination(op_by_id[id_])
        readers = [
            u["cycle"]
            for u in ssa
            if destination(u) not in members and any(aliases.get(x, x) == var for x in operands(u))
        ]
        output[var] = min(readers)
    old = {v: Job(defs[v]["engine"], VLEN, operands(defs[v])) for v in sorted(members)}
    bits, endpoints = extract_rank(family)
    prove(family, bits, endpoints)

    releases = {}

    def include(v):
        owner = aliases.get(v, v)
        producer = defs[owner]
        releases[v] = (producer["cycle"] + 1, 1 if v != owner else VLEN)

    for job in old.values():
        for v in job.inputs:
            if v not in members:
                include(v)
    for v in (*bits, *(base for base, _, _, _ in endpoints)):
        include(v)

    # The canonical equality-rooted vector two is a paid input to
    # the actual doubling FMA. Reuse that exact SSA operand.
    last = op_by_id[family["outputs"][-1]]
    _, two, _ = operands(last)
    assert defs[two]["opcode"] == "+"
    left, right = operands(defs[two])
    assert left == right and defs[left]["opcode"] == "=="
    x, y = operands(defs[left])
    assert x == y
    include(two)

    # Deliberately charge a new literal and broadcast for each required
    # scale. Preserving the old input vector can only make this arm cheaper.
    new = {}
    previous = bits[0]
    rank = [previous]
    for k, bit in enumerate(bits[1:], 2):
        name = ("rank", k)
        new[name] = Job("valu", VLEN, (previous, bit, two))
        previous = name
        rank.append(name)

    for v, (base, offset, size, factor) in zip(output, endpoints, strict=True):
        scale = ("scale", factor)
        raw = ("literal", factor)
        bias = ("bias", base, offset)
        scalar = ("word", base, offset)
        new[raw] = Job("load", 1, ())
        new[scale] = Job("valu", VLEN, (raw,))
        new[scalar] = Job("flow", 1, (base,))
        new[bias] = Job("valu", VLEN, (scalar,))
        new[v] = Job("valu", VLEN, (rank[size - 1], scale, bias))

    last_bit_delays = [
        max(0, releases[bits[size - 1]][0] + 2 - deadline)
        for (_, deadline), (_, _, size, _) in zip(output.items(), endpoints, strict=True)
    ]
    return old, new, releases, output, last_bit_delays


def schedule(old, new, releases, output, arm, budget):
    model = cp_model.CpModel()
    pivot = model.new_bool_var("normalized_rank")
    if arm != "open":
        model.add(pivot == (arm == "forced"))

    end_limit = max(output.values()) + 64
    lag = model.new_int_var(0, end_limit, "maximum_consumer_delay")
    peak = model.new_int_var(1, 256, "scratch_extent")
    ports = defaultdict(list)
    boxes = [[], []]
    versions = {}
    for branch, jobs, on in (("original", old, ~pivot), ("normalized", new, pivot)):
        starts = {v: model.new_int_var(0, end_limit - 1, f"{branch}_{v}") for v in jobs}
        live_end = {
            v: model.new_int_var(1, end_limit, f"{branch}_{v}_last")
            for v in sorted(set(jobs) | (releases.keys() & {x for j in jobs.values() for x in j.inputs}), key=repr)
        }

        for v, task in jobs.items():
            at = starts[v]
            ports[task.engine].append(model.new_optional_fixed_size_interval_var(at, 1, on, f"{branch}:{v}"))
            if v in output:
                model.add(at + 1 <= output[v] + lag).only_enforce_if(on)
                model.add(live_end[v] >= output[v] + lag + 1).only_enforce_if(on)
            for x in task.inputs:
                ready = starts[x] + 1 if x in starts else releases[x][0]
                model.add(at >= ready).only_enforce_if(on)
                model.add(live_end[x] >= at + 1).only_enforce_if(on)

        for v, end in live_end.items():
            start = starts[v] + 1 if v in starts else releases[v][0]
            width = jobs[v].width if v in jobs else releases[v][1]
            extent = model.new_int_var(1, end_limit, f"{branch}_live_{v}")
            address = model.new_int_var(0, 256 - width, f"{branch}_addr_{v}")
            model.add(address + width <= peak).only_enforce_if(on)
            boxes[0].append(model.new_optional_interval_var(start, extent, end, on, f"{branch}_time_{v}"))
            boxes[1].append(model.new_optional_fixed_size_interval_var(address, width, on, f"{branch}_space_{v}"))
        versions[branch] = starts

    for engine, jobs in ports.items():
        model.add_cumulative(jobs, [1] * len(jobs), SLOT_LIMITS[engine])
    model.add_no_overlap_2d(*boxes)
    arithmetic = lambda jobs: sum(j.width for j in jobs.values() if j.engine in ("alu", "valu"))
    base, alternate = arithmetic(old), arithmetic(new)
    model.minimize(1_000_000 * lag + 1000 * (base + (alternate - base) * pivot) + peak)
    cp = cp_model.CpSolver()
    cp.parameters.max_deterministic_time = budget
    cp.parameters.num_workers = 1
    cp.parameters.random_seed = 0
    status = cp.solve(model)
    result = dict(status=cp.status_name(status), deterministic_time=cp.response_proto.deterministic_time)
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        normalized = cp.boolean_value(pivot)
        branch = "normalized" if normalized else "original"
        result.update(
            selected=branch,
            weighted=alternate if normalized else base,
            issues=Counter(j.engine for j in (new if normalized else old).values()),
            worst_consumer_delay=cp.value(lag),
            scratch_extent=cp.value(peak),
            objective=cp.objective_value,
            objective_bound=cp.best_objective_bound,
            ready={v: cp.value(versions[branch][v]) + 1 for v in output},
        )
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ssa", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--budget", type=float, default=2)
    args = parser.parse_args()
    source = json.loads(args.ssa.read_bytes())
    families, _ = discover(source)
    cases = [fixture(source, family) for family in families]
    delays = Counter(max(case[-1]) for case in cases)
    old, new, releases, consumers, _ = cases[0]
    actual = {f: schedule(old, new, releases, consumers, f, args.budget) for f in ("original", "forced", "open")}
    report = dict(
        verified_families=len(cases),
        inferred_endpoints=extract_rank(families[0])[1],
        optimistic_last_bit_delays=delays,
        per_endpoint_delayed_groups=[sum(bool(case[-1][i]) for case in cases) for i in range(len(consumers))],
        example_consumer_ticks=consumers,
        rows=actual,
        normalized_issues_excluding_shared_setup=14,
        original_issues_excluding_shared_setup=len(old),
    )
    args.output.write_text(json.dumps(report, sort_keys=True, indent=2) + "\n")
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
