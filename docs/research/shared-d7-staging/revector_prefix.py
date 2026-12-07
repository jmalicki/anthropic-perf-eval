"""Replay the arithmetic prefix certificate for the granted #779 tapes."""

from collections import Counter, defaultdict
from hashlib import sha256
import json

import sparse_splats
from scripts.kernel_lift import CAP, VLEN, Graph, asap, condense, heights, scratch_edges
from scripts.research.affine_select_repack import new_operation
from scripts.research.constant_issue_repair import checked_ops
from scripts.research.retiming_revectorization import alu_octets
from solver.finite_jump_domains import validate_slot
from verification.memory_alias import KOp


META = {"batch_size": 256, "forest_height": 10, "rounds": 16}
CAPACITY = CAP["alu"] + VLEN * CAP["valu"]
ARMS = {
    0: ("bb6c1f6c355cfbefdb5a9bfaa7a11727a054712f92dc38e65c8affd1327f2f18", 888, "load", 774),
    32: ("9404fed9d1393bb6dea217be6aebe9520c36326219d413e92bc474fc8241b648", 880, "flow", 89),
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def independent_raw(ops, grants):
    """Reconstruct operand versions, treating unwritten words as initial-zero live-ins."""
    by_tick = defaultdict(list)
    for op in ops:
        by_tick[op.cycle].append(op)
    grant_by_tick = {op.cycle: op for op in grants}
    require(len(grant_by_tick) == len(grants), "two grant writes share a bundle")
    raw = set()
    writer = {}
    initial_reads = set()
    for tick in sorted(by_tick.keys() | grant_by_tick.keys()):
        writes = {}
        for op in by_tick[tick]:
            for word in op.reads:
                if word in writer:
                    raw.add((writer[word], op.index))
                else:
                    initial_reads.add(word)
            for word in op.writes:
                require(word not in writes, "two original slots overwrite the same word in a bundle")
                writes[word] = op.index
        if tick in grant_by_tick:
            grant = grant_by_tick[tick]
            require(not writes.keys() & set(grant.writes), "grant overlaps an original same-bundle write")
            writes.update(dict.fromkeys(grant.writes, grant.index))
        writer.update(writes)
    return raw, len(initial_reads)


def check_octets(ops, tape):
    # This receipt counts the octets that share a source bundle.
    groups = [group for group in alu_octets(ops) if all(ops[i].cycle == ops[group[0]].cycle for i in group)]
    require(len({i for group in groups for i in group}) == VLEN * len(groups), "overlapping source octets")
    for group in groups:
        first = ops[group[0]]
        name, dest, left, right = first.slot
        validate_slot("valu", tuple(first.slot))
        vector = new_operation(first.index, first.cycle, "valu", first.slot)
        words = [ops[i] for i in group]
        require(
            all(
                op.cycle == first.cycle and op.slot == [name, dest + i, left + i, right + i]
                for i, op in enumerate(words)
            ),
            "vector encoding changes the ordered lane mapping",
        )
        require(set(vector.reads) == {w for op in words for w in op.reads}, "vector changes the scratch reads")
        require(set(vector.writes) == {w for op in words for w in op.writes}, "vector changes the scratch writes")
    return {
        "groups": len(groups),
        "opcodes": dict(Counter(ops[group[0]].slot[0] for group in groups)),
        "original_tick_has_valu_space": sum(
            len(tape[ops[group[0]].cycle].get("valu", [])) < CAP["valu"] for group in groups
        ),
    }


def prefix_cut(releases, horizon, first):
    demand = sum(weight for tick, weight in releases.items() if tick >= first)
    capacity = CAPACITY * (horizon - first)
    return {
        "horizon": horizon,
        "first_tick": first,
        "work": demand,
        "capacity": capacity,
        "deficit": max(0, demand - capacity),
    }


def move_tokens_earlier(releases, count, before):
    """Promote individual lane tokens to the tick before a tested window."""
    new = releases.copy()
    require(0 <= count <= sum(n for t, n in new.items() if t >= before), "not enough late tokens")
    remaining = count
    for tick in sorted(t for t in new if t >= before):
        delta = min(remaining, new[tick])
        remaining -= delta
        new[tick] -= delta
        new[before - 1] += delta
        if not remaining:
            break
    return new


def fixed_scratch_witness(ops, edges, raw, horizon, engine, last):
    graph = Graph(ops, edges, 0, raw, {})
    grouped = condense(graph)
    heads, tails = asap(graph, grouped), heights(graph, grouped)
    members = [
        op.index for op in ops if op.engine == engine and 0 <= heads[op.index] <= horizon - tails[op.index] <= last
    ]
    available = CAP[engine] * (last + 1)
    require(len(set(members)) == len(members) and len(members) > available, "fixed-scratch witness no longer overloads")
    return {
        "horizon": horizon,
        "first_tick": 0,
        "last_tick": last,
        "engine": engine,
        "demand": len(members),
        "capacity": available,
        "lower_bound": horizon + 1,
    }


def analyze(tape, dates):
    ops = checked_ops(dict(META, instrs=tape))
    roots = sorted(sparse_splats.s.base.replaced)
    grants = [
        KOp(len(ops) + k, dates[ref[0]], "external", [], writes=sorted(sparse_splats.s.g.write[ref]))
        for k, ref in enumerate(roots)
    ]
    require(len(grants) == 32, "expected all 32 granted R7 vectors")
    require(all(op.writes == list(range(op.writes[0], op.writes[0] + VLEN)) for op in grants), "invalid grant span")
    all_ops = [*ops, *grants]
    physical, raw = scratch_edges(all_ops)
    replay, initial_words = independent_raw(ops, grants)
    require(raw == replay, "physical and independent operand version graphs disagree")
    require(
        all(all_ops[i].cycle + lag <= all_ops[j].cycle for (i, j), lag in physical.items()),
        "source clocks violate physical scratch order",
    )
    # Source dates identify operand versions. Erase all dates and even the
    # grant's write-to-read tick, so its value can be ready at tick zero.
    graph = Graph(all_ops, {(i, j): int(i < len(ops)) for i, j in raw}, 0, raw, {})
    releases = asap(graph, condense(graph))
    require(all(releases[op.index] == 0 for op in grants), "grant unexpectedly has an input")
    lanes = Counter()
    for op in ops:
        if op.engine in ("alu", "valu"):
            lanes[releases[op.index]] += VLEN if op.engine == "valu" else 1
    return ops, grants, physical, raw, initial_words, lanes


def report(relays):
    expected_digest, fixed_horizon, fixed_engine, fixed_last = ARMS[relays]
    tape, dates = sparse_splats.compose(sparse_splats.s.oracle, relays, 0)
    digest = sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest()
    require(digest == expected_digest, "conditional tape digest mismatch")
    ops, grants, physical, raw, initial_words, lanes = analyze(tape, dates)
    cuts = [prefix_cut(lanes, h, first) for h in (859, 860) for first in (0, 1, 2, 3)]
    relaxed = []
    for first in (1, 3):
        threshold = prefix_cut(lanes, 860, first)["deficit"]
        for count in range(max(0, threshold - 1), threshold + 1):
            lifted = move_tokens_earlier(lanes, count, first)
            relaxed.append({"promoted_lane_tokens": count, **prefix_cut(lifted, 860, first)})
    return {
        "relays": relays,
        "source_sha256": digest,
        "engine_counts": dict(Counter(op.engine for op in ops)),
        "initial_zero_words_read": initial_words,
        "granted_vectors": len(grants),
        "grant_raw_edges": sum(i >= len(ops) for i, _ in raw),
        "raw_edges": len(raw),
        "arithmetic_lanes": sum(lanes.values()),
        "earliest_lane_tokens_0_through_3": [lanes[tick] for tick in range(4)],
        "arithmetic_lanes_available_before_tick_3": min(
            sum(lanes[tick] for tick in range(3)), min(CAPACITY, lanes[0]) + 2 * CAPACITY
        ),
        "octets": check_octets(ops, tape),
        "raw_prefix_cuts": cuts,
        "h860_prefix_relaxations": relaxed,
        "fixed_scratch_witness": fixed_scratch_witness(
            [*ops, *grants], physical, raw, fixed_horizon, fixed_engine, fixed_last
        ),
    }


if __name__ == "__main__":
    print(json.dumps([report(relays) for relays in ARMS], indent=2))
