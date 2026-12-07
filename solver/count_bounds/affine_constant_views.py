"""Construct checked overlapping coefficient windows for paired affine vector arms."""

import argparse
from collections import Counter, defaultdict
from copy import deepcopy
from itertools import product
import hashlib
import json
from pathlib import Path

from problem import SCRATCH_SIZE, SLOT_LIMITS, VLEN
from scripts.address_forms_producer import _G, _vid
from scripts.inspect_schedule import slot_effects, slot_ints
from verification.kernel_dataflow import Terms, _execute, check, format_report

from .providers import Port, Problem, Provider, Setup, Work, solve


def families(graph):
    """Group x*m+b pairs with a common x and a sole, commutative XOR join."""
    facts = _G(graph)
    found = defaultdict(list)
    for join in graph["ssa_ops"]:
        if (join["engine"], join["opcode"]) != ("valu", "^"):
            continue
        arms = []
        for operand in join["srcs"]:
            v = _vid(operand)
            op = facts.def_of.get(v)
            if not op or op["opcode"] != "multiply_add" or len(facts.readers[v]) != 1:
                break
            if any(facts.readers[lane] for lane in facts.lanes.get(v, ())):
                break
            x, m, b = map(_vid, op["srcs"])
            position = 3  # physical FMA (opcode, dest, x, m, b)
            if facts.const(x) is not None:
                x, m, position = m, x, 2
            if facts.const(m) is None or facts.const(b) is None or facts.const(x) is not None:
                break
            arms.append(((facts.const(m), facts.const(b)), x, op["id"], position, m, b))
        if len(arms) == 2 and arms[0][1] == arms[1][1] and arms[0][0] != arms[1][0]:
            arms.sort()
            found[tuple(arm[0] for arm in arms)].append(arms)
    return facts, found


def fixed_slots(graph, program):
    lows = {op["id"]: op for op in graph["ops"]}

    def locate(oid):
        low = lows.get(oid)
        if low is None:
            raise ValueError("lowered operation has no retained physical identity")
        pc, engine, slot = low["cycle"], low["engine"], slot_ints(low["slot"])
        matches = [i for i, physical in enumerate(program[pc].get(engine, ())) if physical == slot]
        if len(matches) != 1:
            raise ValueError("physical operation is missing or ambiguous")
        return pc, engine, matches[0]

    return locate


def cut(facts, pairs, locate, program):
    new_operands, removed = {}, set()
    arms = {arm[2] for pair in pairs for arm in pair}
    coefficients = set()
    for pair in pairs:
        for phase, (_, _, oid, pos, m, b) in enumerate(pair):
            new_operands[locate(oid)] = (pos, phase)
            coefficients.update((m, b))
    for v in sorted(coefficients):
        producer = facts.def_of[v]
        if any(r["id"] not in arms for r in facts.readers[v]) or any(
            facts.readers[lane] for lane in facts.lanes.get(v, ())
        ):
            raise ValueError("coefficient has other readers")
        key = locate(producer["id"])
        pc, engine, i = key
        opcode = producer["opcode"]
        if (
            engine != "valu"
            or program[pc][engine][i][0] != opcode
            or opcode not in ("vbroadcast", "multiply_add")
            or facts.const(v) is None
        ):
            raise ValueError("coefficient has no removable uniform producer")
        removed.add(key)
        if opcode == "vbroadcast":
            source = _vid(producer["srcs"][0])
            if source in facts.def_of and len(facts.readers[source]) == 1:
                literal = locate(facts.def_of[source]["id"])
                pc, engine, i = literal
                if program[pc][engine][i][0] in ("const", "add_imm"):
                    removed.add(literal)
    return new_operands, removed


def compact(program, substitutions, removed):
    """Compact surviving scratch positions in order. Every vector view stays contiguous."""
    body, band, _ = _compact(program, substitutions, removed)
    return body, band


def _compact(program, substitutions, removed):
    used = {0}
    surviving = []
    for pc, bundle in enumerate(program):
        for engine, slots in bundle.items():
            for index, slot in enumerate(slots):
                key = pc, engine, index
                if key in removed:
                    continue
                if (
                    engine not in {"alu", "valu", "load", "store", "flow"}
                    or slot[0] == "load_offset"
                    or (engine == "flow" and slot[0] not in {"add_imm", "select", "vselect", "pause", "halt"})
                ):
                    raise ValueError("compaction requires modeled straight-line physical scratch operands")
                if slot[0] == "halt" and pc + 1 != len(program):
                    raise ValueError("fixed issue counts require every measured bundle to execute")
                writes, reads = slot_effects(engine, slot)
                if key in substitutions:
                    mul_pos, _ = substitutions[key]
                    reads = [rng for i, rng in enumerate(reads) if i + 2 not in (mul_pos, 4)]
                for address, width in writes + reads:
                    used.update(range(address, address + width))
                surviving.append((key, slot))
    mapping = {old: new for new, old in enumerate(sorted(used))}
    band = len(mapping)
    if band + 2 * (VLEN + 1) > SCRATCH_SIZE:
        raise ValueError("remaining physical views leave insufficient space for both coefficient windows")
    rebuilt = [{} for _ in program]
    for key, slot in surviving:
        pc, engine, _ = key
        copy = list(slot)
        # const's final field and add_imm's final field are immediate.
        last = len(slot) - (slot[0] in ("const", "add_imm"))
        for i in range(1, last):
            if key in substitutions:
                mul_pos, phase = substitutions[key]
                if i == mul_pos or i == 4:
                    copy[i] = band + phase + (VLEN + 1 if i == 4 else 0)
                    continue
            copy[i] = mapping[slot[i]]
        rebuilt[pc].setdefault(engine, []).append(copy)
    return rebuilt, band, mapping


def known_constants(prefix, reserved):
    terms = Terms()
    scratch = [terms.const(0)] * SCRATCH_SIZE
    result = []
    for pc, bundle in enumerate(prefix):
        known = {}
        for addr, value in enumerate(scratch[:reserved]):
            if (literal := terms.const_value(value)) is not None:
                known.setdefault(literal, addr)
        result.append(known)
        writes = {}
        for engine, slots in bundle.items():
            for j, slot in enumerate(slots):
                if engine == "store":
                    continue
                effect = _execute(
                    terms, scratch.__getitem__, engine, slot, lambda a: terms._intern(("load", pc, engine, j, a))
                )
                if effect is not None:
                    writes.update(zip(effect[0], effect[1]))
        for addr, value in writes.items():
            scratch[addr] = value
        if terms.unproven_bool_conds:
            raise ValueError("conditional constant equality was not proved")
    return result


def scalar_forms(known, targets):
    """One instruction per form. A subset of prerequisites dominates a superset."""
    forms = defaultdict(dict)
    mask = (1 << 32) - 1
    for a, b in product(known.keys() | targets.keys(), repeat=2):
        for op, value in (
            ("+", a + b),
            ("-", a - b),
            ("^", a ^ b),
            ("|", a | b),
            ("&", a & b),
            ("*", a * b),
            ("<<", a << b if b < 32 else 0),
            (">>", a >> b if b < 32 else 0),
        ):
            value &= mask
            if value in targets:
                required = frozenset(v for v in (a, b) if v not in known)
                forms[value].setdefault(required, (op, a, b))
    return {
        value: {r: form for r, form in variants.items() if not any(q < r for q in variants)}
        for value, variants in forms.items()
    }


def initialize(prefix, targets, reserved, max_loads=None, *, statistics=None):
    """Select the single shared constructor at a fixed prefix horizon with CP-SAT."""
    from ortools.sat.python import cp_model

    model = cp_model.CpModel()
    static = known_constants(prefix, reserved)
    produced = {v: [] for v in targets}
    actions = []
    for t, bundle in enumerate(prefix):
        known = static[t]
        forms = scalar_forms(known, targets)
        capacity = {engine: SLOT_LIMITS[engine] - len(bundle.get(engine, ())) for engine in ("alu", "load", "flow")}
        available = {}
        for value, earlier in produced.items():
            present = available[value] = model.NewBoolVar(f"ready_{t}_{value}")
            model.Add(sum(earlier) >= present)
            model.Add(sum(earlier) <= len(targets[value]) * present)
        per_engine = defaultdict(list)
        for value, words in targets.items():
            modes = [("load", None, ())]
            if 0 in known:
                modes.append(("flow", None, ()))
            modes.extend(("alu", form, required) for required, form in forms.get(value, {}).items())
            for engine, form, required in modes:
                if capacity[engine] == 0:
                    continue
                n = model.NewIntVar(0, min(len(words), capacity[engine]), f"{t}_{value}_{engine}_{form}")
                for dep in required:
                    model.Add(n <= len(words) * available[dep])
                actions.append((t, engine, value, form, n))
                per_engine[engine].append(n)
                produced[value].append(n)
        for engine, uses in per_engine.items():
            model.Add(sum(uses) <= capacity[engine])
    for value, words in targets.items():
        model.Add(sum(produced[value]) == len(words))
    if max_loads is not None:
        if type(max_loads) is not int or max_loads < 0:
            raise ValueError("constructor load ceiling must be a nonnegative integer")
        model.Add(sum(n for _, engine, _, _, n in actions if engine == "load") <= max_loads)
    model.Minimize(sum(n for _, engine, _, _, n in actions if engine == "alu"))
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = 2.0
    status = solver.Solve(model)
    if statistics is not None:
        statistics.update(
            deterministic_time=solver.response_proto.deterministic_time,
            deterministic_budget=solver.parameters.max_deterministic_time,
            branches=solver.num_branches,
        )
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return solver.StatusName(status), None
    remaining = deepcopy(targets)
    placement = Counter()
    ready = {}
    for t, bundle in enumerate(prefix):
        known = ready | static[t]
        newly_ready = {}
        for pc, engine, value, form, variable in actions:
            if pc != t:
                continue
            for _ in range(solver.Value(variable)):
                addr = remaining[value].pop()
                if engine == "alu":
                    assert form is not None
                    op, a, b = form
                    slot = [op, addr, known[a], known[b]]
                elif engine == "flow":
                    slot = ["add_imm", addr, known[0], value]
                else:
                    slot = ["const", addr, value]
                bundle.setdefault(engine, []).append(slot)
                newly_ready[value] = addr
                placement[engine] += 1
        ready.update(newly_ready)
    return solver.StatusName(status), dict(placement)


def tape_digest(kernel):
    data = json.dumps(kernel["instrs"], sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(data).hexdigest()


def saved_constructor(prefix, targets, band, rows):
    """Check each saved write against the available scalar values of its own bundle."""
    from verification.kernel_dataflow import _FOLD

    static = known_constants(prefix, band)
    expected = {addr: value for value, words in targets.items() for addr in words}
    ready = {}
    work = Counter()
    for t, actions in enumerate(rows):
        known = {addr: value for value, addr in static[t].items()} | ready
        pending = {}
        for engine, slot in actions:
            op, dest, *sources = slot
            if type(dest) is not int or dest not in expected or dest in ready or dest in pending:
                raise ValueError("invalid or repeated striped constructor destination")
            if engine == "load" and op == "const" and len(sources) == 1:
                value = sources[0]
            elif engine == "flow" and op == "add_imm" and len(sources) == 2:
                if sources[0] not in known or type(sources[1]) is not int:
                    raise ValueError("unavailable constructor input")
                value = known[sources[0]] + sources[1]
            elif engine == "alu" and op in ("+", "-", "^", "|", "&", "*", "<<", ">>") and len(sources) == 2:
                if any(addr not in known for addr in sources):
                    raise ValueError("unavailable constructor input")
                a, b = (known[addr] for addr in sources)
                value = 0 if op in ("<<", ">>") and b >= 32 else _FOLD[op](a, b)
            else:
                raise ValueError("unknown constructor instruction")
            value %= 1 << 32
            if value != expected[dest] or len(prefix[t].get(engine, ())) >= SLOT_LIMITS[engine]:
                raise ValueError("saved constructor violates its literal or issue contract")
            prefix[t].setdefault(engine, []).append(slot)
            pending[dest] = value
            work[engine] += 1
        ready.update(pending)
    if ready != expected:
        raise ValueError("constructor does not initialize every coefficient word")
    return dict(work)


def relocated_select_bindings(graph, program, mapping, gap):
    """Translate the physical bindings used to verify demanded packet-select lanes.

    Original operation IDs and SSA semantics stay fixed. Each old select must
    identify its original physical slot before its issue tick and scratch words
    can be transported through the known relocation.
    """
    demanded = {op["id"] for op in graph["ssa_ops"] if op["opcode"] == "demanded_packet_select"}
    if not demanded:
        return graph
    locate = fixed_slots(graph, program)
    rebound = []
    for op in graph["ops"]:
        if op["id"] in demanded and op["opcode"] == "vselect":
            pc, engine, idx = locate(op["id"])
            slot = program[pc][engine][idx]
            if engine != "flow" or slot[0] != "vselect":
                raise ValueError("invalid original demanded-select binding")
            op = {**op, "cycle": pc + gap, "slot": [slot[0], *(mapping[word] for word in slot[1:])]}
        rebound.append(op)
    return {**graph, "ops": rebound}


def materialize(kernel, graph, *, extra_cycles=0, max_loads=None, recipe=None, verify_ssa=False):
    """Choose one matched coefficient family. Return a physical candidate for exact verification."""
    program = kernel["instrs"]
    facts, pool = families(graph)
    if not pool:
        raise ValueError("no pair of singly used affine arms with compatible coefficients")
    coefficients, pairs = max(pool.items(), key=lambda item: len(item[1]))
    substitutions, removed = cut(facts, pairs, fixed_slots(graph, program), program)
    body, band, mapping = _compact(program, substitutions, removed)
    targets = defaultdict(list)
    for component in range(2):
        for lane in range(VLEN + 1):
            targets[coefficients[lane % 2][component]].append(band + component * (VLEN + 1) + lane)
    first = min(substitutions)[0]
    source_hash = tape_digest(kernel)
    if recipe is not None:
        if recipe.get("schema") != "affine-window-constructor/1" or recipe.get("source_sha256") != source_hash:
            raise ValueError("constructor is for a different physical source")
        gap = recipe["additional_bundles"]
        if type(gap) is not int or not 0 <= gap <= extra_cycles or len(recipe["writes"]) != first + gap:
            raise ValueError("constructor does not fit the requested setup horizon")
        gaps = [gap]
    else:
        gaps = range(extra_cycles + 1)
    solves = []
    for gap in gaps:
        base_prefix = [{} for _ in range(gap)] + body[:first]
        prefix = deepcopy(base_prefix)
        if recipe is None:
            statistics = {}
            status, inserted = initialize(prefix, targets, band, max_loads, statistics=statistics)
            solves.append({"extra_bundles": gap, "status": status, **statistics})
        else:
            inserted = saved_constructor(prefix, targets, band, recipe["writes"])
            if max_loads is not None and inserted.get("load", 0) > max_loads:
                raise ValueError("constructor exceeds requested LOAD ceiling")
        if inserted is None:
            continue
        result = dict(kernel, instrs=prefix + body[first:])
        writes = [
            [(engine, slot) for engine, slots in bundle.items() for slot in slots[len(base.get(engine, ())) :]]
            for base, bundle in zip(base_prefix, prefix)
        ]
        witness = {
            "schema": "affine-window-constructor/1",
            "source_sha256": source_hash,
            "result_sha256": tape_digest(result),
            "additional_bundles": gap,
            "writes": writes,
        }
        if recipe is not None and recipe["result_sha256"] != witness["result_sha256"]:
            raise ValueError("replayed kernel digest differs from the recorded constructor")
        verification = {}
        if verify_ssa:
            report = check(result, relocated_select_bindings(graph, program, mapping, gap))
            if not report.ok or report.unproven_bool_conds:
                raise ValueError(format_report(report))
            verification["dataflow"] = format_report(report)
        return result, {
            **verification,
            "coefficient_pairs": coefficients,
            "pairs": len(pairs),
            "removed": len(removed),
            "construction": inserted,
            "additional_bundles": gap,
            "solves": solves,
            "addressed_words": band + 2 * (VLEN + 1),
            "recipe": witness,
        }
    raise ValueError(f"no constructor found in the requested prefix: {solves}")


def provider_problem(kernel, graph, candidates):
    """Build a typed cover for this fixed body and its verified shared setup recipes.

    Each affine-arm pair has one observable joined vector. Across this scope
    every consumer changes together, so one constructor supplies all pairs.
    The background includes only physical operations retained by every recipe.
    """
    facts, pool = families(graph)
    if not pool:
        raise ValueError("no affine coefficient families")
    _, pairs = max(pool.items(), key=lambda item: len(item[1]))
    _, removed = cut(facts, pairs, fixed_slots(graph, kernel["instrs"]), kernel["instrs"])
    inputs, outputs = set(), []
    for pair in pairs:
        for _, x, _, _, _, _ in pair:
            inputs.add(Port(str(x), "v8:u32:arm-input"))
        defining = facts.ops[pair[0][2]]
        vector = int(defining["dest"][1:].split("_")[0])
        join = facts.readers[vector][0]["id"]
        outputs.append(Port(f"join:{join}", "v8:u32:xor"))
    inputs, outputs = tuple(sorted(inputs)), tuple(sorted(outputs))
    original = Counter(engine for _, engine, _ in removed)
    counts = Counter()
    for bundle in kernel["instrs"]:
        for engine, slots in bundle.items():
            counts[engine] += len(slots)
    background = Work(**(counts - original))
    setups = [Setup("uniform", Work(**original))]
    for name, evidence in candidates.items():
        setups.append(Setup(name, Work(**evidence["construction"])))
    providers = tuple(Provider(s.id, inputs, outputs, Work(), (s.id,)) for s in setups)
    return Problem(inputs, outputs, providers, ("uniform",), tuple(setups), background)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("ssa", type=Path)
    parser.add_argument("--extra-cycles", type=int, default=0)
    parser.add_argument("--max-constructor-loads", type=int, help="trade constructor LOAD slots against ALU slots")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--write-recipe", type=Path)
    parser.add_argument("--use-recipe", type=Path, help="check and apply saved constructor writes without solving")
    parser.add_argument(
        "--compare-covers",
        action="store_true",
        help="compare uniform and constructed plans in the typed Stage 1 issue-count model",
    )
    args = parser.parse_args()
    kernel, ssa = (json.loads(path.read_text()) for path in (args.kernel, args.ssa))
    recipe = json.loads(args.use_recipe.read_text()) if args.use_recipe else None
    new, evidence = materialize(
        kernel,
        ssa,
        extra_cycles=args.extra_cycles,
        max_loads=args.max_constructor_loads,
        recipe=recipe,
        verify_ssa=True,
    )
    from solver.count_bounds.replay import simulate

    witness = evidence.pop("recipe")
    evidence["result_sha256"] = witness["result_sha256"]
    if args.compare_covers:
        issue = solve(provider_problem(kernel, ssa, {"striped": evidence}), tie_limit=3)
        evidence["cover_selection"] = {k: issue[k] for k in ("status", "objective", "covers", "ties_complete")}
    cycles = simulate(new)
    if args.write_recipe:
        args.write_recipe.write_text(json.dumps(witness, separators=(",", ":")) + "\n")
    print(json.dumps(dict(evidence, cycles=cycles), indent=2))
    if args.out:
        args.out.write_text(json.dumps(new) + "\n")


if __name__ == "__main__":
    main()
