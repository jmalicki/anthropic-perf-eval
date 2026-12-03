"""Select packet bias recipes against the incumbent's physical issue calendar."""

from __future__ import annotations

import argparse
from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import groupby
import json
from pathlib import Path
from unicodedata import normalize

from problem import SCRATCH_SIZE, VLEN
from scripts.inspect_schedule import slot_effects
from scripts.kernel_lift import CAP, KOp, scratch_edges
from scripts.research.affine_select_repack import MASK, issue, layouts
from scripts.research.scratch_reuse_distance import trace
from scripts.research.scratch_version_layout import ScratchLayout, verify_versions
from scripts.research.solver_budget import budget_stop
from verification.kernel_dataflow import _WrittenMemory
from verification.memory_alias import AliasTerms, MemLayout
from verification.packet_layout_frame import validate_straight_line_tape


@dataclass(frozen=True)
class Offer:
    bias: int
    first: int
    late_operand: int
    shifted_palette: tuple[int, int]
    early_predicate: tuple[int, ...]
    late_predicate: tuple[int, ...]
    base: tuple[int, ...]


def trace_inputs(code, size=SCRATCH_SIZE):
    ops, _, _, _, operands = trace(code, scratch_size=size)
    refs = iter(operands)
    return ops, [tuple(next(refs) for _ in slot_effects(op.engine, op.slot)[1]) for op in ops]


def writers(refs):
    return tuple(sorted({origin for origin, _ in refs if origin >= 0}))


def full_vector(refs):
    origin = refs[0][0]
    if origin >= 0 and refs == tuple((origin, lane) for lane in range(VLEN)):
        return origin
    return None


def discover(kernel):
    """Prove same-lane predicates and compensate exact palette values in each header."""
    metadata = MemLayout.from_metadata(kernel, require_complete=True)
    if "n_nodes" in kernel and (type(kernel["n_nodes"]) is not int or kernel["n_nodes"] != metadata.n_nodes):
        raise ValueError("n_nodes must agree with forest_height")
    code = kernel["instrs"]
    validate_straight_line_tape(code)
    ops, inputs = trace_inputs(code)
    readers = defaultdict(set)
    for i, operands in enumerate(inputs):
        for refs in operands:
            for j, _ in refs:
                readers[j].add(i)
    states = []
    for layout in layouts(kernel):
        terms = AliasTerms()
        states.append((terms, _WrittenMemory(terms, layout.header()), [terms.const(0)] * SCRATCH_SIZE))

    def constants(base, width):
        uniform = []
        for terms, _, scratch in states:
            values = {terms.const_value(value) for value in scratch[base : base + width]}
            uniform.append(next(iter(values)) if len(values) == 1 else None)
        return tuple(uniform)

    def is_bit_vector(base):
        return all(terms.is_bool(value) for terms, _, scratch in states for value in scratch[base : base + VLEN])

    palette, masks, coefficients, literals = {}, {}, {}, {}
    for _, bundle in groupby(enumerate(ops), key=lambda row: row[1].tick):
        bundle = list(bundle)
        for i, op in bundle:
            name = op.slot[0]
            if (op.engine, name) == ("valu", "multiply_add"):
                coefficients[i] = constants(op.slot[3], VLEN)
                masks[i] = is_bit_vector(op.slot[2])
            elif (op.engine, name) == ("valu", "-"):
                coefficients[i] = (MASK, MASK)
                masks[i] = is_bit_vector(op.slot[3])
            elif (op.engine, name) == ("flow", "vselect"):
                masks[i] = is_bit_vector(op.slot[2])
                coefficients[i] = tuple(constants(base, VLEN) for base in op.slot[3:])
            elif (op.engine, name) == ("flow", "add_imm"):
                left, right = constants(op.slot[2], 1)
                if left is not None and left == right:
                    literals[i] = (left + op.slot[3]) & MASK
        for state in states:
            issue(*state, (op for _, op in bundle))
        for i, op in bundle:
            if op.width == VLEN:
                pair = constants(op.dest, VLEN)
                if None not in pair:
                    palette.setdefault(pair, i)

    offers = {}
    screened = Counter()
    for final, op in enumerate(ops):
        if op.engine != "valu" or op.slot[0] not in ("multiply_add", "-") or not masks[final]:
            continue
        weight = coefficients[final]
        if None in weight or not all(weight):
            continue
        late_operand, addend_operand = (1, 0) if op.slot[0] == "-" else (0, 2)
        first = full_vector(inputs[final][addend_operand])
        if first is None or (ops[first].engine, ops[first].slot[0]) != ("valu", "multiply_add"):
            continue
        bias = full_vector(inputs[first][2])
        if bias is None or (ops[bias].engine, ops[bias].slot[0]) != ("flow", "vselect") or not masks[bias]:
            continue
        # Each lane must have a distinct original packet reload. The final address
        # definition remains available to all other users at its selected time.
        packet_lanes = {
            refs[0][1]
            for reader in readers[final]
            if ops[reader].slot[0] == "vload"
            for refs in inputs[reader]
            if len(refs) == 1 and refs[0][0] == final
        }
        if packet_lanes != set(range(VLEN)):
            continue
        if readers[first] != {final} or readers[bias] != {first}:
            screened["shared_intermediate"] += 1
            continue
        original_palette = coefficients[bias]
        if any(None in pair for pair in original_palette):
            screened["nonuniform_palette"] += 1
            continue
        shifted = tuple(
            tuple((value + delta) & MASK for value, delta in zip(pair, weight, strict=True))
            for pair in original_palette
        )
        if any(pair not in palette for pair in shifted):
            screened["missing_shifted_palette"] += 1
            continue
        offers[final] = Offer(
            bias,
            first,
            late_operand,
            tuple(palette[pair] for pair in shifted),
            writers(inputs[bias][0]),
            writers(inputs[final][late_operand]),
            writers(sum(inputs[first][:2], ())),
        )
    return ops, offers, literals, dict(screened)


def detached_layout(code):
    """Separate unrelated versions while keeping contiguous mixed operands."""
    layout = ScratchLayout(code, SCRATCH_SIZE)
    addresses = {}
    extent = 0
    for root, component in sorted(layout.components.items()):
        addresses[root] = extent
        extent += component.width
    logical = layout.lower(addresses)
    verify_versions(code, logical, SCRATCH_SIZE, extent)
    return layout, addresses, logical, extent


def _recipe_overwrites(ops, offers):
    """Find live-through limits on every word read by a changed recipe."""
    if not offers:
        return {}
    bundles = [defaultdict(list) for _ in range(ops[-1].tick + 1)]
    for op in ops:
        bundles[op.tick][op.engine].append(op.slot)
    _, _, logical, extent = detached_layout(bundles)
    detached, inputs = trace_inputs(logical, extent)
    written = defaultdict(list)
    for i, op in enumerate(detached):
        for word in range(op.dest, op.dest + op.width):
            written[word].append(i)

    def overwrites(base, refs):
        out = set()
        for offset, (origin, _) in enumerate(refs):
            writers_at_word = written[base + offset]
            out.update(writers_at_word[bisect_right(writers_at_word, origin) :])
        return out

    out = {}
    for i, offer in offers.items():
        first, bias, final = detached[offer.first], detached[offer.bias], detached[i]
        complement = overwrites(bias.slot[2], inputs[offer.bias][0])
        for j in offer.shifted_palette:
            complement.update(overwrites(detached[j].dest, [(j, lane) for lane in range(VLEN)]))
        late = overwrites(final.slot[2 + offer.late_operand], inputs[i][offer.late_operand])
        address = overwrites(first.slot[2], inputs[offer.first][0])
        address.update(overwrites(first.slot[3], inputs[offer.first][1]))
        out[i] = complement, late, address
    return out


def _kernel_ops(ops):
    def words(ranges):
        return [word for base, width in ranges for word in range(base, base + width)]

    rows = []
    for i, op in enumerate(ops):
        writes, reads = slot_effects(op.engine, op.slot)
        rows.append(KOp(i, op.tick, op.engine, op.slot, words(reads), words(writes)))
    return rows


def solve(ops, offers, literals, horizon, *, budget, radius=0, count_only=False):
    from ortools.sat.python import cp_model

    model = cp_model.CpModel()
    active = {i: model.new_bool_var(f"bias-{i}") for i in offers}
    retire = {offer.first: active[i] for i, offer in offers.items()}
    literal = {i: model.new_bool_var(f"literal-{i}") for i in literals}
    replaced_bias = {offer.bias: active[i] for i, offer in offers.items()}
    for i, offer in offers.items():
        required = (i, offer.bias, *offer.early_predicate, *offer.late_predicate, *offer.base, *offer.shifted_palette)
        for source in set(required).intersection(retire):
            model.add_implication(active[i], ~retire[source])
        for source in set(offer.shifted_palette).intersection(replaced_bias):
            model.add_implication(active[i], ~replaced_bias[source])

    starts, new_flow = {}, {}
    if count_only:
        usage = Counter(op.engine for op in ops)
        model.add(usage["flow"] + 2 * sum(active.values()) - sum(literal.values()) <= CAP["flow"] * horizon)
        model.add(usage["load"] + sum(literal.values()) <= CAP["load"] * horizon)
    else:
        intervals = defaultdict(list)
        overwrites = _recipe_overwrites(ops, offers)
        for i, op in enumerate(ops):
            if op.engine == "flow" or i in active:
                lo, hi = 0, horizon - 1
            elif radius and op.engine in ("alu", "valu"):
                lo, hi = max(0, op.tick - radius), min(horizon - 1, op.tick + radius)
            else:
                starts[i] = op.tick
                continue
            starts[i] = model.new_int_var(lo, hi, f"tick-{i}")
            model.add_hint(starts[i], op.tick)

        for (s, d), lag in scratch_edges(_kernel_ops(ops))[0].items():
            if isinstance(starts[s], int) and isinstance(starts[d], int):
                if starts[d] < starts[s] + lag:
                    raise ValueError("inconsistent source scratch dependency")
                continue
            model.add(starts[d] >= starts[s] + lag).only_enforce_if([~retire[i] for i in (s, d) if i in retire])

        def reserve(engine, tick, name, enabled=None):
            interval = (
                model.new_fixed_size_interval_var(tick, 1, name)
                if enabled is None
                else model.new_optional_fixed_size_interval_var(tick, 1, enabled, name)
            )
            intervals[engine].append(interval)

        for i, op in enumerate(ops):
            if i in literal:
                reserve("flow", starts[i], f"flow-{i}", ~literal[i])
                reserve("load", starts[i], f"load-{i}", literal[i])
            else:
                reserve(op.engine, starts[i], f"issue-{i}", ~retire[i] if i in retire else None)

        for i, offer in offers.items():
            complement = model.new_int_var(0, horizon - 1, f"complement-{i}")
            join = model.new_int_var(0, horizon - 1, f"join-{i}")
            new_flow[i] = (complement, join)
            for source in (*offer.early_predicate, *offer.shifted_palette):
                model.add(complement >= starts[source] + 1).only_enforce_if(active[i])
            for source in (offer.bias, *offer.late_predicate):
                model.add(join >= starts[source] + 1).only_enforce_if(active[i])
            model.add(join >= complement + 1).only_enforce_if(active[i])
            model.add(starts[i] >= join + 1).only_enforce_if(active[i])
            for source in offer.base:
                model.add(starts[i] >= starts[source] + 1).only_enforce_if(active[i])
            for read, following in zip((complement, join, starts[i]), overwrites[i], strict=True):
                for writer in sorted(following):
                    enabled = [active[i]]
                    if writer in retire:
                        enabled.append(~retire[writer])
                    if writer in replaced_bias:
                        enabled.append(~replaced_bias[writer])
                    model.add(read <= starts[writer]).only_enforce_if(enabled)
            reserve("flow", complement, f"complement-issue-{i}", active[i])
            reserve("flow", join, f"join-issue-{i}", active[i])
        for engine, uses in intervals.items():
            model.add_cumulative(uses, [1] * len(uses), CAP[engine])

    for flag in (*active.values(), *literal.values()):
        model.add_hint(flag, 0)
    weight = max(16, len(literal) + 1)
    model.maximize(weight * sum(active.values()) - sum(literal.values()))
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.interleave_search = True
    solver.parameters.max_deterministic_time = budget
    backstop = 180
    solver.parameters.max_time_in_seconds = backstop
    status = solver.solve(model)
    label = solver.status_name(status)
    feasible = status in (cp_model.OPTIMAL, cp_model.FEASIBLE)
    used = solver.response_proto.deterministic_time
    selected = [i for i, flag in active.items() if feasible and solver.value(flag)]
    loads = [i for i, flag in literal.items() if feasible and solver.value(flag)]
    result = dict(
        status=label,
        deterministic_time=used,
        budget=budget,
        branches=solver.num_branches,
        stop=budget_stop(label, used, budget, solver.wall_time, backstop),
        selected=selected,
        literal_loads=loads,
        arithmetic_credit=VLEN * len(selected),
        count_only=count_only,
        radius=radius,
        objective=solver.objective_value if feasible else None,
        bound=solver.best_objective_bound,
    )
    if selected and not count_only:
        result["calendar"] = [tick if isinstance(tick, int) else solver.value(tick) for tick in starts.values()]
        result["added_flow"] = {i: tuple(solver.value(v) for v in new_flow[i]) for i in selected}
    return result


def _check_paths(source, destinations):
    paths = (source, *destinations)
    keys = {normalize("NFC", str(path.resolve())).casefold() for path in paths}
    if len(keys) != len(paths):
        raise ValueError("source, report and output must be distinct files")
    for path in destinations:
        if path.exists() or path.is_symlink():
            raise ValueError(f"refusing to overwrite {path}")


def _create_json(path, data, **options):
    with path.open("x") as handle:
        json.dump(data, handle, **options)
        handle.write("\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--count-only", action="store_true")
    parser.add_argument("--no-literals", action="store_true")
    parser.add_argument("--radius", type=int, choices=range(3), default=0)
    parser.add_argument("--deterministic-time", type=float, default=3.0)
    parser.add_argument("--full-recolor", action="store_true")
    args = parser.parse_args()
    destinations = (args.report,) if args.out is None else (args.report, args.out)
    try:
        _check_paths(args.source, destinations)
    except ValueError as exc:
        parser.error(str(exc))
    if args.count_only == (args.out is not None):
        parser.error("provide --out for calendar solves and omit it with --count-only")
    if not 0 < args.deterministic_time < float("inf"):
        parser.error("--deterministic-time must be positive and finite")
    try:
        kernel = json.loads(args.source.read_bytes())
        ops, offers, literals, screened = discover(kernel)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    if args.no_literals:
        literals = {}
    result = solve(
        ops,
        offers,
        literals,
        len(kernel["instrs"]),
        budget=args.deterministic_time,
        radius=args.radius,
        count_only=args.count_only,
    )
    result.update(offers=len(offers), eligible_literal_loads=len(literals), screened=screened)
    if args.out is not None:
        from scripts.research.joint_packet_bias_lower import materialize

        compiled = kernel
        result.update(materialized=False, emitted_arithmetic_credit=0)
        if result["selected"]:
            try:
                compiled, receipt = materialize(kernel, offers, literals, result, full_recolor=args.full_recolor)
                result.update(materialized=True, emitted_arithmetic_credit=result["arithmetic_credit"], **receipt)
            except ValueError as exc:
                result["refusal"] = str(exc)
        _create_json(args.out, compiled, separators=(",", ":"))
    _create_json(args.report, result, indent=2)
    print({key: value for key, value in result.items() if key not in ("calendar", "added_flow")})


if __name__ == "__main__":
    main()
