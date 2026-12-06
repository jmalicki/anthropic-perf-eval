"""Reschedule typed gather consumers on the two arithmetic engines of the native source."""

import argparse
from bisect import bisect_left
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat.python import cp_model

from packed_placement import KERNEL_SHA, SSA_SHA, WIDTH, Physical, recorded_shape, replay, require
from problem import SCRATCH_SIZE, SLOT_LIMITS
from scripts.inspect_schedule import slot_effects
from scripts.research.scratch_repack import repack
from solver.gather_packing import apply, discover
from verification.ssa_equivalence import check_temporal_equivalence

EQUIVALENT_ALU = {"^", "+", "-", "*", "<<", ">>", "&", "|", "==", "<"}


def intersect(limits):
    return max(a for a, _ in limits), min(b for _, b in limits)


def read_range(f, word, ref):
    writers = f.writes[word]
    pos = bisect_left(writers, (ref[0],))
    return (writers[pos - 1][0] + 1 if pos else 0, writers[pos][0] if pos < len(writers) else len(f.tape) - 1)


def write_range(f, word, ref):
    writers = f.writes[word]
    pos = writers.index(ref)
    old = writers[pos - 1] if pos else None
    low = max([old[0] + 1 if old else 0, *(c[0] for c in f.users[word, old])])
    high = min(
        [
            writers[pos + 1][0] - 1 if pos + 1 < len(writers) else len(f.tape) - 1,
            *(c[0] - 1 for c in f.users[word, ref]),
        ]
    )
    return low, high


def dates(f, ref, lane):
    _, dst, a, b = f.slot(ref)
    return intersect([read_range(f, a + lane, ref), read_range(f, b + lane, ref), write_range(f, dst + lane, ref)])


def exchange_range(f, ref, lane, xor, packed_at, other):
    """Preserve RAW/WAR/WAW order across the two changed instructions.

    Reads see the pre-bundle state. A read and a following overwrite may
    share a clock. Two writes or a write followed by a read must be apart.
    """
    low, high = dates(f, ref, lane)
    _, dst, a, b = f.slot(ref)
    for j, scalar in enumerate(xor):
        scalar_dst = f.slot(scalar)[1]
        for first_word, victim_writes in ((dst + lane, True), (a + lane, False), (b + lane, False)):
            for second_word, scalar_writes in ((scalar_dst, True), (other + j, False)):
                if first_word != second_word or not (victim_writes or scalar_writes):
                    continue
                if (ref[0], victim_writes) < (scalar[0], scalar_writes):
                    high = min(high, packed_at - int(victim_writes))
                else:
                    low = max(low, packed_at + int(scalar_writes))
    return low, high


def bind(f, pack):
    xor = [f.refs[i] for i in pack.scalars]
    loads = [f.refs[i] for i in pack.loads]
    state, dst = [], []
    for r, l in zip(xor, loads, strict=True):
        code, dest, a, b = f.slot(r)
        opcode, data, _ = f.slot(l)
        require(
            code == pack.code and opcode == "load" and (a == data) != (b == data) and f.users[data, l] == [r],
            "expected exactly one physical payload use",
        )
        other = b if a == data else a
        state.append(other)
        dst.append(dest)
    require(all(ws == list(range(ws[0], ws[0] + WIDTH)) for ws in (state, dst)), "unassembled physical vector")
    span = intersect(
        [
            *(read_range(f, w, r) for w, r in zip(state, xor, strict=True)),
            *(write_range(f, w, r) for w, r in zip(dst, xor, strict=True)),
            (max(r[0] for r in loads) + 1, len(f.tape) - 1),
        ]
    )
    return xor, loads, state[0], dst[0], span


def problem(f, pack):
    xor, _, other, _, (lo, hi) = bind(f, pack)
    capacity = [SLOT_LIMITS["alu"] - len(b.get("alu", [])) for b in f.tape]
    for r in xor:
        capacity[r[0]] += 1

    def clocks(bounds):
        return [[t for t in range(a, b + 1) if capacity[t]] for a, b in bounds]

    ordinary = clocks([dates(f, r, 0) for r in xor])
    offers = []
    free_vectors = []
    relocations = []
    for tick in range(lo, hi + 1):
        incumbents = f.tape[tick].get("valu", [])
        if len(incumbents) < SLOT_LIMITS["valu"]:
            free_vectors.append(tick)
            offers.append((tick, None, []))
        for i, instr in enumerate(incumbents):
            victim = (tick, "valu", i)
            writes, reads = f.effects[victim]
            start, end = intersect(
                [*(write_range(f, a, victim) for a in writes), *(read_range(f, a, victim) for a in reads)]
            )
            relocations.extend(
                (victim, t)
                for t in range(start, end + 1)
                if t != tick and len(f.tape[t].get("valu", [])) < SLOT_LIMITS["valu"]
            )
            if instr[0] not in EQUIVALENT_ALU:
                continue
            possible = clocks([exchange_range(f, victim, j, xor, tick, other) for j in range(WIDTH)])
            if all(possible):
                offers.append((tick, victim, possible))
    return (capacity, ordinary, offers), free_vectors, relocations


def solve(instance, mode, budget):
    """Date the eight scalar instructions or activate one exchange on the same calendar."""
    capacity, ordinary, offers = instance
    model = cp_model.CpModel()
    arms = []
    if mode != "forced":
        arms.append((None, None, ordinary))
    if mode != "original":
        arms.extend(offers)
    active = [model.new_bool_var("choose") for _ in arms]
    model.add_exactly_one(active)
    ready = model.new_int_var(0, len(capacity), "gather_complete")
    at = defaultdict(list)
    choices = []
    for i, (tick, _, lanes) in enumerate(arms):
        if tick is not None:
            model.add(ready >= tick + 1).only_enforce_if(active[i])
        jobs = []
        for times in lanes:
            flags = [model.new_bool_var("lane") for _ in times]
            model.add(sum(flags) == active[i])
            for t, flag in zip(times, flags, strict=True):
                at[t].append(flag)
                if tick is None:
                    model.add(ready >= t + 1).only_enforce_if(flag)
            jobs.append(list(zip(times, flags, strict=True)))
        choices.append(jobs)
    for t, flags in at.items():
        model.add(sum(flags) <= capacity[t])
    model.minimize(ready)
    solver = cp_model.CpSolver()
    solver.parameters.max_deterministic_time = budget
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 0
    status = solver.solve(model)
    result = {
        "status": solver.status_name(status),
        "deterministic": round(solver.response_proto.deterministic_time, 12),
    }
    if status == cp_model.INFEASIBLE:
        return result
    require(status == cp_model.OPTIMAL, "unresolved bounded timing query")
    i = next(i for i, b in enumerate(active) if solver.value(b))
    tick, victim, _ = arms[i]
    result.update(
        ready=solver.value(ready),
        bound=round(solver.best_objective_bound),
        tick=tick,
        victim=victim,
        clocks=[next(t for t, b in bins if solver.value(b)) for bins in choices[i]],
    )
    return result


def digest(x):
    return sha256(json.dumps(x, separators=(",", ":")).encode()).hexdigest()


def realize(f, pairs):
    """Emit a virtual tape with private payload vectors. Recolor it into real scratch below."""
    drop = set()
    insert = defaultdict(list)
    change = {}
    origins = {}
    for i, (p, r) in enumerate(pairs):
        xor, loads, other, dest, _ = bind(f, p)
        tick = r["tick"]
        if tick is None:
            for ref, date in zip(xor, r["clocks"], strict=True):
                drop.add(ref)
                insert[date, "alu"].append((f.slot(ref), [(ref, 0)]))
            continue
        base = SCRATCH_SIZE + WIDTH * i
        for j, l in enumerate(loads):
            op, _, addr = f.slot(l)
            change[l] = [op, base + j, addr]
        drop.update(xor)
        insert[tick, "valu"].append(([p.code, dest, base, other], [(ref, 0) for ref in xor]))
        if r["victim"] is not None:
            ref = tuple(r["victim"])
            require(ref not in drop, "overlapping vector exchanges")
            drop.add(ref)
            op, d, a, b = f.slot(ref)
            for j, t in enumerate(r["clocks"]):
                insert[t, "alu"].append(([op, d + j, a + j, b + j], [(ref, j)]))
    result = []
    for t, src in enumerate(f.tape):
        bundle = {}
        for e in sorted(set(src) | {e for tick, e in insert if tick == t}):
            scheduled = []
            for i, slot in enumerate(src.get(e, ())):
                ref = (t, e, i)
                if ref not in drop:
                    scheduled.append((change.get(ref, slot), ref))
            scheduled.extend(insert[t, e])
            if scheduled:
                require(len(scheduled) <= SLOT_LIMITS[e], "joint issue overload")
                bundle[e] = [slot for slot, _ in scheduled]
                for i, (_, original) in enumerate(scheduled):
                    origins[t, e, i] = original
        result.append(bundle)
    return result, origins


def signatures(tape, known=None, expected=None):
    """Match scalar semantics and every pre-bundle operand version, including stores."""
    words = {}
    all_outputs = {}
    for t, bundle in enumerate(tape):
        pending = {}
        for e, slots in bundle.items():
            for i, slot in enumerate(slots):
                ref = t, e, i
                writes, reads = slot_effects(e, slot)
                lanes = writes[0][1] if writes else (WIDTH if slot[0] == "vstore" else 1)
                origin = known.get(ref) if known is not None else ref
                for j in range(lanes):
                    source = (origin, j) if isinstance(origin, tuple) else origin[j]
                    args = [
                        words.get(start + (j if width > 1 else 0), ("initial", start + (j if width > 1 else 0)))
                        for start, width in reads
                    ]
                    if slot[0] in ("^", "+", "*", "&", "|", "=="):
                        args = sorted(args, key=repr)
                    extra = slot[-1] if slot[0] in ("const", "add_imm") else None
                    sig = (slot[0], args, extra)
                    if e in ("load", "store"):
                        require(source == (ref, j), "memory effect moved")
                    require(source not in all_outputs, "duplicated lane")
                    if expected is not None:
                        require(expected[source] == sig, f"changed reaching operands at {source}")
                    all_outputs[source] = sig
                    if writes:
                        w = writes[0][0] + j
                        require(w not in pending, "overlapping same-cycle writes")
                        pending[w] = source
        words.update(pending)
    if expected is not None:
        require(all_outputs.keys() == expected.keys(), "missing original lane")
    return all_outputs


def run(source, baseline, logical, tape, budget, export):
    physical = Physical(source, baseline)
    mapping = []
    for op in source["ops"]:
        t, e, i = physical.refs[op["id"]]
        mapping.append({**op, "slot": tape[t][e][i]})
    f = Physical({**source, "ops": mapping}, tape)
    auxiliary = logical.get("auxiliary_uses", ())
    packs = discover(logical["ssa_ops"], logical["vector_group_lanes"], auxiliary)
    rows = []
    chosen = []
    improving = []
    for p in packs:
        instance, free, relocations = problem(f, p)
        require(not relocations, "native window admits a vector relocation; add it to the comparison")
        arms = {mode: solve(instance, mode, budget) for mode in ("original", "forced", "open")}
        ordinary, forced, opened = arms.values()
        require(opened["ready"] == min(ordinary["ready"], forced.get("ready", len(tape) + 1)), "arm union mismatch")
        source_ready = max(f.refs[i][0] + 1 for i in p.scalars)
        require(ordinary["ready"] == source_ready, "retimed scalar optimum needs its own physical witness")
        if "ready" in forced:
            chosen.append((p, forced))
            if forced["ready"] < ordinary["ready"]:
                improving.append((p, forced))
        rows.append(
            {
                "group": p.group,
                "free_vector_dates": free,
                "vector_only_moves": relocations,
                "source_ready": source_ready,
                "arms": arms,
            }
        )
    expected = signatures(tape)
    shape = recorded_shape(source)
    require(shape is not None, "missing native shape")
    output = {}
    if export:
        export.mkdir()
    for name, pairs in (("original", []), ("all_placeable", chosen), ("open", improving)):
        virtual, origins = realize(f, pairs)
        signatures(virtual, origins, expected)
        physical, cert = repack(virtual, source_words=SCRATCH_SIZE + WIDTH * len(pairs), budget=SCRATCH_SIZE)
        ops, groups = apply(logical["ssa_ops"], logical["vector_group_lanes"], [p for p, _ in pairs], auxiliary)
        rewritten = {**logical, "ssa_ops": ops, "vector_group_lanes": groups}
        proofs = check_temporal_equivalence(logical, rewritten, samples=2) if pairs else []
        require(all(p.ok for p in proofs), "packed SSA equivalence unresolved")
        if export:
            with (export / f"{name}.json").open("x") as out:
                json.dump(physical, out, separators=(",", ":"))
            changes = [[ref, ids] for ref, ids in origins.items() if ids != ref]
            with (export / f"{name}-origins.json").open("x") as out:
                json.dump(changes, out, separators=(",", ":"))
        output[name] = {
            "groups": [p.group for p, _ in pairs],
            "repack": cert,
            "ssa_proved_words": [p.proved_words for p in proofs],
            "tape_sha256": digest(physical),
            "physical": replay(baseline, physical, shape),
        }
    return {
        "kernel_sha256": KERNEL_SHA,
        "source_sha256": SSA_SHA,
        "budget": budget,
        "sites": rows,
        "verified_lane_definitions": len(expected),
        "placements": output,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("source", "kernel", "narrow_ssa", "narrow_tape"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("--budget", type=float, default=0.2)
    parser.add_argument("--export", type=Path)
    args = parser.parse_args()
    s, k = args.source.read_bytes(), args.kernel.read_bytes()
    require((sha256(s).hexdigest(), sha256(k).hexdigest()) == (SSA_SHA, KERNEL_SHA), "unmatched native source")
    logical = json.loads(args.narrow_ssa.read_bytes())
    require(
        sha256(json.dumps(logical, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        == "f96e8bd42fc9ef7083f3662749d4544714538ea7e2cb5bb26c792d6a94b3a46b",
        "unmatched unplaced SSA",
    )
    tape = json.loads(args.narrow_tape.read_bytes())
    require(digest(tape) == "48f4bd6790aa1fb6b8fa4dff667a1d3d9dc13d0064b10435430c4b3f7484681c", "unmatched narrow tape")
    print(
        json.dumps(
            run(json.loads(s), json.loads(k)["instrs"], logical, tape, args.budget, args.export),
            sort_keys=True,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
