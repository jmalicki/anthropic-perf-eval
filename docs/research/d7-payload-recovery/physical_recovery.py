"""Reconstruct three real restore operands from paid D7 payload on the full sparse tape."""

from collections import Counter, defaultdict
from copy import deepcopy
from pathlib import Path
import argparse
import json

from recoverable_fields import base, graph, s, source_fields
from geometry import z
from release import releases
from scripts.inspect_schedule import slot_effects
from scripts.research.constant_issue_repair import checked_ops, instruction_digest
from scripts.research.affine_select_repack import verify_same_memory
from verification.memory_alias import AliasTerms
from scripts.research.frozen_region import FrozenRegion
from solver.count_bounds.replay import simulate_samples

META = dict(forest_height=10, batch_size=256, rounds=16, values_only=True, seed=123)
MASK = 0xB55A4F09


class RecoveryTerms(AliasTerms):
    """Normalize (word XOR mask) XOR mask to the original 32-bit word."""

    def binop(self, op, a, b):
        if op == "^":
            for outer, other in ((a, b), (b, a)):
                term = self.defs[outer]
                if term[0] == "^" and other in term[1:]:
                    return term[2] if term[1] == other else term[1]
        return super().binop(op, a, b)


def holes(code, original, earliest, latest):
    used = set()
    for bundle in code[earliest : latest + 1]:
        for engine, slots in bundle.items():
            for slot in slots:
                for group in slot_effects(engine, slot):
                    for addr, width in group:
                        used.update(range(addr, addr + width))
    for addr in range(1536):
        writer = original.source(addr, earliest)
        if any(r[0] >= earliest for r in original.versions.get((addr, writer), ())):
            used.add(addr)
    return set(range(1536)) - used


def take(free, width):
    for addr in sorted(free):
        span = set(range(addr, addr + width))
        if span <= free:
            free.difference_update(span)
            return addr
    raise ValueError(f"no {width}-word region free for the bounded replay")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", type=Path)
    args = parser.parse_args()
    code, dates = z.compose(s.executable, 3, 57)
    original = FrozenRegion(code, (), start=0, stop=len(code))
    moved = releases()["d3_d5"]
    snapshots = {}
    for t, e, i in moved:
        tick = dates[t]
        op = graph.slots[t, e, i]
        snapshots[tick, e, code[tick][e].index(op)] = op
    # Choose one complete family (one parent pack and two child packs)
    # that has three real raw restores in the unmodified full-size graph.
    packs = (135, 271, 279)
    sources = {}
    for header in (7, 8):
        for (family, addr), (origin, mask) in source_fields(header).items():
            if family == "d7" and any(p <= origin < p + 8 for p in packs):
                assert mask == MASK
                physical = s.anchor + (addr - (header - 5))
                assert sources.setdefault(origin, physical) == physical
    windows = sorted({(a - s.anchor) // 8 * 8 + s.anchor for a in sources.values()})
    assert len(sources) == 24 and len(windows) == 4
    # Load into wholly untouched scratch, so existing bindings stay valid.
    start = 750
    rows = defaultdict(dict)
    captured = defaultdict(set)
    for h in (7, 8):

        def observe(tick, scratch, memory):
            if tick < start:
                return
            for ref in [(tick, "store", i) for i in range(len(code[tick].get("store", ())))]:
                if ref in snapshots:
                    op = snapshots[ref]
                    p = scratch[op[1]].const - h
                    if p in packs:
                        assert all(
                            scratch[op[2] + i].origin == h + p + i and not scratch[op[2] + i].mask for i in range(8)
                        )
                        captured[p].add(ref)
            for value in (MASK, 0, *windows):
                regs = {r for r, w in enumerate(scratch) if w.const == value}
                if value in rows[tick]:
                    rows[tick][value] &= regs
                else:
                    rows[tick][value] = regs
            for w in windows:
                valid = all(
                    memory[a].origin == h + origin and memory[a].mask == MASK
                    for origin, a in sources.items()
                    if w <= a < w + 8
                )
                rows[tick][("live", w)] = rows[tick].get(("live", w), True) and valid

        base.prove(code, h, observe=observe)
    assert set(captured) == set(packs) and all(len(refs) == 1 for refs in captured.values())
    sinks = {p: next(iter(refs)) for p, refs in captured.items()}
    first = min(t for t, _, _ in sinks.values())
    last = max(t for t, _, _ in sinks.values())
    load_ticks = [t for t in range(start, first) for _ in range(2 - len(code[t].get("load", ())))]
    flow_ticks = [t for t in range(start, first) if not code[t].get("flow") and rows[t][MASK]]
    new = deepcopy(code)
    reads = {}
    reserved = set()
    helpers = []
    for w in windows:
        date = next(t for t in load_ticks if rows[t][("live", w)] and (rows[t][w] or any(f < t for f in flow_ticks)))
        load_ticks.remove(date)
        if rows[date][w]:
            ptr = min(rows[date][w])
        else:
            t = max(f for f in flow_ticks if f < date)
            flow_ticks.remove(t)
            ptr = take(holes(code, original, t, date) - reserved, 1)
            reserved.add(ptr)
            new[t].setdefault("flow", []).append(["add_imm", ptr, min(rows[t][MASK]), w - MASK])
            helpers.append(t)
        reg = take(holes(code, original, date, first) - reserved, 8)
        reserved.update(range(reg, reg + 8))
        new[date].setdefault("load", []).append(["vload", reg, ptr])
        reads[w] = (date, reg)
    raw = {}
    for p in packs:
        raw[p] = take(holes(code, original, first, sinks[p][0]) - reserved, 8)
        reserved.update(range(raw[p], raw[p] + 8))
        t, e, i = sinks[p]
        new[t][e][i][2] = raw[p]
    mask = min(rows[first][MASK] - reserved)
    decode = []
    for p in packs:
        for i in range(8):
            addr = sources[p + i]
            window = next(w for w in windows if w <= addr < w + 8)
            decode.append(["^", raw[p] + i, reads[window][1] + addr - window, mask])
    new[first:first] = [{"alu": decode[:12]}, {"alu": decode[12:]}]
    candidate = META | {"instrs": new}
    from z3 import BitVecs, Solver, unsat

    x, mask_var = BitVecs("raw mask", 32)
    proof = Solver()
    proof.add(((x ^ mask_var) ^ mask_var) != x)
    assert proof.check() == unsat
    for h in (7, 8):
        base.prove(new, h)
    candidate_ops = checked_ops(candidate)
    verify_same_memory(
        candidate,
        candidate_ops,
        [op.cycle for op in candidate_ops],
        checked_ops(META | {"instrs": code}),
        terms_type=RecoveryTerms,
    )
    replay = simulate_samples(candidate, seeds=(0, 42, 123, 9241))
    lifetimes = []
    for p, (t, e, i) in sinks.items():
        orig = snapshots[t, e, i][2]
        for word in range(orig, orig + 8):
            writer = original.source(word, t)
            others = [r[0] for r in original.versions[word, writer] if r != (t, e, i)]
            lifetimes.append((writer[0], max([writer[0], *others]), t))
    relief = {t: sum(new_end < t <= old_end for born, new_end, old_end in lifetimes) for t in (348, 463, 558, 700)}
    delta = Counter(e for b in new for e, ops in b.items() for _ in ops)
    delta.subtract(e for b in code for e, ops in b.items() for _ in ops)
    print(
        json.dumps(
            dict(
                source=instruction_digest(code),
                result=instruction_digest(new),
                cycles=replay["cycles"],
                samples=len(replay["samples"]),
                issue_delta=dict(delta),
                fields=list(packs),
                existing_slot_reads={w: t for w, (t, r) in reads.items()},
                flow_dates=sorted(helpers),
                decode_before=first,
                restore_ticks={p: r[0] for p, r in sinks.items()},
                original_version_lifetime_relief=relief,
            ),
            indent=2,
        )
    )
    if args.write:
        with args.write.open("x") as stream:
            json.dump(candidate, stream, separators=(",", ":"))


if __name__ == "__main__":
    main()
