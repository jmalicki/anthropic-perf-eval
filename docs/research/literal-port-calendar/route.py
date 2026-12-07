"""Choose scalar constant encodings and issue dates inside a physical entry block."""

from __future__ import annotations

import argparse
import gzip
import json
from bisect import bisect_left
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from cpsat_lab.capacity_matching import capacity_matching
from ortools.sat.python import cp_model

from scripts.inspect_schedule import slot_effects
from solver.finite_jump_domains import BINARY, MASK, SCRATCH_SIZE, SLOT_LIMITS, ZERO, transfer, validate_slot


@dataclass(frozen=True)
class Literal:
    clock: int
    dest: int
    value: int
    engine: str
    slot: tuple


def entry(program):
    data_flow = {"add_imm", "vselect", "select"}
    end = next(
        (pc for pc, row in enumerate(program) if any(s[0] not in data_flow for s in row.get("flow", ()))), len(program)
    )
    if end == 0:
        return []
    # Arithmetic proofs use zero-initialized scratch. A back edge into the
    # transformed prefix would execute them again under another entry state.
    pending = [end]
    seen = set()
    while pending:
        pc = pending.pop()
        if pc < end:
            raise ValueError("control flow re-enters the constant-routing prefix")
        if pc >= len(program) or pc in seen:
            continue
        seen.add(pc)
        slots = program[pc].get("flow", ())
        if len(slots) > SLOT_LIMITS["flow"]:
            raise ValueError("overbooked FLOW bundle")
        if not slots or slots[0][0] in data_flow | {"pause", "trace_write", "coreid"}:
            pending.append(pc + 1)
            continue
        slot = slots[0]
        name = slot[0]
        if name == "halt":
            continue
        if name not in {"jump", "cond_jump", "cond_jump_rel"}:
            raise ValueError("unresolved control transfer may re-enter constant-routing prefix")
        validate_slot("flow", tuple(slot))
        target = slot[-1]
        if name == "cond_jump_rel":
            target += pc + 1
        pending.append(target)
        if name != "jump":
            pending.append(pc + 1)
    return program[:end]


def words(ranges):
    return [word for addr, width in ranges for word in range(addr, addr + width)]


def analyze(block, jointly_route_immediates=False):
    reads = defaultdict(list)
    writes = defaultdict(list)
    known = []
    literals = []
    state = [ZERO] * SCRATCH_SIZE
    for clock, bundle in enumerate(block):
        # Initial scratch is zero. Memory is unconstrained, including inputs and header.
        known.append([next(iter(v)) if v is not None and len(v) == 1 else None for v in state])
        changes = {}
        for engine, slots in bundle.items():
            if len(slots) > SLOT_LIMITS[engine]:
                raise ValueError("input exceeds port limit")
            for slot in slots:
                validate_slot(engine, tuple(slot))
                wr, rd = slot_effects(engine, slot)
                for word in words(wr):
                    if writes[word] and writes[word][-1] == clock:
                        raise ValueError("simultaneous definitions of a scratch word")
                    writes[word].append(clock)
                values = transfer(engine, slot, state, {})
                changes.update(values)
                if slot[0] == "const" or jointly_route_immediates and slot[0] == "add_imm":
                    value = values[slot[1]]
                    if value is not None and len(value) == 1:
                        literals.append(Literal(clock, slot[1], next(iter(value)), engine, tuple(slot)))
                        continue
                for word in words(rd):
                    reads[word].append(clock)
        for word, value in changes.items():
            state[word] = value
    known.append([next(iter(v)) if v is not None and len(v) == 1 else None for v in state])
    return reads, writes, known, literals


def bounds(lit, size, reads, writes, ids):
    # Same-cycle reads observe the old definition. Fixed writes must stay strictly ordered.
    dates = writes[lit.dest]
    i = dates.index(lit.clock)
    lo = max((c for c in reads[lit.dest] if c <= lit.clock), default=0)
    hi = min((c - 1 for c in reads[lit.dest] if c > lit.clock), default=size - 1)
    if i and (dates[i - 1], lit.dest) not in ids:
        lo = max(lo, dates[i - 1] + 1)
    if i + 1 < len(dates) and (dates[i + 1], lit.dest) not in ids:
        hi = min(hi, dates[i + 1] - 1)
    return lo, hi


def original_immediate(lit, clock, writes, ids, domains, horizon):
    """Keep the original opcode, operands, and reaching version while retiming."""
    src = lit.slot[2]
    seq = writes[src]
    i = bisect_left(seq, lit.clock)
    guards = set()
    for writer, before in ((seq[i - 1] if i else -1, True), (seq[i] if i < len(seq) else horizon, False)):
        j = ids.get((writer, src))
        lo, hi = domains[j] if j is not None else (writer, writer)
        if (before and lo >= clock) or (not before and hi < clock):
            return {}
        if j is not None and ((before and hi >= clock) or (not before and lo < clock)):
            guards.add((j, before))
    return {lit.engine: {frozenset(guards): lit.slot}}


def add_minimal(mapping, key, guards, value):
    choices = mapping[key]
    if any(prior <= guards for prior in choices):
        return
    for prior in list(choices):
        if guards < prior:
            del choices[prior]
    choices[guards] = value


def donor_calendars(known, writes, ids, domains):
    # Include versions exposed only by moving a donor; both bounding writes
    # constrain its lifetime. A coissued reader sees the previous definition.
    horizon = len(known) - 1
    calendars = [defaultdict(dict) for _ in range(horizon)]
    for word in range(SCRATCH_SIZE):
        dates = [-1, *writes[word], horizon]
        for a, b in zip(dates, dates[1:]):
            value = known[a + 1][word]
            if value is None:
                continue
            prev, nxt = ids.get((a, word)), ids.get((b, word))
            earliest, latest = domains[prev] if prev is not None else (a, a)
            next_earliest, next_latest = domains[nxt] if nxt is not None else (b, b)
            for clock in range(earliest + 1, min(next_latest + 1, horizon)):
                guards = set()
                if prev is not None and latest >= clock:
                    guards.add((prev, True))
                if nxt is not None and next_earliest < clock:
                    guards.add((nxt, False))
                add_minimal(calendars[clock], value, frozenset(guards), word)
    return calendars


@lru_cache(maxsize=64)
def other_equations(values, targets):
    equations = defaultdict(list)
    for a in values:
        for b in values:
            for op in ("*", "&", "|", "<<", ">>", "==", "<", "%", "//", "cdiv"):
                if op in {"<<", ">>"} and b >= 32 or op in {"%", "//", "cdiv"} and b == 0:
                    continue
                value = BINARY[op](a, b) & MASK
                if value in targets:
                    equations[value].append((op, a, b))
    return equations


def recipes(lit, available_words, flow, alu, other):
    choices = defaultdict(dict)
    for a, left in available_words.items():
        if flow:
            for g, word in left.items():
                add_minimal(choices, "flow", g, ("add_imm", lit.dest, word, (lit.value - a) & MASK))
        if alu:
            partners = (("+", (lit.value - a) & MASK), ("-", (a - lit.value) & MASK), ("^", lit.value ^ a))
            for opcode, b in partners:
                for lg, x in left.items():
                    for rg, y in available_words.get(b, {}).items():
                        add_minimal(choices, "alu", lg | rg, (opcode, lit.dest, x, y))
    for opcode, a, b in other:
        for lg, x in available_words[a].items():
            for rg, y in available_words[b].items():
                add_minimal(choices, "alu", lg | rg, (opcode, lit.dest, x, y))
    return choices


def compulsory_loads(options, base, literals):
    """Hall lower bound after relaxing simultaneous donor-version compatibility."""
    ports = sorted({(t, e) for opts in options.values() for _, t, e, _ in opts if e != "load"})
    ids = {port: i for i, port in enumerate(ports)}
    capacities = [SLOT_LIMITS[e] - len(base[t].get(e, ())) for t, e in ports]
    domains = [{ids[t, e] for _, t, e, _ in options[j] if e != "load"} for j in range(len(literals))]
    result = capacity_matching(domains, capacities)
    neighbors = sorted({p for j in result.deficient_jobs for p in domains[j]})
    if len(result.deficient_jobs) - sum(capacities[p] for p in neighbors) != result.minimum_unmatched:
        raise ValueError("invalid deficient site set")
    supports = {(j, ports[p]) for j, allowed in enumerate(result.supported_ports) for p in allowed}
    supports.update((j, None) for j, ok in enumerate(result.can_be_unmatched) if ok)
    return {
        "minimum": result.minimum_unmatched,
        "sites": len(result.deficient_jobs),
        "neighborhood": [(*ports[p], capacities[p]) for p in neighbors],
        "site_definitions": [(literals[j].clock, literals[j].dest) for j in result.deficient_jobs],
        "matching_jobs": len(literals),
        "matching_ports": len(ports),
        "matching_edges": sum(map(len, domains)),
    }, supports


def route(
    program,
    arm="open",
    fixed=False,
    jointly_route_immediates=False,
    extended=False,
    deterministic_budget=2,
    *,
    measure=False,
    hall_cut=False,
    at_bound=False,
    filter_supports=False,
):
    if arm not in {"original", "forced", "open"} or deterministic_budget <= 0:
        raise ValueError("invalid arm or deterministic budget")
    block = entry(program)
    reads, writes, known, literals = analyze(block, jointly_route_immediates)
    ids = {(lit.clock, lit.dest): j for j, lit in enumerate(literals)}
    domains = [(l.clock, l.clock) if fixed else bounds(l, len(block), reads, writes, ids) for l in literals]
    model = cp_model.CpModel()
    dates = [model.new_int_var(lo, hi, f"issue_{j}") for j, (lo, hi) in enumerate(domains)]
    for word, seq in writes.items():
        for a, b in zip(seq, seq[1:]):
            if (a, word) in ids and (b, word) in ids:
                model.add(dates[ids[a, word]] < dates[ids[b, word]])
    selected = {(lit.clock, lit.engine, lit.slot) for lit in literals}
    base = [
        {e: [s for s in slots if (clock, e, tuple(s)) not in selected] for e, slots in bundle.items()}
        for clock, bundle in enumerate(block)
    ]
    options = defaultdict(list)
    by_port = defaultdict(list)
    pending = defaultdict(list)
    donors = donor_calendars(known, writes, ids, domains) if arm != "original" else None
    for clock, bundle in enumerate(base):
        free = {e: SLOT_LIMITS[e] - len(bundle.get(e, ())) for e in ("alu", "load", "flow")}
        residents = donors[clock] if donors is not None else {}
        targets = frozenset(lit.value for lit, (lo, hi) in zip(literals, domains, strict=True) if lo <= clock <= hi)
        other = other_equations(tuple(sorted(residents)), targets) if extended and free["alu"] and targets else {}
        for j, (lit, (lo, hi)) in enumerate(zip(literals, domains, strict=True)):
            if not lo <= clock <= hi:
                continue
            variants = (
                recipes(lit, residents, free["flow"], free["alu"], other.get(lit.value, ()))
                if arm != "original"
                else {}
            )
            if arm == "original" and lit.engine != "load" and free[lit.engine]:
                variants = original_immediate(lit, clock, writes, ids, domains, len(block))
            if free["load"] and arm != "forced" and (arm != "original" or lit.engine == "load"):
                variants["load"] = {frozenset(): ("const", lit.dest, lit.value)}
            for engine, variants_by_guard in variants.items():
                for guards, slot in variants_by_guard.items():
                    if (j, True) in guards:
                        continue
                    pending[j].append((guards, clock, engine, slot))
    hall, supports = compulsory_loads(pending, base, literals) if arm == "open" else (None, set())
    if filter_supports and not at_bound or at_bound and hall is None:
        raise ValueError("support filtering needs the maximum matching target")
    total = sum(map(len, pending.values()))
    for j in range(len(literals)):
        for guards, clock, engine, slot in pending[j]:
            if filter_supports and (j, None if engine == "load" else (clock, engine)) not in supports:
                continue
            v = model.new_bool_var(f"{engine}_{j}_{clock}_{len(options[j])}")
            model.add(dates[j] == clock).only_enforce_if(v)
            for k, before in guards:
                model.add(dates[k] < clock if before else dates[k] >= clock).only_enforce_if(v)
            by_port[clock, engine].append(v)
            options[j].append((v, clock, engine, slot))
    for j in range(len(literals)):
        model.add_exactly_one(v for v, *_ in options[j])
    for (clock, engine), vs in by_port.items():
        model.add(sum(vs) <= SLOT_LIMITS[engine] - len(base[clock].get(engine, ())))
    # Lexicographic: fewest load literals, then fewest FLOW substitutions, then moves.
    n = len(literals) + 1
    cost = sum(
        v * (n * n * (e == "load") + n * (e == "flow") + (t != literals[j].clock))
        for j, opts in options.items()
        for v, t, e, _ in opts
    )
    if hall_cut and hall:
        cohort = [ids[clock, dest] for clock, dest in hall["site_definitions"]]
        model.add(sum(v for j in cohort for v, _, e, _ in options[j] if e == "load") >= hall["minimum"])
    load_count = sum(v for opts in options.values() for v, _, e, _ in opts if e == "load")
    if at_bound:
        model.add(load_count == hall["minimum"])
    model.minimize(load_count if measure else cost)
    solver = cp_model.CpSolver()
    solver.parameters.max_deterministic_time = deterministic_budget
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    status = solver.solve(model)
    result = {
        "status": solver.status_name(status),
        "deterministic_time": solver.response_proto.deterministic_time,
        "literals": len(literals),
        "block_clocks": len(block),
    }
    result["routes_before_filter"] = total
    result["routes_after_filter"] = sum(map(len, options.values()))
    if measure:
        result["solver_bound_on_loads"] = solver.best_objective_bound
    if hall is not None:
        result["compulsory_loads"] = hall
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return None, result
    picked = []
    for j, opts in sorted(options.items()):
        ((_, t, e, slot),) = [opt for opt in opts if solver.value(opt[0])]
        base[t].setdefault(e, []).append(list(slot))
        picked.append((literals[j], t, e, slot))
    verify(block, base, picked)
    result["routes"] = dict(Counter(e for _, _, e, _ in picked))
    result["changed_dates"] = sum(l.clock != t for l, t, _, _ in picked)
    return base + program[len(block) :], result


def verify(before, after, picked):
    """Check all fixed reads and live-outs by word-version identity and prove each replacement constant."""
    starts = {(lit.clock, lit.dest): (j, lit.value) for j, (lit, *_rest) in enumerate(picked)}
    ends = {(t, slot[1]): (j, lit.value) for j, (lit, t, _, slot) in enumerate(picked)}

    def fingerprint(block, moved):
        state = [ZERO] * SCRATCH_SIZE
        versions = [None] * SCRATCH_SIZE
        events = []
        for t, bundle in enumerate(block):
            updates, names = {}, {}
            for engine in sorted(bundle):
                if len(bundle[engine]) > SLOT_LIMITS[engine]:
                    raise ValueError("overbooked calendar")
                for slot in bundle[engine]:
                    validate_slot(engine, tuple(slot))
                    wr, rd = slot_effects(engine, slot)
                    written = words(wr)
                    value = transfer(engine, slot, state, {})
                    key = (t, written[0]) if len(written) == 1 else None
                    if key in moved:
                        j, wanted = moved[key]
                        if value[written[0]] != frozenset({wanted}):
                            raise ValueError("rewritten definition does not prove original literal value")
                        name = ("literal", j)
                    else:
                        name = (t, engine, tuple(slot))
                        events.append((name, tuple(versions[w] for w in words(rd))))
                    for w in written:
                        if w in names:
                            raise ValueError("overlapping writes")
                        names[w] = (name, w)
                    updates.update(value)
            for w, val in updates.items():
                state[w] = val
                versions[w] = names[w]
        return events, versions

    if len(ends) != len(starts) or fingerprint(before, starts) != fingerprint(after, ends):
        raise ValueError("fixed read operands or block exit changed")


def match_first(program, *, jointly_route_immediates=False, extended=False, budget=2):
    """Try the relaxation bound, then restore every route if the target fails."""
    common = dict(measure=True, jointly_route_immediates=jointly_route_immediates, extended=extended)
    candidate, first = route(program, **common, at_bound=True, filter_supports=True, deterministic_budget=budget / 2)
    if candidate is not None:
        return candidate, [first]
    remaining = budget - first["deterministic_time"]
    if remaining <= 0:
        return None, [first]
    candidate, fallback = route(program, **common, deterministic_budget=remaining)
    return candidate, [first, fallback]


def write_tape(path, program):
    compressed = gzip.compress(json.dumps(program, separators=(",", ":")).encode(), mtime=0)
    with path.open("xb") as stream:
        stream.write(compressed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("program", type=Path)
    parser.add_argument("--write", type=Path)
    parser.add_argument(
        "--joint", action="store_true", help="also route singleton-valued scalar FLOW add_imm definitions"
    )
    parser.add_argument("--extended", action="store_true", help="allow additional single-issue scalar ALU equations")
    parser.add_argument("--measure", action="store_true", help="compare matched minimum-LOAD formulations")
    parser.add_argument(
        "--match-first", action="store_true", help="minimize LOADs with a matching probe and full fallback"
    )
    args = parser.parse_args()
    if args.measure and (args.match_first or args.write):
        parser.error("--measure emits comparison results on stdout")
    if args.write and (args.write.exists() or args.write.is_symlink()):
        parser.error("--write requires a fresh output path")
    program = json.loads(gzip.decompress(args.program.read_bytes()))
    if args.match_first:
        output, results = match_first(program, jointly_route_immediates=args.joint, extended=args.extended)
        print(json.dumps({"matching_first": results}), flush=True)
        if args.write and output is not None:
            write_tape(args.write, output)
        return
    if args.measure:
        for budget in (0.06, 2):
            for label, cut, target, prune in (
                ("open", False, False, False),
                ("hall_row", True, False, False),
                ("at_bound", False, True, False),
                ("at_bound_supported", False, True, True),
            ):
                _, result = route(
                    program,
                    "open",
                    False,
                    args.joint,
                    args.extended,
                    budget,
                    measure=True,
                    hall_cut=cut,
                    at_bound=target,
                    filter_supports=prune,
                )
                print(json.dumps({"budget": budget, "formulation": label, **result}), flush=True)
        return
    for fixed in (True, False):
        for arm in ("original", "forced", "open"):
            output, result = route(program, arm, fixed, args.joint, args.extended)
            print(json.dumps({"fixed": fixed, "arm": arm, **result}), flush=True)
            if output is not None and not fixed and arm == "open" and args.write:
                write_tape(args.write, output)


if __name__ == "__main__":
    main()
