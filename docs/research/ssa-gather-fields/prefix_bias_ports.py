"""Schedule a read-only prefix with affine scalar values offered on two issue ports."""

import argparse
from collections import defaultdict
import json
from pathlib import Path

from ortools.sat.python import cp_model

from check_bias_prefix import prove

from problem import SCRATCH_SIZE, SLOT_LIMITS
from scripts.kernel_lift import scratch_edges
from scripts.research.affine_select_repack import affine_add, affine_terms, read_json
from scripts.research.constant_issue_repair import checked_ops, instruction_digest
from verification.kernel_dataflow import _execute
from verification.memory_alias import AliasTerms


def prefix_states(terms, bundles):
    """Record values available to instruction selection before each source bundle."""
    scratch = [terms.const(0)] * SCRATCH_SIZE
    before = []
    for bundle in bundles:
        before.append(scratch.copy())
        writes = {}
        for engine, slots in bundle.items():
            for slot in slots:
                if engine == "store":
                    raise ValueError("this study requires a read-only prefix")
                dst, values, _ = _execute(terms, scratch.__getitem__, engine, slot)
                if writes.keys() & set(dst):
                    raise ValueError("simultaneous scratch writes")
                writes.update(zip(dst, values, strict=True))
        for word, value in writes.items():
            scratch[word] = value
    return before


def alu_suppliers(target, resident):
    for value, a in resident.items():
        b = resident.get(affine_add(target, value, -1))
        if b is not None and a <= b:
            yield "+", a, b
        b = resident.get(affine_add(value, target, -1))
        if b is not None:
            yield "-", a, b


def retained_precedence(ops):
    edges, _ = scratch_edges(ops)
    # Preserve faulting read order, including slot order when reads coissue.
    loads = [op.index for op in ops if op.engine == "load" and op.slot[0] != "const"]
    for earlier, later in zip(loads, loads[1:]):
        edges.setdefault((earlier, later), 0)
    return edges


def precedence_witness(ops):
    edges = retained_precedence(ops)
    dates = [0] * len(ops)
    paths = [[op.index] for op in ops]
    for _ in ops:
        changed = False
        for (src, dst), lag in edges.items():
            if dates[src] + lag > dates[dst]:
                dates[dst] = dates[src] + lag
                paths[dst] = [*paths[src], dst]
                changed = True
        if not changed:
            break
    path = paths[dates.index(max(dates))]
    lags = [edges[a, b] for a, b in zip(path, path[1:])]
    return dict(minimum_span=1 + sum(lags), source_operation_indices=path, lags=lags)


def repack(tape, stop, mode, budget, service_bounds=True, price_at=None):
    prefix = tape[:stop]
    total = {
        "+",
        "-",
        "*",
        "&",
        "|",
        "^",
        "<<",
        ">>",
        "<",
        "==",
        "multiply_add",
        "vbroadcast",
        "vselect",
        "select",
        "add_imm",
        "vload",
        "load",
        "load_offset",
        "const",
    }
    if any(slot[0] not in total for row in prefix for slots in row.values() for slot in slots):
        raise ValueError("unsupported prefix operation")
    ops = checked_ops({"instrs": prefix})
    if not ops:
        raise ValueError("prefix must contain an instruction")
    terms = AliasTerms()
    form = affine_terms(terms)
    before = prefix_states(terms, prefix)
    model = cp_model.CpModel()
    upper = len(ops) if mode == "forced" else stop
    horizon = model.new_int_var(1, upper, "prefix_length")
    clock = [model.new_int_var(0, upper - 1, f"t_{op.index}") for op in ops]
    for (src, dst), lag in retained_precedence(ops).items():
        model.add(clock[src] + lag <= clock[dst])

    writers = defaultdict(list)
    for op in ops:
        for word in op.writes:
            writers[word].append(op)

    forms = {}
    for tick in {op.cycle for op in ops if op.slot[0] in ("add_imm", "const")}:
        resident = {}
        for word, term in enumerate(before[tick]):
            resident.setdefault(form(term), word)
        forms[tick] = resident

    options = []
    capacity = defaultdict(list)
    issue_counts = defaultdict(list)
    for op in ops:
        encodings = [(op.engine, op.slot)]
        if mode != "original" and op.slot[0] in ("add_imm", "const"):
            dest = op.slot[1]
            target = (op.slot[-1] & 0xFFFFFFFF, ())
            if op.slot[0] == "add_imm":
                target = affine_add(form(before[op.cycle][op.slot[2]]), target)
            for opcode, a, b in alu_suppliers(target, forms[op.cycle]):
                encodings.append(("alu", [opcode, dest, a, b]))
            if mode == "forced" and len(encodings) > 1:
                encodings.pop(0)
        choices = []
        model.add(clock[op.index] < horizon)
        model.add_hint(clock[op.index], op.cycle)
        for engine, slot in encodings:
            flag = model.new_bool_var("")
            choices.append(flag)
            options.append((op.index, engine, flag, slot))
            interval = model.new_optional_fixed_size_interval_var(clock[op.index], 1, flag, "")
            capacity[engine].append(interval)
            issue_counts[engine].append(flag)
            model.add_hint(flag, int(engine == op.engine))
            if engine != op.engine:
                for word in slot[2:]:
                    earlier = [w for w in writers[word] if w.cycle < op.cycle]
                    if earlier:
                        model.add(clock[earlier[-1].index] < clock[op.index]).only_enforce_if(flag)
                    later = [w for w in writers[word] if w.cycle >= op.cycle]
                    if later and later[0].index != op.index:
                        model.add(clock[op.index] <= clock[later[0].index]).only_enforce_if(flag)
        model.add_exactly_one(choices)
    for engine, intervals in capacity.items():
        model.add_cumulative(intervals, [1] * len(intervals), SLOT_LIMITS[engine])
        if service_bounds:
            model.add(sum(issue_counts[engine]) <= horizon * SLOT_LIMITS[engine])
    model.add_hint(horizon, stop)
    if price_at is None:
        model.minimize(horizon)
    else:
        model.add(horizon <= price_at)
        model.minimize(sum(flag for i, engine, flag, _ in options if engine != ops[i].engine))
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = budget
    status = solver.solve(model)
    receipt = dict(
        arm=mode,
        status=solver.status_name(status),
        bound=solver.best_objective_bound,
        deterministic_time=solver.response_proto.deterministic_time,
        budget=budget,
        service_bounds=service_bounds,
        objective="cycles" if price_at is None else "changed_issues",
        target_prefix=price_at,
    )
    if status not in (cp_model.FEASIBLE, cp_model.OPTIMAL):
        return receipt, None
    bundles = [{} for _ in range(solver.value(horizon))]
    edits = []
    for i, engine, flag, slot in options:
        if solver.value(flag):
            tick = solver.value(clock[i])
            bundles[tick].setdefault(engine, []).append(slot)
            op = ops[i]
            if engine != op.engine:
                edits.append(dict(source=[op.cycle, op.engine, op.slot], selected=[tick, engine, slot]))
    compact = [b for b in bundles if b]
    result = compact + tape[stop:]
    receipt["proof"] = prove(tape, result, stop)
    receipt.update(prefix=len(compact), cycles=len(result), edits=edits, sha256=instruction_digest(result))
    return receipt, result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tape", type=Path)
    parser.add_argument("--stop", type=int, required=True)
    parser.add_argument("--budget", type=float, default=2.0)
    parser.add_argument("--no-service-bounds", action="store_true")
    parser.add_argument("--price-at", type=int, help="minimize changed engine issues with this prefix deadline")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    tape = read_json(args.tape)
    if isinstance(tape, dict):
        tape = tape["instrs"]
    if not 0 < args.stop <= len(tape):
        parser.error("prefix extent outside tape")
    args.out.mkdir(parents=True, exist_ok=False)
    results = []
    for mode in ("original", "forced", "open") if args.price_at is None else ("open",):
        record, result = repack(tape, args.stop, mode, args.budget, not args.no_service_bounds, args.price_at)
        results.append(record)
        if result is not None:
            (args.out / f"{mode}.json").write_text(json.dumps(result))
    witness = precedence_witness(checked_ops({"instrs": tape[: args.stop]}))
    print(
        json.dumps(
            dict(source_sha256=instruction_digest(tape), stop=args.stop, precedence=witness, arms=results), indent=2
        )
    )


if __name__ == "__main__":
    main()
