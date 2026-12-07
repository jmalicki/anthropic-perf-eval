"""Find and price shared word-affine address-bias producers in paid SSA."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from copy import deepcopy
from itertools import groupby
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat.python import cp_model
import z3

from problem import SCRATCH_SIZE, SLOT_LIMITS, VLEN
from scripts.research.affine_select_repack import issue
from solver.memory_contract import MemoryContract, run_and_check
from solver.memory_contract.benchmark import observe_indices, shape
from scripts.research.constant_issue_repair import checked_layouts, checked_ops, instruction_digest
from scripts.research.dead_packet_store_lanes import address_word
from verification.kernel_dataflow import _WrittenMemory
from verification.memory_alias import AliasTerms

MASK = (1 << 32) - 1
ZERO = (0, 0, 0)


def combine(a, b, opcode):
    if opcode == "+":
        return tuple((x + y) & MASK for x, y in zip(a, b, strict=True))
    if opcode == "-":
        return tuple((x - y) & MASK for x, y in zip(a, b, strict=True))
    if opcode == "*":
        if a[:2] == (0, 0):
            return tuple(a[2] * x & MASK for x in b)
        if b[:2] == (0, 0):
            return tuple(b[2] * x & MASK for x in a)
    raise ValueError(f"nonaffine instruction {opcode}")


def literal(value):
    return (0, 0, value & MASK)


def signed(word):
    return word if word < 1 << 31 else word - (1 << 32)


def destination(op):
    if op.get("dest") is not None:
        return int(op["dest"][1:-2])
    return None


def operands(op):
    return tuple(src["VReg"]["id"] for src in op["srcs"] if "VReg" in src)


@dataclass(frozen=True, order=True)
class Recipe:
    engine: str
    opcode: str
    inputs: tuple
    immediate: int = 0


@dataclass
class Slice:
    track: dict
    releases: dict
    original: dict
    targets: dict
    target_limits: dict
    original_issues: Counter
    ids: list
    external_producers: dict
    excluded_singletons: list


def extract(source, tape):
    ops = source["ssa_ops"]
    defs = {destination(op): op for op in ops if destination(op) is not None}
    readers = defaultdict(set)
    for op in ops:
        for value in operands(op):
            readers[value].add(op["id"])

    # Header register lanes are real incoming pointers. Give them unrelated
    # symbols, so the proof requires no arithmetic relation between arrays.
    [header] = [o for o in ops if o["cycle"] == 0 and o["opcode"] == "vload" and o["var_type"] == "pointer"]
    lane_ids = source["vector_group_lanes"][str(destination(header))]
    atom_tree, atom_indices = (1, 0, 0), (0, 1, 0)
    incoming = {lane_ids[4]: atom_tree, lane_ids[5]: atom_indices}
    const_ops = {o["from_const_choice"]: o for o in source["ops"] if "from_const_choice" in o}
    bundles = tape["instrs"]

    def verify_literal(op):
        word = op["srcs"][0]["Imm"] & MASK
        actual = const_ops[op["id"]]
        assert actual["cycle"] == op["cycle"]
        slot = actual["slot"]
        assert [slot[0], *map(int, slot[1:])] in bundles[actual["cycle"]][actual["engine"]]
        assert slot[0] == "const" or (slot[0] == "add_imm" and actual["reads"] == [0])
        assert int(slot[-1]) & MASK == word
        return literal(word), Recipe(actual["engine"], actual["opcode"], (), signed(word))

    forms = dict(incoming)
    recipe_by_reg = {}

    def visit(reg):
        if reg in forms:
            return forms[reg]
        op = defs[reg]
        code = op["opcode"]
        if code == "const_choice":
            value, recipe = verify_literal(op)
        else:
            args = tuple(visit(v) for v in operands(op))
            assert op["engine"] == "alu" and len(args) == 2
            value, recipe = combine(*args, code), Recipe("alu", code, args)
        forms[reg] = value
        recipe_by_reg[reg] = recipe
        return value

    families = defaultdict(list)
    select_ids = {op["id"] for op in ops if op["opcode"] == "vselect"}
    for op in ops:
        if op["opcode"] != "vbroadcast":
            continue
        users = readers[destination(op)]
        if len(select_ids & users) < 2:
            continue
        [scalar] = operands(op)
        try:
            form = visit(scalar)
        except (KeyError, ValueError, AssertionError):
            continue
        if form[:2] != (0, 0):
            families[form[:2]].append(op)
    roots = [op for family in families.values() if len(family) > 1 for op in family]
    excluded_singletons = [family[0]["id"] for family in families.values() if len(family) == 1]
    if not roots:
        raise ValueError("no repeated affine bias arms with independently checked source words")

    # Traverse again only from actual targets. A leaf used by any other part
    # of the graph remains paid there, along with its transitive operands.
    needed = set()

    def collect(reg):
        if reg in incoming or reg in needed:
            return
        needed.add(reg)
        for arg in operands(defs[reg]):
            collect(arg)

    for root in roots:
        [scalar] = operands(root)
        collect(scalar)
    local = {o["id"] for o in roots} | {defs[r]["id"] for r in needed}
    shared = set()

    def keep(reg):
        if reg in incoming or reg in shared:
            return
        shared.add(reg)
        for arg in operands(defs[reg]):
            keep(arg)

    for reg in needed:
        if readers[reg] - local:
            keep(reg)
    exclusive = needed - shared
    paid = exclusive | {destination(o) for o in roots}
    target_limits = {}
    targets = {}
    original = {}
    for o in roots:
        vreg = destination(o)
        [scalar] = operands(o)
        consumers = [u for u in ops if u["id"] in readers[vreg]]
        target = ("vector", forms[scalar])
        targets[target] = o["id"]
        target_limits[target] = min(u["cycle"] for u in consumers)
        original[target] = [Recipe("valu", "vbroadcast", (forms[scalar],))]

    providers = {value: (header["cycle"] + 1, header["id"], reg) for reg, value in incoming.items()}
    for reg in shared:
        providers[forms[reg]] = (defs[reg]["cycle"] + 1, defs[reg]["id"], reg)
    # Small early literal leaves already paid outside the target cones.
    for op in ops:
        if op["cycle"] >= 20 or op["opcode"] != "const_choice" or destination(op) in exclusive:
            continue
        if abs(signed(op["srcs"][0]["Imm"])) > 255:
            continue
        try:
            form, _ = verify_literal(op)
        except (KeyError, AssertionError):
            continue
        supplier = (op["cycle"] + 1, op["id"], destination(op))
        if supplier < providers.get(form, (10**9,)):
            providers[form] = supplier
    # Keep the actual baseline leaf identity when a same-valued resident
    # literal happened to be found elsewhere. The alternatives may reuse it.
    original_releases = {value: header["cycle"] + 1 for value in incoming.values()}
    original_releases.update({forms[reg]: defs[reg]["cycle"] + 1 for reg in shared})
    for reg in exclusive:
        original.setdefault(forms[reg], []).append(recipe_by_reg[reg])
    assert len(paid) == len(original)
    if set(original) & providers.keys():
        raise ValueError("choose a witness with unique boundary and local affine values")
    original_issues = Counter(recipes[0].engine for recipes in original.values())
    return Slice(
        original_releases,
        {form: p[0] for form, p in providers.items()},
        original,
        targets,
        target_limits,
        original_issues,
        sorted(defs[r]["id"] for r in paid),
        providers,
        excluded_singletons,
    )


def grammar(slc):
    menu = {key: set(recipes) for key, recipes in slc.original.items()}
    targets = [word for kind, word in slc.targets]
    # Shift each affine class to zero constant part, then expose the new
    # partial as a potential producer. This covers common subexpressions
    # whose exact word values never occurred in the original graph.
    pool = set(slc.releases) | {k for k in menu if len(k) == 3}
    pool |= {(a, b, 0) for a, b, _ in targets}
    for out in targets:
        for other in targets:
            if other[:2] == out[:2]:
                pool.add(literal(out[2] - other[2]))

    for out in sorted(pool):
        if out in slc.releases:
            continue
        recipes = menu.setdefault(out, set())
        if out[:2] == ZERO[:2]:
            recipes.add(Recipe("load", "const", (), signed(out[2])))
            continue
        for a in sorted(pool):
            if a == out:
                continue
            if a[:2] == out[:2]:
                offset = signed((out[2] - a[2]) & MASK)
                if 0 < abs(offset) <= 255:
                    recipes.add(Recipe("flow", "add_imm", (a,), offset))
            # Generate pairs from the required output rather than a
            # Cartesian product of operand recipes and produced values.
            for code, b in (
                ("+", tuple((u - v) & MASK for u, v in zip(out, a, strict=True))),
                ("-", tuple((v - u) & MASK for u, v in zip(out, a, strict=True))),
            ):
                if b in pool and b not in (a, out) and (code != "+" or a < b):
                    recipes.add(Recipe("alu", code, (a, b)))
    return {node: sorted(recipes) for node, recipes in menu.items() if recipes and node not in slc.releases}


@dataclass
class Placement:
    tape: dict
    issue_ids: set
    background: dict
    roots: dict
    inputs: dict
    blocked: dict
    addresses: tuple


def authenticate_placement(source, tape, slc):
    physical = checked_ops(tape)
    if any(0 in op.writes for op in physical):
        raise ValueError("literal FLOW recipes require the permanently zero scratch word")
    by_slot = {(op.cycle, op.engine, tuple(op.slot)): op for op in physical}
    assert len(by_slot) == len(physical)
    lowered = {
        o["id"]: by_slot[o["cycle"], o["engine"], (o["slot"][0], *map(int, o["slot"][1:]))]
        for o in source["ops"]
        if o["id"] in set(slc.ids) | {p[1] for p in slc.external_producers.values()}
    }
    root_by_issue = {lowered[key].index: node for node, key in slc.targets.items()}
    issue_ids = {lowered[key].index for key in slc.ids}
    source_addr = {reg["id"]: reg["address"] for reg in source["vregs"] if "address" in reg}
    source_addr.update({int(name.split()[3].rstrip(",")): address for name, address in source["vreg_to_addr"].items()})
    next_write = defaultdict(list)
    for op in physical:
        if op.index not in issue_ids:
            for addr in op.writes:
                next_write[addr].append(op.cycle)

    # Fixed consumers bind to their original producer. When that producer
    # is a replaced broadcast, bind to its retained physical result words.
    roots = {node: (lowered[op].writes[0], lowered[op].cycle + 1) for node, op in slc.targets.items()}
    live = [(None, 0, 0)] * SCRATCH_SIZE
    blocked = defaultdict(list)

    def close(addr):
        owner, born, dead = live[addr]
        if owner in issue_ids:
            if owner in root_by_issue:
                node = root_by_issue[owner]
                base, end = roots[node]
                roots[node] = (base, max(end, dead))
            elif dead > born + 1:
                raise ValueError("a removed scalar retains a non-slice physical consumer")
        elif dead > born:
            blocked[addr].append((born, dead))

    pending = []
    last = -1
    for op in physical:
        if op.cycle != last:
            for addr, issue in pending:
                close(addr)
                live[addr] = (issue, last + 1, last + 2)
            pending.clear()
            last = op.cycle
        if op.index not in issue_ids:
            for addr in op.reads:
                owner, born, dead = live[addr]
                if owner in issue_ids and owner not in root_by_issue:
                    raise ValueError("unchanged consumer reads a retired scalar")
                live[addr] = (owner, born, max(dead, op.cycle + 1))
        pending.extend((addr, op.index) for addr in op.writes)
    for addr, issue in pending:
        close(addr)
        live[addr] = (issue, last + 1, last + 2)
    for addr in range(SCRATCH_SIZE):
        close(addr)

    root_words = {base + i for base, _ in roots.values() for i in range(VLEN)}
    inputs = {}
    for form, (release, producer, reg) in slc.external_producers.items():
        addr = source_addr[reg]
        assert addr in lowered[producer].writes
        if addr not in root_words:
            inputs[form] = (addr, next((t for t in next_write[addr] if t >= release), len(tape["instrs"])))
    reserve = root_words | {addr for addr, _ in inputs.values()} | {0}
    temp_candidates = tuple(sorted({addr for key in slc.ids for addr in lowered[key].writes} - reserve))
    background = defaultdict(list)
    for op in physical:
        if op.index not in issue_ids and op.cycle < max(slc.target_limits.values()):
            background[op.engine].append(op.cycle)
    return Placement(tape, issue_ids, background, roots, inputs, blocked, temp_candidates)


def gaps(blocked, address, width, limit):
    used = sorted(i for a in range(address, address + width) for i in blocked[a])
    end = 0
    for first, last in used:
        if first > end:
            yield end, min(first, limit)
        end = max(end, last)
        if end >= limit:
            return
    if end < limit:
        yield end, limit


def solve(slc, *, arm, flow, budget=0.25, placement=None):
    # A common cut exposes all results immediately after this circuit.
    # The original physical input release times are fixed in both arms.
    horizon = 48
    model = cp_model.CpModel()
    original_only = arm == "original"
    alternatives = slc.original if original_only else grammar(slc)
    external = slc.track if original_only else slc.releases
    ready = {}
    present = {}
    clocks = {}
    choose = {}
    usage = defaultdict(list)
    scratch_limit = SCRATCH_SIZE if placement else 160
    peaks = model.new_int_var(0, scratch_limit, "scratch_high")
    makespan = model.new_int_var(0, horizon, "ready")
    for node in alternatives:
        present[node] = model.new_bool_var(f"use{node}")
        clocks[node] = model.new_int_var(0, horizon - 1, f"at{node}")
        ready[node] = clocks[node] + 1
    for root, limit in slc.target_limits.items():
        model.add(present[root] == 1)
        model.add(makespan >= ready[root])
        model.add(ready[root] <= limit)
    consumed_by = defaultdict(list)
    for node, recipes in alternatives.items():
        choose[node] = []
        for recipe in recipes:
            on = model.new_bool_var(f"{node}:{recipe}")
            choose[node].append((recipe, on))
            usage[recipe.engine].append(
                model.new_optional_fixed_size_interval_var(clocks[node], 1, on, f"issue{node}:{recipe}")
            )
            for src in recipe.inputs:
                if src in external:
                    model.add(clocks[node] >= external[src]).only_enforce_if(on)
                    if placement is not None:
                        if src in placement.inputs:
                            model.add(clocks[node] <= placement.inputs[src][1]).only_enforce_if(on)
                        else:
                            model.add(on == 0)
                elif src in present:
                    model.add(present[src] == 1).only_enforce_if(on)
                    model.add(clocks[node] >= ready[src]).only_enforce_if(on)
                else:
                    model.add(on == 0)
                consumed_by[src].append((clocks[node], on))
        model.add(sum(on for _, on in choose[node]) == present[node])
    for node, on in present.items():
        if node not in slc.targets:
            model.add_bool_or([used for _, used in consumed_by[node]]).only_enforce_if(on)
    if arm == "forced":
        helpers = [(a, b, 0) for kind, (a, b, _) in slc.targets if a and b]
        for helper in set(helpers):
            model.add(present[helper] == 1)

    for engine, cap in SLOT_LIMITS.items():
        if engine not in usage:
            continue
        if engine == "flow":
            cap = flow
        if placement is not None:
            usage[engine].extend(
                model.new_fixed_size_interval_var(tick, 1, f"unchanged-{engine}-{i}")
                for i, tick in enumerate(placement.background[engine])
            )
        model.add_cumulative(usage[engine], [1] * len(usage[engine]), cap)

    # Store-to-scratch slots are not consumed in their issue bundle. At the
    # following issue tick they can occupy the address of a just-read value.
    # Preserve every selected vector as an exact contiguous eight-word span.
    boxes = [[], []]
    addresses = {}
    for node, on in present.items():
        end_limit = len(placement.tape["instrs"]) + 1 if placement is not None else horizon + 1
        end = model.new_int_var(0, end_limit, f"end{node}")
        duration = model.new_int_var(1, end_limit, f"lifetime{node}")
        start = clocks[node] + 1
        model.add(end == start + duration).only_enforce_if(on)
        if node in slc.targets:
            if placement is not None:
                model.add(end == placement.roots[node][1])
            else:
                model.add(end >= makespan + 1)
        for clock, chosen in consumed_by[node]:
            model.add(end >= clock + 1).only_enforce_if(chosen)
        width = VLEN if len(node) == 2 else 1
        address = model.new_int_var(1, scratch_limit - width, f"scratch{node}")
        addresses[node] = address
        if placement is not None:
            candidates = (placement.roots[node][0],) if node in slc.targets else placement.addresses
            choices = []
            for addr in candidates:
                for low, high in gaps(
                    placement.blocked, addr, width, end_limit if node in slc.targets else horizon + 1
                ):
                    if low >= horizon or high <= low:
                        continue
                    valid = model.new_bool_var(f"where{node}:{addr}@{low}")
                    model.add(address == addr).only_enforce_if(valid)
                    model.add(start >= low).only_enforce_if(valid)
                    model.add(end <= high).only_enforce_if(valid)
                    choices.append(valid)
            model.add(sum(choices) == on)
        model.add(address + width <= peaks).only_enforce_if(on)
        boxes[0].append(model.new_optional_interval_var(start, duration, end, on, f"time{node}"))
        boxes[1].append(model.new_optional_fixed_size_interval_var(address, width, on, f"words{node}"))
    if placement is None:
        for node, release in external.items():
            consumers = consumed_by[node]
            if not consumers:
                continue
            on = model.new_bool_var(f"resident{node}")
            end = model.new_int_var(release + 1, horizon + 1, f"input-end{node}")
            duration = model.new_int_var(1, horizon + 1, f"input-live{node}")
            for clock, used in consumers:
                model.add_implication(used, on)
                model.add(end >= clock + 1).only_enforce_if(used)
            model.add_bool_or([used for _, used in consumers]).only_enforce_if(on)
            address = model.new_int_var(1, scratch_limit - 1, f"input-addr{node}")
            model.add(address + 1 <= peaks).only_enforce_if(on)
            boxes[0].append(model.new_optional_interval_var(release, duration, end, on, f"input{node}"))
            boxes[1].append(model.new_optional_fixed_size_interval_var(address, 1, on, f"input-word{node}"))
    model.add_no_overlap_2d(*boxes)

    counts = {
        engine: sum(on for recipes in choose.values() for recipe, on in recipes if recipe.engine == engine)
        for engine in usage
    }
    weighted = counts.get("alu", 0) + VLEN * counts.get("valu", 0)
    issued = sum(counts.values())
    # Minimum completion, then arithmetic, total issues and scratch extent.
    if placement is not None:
        model.minimize(10_000_000 * weighted + 100_000 * issued + 2000 * makespan + peaks)
    else:
        model.minimize(10_000_000 * makespan + 10_000 * weighted + 100 * issued + peaks)
    solver = cp_model.CpSolver()
    solver.parameters.max_deterministic_time = budget
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    status = solver.solve(model)
    result = dict(status=solver.status_name(status), deterministic_time=solver.response_proto.deterministic_time)
    selected = []
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        result.update(
            cycles=solver.value(makespan),
            objective=solver.objective_value,
            bound=solver.best_objective_bound,
            weighted=solver.value(weighted),
            issues={e: solver.value(expr) for e, expr in counts.items()},
            scratch_words=solver.value(peaks),
        )
        for node, recipes in choose.items():
            for recipe, on in recipes:
                if solver.boolean_value(on):
                    selected.append((solver.value(clocks[node]), solver.value(addresses[node]), node, recipe))
        selected.sort()
        result["schedule"] = [
            (tick, addr, node, (r.engine, r.opcode, r.inputs, r.immediate)) for tick, addr, node, r in selected
        ]
    return result, selected, external


def verify(selected, external, targets):
    tree, indices = z3.BitVecs("tree indices", 32)

    def affine(form):
        a, b, k = form
        return a * tree + b * indices + k

    words = {node: affine(node) for node in external}
    for _, _, out, recipe in selected:
        args = [words[x] for x in recipe.inputs]
        if recipe.opcode in ("const", "add_imm") or (not args and recipe.engine == "flow"):
            value = z3.BitVecVal(recipe.immediate, 32) + (args[0] if args else 0)
        elif recipe.opcode == "vbroadcast":
            value = args[0]
        elif recipe.opcode == "+":
            value = args[0] + args[1]
        elif recipe.opcode == "-":
            value = args[0] - args[1]
        elif recipe.opcode == "*":
            value = args[0] * args[1]
        else:
            raise ValueError(recipe)
        words[out] = value
    solver = z3.Solver()
    solver.add(z3.Or(*(words[node] != affine(node[1]) for node in targets)))
    assert solver.check() == z3.unsat


def check_memory(before, after):
    checks = []
    for layout in checked_layouts(before):
        terms = AliasTerms()

        def execute(tape):
            head = layout.header()
            memory = _WrittenMemory(terms, head)
            scratch = [terms.const(0)] * SCRATCH_SIZE
            accesses = []
            for tick, iterator in groupby(checked_ops(tape), key=lambda op: op.cycle):
                bundle = list(iterator)
                for op in bundle:
                    if (addr := address_word(op)) is None:
                        continue
                    if op.engine == "store":
                        width = VLEN if op.slot[0] == "vstore" else 1
                        source = op.slot[2]
                        accesses.append((tick, op.slot[0], scratch[addr], tuple(scratch[source : source + width])))
                    else:
                        accesses.append((tick, op.slot[0], scratch[addr]))
                issue(terms, memory, scratch, bundle)
            return accesses, memory

        old, expected = execute(before)
        new, observed = execute(after)
        if old != new:
            raise ValueError(f"header {layout.forest_p} changes an existing memory operation")
        words = expected.written
        if words != observed.written or any(
            expected.load(terms.const(p)) != observed.load(terms.const(p)) for p in words
        ):
            raise ValueError(f"header {layout.forest_p} changes final memory")
        checks.append(dict(header=layout.forest_p, accesses=len(old), final_words=len(words)))
    return checks


def emit(placement, selected, path):
    base = placement.tape
    old = checked_ops(base)
    instructions = [{} for _ in base["instrs"]]
    for op in old:
        if op.index not in placement.issue_ids:
            instructions[op.cycle].setdefault(op.engine, []).append(op.slot)
    address = {form: addr for form, (addr, _) in placement.inputs.items()}
    for tick, dest, node, recipe in selected:
        operands = [address[form] for form in recipe.inputs]
        if recipe.opcode == "const":
            values = [recipe.immediate & MASK]
        elif recipe.opcode == "add_imm":
            values = [operands[0] if operands else 0, recipe.immediate & MASK]
        else:
            values = operands
        instructions[tick].setdefault(recipe.engine, []).append([recipe.opcode, dest, *values])
        address[node] = dest
    updated = deepcopy(base)
    updated["instrs"] = instructions
    new = checked_ops(updated)
    proof = check_memory(base, updated)
    observed = observe_indices(MemoryContract.preset("frame-preserving"), base["values_only"])
    samples = run_and_check(
        instructions, observed, shape=shape(base["forest_height"], base["batch_size"], base["rounds"])
    )
    if not samples["ok"]:
        raise ValueError(samples["violations"])
    with path.open("x") as out:
        json.dump(updated, out, separators=(",", ":"))
    return dict(
        cycles=len(instructions),
        instructions=instruction_digest(instructions),
        dual_abi_symbolic=proof,
        physical_replays=len(samples["samples"]),
        full_issues=Counter(operation.engine for operation in new),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ssa", type=Path)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--budget", type=float, default=0.25)
    parser.add_argument("--physical-out", type=Path, help="check and save the strictly lower-work fixed-calendar tape")
    parser.add_argument("--forced-physical-out", type=Path, help="also check and save the centred-helper arm")
    args = parser.parse_args()
    ssa, kernel = (json.loads(path.read_bytes()) for path in (args.ssa, args.kernel))
    slc = extract(ssa, kernel)
    result = dict(
        ssa_sha256=sha256(args.ssa.read_bytes()).hexdigest(),
        instructions=instruction_digest(kernel["instrs"]),
        slice_ids=slc.ids,
        output_ids=list(slc.targets.values()),
        original_issues=slc.original_issues,
        original_deadlines=list(slc.target_limits.values()),
        excluded_singletons=slc.excluded_singletons,
        cases={},
    )
    physical_outputs = {"open": args.physical_out, "forced": args.forced_physical_out}
    placement = authenticate_placement(ssa, kernel, slc) if any(physical_outputs.values()) else None
    for case in ("reduced", "fixed_physical") if placement else ("reduced",):
        result["cases"][case] = rows = {}
        for arm in ("original", "forced", "open"):
            fixed = placement if case == "fixed_physical" else None
            row, selected, external = solve(slc, arm=arm, flow=SLOT_LIMITS["flow"], budget=args.budget, placement=fixed)
            if selected:
                verify(selected, external, slc.targets)
                row["equivalence"] = "unsat for any differing output over 32-bit words"
                if fixed and physical_outputs.get(arm) and row["weighted"] < rows["original"]["weighted"]:
                    row["physical"] = emit(fixed, selected, physical_outputs[arm])
            rows[arm] = row
            print(case, arm, {k: v for k, v in row.items() if k != "schedule"}, flush=True)
    args.output.write_text(json.dumps(result, sort_keys=True, indent=2) + "\n")


if __name__ == "__main__":
    main()
