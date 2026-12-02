"""Check and replay a pinned-calendar hash-tail substitution on both layouts."""

import argparse
from collections import Counter
from copy import deepcopy
import hashlib
import json
from pathlib import Path

import z3

from problem import SLOT_LIMITS, SCRATCH_SIZE, VLEN
from scripts.inspect_schedule import slot_effects
from scripts.research.hash_tail_calendar import Calendar, match, issue, place
from scripts.research.pinned_deep_pointer import (
    specialize,
    rebase_header7,
    combine,
    prove_recurrence,
)
from scripts.study_bank_pointer import simulator_check
from verification.kernel_dataflow import Terms, _execute


class TailTerms(Terms):
    def xor_parts(self, a):
        if self.defs[a][0] == "xor_sum":
            return set(self.defs[a][1]), self.defs[a][2]
        c = self.const_value(a)
        return ({a}, 0) if c is None else (set(), c)

    def form(self, atoms, const):
        if not atoms:
            return self.const(const)
        if len(atoms) == 1 and not const:
            return next(iter(atoms))
        return self._intern(("xor_sum", tuple(sorted(atoms)), const))

    def binop(self, o, a, b):
        if o == "^":
            aa, ac = self.xor_parts(a)
            ba, bc = self.xor_parts(b)
            return self.form(aa ^ ba, ac ^ bc)
        if o == "&" and self.const(1) in (a, b):
            arg = b if a == self.const(1) else a
            atoms, c = self.xor_parts(arg)
            bit = self._intern(("low", self.form(atoms, 0))) if atoms else self.const(0)
            return self.binop("^", bit, self.const(c & 1))
        return super().binop(o, a, b)

    def select(self, c, t, f):
        if t == self.const(0) and f == self.const(1):
            atoms, n = self.xor_parts(c)
            if (
                len(atoms) == 1
                and self.defs[next(iter(atoms))][0] == "low"
                and n in (0, 1)
            ):
                return self.form(atoms, n ^ 1)
        return super().select(c, t, f)

    def fma(self, a, b, c):
        return self._intern(("full-fma", min(a, b), max(a, b), c))


def laws():
    e, s, c = z3.BitVecs("e s c", 32)
    z, o = z3.BitVecVal(0, 32), z3.BitVecVal(1, 32)
    laws = [
        ((e ^ c) ^ s) == ((e ^ s) ^ c),
        ((e ^ c) & 1) == ((e & 1) ^ (c & 1)),
        z3.If((e & 1) != 0, z, o) == ((e & 1) ^ 1),
        (e ^ c) == (c ^ e),
        e * s + c == s * e + c,
        (e ^ e) == z,
        (e ^ z) == e,
    ]
    solver = z3.SolverFor("QF_BV")
    solver.add(z3.Not(z3.And(*laws)))
    if solver.check() != z3.unsat:
        raise ValueError("32-bit normalization obligations failed")


def exact(oldkernel, newkernel, base):
    """Check two straight-line, synchronously observed arms with header[4] = base."""
    if base not in (7, 8):
        raise ValueError("unsupported header")
    terms = TailTerms()
    pins = [[terms.const(0)] * SCRATCH_SIZE for _ in range(2)]
    count = [0, 0]
    seen_store = False
    for t, pair in enumerate(
        zip(oldkernel["instrs"], newkernel["instrs"], strict=True)
    ):
        events = [[], []]
        for h, b in enumerate(pair):
            st = pins[h]
            pending = {}
            for eng, slots in b.items():
                if len(slots) > SLOT_LIMITS[eng]:
                    raise ValueError(f"{eng} issue limit at tick {t}")
                for sl in slots:
                    if eng == "flow" and sl[0] not in ("vselect", "select", "add_imm"):
                        raise ValueError(
                            "nonlinear or observable control in compared arm"
                        )
                    writes, reads = slot_effects(eng, sl)
                    if any(
                        a < 0 or a + width > SCRATCH_SIZE for a, width in writes + reads
                    ):
                        raise ValueError("out-of-range scratch access")
                    if eng == "store":
                        if sl[0] not in ("store", "vstore"):
                            raise ValueError("unrecognized write")
                        values = tuple(
                            st[sl[2] + i]
                            for i in range(VLEN if sl[0] == "vstore" else 1)
                        )
                        events[h].append(("write", sl[0], st[sl[1]], values))
                        continue

                    def read(a):
                        events[h].append(("read", a))
                        # A congruent read from the same position in the two traces
                        # gets a fresh word, overapproximating external memory/state.
                        if not seen_store and terms.const_value(a) == 4:
                            return terms.const(base)
                        return terms._intern(("load-event", t, len(events[h])))

                    res = _execute(terms, st.__getitem__, eng, sl, read)
                    if res:
                        addrs, vals, _ = res
                        for a, v in zip(addrs, vals, strict=True):
                            if a in pending:
                                raise ValueError(
                                    f"conflicting scratch writes at tick {t} word {a}"
                                )
                            pending[a] = v
            for a, v in pending.items():
                st[a] = v
        # In these tapes loads/stores are ordered identically within each bundle;
        # read-before-write and full bus equivalence imply memory-frame equality.
        if events[0] != events[1]:
            raise ValueError(f"different memory events at tick {t}")
        seen_store |= any(event[0] == "write" for event in events[0])
        for what, i in [("read", 0), ("write", 1)]:
            count[i] += sum(ev[0] == what for ev in events[0])
    return count


def patch(raw, rebased, nine, plans):
    out = deepcopy(nine)
    for pl in plans:

        def orig(k):
            return raw["instrs"][k[0]][k[1]][k[2]]

        def pre(k):
            return rebased["instrs"][k[0]][k[1]][k[2]]

        for k, nextslot in pl["replacements"]:
            t, e, _ = k
            old, new = orig(k), pre(k)[:]
            for j, (a, b) in enumerate(zip(old, nextslot, strict=True)):
                if a != b:
                    if new[j] != a:
                        raise ValueError("overlapping operand edit")
                    new[j] = b
            slots = out["instrs"][t][e]
            if slots.count(pre(k)) != 1:
                raise ValueError("ambiguous exterior slot")
            slots[slots.index(pre(k))] = new
        for k in pl["dead"]:
            t, e, _ = k
            slots = out["instrs"][t][e]
            slots.remove(pre(k))
            if not slots:
                del out["instrs"][t][e]
        for t, e, slot in pl["added"]:
            out["instrs"][t].setdefault(e, []).append(slot)
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("ssa", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    data = [p.read_bytes() for p in (args.kernel, args.ssa)]
    if [hashlib.sha256(d).hexdigest() for d in data] != [
        "44c955eca6bc894580834b9df1a7bedc2d1615772e908f86e0a3bb052f6ffb23",
        "fce038573bfec9b82705babd42e80711b374167608e3097f7bed659fdca941d1",
    ]:
        parser.error("the two-layout baseline requires the graded 895 pinned inputs")
    k, g = map(json.loads, data)
    laws()
    prove_recurrence()
    c = Calendar(k, g)
    rebased, _ = rebase_header7(k, g)
    seven, ready, declined = specialize(rebased, g)
    eight, ready8, _ = specialize(k, g)
    if ready != ready8:
        raise ValueError("baseline readiness differs by arm")
    plans = []
    reserved = []
    rows = []
    for fma in c.graph.ssa.values():
        reg = fma.get("region") or {}
        tag = (reg.get("round"), reg.get("group"))
        if (
            reg.get("kind") != "index_step"
            or fma["opcode"] != "multiply_add"
            or (tag not in ready and tag not in declined)
        ):
            continue
        cone = match(c, fma)
        serial, _ = issue(c, cone, serial=True)
        forked, solution = issue(c, cone)
        row = dict(
            site=tag,
            original_order=serial,
            reassociated=forked,
            baseline_ready=tag in ready,
        )
        if solution and tag not in ready:
            plan = place(c, cone, solution, reserved)
            row["placed"] = bool(plan)
            if plan:
                plans.append(plan)
        rows.append(row)
    arms = []
    buses = {}
    for base, source, reference in [(7, rebased, seven), (8, k, eight)]:
        new = patch(k, source, reference, plans)
        buses[base] = exact(reference, new, base)
        arms.append(new)
    out = combine(*arms)
    measured = simulator_check(out["instrs"])
    report = dict(sites=rows, matched_bus_events=buses, simulator=measured)
    if args.report:
        args.report.write_text(json.dumps(report, indent=2) + "\n")
    if args.out:
        args.out.write_text(json.dumps(out) + "\n")
    print(
        json.dumps(
            dict(
                matched=len(rows),
                previously_ready=len(ready),
                additional=len(plans),
                original_order=Counter(row["original_order"] for row in rows),
                reassociated=Counter(row["reassociated"] for row in rows),
                bus_events=buses,
                replay=measured,
            ),
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
