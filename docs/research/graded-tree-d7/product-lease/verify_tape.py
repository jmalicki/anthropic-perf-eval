"""Prove the relocated physical loads agree on the same paths, then compare final Values."""

import argparse
from collections import Counter
from functools import cache
from itertools import count
import json
from pathlib import Path

import z3

from check import outgoing
from scripts.research.constant_issue_repair import instruction_digest
from scripts.research.frame_provenance import bundle_effect, commit, constant
from study import initial_memory, record_map
from verification.cfg_dataflow import Encoder
from verification.kernel_dataflow import _execute
from verification.memory_alias import AliasTerms
from verification.scratch_lane_demand import load_demand


class Relations:
    def __init__(self, terms):
        self.terms = terms
        self.memo = set()
        self.stats = Counter()

    def prove(self, left, right, pairs=None):
        if left == right and pairs is None:
            self.stats["structurally_identical"] += 1
            return
        # Hash outputs may be arbitrary, but occurrences of the same hash must
        # denote the same word on both sides. Keep masks, tests and selects exact.
        stack = [left, right]
        cut = set()
        seen = set()
        while stack:
            at = stack.pop()
            if at in seen:
                continue
            seen.add(at)
            op, *args = self.terms.defs[at]
            if op == "^" and all(self.terms.const_value(a) is None for a in args):
                cut.add(at)
            elif op not in ("const", "in"):
                stack.extend(args)
        names = {}

        @cache
        def shape(term):
            op, *args = self.terms.defs[term]
            if term in cut or op == "in":
                return ("atom", names.setdefault(term, len(names)))
            if op == "const":
                return (op, args[0])
            return (op, *(shape(a) for a in args))

        fingerprint = (shape(left), shape(right), None if pairs is None else tuple(sorted(pairs.items())))
        if fingerprint not in self.memo:
            enc = Encoder(self.terms, cut=frozenset(cut))
            left, right = enc(left, False), enc(right, False)
            bad = (
                (left != right) if pairs is None else z3.Or(*[z3.And(left == a, right != b) for a, b in pairs.items()])
            )
            solver = z3.SolverFor("QF_BV")
            solver.set(rlimit=2_000_000)
            solver.add(bad)
            result = solver.check()
            if result != z3.unsat:
                raise ValueError(
                    (
                        str(result),
                        str(solver.model()) if result == z3.sat else solver.reason_unknown(),
                        str(fingerprint)[:2000],
                    )
                )
            self.memo.add(fingerprint)
        self.stats["bitvector_checks"] += 1


def verify(source, after, kinds, retained, places, header, *, bank_reads=frozenset()):
    terms = AliasTerms()
    prover = Relations(terms)
    fresh = count()

    def atom():
        return terms._intern(("in", next(fresh)))

    records = record_map()
    slab = header + 2047
    # Each matched load may return arbitrary data. Reuse its symbol in the
    # candidate only after proving address correspondence and the exact value
    # in every possible physical source word. Untested padding stays fresh.
    source_reads = {}
    count_by_kind = Counter()

    def run(tape, mapping, original):
        finite = [constant(0)] * 1536
        memory = initial_memory(header)
        regs = [terms.const(0)] * 1536
        observed = {}
        stored = {}
        masks = load_demand(tape)
        for tick, bundle in enumerate(tape):
            pending = {}
            stores = {}
            for engine, slots in bundle.items():
                for i, op in enumerate(slots):
                    ref = (tick, engine, i)
                    if engine == "store":
                        width = 8 if op[0] == "vstore" else 1
                        (addr,) = finite[op[1]].values
                        assert header <= addr and (addr + width <= header + 511 or slab <= addr), (
                            header,
                            ref,
                            addr,
                            width,
                        )
                        for lane in range(width):
                            stores[addr + lane] = regs[op[2] + lane]
                            if addr + lane >= slab + 256:
                                observed[addr + lane] = regs[op[2] + lane]
                        continue
                    if engine != "load" or op[0] == "const":
                        dest, values, _ = _execute(terms, regs.__getitem__, engine, op)
                        pending.update(zip(dest, values, strict=True))
                        continue
                    assert op[0] in ("load", "vload")
                    if not original and ref in bank_reads:
                        assert op[0] == "vload"
                        (start,) = finite[op[2]].values
                        assert slab <= start <= slab + 256 - 8
                        # Recover the actual reaching scalar stores, respecting
                        # the machine's pre-bundle snapshot on a same-tick read.
                        for lane in range(8):
                            pending[op[1] + lane] = stored[start + lane]
                        count_by_kind["bank_words"] += 8
                        continue
                    old = ref if original else mapping[ref]
                    kind = kinds[old]
                    width = 8 if op[0] == "vload" else 1
                    address = regs[op[2]]
                    bases = finite[op[2]].values
                    assert bases
                    demand = masks[tick, op[1]]
                    if original:
                        data = {a: tuple(memory[a : a + width]) for a in bases}
                        result = []
                        for j in range(width):
                            values = {w[j].const for w in data.values()}
                            word = (
                                terms.const(next(iter(values))) if len(values) == 1 and None not in values else atom()
                            )
                            result.append(word)
                        source_reads[ref] = address, data, result
                    else:
                        previous, data, source_result = source_reads[old]
                        transform = kind in ("d3", "d5")
                        pairs = {a: slab + places[records[kind, a]] if transform else a for a in data}
                        assert set(pairs.values()) == bases, (header, old, kind)
                        if len(bases) > 1:
                            try:
                                prover.prove(previous, address, pairs if transform else None)
                            except ValueError as exc:
                                raise ValueError((header, old, ref, kind, exc)) from exc
                        result = []
                        for j in range(width):
                            if kind == "d5" and 3 <= j <= (3 if bank_reads else 6):
                                for a, location in pairs.items():
                                    word = memory[location + j].const
                                    assert (
                                        word
                                        == outgoing(header, records[kind, a])[j - 3]
                                        == 4 * a + header - 8709 - 4 * (j - 3)
                                    )
                                result.append(
                                    terms.fma(previous, terms.const(4), terms.const(header - 8709 - 4 * (j - 3)))
                                )
                            elif demand & (1 << j) and not (transform and j >= 3):
                                for a, location in pairs.items():
                                    v = data[a][j]
                                    assert (v.origin is not None or v.const is not None) and v == memory[
                                        location + j
                                    ], (header, old, kind, a, j)
                                result.append(source_result[j])
                            else:
                                result.append(atom())
                        count_by_kind[kind] += len(bases)
                    pending.update((op[1] + j, word) for j, word in enumerate(result))
            stored.update(stores)
            commit(bundle_effect(bundle, finite, memory, tick=tick), finite, memory)
            for addr, value in pending.items():
                regs[addr] = value
        assert observed.keys() == set(range(slab + 256, slab + 512))
        return observed

    left = run(source, {}, True)
    right = run(after, retained, False)
    for addr in left:
        prover.prove(left[addr], right[addr])
    return dict(
        possible_addresses=count_by_kind,
        final_values=len(left),
        address_and_value_checks=prover.stats,
        distinct_unsat_queries=len(prover.memo),
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("source", "audit", "plan", "tape", "provenance"):
        p.add_argument(name, type=Path)
    args = p.parse_args()
    source, (_, links), plan, tape, provenance = (json.loads(path.read_text()) for path in vars(args).values())
    assert instruction_digest(source) == provenance["source_sha256"] == plan["source_sha256"]
    assert instruction_digest(tape) == provenance["tape_sha256"]
    kinds = {tuple(dest): kind for _, dest, kind in links}
    retained = {tuple(dest): tuple(old) for old, dest, _ in provenance["retained"] if tuple(old) in kinds}
    assert set(retained.values()) == set(kinds) and len(retained) == len(kinds)
    banks = {tuple(bank["load"]) for bank in provenance.get("banks", ())}
    if banks:
        rows = [row for stage in provenance["stages"] for row in stage["rows"]]
    else:
        rows = plan["best"]["stage"]
    places = {tuple(row["bits"]): row["relative_word"] for row in rows}
    assert places.keys() == set(record_map().values()) and banks.isdisjoint(retained)
    for header in (7, 8):
        print(header, json.dumps(verify(source, tape, kinds, retained, places, header, bank_reads=banks)), flush=True)


if __name__ == "__main__":
    main()
