#!/usr/bin/env python3
"""CFG-aware dataflow replay: prove a kernel with jumps equals a specification on every path.

``verification/kernel_dataflow.py`` proves straight-line kernels. This module executes a
kernel whose bundles may contain ``jump``, ``cond_jump``, ``cond_jump_rel``,
``jump_indirect`` and ``halt`` symbolically over its control-flow graph, with the same
hash-consed terms (``kernel_dataflow.Terms``) and the same slot semantics
(``kernel_dataflow._execute``), and compares its final effects with a specification
for all inputs.

Control flow (frozen machine, ``problem.Machine.run``):
- A bundle reads the state before it and commits its scratch and memory writes at its
  end. The PC advances by one unless the bundle's single FLOW slot is a taken jump:
  ``jump a`` goes to ``a``, ``cond_jump c a`` to ``a`` if ``s[c] != 0``,
  ``cond_jump_rel c o`` to ``pc + 1 + o``, ``jump_indirect r`` to ``s[r]``.
- ``halt`` stops after the bundle; a PC at or past the end of the program stops.
  ``pause`` is a no-op (the graded harness sets ``enable_pause = False``).
- A bundle counts one cycle unless it is empty or holds only ``debug`` slots.

Paths:
- Every state carries a path condition: a tuple of 0/1 terms whose conjunction holds on
  the inputs that reach it.
- ``cond_jump`` forks into ``c != 0`` and ``c == 0``; a branch Z3 shows infeasible is
  dropped.
- ``jump_indirect`` forks into one state per value of the target term, so the target
  set is complete by construction and needs no metadata. When the target is a finite
  function of a few finite-valued leaves (``h & 1`` bits of hash words feeding select
  trees and arithmetic over constants), every leaf assignment is evaluated in Python and
  each target's condition is the disjunction of its assignments (``Prover.split``; no
  Z3). Otherwise the values are enumerated with Z3 (a model, then block it, until UNSAT).
  If the caller declares the case table of that jump, every target must be in it (key
  coverage: every key value has a case and no target falls outside the table); a target
  outside it is reported with the jump's dynamic cycle and a concrete input that reaches
  it. Targets that land on an empty bundle are counted per site (``Fork.padding``).
- States wait in a priority queue and are merged when they meet at one PC
  (``merge=True``, the default): each differing word becomes a select over the branch
  conditions that are not common to all of them, and the merged condition is the
  common part when those branches are known (from the fork that made them) or proved
  (Z3) to cover it. ``order="pc"`` processes states in PC order, which is exact for
  forward-only code (every state that can reach a PC is processed before it);
  ``order="time"`` processes them by elapsed cycles, then PC, which lines up chains whose
  stages rejoin at PCs that are not in stage order (the public 861 interleaves its
  case tables and jumps from each case straight into the next stage's table). Either way
  sixteen 64-way stages cost about 16 x 64 x 64 states, not 64**16. ``merge=False``
  enumerates every path instead (exact per-path cycle counts and keys; use when the path
  count is small).

Cycles: each state carries its counted cycles as a term; merges select over the branch
conditions like any other word, so the final term is exact per path. Its candidate values
are enumerated with Z3 (an over-approximation: hash words are free in the cut encoding and
split paths may be infeasible), then each candidate must have a satisfying input under
the full encoding and the premises. ``cycles_max`` is then exact: the worst case over the
paths that some input takes, proved, not sampled. If Z3 cannot decide a candidate, it is
kept and ``cycles_exact`` is False: the maximum is an upper bound.

Specification: none (then only target domains, table coverage and cycle counts are
proved; status EXPLORED), a reference program run by the same executor (for example the
straight-line form of a region, or another CFG), an explicit map of scratch and memory
terms, or (whole kernels only) an SSA scheduler JSON via ``kernel_dataflow.ssa_values``. Equality of two terms is checked by congruence first
(same operator and pairwise-equal operands), and Z3 only at the pairs where congruence
fails, under the path condition. Z3 first sees every subterm with an unbounded value set
(hash words, loaded words) as an opaque variable (sound: a proof with fewer facts is
still a proof), then the full term on failure; a
counterexample is always from the full encoding and is replayed along its own path to
name the dispatch keys taken and the cycle that wrote the wrong word.

Assumptions (listed in every report):
- Memory: two store or load addresses that are different terms and not both constants
  name different words (Assumption D). Discharged with Z3 under the caller's premises
  when at most 64 addresses are involved, otherwise listed; ``verification/memory_alias.py``
  proves the straight-line analogue for the benchmark layouts.
- Arithmetic is defined (no division by zero), as in ``solver.finite_jump_domains``.
- A select lowered to ``c * (t - f) + f`` has a 0/1 condition: discharged with Z3 where
  possible, otherwise listed.

Usage:
    uv run python -m verification.cfg_dataflow --kernel kern.json --reference ref.json \
        --live-in 1 --live-in 2 ... [--live-out W] [--table PC:T1,T2,...] [--no-merge]
    # no spec: target domains, table coverage and cycle counts only
    uv run python -m verification.cfg_dataflow --kernel 861.kernel.json --frozen-header --order time
"""

from __future__ import annotations

import argparse
import heapq
from itertools import product
import json
import sys
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import cast

import z3

from solver.finite_jump_domains import Unknown, validate_slot
from verification.kernel_dataflow import _FOLD, VLEN, Terms, _execute

SLOT_LIMITS = {"alu": 12, "valu": 6, "load": 2, "store": 2, "flow": 1, "debug": 64}
CONTROL = ("jump", "cond_jump", "cond_jump_rel", "jump_indirect")
HALT = -1  # pc of a state whose path executed halt (never a real pc: negative pcs are rejected)
ENGINES = ("alu", "valu", "load", "store", "flow")
MAX_TARGETS = 4096
ASSUMPTION_D = "distinct address terms denote distinct words (Assumption D, not proved)"
ALIAS_SAMPLE = 256
ASSUMPTION_ARITH = "arithmetic is defined (no division by zero)"


class Unsupported(Exception):
    """The kernel uses something this replay cannot prove (reported as UNKNOWN)."""


# =============================================================================
# Terms -> Z3
# =============================================================================


VALUE_CAP = 4096


class Encoder:
    """Translate terms to 32-bit Z3 bit-vectors.

    With ``cut=True``, every compound non-root subterm whose value set is unbounded (see
    ``value_set``: hash words, live-ins combined arithmetically) becomes a fresh variable,
    one per term id; with ``cut`` a set of term ids, exactly those do (Prover.equal), while finite-valued structure (select trees over
    constants, ``x & 1`` bits, compares) stays exact. Proving with the cut encoding is
    sound (fewer facts); enumerating with it gives a superset. Atoms: ``("in", a)`` is the
    live-in scratch word ``a`` (``s<a>``, never cut, so premises apply); ``("mem", t)``
    reads one array ``mem`` at the encoded address and is never cut itself.
    """

    def __init__(self, terms: Terms, cut: bool | frozenset = False, domains: Mapping[int, Iterable[int]] | None = None) -> None:
        self.terms = terms
        self.cut = cut
        self.domains = {a: frozenset(v) for a, v in (domains or {}).items()}
        self.cache: dict[int, z3.BitVecRef] = {}
        self.top: dict[int, z3.BitVecRef] = {}  # roots that are cut as subterms
        self.vs: dict[int, frozenset | None] = {}
        self.mem = z3.Array("mem", z3.BitVecSort(32), z3.BitVecSort(32))

    def value_set(self, t: int) -> frozenset | None:
        """A finite superset of the values of term t, or None (unbounded)."""
        stack = [t]
        while stack:
            cur = stack[-1]
            if cur in self.vs:
                stack.pop()
                continue
            term = self.terms.defs[cur]
            kids = [k for k in _kids(term) if k not in self.vs]
            if kids:
                stack.extend(kids)
                continue
            stack.pop()
            if term[0] == "in":
                # A declared domain larger than VALUE_CAP is treated as unbounded, like any
                # other value set: memory, alias tracking and splits then agree (review of #274).
                domain = self.domains.get(term[1])
                self.vs[cur] = domain if domain is not None and len(domain) <= VALUE_CAP else None
            else:
                self.vs[cur] = _value_set(term, [self.vs[k] for k in _kids(term)])
        return self.vs[t]

    def _is_cut(self, t: int) -> bool:
        op = self.terms.defs[t][0]
        # Memory reads stay array reads (their addresses may be cut): cutting a read would
        # forget that equal addresses read equal words.
        if not self.cut or op in ("const", "in", "mem"):
            return False
        if isinstance(self.cut, (set, frozenset)):
            return t in self.cut
        return self.value_set(t) is None

    def __call__(self, t: int, top: bool = True) -> z3.BitVecRef:
        if top and self._is_cut(t):
            if t not in self.top:
                term = self.terms.defs[t]
                for k in _kids(term):
                    self(k, False)
                self.top[t] = self._build(term)
            return self.top[t]
        stack = [t]
        while stack:
            cur = stack[-1]
            if cur in self.cache:
                stack.pop()
                continue
            if self._is_cut(cur):
                self.cache[cur] = z3.BitVec(f"x{cur}", 32)
                stack.pop()
                continue
            term = self.terms.defs[cur]
            kids = [k for k in _kids(term) if k not in self.cache]
            if kids:
                stack.extend(kids)
                continue
            stack.pop()
            self.cache[cur] = self._build(term)
        return self.cache[t]

    def truth(self, t: int) -> z3.BoolRef:
        return self(t) != 0

    def _build(self, term: tuple) -> z3.BitVecRef:
        op = term[0]
        if op == "const":
            return z3.BitVecVal(term[1], 32)
        if op == "in":
            return z3.BitVec(f"s{term[1]}", 32)
        args = [self.cache[k] for k in term[1:]]
        if op == "mem":
            return z3.Select(self.mem, args[0])
        if op == "sel":
            return z3.If(args[0] != 0, args[1], args[2])
        if op == "fma":
            return args[0] * args[1] + args[2]
        if op == "ite_eq":
            return z3.If(args[0] == args[1], args[2], args[3])
        a, b = args
        one, zero = z3.BitVecVal(1, 32), z3.BitVecVal(0, 32)
        simple = {"+": a + b, "-": a - b, "*": a * b, "^": a ^ b, "&": a & b, "|": a | b}
        if op in simple:
            return simple[op]
        if op == "<<":
            return a << b
        if op == ">>":
            return z3.LShR(a, b)
        if op == "//":
            return z3.UDiv(a, b)
        if op == "%":
            return z3.URem(a, b)
        if op == "cdiv":
            wa, wb = z3.ZeroExt(1, a), z3.ZeroExt(1, b)
            return z3.Extract(31, 0, z3.UDiv(wa + wb - 1, wb))
        if op == "<":
            return z3.If(z3.ULT(a, b), one, zero)
        if op == "==":
            return z3.If(a == b, one, zero)
        raise Unsupported(f"term operator {op!r} has no Z3 encoding")


def _kids(term: tuple) -> tuple[int, ...]:
    return () if term[0] in ("const", "in") else term[1:]


def _subterms(terms: Terms, t: int) -> set[int]:
    out, stack = set(), [t]
    while stack:
        cur = stack.pop()
        if cur not in out:
            out.add(cur)
            stack.extend(_kids(terms.defs[cur]))
    return out


_BOOL = frozenset((0, 1))


def _value_set(term: tuple, kids: list) -> frozenset | None:
    op = term[0]
    if op == "const":
        return frozenset((term[1],))
    if op in ("in", "mem"):
        return None
    if op in ("==", "<"):
        return _BOOL
    if op == "sel":
        a, b = kids[1], kids[2]
        return None if a is None or b is None or len(a | b) > VALUE_CAP else a | b
    # x & m <= m and x % d < d: bounded even when x is not.
    if op == "&" and any(k is None for k in kids):
        bounds = [max(k) for k in kids if k is not None]
        if bounds and min(bounds) < VALUE_CAP:
            return frozenset(range(min(bounds) + 1))
    if op == "%" and kids[0] is None and kids[1] is not None and 0 < max(kids[1]) <= VALUE_CAP:
        return frozenset(range(max(kids[1])))
    # x | c keeps the bits of c and varies only the others; x >> s < 2**(32 - s).
    if op == "|" and any(k is None for k in kids) and any(k is not None for k in kids):
        known = next(k for k in kids if k is not None)
        free = [32 - bin(c).count("1") for c in known]
        if sum(2 ** f for f in free) <= VALUE_CAP:
            out = set()
            for c in known:
                bits = [1 << i for i in range(32) if not c >> i & 1]
                for mask in range(2 ** len(bits)):
                    out.add(c | sum(b for i, b in enumerate(bits) if mask >> i & 1))
            return frozenset(out)
    if op == ">>" and kids[0] is None and kids[1] is not None and min(kids[1]) >= 20:
        return frozenset(range(2 ** (32 - min(kids[1]))))
    if any(k is None for k in kids):
        return None
    size = 1
    for k in kids:
        size *= len(k)
    if size > VALUE_CAP:
        return None
    out = set()
    for vals in product(*kids):
        if op == "fma":
            out.add((vals[0] * vals[1] + vals[2]) % 2**32)
        elif op == "ite_eq":
            out.add(vals[2] if vals[0] == vals[1] else vals[3])
        elif op in ("//", "%", "cdiv") and vals[1] == 0:
            continue
        else:
            out.add(_fold(op, vals))
    return frozenset(out)


def _fold(op: str, vals) -> int:
    """The machine's 32-bit result (a shift by 32 or more leaves 0 of a 32-bit word)."""
    if op in ("<<", ">>") and vals[1] >= 32:
        return 0
    return _FOLD[op](*vals) % 2**32


class Prover:
    """Z3 queries over one Terms store, with a cut encoding first and the full one second."""

    def __init__(self, terms: Terms, timeout_ms: int = 20_000, premises: Iterable[z3.BoolRef] = (),
                 domains: Mapping[int, Iterable[int]] | None = None) -> None:
        self.terms = terms
        self.domains = {a: tuple(sorted(set(v))) for a, v in (domains or {}).items()}
        # A declared domain is also a premise, so Z3 knows it in every query.
        self.premises = list(premises) + [
            z3.Or(*(z3.BitVec(f"s{a}", 32) == v for v in vals)) for a, vals in self.domains.items()]
        self.cut = Encoder(terms, True, self.domains)
        self.full = Encoder(terms, False, self.domains)
        self.timeout_ms = timeout_ms
        self.queries = 0
        self._sizes: dict[int, int] = {}

    def _solver(self, enc: Encoder, cond: Iterable[int]) -> z3.Solver:
        s = z3.SolverFor("QF_ABV")
        s.set(timeout=self.timeout_ms)
        s.add(*self.premises)
        s.add(*(enc.truth(c) for c in cond))
        return s

    def satisfiable(self, cond: Iterable[int]) -> bool:
        """False only if the conjunction is proved unsatisfiable (cut encoding suffices)."""
        cond = tuple(cond)
        for enc in (self.cut, self.full):
            self.queries += 1
            s = self._solver(enc, cond)
            if s.check() == z3.unsat:
                return False
        return True

    def valid(self, cond: Iterable[int], claim: Callable[[Encoder], z3.BoolRef], full: bool = True):
        """Prove cond => claim. Returns (True, None), (False, model) or (None, reason).

        With ``full=False`` only the cut encoding is tried (a failure is then (None, ...)).
        """
        cond = tuple(cond)
        for enc in (self.cut, self.full) if full else (self.cut,):
            self.queries += 1
            s = self._solver(enc, cond)
            s.add(z3.Not(claim(enc)))
            r = s.check()
            if r == z3.unsat:
                return True, None
            if enc is self.full:
                return (False, s.model()) if r == z3.sat else (None, s.reason_unknown())
        return None, "not proved with hash words opaque"

    def equal(self, cond: Iterable[int], a: int, b: int, full: bool = True):
        """Prove cond => a == b, first with shared unbounded subterms opaque.

        Subterms that occur in both a and b (hash words, typically) are abstracted to one
        variable each. That is sound, and keeps the structure in which a and b differ
        (selects, table reads, key arithmetic). A small shared term can be needed
        exactly (a table word ``B ^ mem(c)`` that also occurs inside a hash), so the
        abstraction is refined: shared terms larger than 64, then larger than 8 nodes are
        cut, before the full encoding. Unbounded words seen only through a finite projection
        (the hash word in ``h & 1``) are cut in both rounds. Returns like ``valid``.
        """
        cond = tuple(cond)
        vs = self.cut.value_set
        sa, sb = _subterms(self.terms, a), _subterms(self.terms, b)
        shared = [t for t in sa & sb if vs(t) is None]
        # Unbounded words seen only through a finite projection (h in h & 1) are cut too.
        projected = {k for t in sa | sb | set().union(*(_subterms(self.terms, c) for c in cond))
                     if self.terms.defs[t][0] not in ("const", "in", "mem") and vs(t) is not None
                     for k in _kids(self.terms.defs[t]) if vs(k) is None and self.terms.defs[k][0] != "mem"}
        # Live-in words with a declared domain that both sides read: decide each assignment
        # separately (multiplications by a known 0/1 are easy for Z3, unknown ones are not).
        atoms = sorted(t for t in sa & sb if self.terms.defs[t][0] == "in" and self.terms.defs[t][1] in self.domains)
        n = 1
        for t in atoms:
            n *= len(self.domains[self.terms.defs[t][1]])
        if atoms and n <= 256:
            enc = Encoder(self.terms, frozenset(t for t in shared if self._tree_size(t) > 8) | projected, self.domains)
            goal = z3.And(*self.premises, *(enc.truth(c) for c in cond), enc(a) != enc(b))
            for values in product(*(self.domains[self.terms.defs[t][1]] for t in atoms)):
                self.queries += 1
                # Substitute, then simplify: products with a known 0/1 disappear before Z3
                # bit-blasts anything.
                case = z3.simplify(z3.substitute(goal, *((enc(t), z3.BitVecVal(v, 32))
                                                         for t, v in zip(atoms, values))))
                s = z3.SolverFor("QF_ABV")
                s.set(timeout=self.timeout_ms)
                s.add(case)
                if s.check() != z3.unsat:
                    break
            else:
                return True, None
        for threshold in (64, 8):
            cut = frozenset(t for t in shared if self._tree_size(t) > threshold) | projected
            self.queries += 1
            enc = Encoder(self.terms, cut, self.domains)
            s = z3.SolverFor("QF_ABV")
            s.set(timeout=self.timeout_ms)
            s.add(*self.premises)
            s.add(*(enc.truth(c) for c in cond))
            s.add(enc(a) != enc(b))
            if s.check() == z3.unsat:
                return True, None
        if not full:
            return None, "not proved with shared subterms opaque"
        return self.valid(cond, lambda e: e(a) == e(b))

    def _tree_size(self, t: int, cap: int = 65) -> int:
        """Size of t as a tree, capped (memoised)."""
        stack = [t]
        while stack:
            cur = stack[-1]
            if cur in self._sizes:
                stack.pop()
                continue
            kids = [k for k in _kids(self.terms.defs[cur]) if k not in self._sizes]
            if kids:
                stack.extend(kids)
                continue
            stack.pop()
            self._sizes[cur] = min(cap, 1 + sum(self._sizes[k] for k in _kids(self.terms.defs[cur])))
        return self._sizes[t]

    def witnessed_values(self, cond: Iterable[int], t: int, limit: int = MAX_TARGETS) -> tuple[list[int], bool]:
        """Values of t under cond, each confirmed by a full-encoding model; and whether all were.

        ``values`` may over-approximate (the cut encoding frees hash words; split paths may
        be infeasible). Here each candidate needs a satisfying assignment of the full
        encoding with the premises, so the list is exact; a candidate Z3 cannot decide is
        kept and the second result is False (the maximum is then an upper bound).
        """
        cond = tuple(cond)
        confirmed, exact = [], True
        for v in self.values(cond, t, limit):
            s = self._solver(self.full, cond)
            if self.terms.const_value(t) is None:
                s.add(self.full(t) == v)
            self.queries += 1
            r = s.check()
            if r == z3.sat:
                confirmed.append(v)
            elif r == z3.unknown:
                confirmed.append(v)
                exact = False
        return confirmed, exact

    def values(self, cond: Iterable[int], t: int, limit: int = MAX_TARGETS) -> list[int]:
        """Every value of term t under cond (complete: the last query is UNSAT)."""
        cond = tuple(cond)
        const = self.terms.const_value(t)
        if const is not None:
            return [const]
        for enc in (self.cut, self.full):
            s = self._solver(enc, cond)
            x = enc(t)
            found: list[int] = []
            while True:
                self.queries += 1
                r = s.check()
                if r == z3.unsat:
                    return sorted(found)
                if r != z3.sat or len(found) >= limit:
                    break
                v = s.model().eval(x, model_completion=True).as_long()
                found.append(v)
                s.add(x != v)
        raise Unsupported(f"cannot bound the values of {_show(self.terms, t)} (more than {limit} or unknown)")


    def split(self, t: int, limit: int = MAX_TARGETS) -> list[tuple[int, int]] | None:
        """Values of t with the condition selecting each, without Z3, or None.

        Applies when t is a finite function of a few finite-valued leaves (typically bits
        ``h & 1`` of hash words feeding select trees and arithmetic over constants): every
        assignment of the leaves is evaluated, and each value's condition is the
        disjunction of its assignments as equalities on the leaves. The conditions cover
        every assignment, so they are exhaustive; assignments that cannot occur (correlated
        leaves) only add paths that no input takes.
        """
        leaves = self.leaves(t)
        if leaves is None:
            return None
        domains = [sorted(self.cut.value_set(leaf) or ()) for leaf in leaves]  # leaves are finite
        return self._split(t, leaves, domains, limit)

    def leaves(self, t: int) -> list[int] | None:
        """The finite-valued leaves t is a function of (see split), or None if t is unbounded."""
        terms, enc = self.terms, self.cut
        leaves: list[int] = []
        seen: set[int] = set()
        stack = [t]
        while stack:
            cur = stack.pop()
            if cur in seen:
                continue
            seen.add(cur)
            term = terms.defs[cur]
            if term[0] == "const":
                continue
            if enc.value_set(cur) is None:
                return None
            kids = _kids(term)
            if term[0] in ("in", "mem") or any(enc.value_set(k) is None for k in kids):
                leaves.append(cur)
            else:
                stack.extend(kids)
        return leaves

    def _split(self, t, leaves, domains, limit):
        terms = self.terms
        n = 1
        for d in domains:
            n *= len(d)
        if n > limit:
            return None
        by_value: dict[int, list[tuple[int, ...]]] = {}
        for assignment in product(*domains):
            env = dict(zip(leaves, assignment))
            try:
                value = _evaluate(terms, t, env)
            except ZeroDivisionError:
                return None  # leave it to Z3 (arithmetic is assumed defined there)
            by_value.setdefault(value, []).append(assignment)
        out: list[tuple[int, int]] = []
        for value in sorted(by_value):
            cond: int | None = None
            for assignment in by_value[value]:
                cube = None
                for leaf, v in zip(leaves, assignment):
                    lit = leaf if v == 1 and terms.is_bool(leaf) else terms.binop("==", leaf, terms.const(v))
                    cube = lit if cube is None else terms.binop("&", cube, lit)
                cube = self.terms.const(1) if cube is None else cube
                cond = cube if cond is None else terms.binop("|", cond, cube)
            assert cond is not None  # every value has at least one assignment
            out.append((value, cond))
        return out


def _evaluate(terms: Terms, t: int, env: dict[int, int]) -> int:
    memo: dict[int, int] = {}
    stack = [t]
    while stack:
        cur = stack[-1]
        if cur in memo:
            stack.pop()
            continue
        if cur in env:
            memo[cur] = env[cur]
            stack.pop()
            continue
        term = terms.defs[cur]
        if term[0] == "const":
            memo[cur] = term[1]
            stack.pop()
            continue
        kids = [k for k in term[1:] if k not in memo]
        if kids:
            stack.extend(kids)
            continue
        stack.pop()
        vals = [memo[k] for k in term[1:]]
        if term[0] == "sel":
            memo[cur] = vals[1] if vals[0] else vals[2]
        elif term[0] == "fma":
            memo[cur] = (vals[0] * vals[1] + vals[2]) % 2**32
        elif term[0] == "ite_eq":
            memo[cur] = vals[2] if vals[0] == vals[1] else vals[3]
        else:
            memo[cur] = _fold(term[0], vals)
    return memo[t]


# =============================================================================
# Symbolic machine state
# =============================================================================


@dataclass
class State:
    pc: int  # HALT: the path executed halt
    scratch: dict[int, int]  # word -> term; absent = initial value
    memory: dict[int, int]  # address term -> value term; absent = initial memory
    cond: tuple[int, ...]  # conjuncts, each a 0/1 term
    cycles: int  # term: counted bundles so far
    trail: tuple[tuple[int, int], ...] = ()  # (jump pc, chosen target) per fork on this path
    writer: dict = field(default_factory=dict)  # ("s", word) | ("m", addr term) -> (cycle term, pc, engine, slot)
    steps: int = 0  # fewest counted bundles of any path in this state (scheduling key)
    issues: frozenset = frozenset({(0, 0, 0, 0, 0)})  # executed alu/valu/load/store/flow per path


@dataclass
class Finding:
    kind: str
    message: str
    pc: int | None = None
    cycle: int | None = None
    keys: tuple[tuple[int, int], ...] = ()  # (jump pc, target) on the witness path
    witness: dict[str, int] = field(default_factory=dict)


@dataclass
class Fork:
    pc: int
    cycle_values: tuple[int, ...]
    targets: tuple[int, ...]
    table: tuple[int, ...] | None
    padding: int = 0  # targets whose bundle is empty (execution slides to the next bundle)


@dataclass
class Final:
    scratch: dict[int, int]
    memory: dict[int, int]
    cond: tuple[int, ...]
    cycles: int
    trail: tuple[tuple[int, int], ...] = ()
    issues: frozenset = frozenset()


@dataclass
class CfgReport:
    status: str  # PROVED | REFUTED | UNKNOWN
    findings: list[Finding]
    forks: list[Fork]
    cycle_values: tuple[int, ...]
    path_cycles: list[tuple[tuple[tuple[int, int], ...], int]]  # merge=False only
    bundles_executed: int
    states_merged: int
    z3_queries: int
    assumptions: list[str]
    unproven_bool_conds: list[str]
    cycles_exact: bool = True  # every cycle value has a witness input (else: an upper bound)
    assumed_distinct: int = 0  # address pairs that rely on Assumption D (0: memory model exact)
    path_issues: tuple = ()  # distinct (alu, valu, load, store, flow) vectors over the paths

    @property
    def ok(self) -> bool:
        return self.status == "PROVED"

    @property
    def cycles_max(self) -> int | None:
        return max(self.cycle_values) if self.cycle_values else None

    @property
    def cycles_min(self) -> int | None:
        return min(self.cycle_values) if self.cycle_values else None


class CfgMachine:
    """Symbolic executor for one program over a shared Terms store and Prover."""

    def __init__(self, terms: Terms, prover: Prover, *, live_ins: Iterable[int] = (),
                 scratch_constants: Mapping[int, int] | None = None,
                 header: Iterable[int] = (), tables: Mapping[int, Iterable[int]] | None = None,
                 merge: bool = True, order: str = "pc", max_bundles: int = 2_000_000, follow=None) -> None:
        self.terms = terms
        self.prover = prover
        self.zero = terms.const(0)
        self.one = terms.const(1)
        self.live_ins = set(live_ins)
        self.scratch_constants = dict(scratch_constants or {})
        self.header = list(header)
        self.tables = {pc: tuple(sorted(set(t))) for pc, t in (tables or {}).items()}
        if order not in ("pc", "time"):
            raise ValueError("order must be 'pc' or 'time'")
        self.merge = merge
        self.order = order
        self.covers: set[frozenset[int]] = set()  # condition sets known to be exhaustive
        self.max_bundles = max_bundles
        self.follow = follow  # (Encoder, model): keep only the branches the model takes
        self.code: list[dict] = []
        self.findings: list[Finding] = []
        self.forks: dict[int, Fork] = {}
        self.bundles = 0
        self.merged = 0
        self.alias_pairs: dict[tuple[int, int], int] = {}  # sample: (addr, addr) assumed distinct -> pc
        self.alias_count = 0  # pairs that need Assumption D (first ALIAS_SAMPLE are kept)
        self.symbolic_keys: set[int] = set()  # unbounded addresses used as memory keys
        self.pc = 0

    def sibling(self, *, tables: Mapping[int, Iterable[int]] | None = None, merge: bool = True,
                follow=None) -> "CfgMachine":
        """A new machine on the same terms, prover and inputs (live-ins, constants, header)."""
        return CfgMachine(self.terms, self.prover, live_ins=self.live_ins, scratch_constants=self.scratch_constants,
                          header=self.header, tables=tables, merge=merge, follow=follow)

    # -- initial values ------------------------------------------------------------

    def initial_scratch(self, addr: int) -> int:
        if addr in self.scratch_constants:
            return self.terms.const(self.scratch_constants[addr])
        if addr in self.live_ins:
            return self.terms._intern(("in", addr))
        return self.zero

    def initial_memory(self, addr: int) -> int:
        word = self.terms.const_value(addr)
        if word is not None and word < len(self.header):
            return self.terms.const(self.header[word])
        return self.terms.mem(addr)

    # -- memory --------------------------------------------------------------------

    def load(self, memory: dict[int, int], addr: int) -> int:
        """Read addr from memory (exact unless an unbounded address is involved).

        A constant address reads its own word. An address with a finite value set reads a
        select chain over the stored constant words it may equal. Only addresses with an
        unbounded value set fall back on Assumption D, recorded pair by pair.
        """
        terms = self.terms
        node = terms.defs[addr]
        if node[0] == "sel":
            _, c, yes, no = node
            return terms.select(c, self.load(memory, yes), self.load(memory, no))
        result = memory[addr] if addr in memory else self.initial_memory(addr)
        if not memory:
            return result
        if terms.const_value(addr) is None and self._bounded(addr):
            vs = self.prover.cut.value_set(addr) or frozenset()
            for word in sorted(self._const_words(memory, vs)):
                key = terms.const(word)
                result = terms.select(terms.binop("==", addr, key), memory[key], result)
        self._note_alias(addr, memory)
        return result

    def store(self, memory: dict[int, int], addr: int, value: int, guard: int | None = None) -> list[int]:
        """Write value at addr (a select splits into guarded writes). Returns the words touched.

        An address with a finite value set writes each word it may equal under
        ``addr == word``, so later reads of those words are exact.
        """
        terms = self.terms
        node = terms.defs[addr]
        if node[0] == "sel":
            _, c, yes, no = node
            taken, other = self.truth(c), terms.binop("==", c, self.zero)
            return (self.store(memory, yes, value, self.conj(guard, taken))
                    + self.store(memory, no, value, self.conj(guard, other)))
        if terms.const_value(addr) is None and self._bounded(addr):
            touched = []
            for word in sorted(self.prover.cut.value_set(addr) or ()):
                key = terms.const(word)
                hit = terms.binop("==", addr, key)
                self._write(memory, key, value, self.conj(guard, hit))
                touched.append(key)
            return touched
        self._write(memory, addr, value, guard)
        return [addr]

    def _write(self, memory, key, value, guard):
        # Always record a written key, even into empty memory: a later access to a different
        # address term may alias it (Assumption D must then cover the pair). Review of #247.
        self._note_alias(key, memory)
        old = memory[key] if key in memory else self.initial_memory(key)
        memory[key] = value if guard is None else self.terms.select(guard, value, old)

    def _const_words(self, memory: dict[int, int], vs: frozenset) -> list[int]:
        const = self.terms.const_value
        if len(vs) < len(memory):
            return [w for w in vs if self.terms.const(w) in memory]
        return [c for k in memory if (c := const(k)) is not None and c in vs]

    def _bounded(self, addr: int) -> bool:
        """Whether the memory model handles addr exactly (constant, or few enough values).

        store() and load() split exactly these addresses into their candidate words; any other
        address is a symbolic key, and its pairs rely on Assumption D. One predicate for both.
        """
        if self.terms.const_value(addr) is not None:
            return True
        vs = self.prover.cut.value_set(addr)
        return vs is not None and len(vs) <= MAX_TARGETS

    def _note_alias(self, addr: int, memory: dict[int, int]) -> None:
        """Record the address pairs whose distinctness the model assumes (Assumption D).

        A pair is needed when one side has an unbounded value set and the other is a
        different key in memory that it might equal.
        """
        terms = self.terms
        a_vs = True if self._bounded(addr) else None
        for key in self.symbolic_keys if a_vs else memory:
            if key == addr or key not in memory:
                continue
            if terms.const_value(key) is not None and a_vs:
                continue
            if a_vs is None or not self._bounded(key):
                pair = (min(addr, key), max(addr, key))
                if pair not in self.alias_pairs:
                    self.alias_count += 1
                    if len(self.alias_pairs) < ALIAS_SAMPLE:
                        self.alias_pairs[pair] = self.pc
        if a_vs is None and terms.const_value(addr) is None:
            self.symbolic_keys.add(addr)

    def alias_report(self) -> tuple[int, list[tuple[int, int, int]]]:
        return self.alias_count, sorted((a, b, pc) for (a, b), pc in self.alias_pairs.items())

    # -- conditions ----------------------------------------------------------------

    def truth(self, c: int) -> int:
        return c if self.terms.is_bool(c) else self.terms.binop("<", self.zero, c)

    def conj(self, a: int | None, b: int) -> int:
        return b if a is None else self.terms.binop("&", a, b)

    def _model_takes(self, cond: int) -> bool:
        assert self.follow is not None
        enc, model = self.follow
        return z3.is_true(model.eval(enc.truth(cond), model_completion=True))

    # -- execution -----------------------------------------------------------------

    def run(self, code: list[dict], start: State | None = None, exits: Iterable[int] = ()) -> list[Final]:
        """Execute from pc 0 (or `start`) until every path stops or reaches a pc in `exits`."""
        self.code = code
        exits = set(exits)
        start = start or State(0, {}, {}, (), self.zero)
        heap: list[tuple] = [(self._key(start), 0, start)]
        seq = 1
        finals: list[State] = []
        while heap:
            key = heap[0][0]
            group = []
            while heap and heap[0][0] == key:
                group.append(heapq.heappop(heap)[2])
            if self.merge and len(group) > 1:
                self.merged += len(group) - 1
                group = [self.merge_states(group)]
            for state in group:
                if not 0 <= state.pc:
                    self.findings.append(Finding("bad-pc", f"jump to negative pc {state.pc}", pc=state.pc))
                    continue
                if state.pc >= len(code) or state.pc in exits:
                    finals.append(state)
                    continue
                for nxt in self.step(code, state):
                    if nxt.pc == HALT:
                        finals.append(nxt)
                    else:
                        heapq.heappush(heap, (self._key(nxt), seq, nxt))
                        seq += 1
        self.last_states = self._close(finals)
        return [Final(s.scratch, s.memory, s.cond, s.cycles, s.trail, s.issues) for s in self.last_states]

    def _key(self, state: State) -> tuple:
        # "pc": exact for forward-only code (every state that can reach a PC is processed
        # before it). "time": lines up paths of equal length whose rejoins are not in PC
        # order, e.g. dispatch chains whose case tables are interleaved in code.
        return (state.pc,) if self.order == "pc" else (state.steps, state.pc)

    def _close(self, finals: list[State]) -> list[State]:
        if self.merge and len(finals) > 1:
            self.merged += len(finals) - 1
            return [self.merge_states(finals)]
        return finals

    def step(self, code: list[dict], state: State) -> list[State]:
        self.bundles += 1
        if self.bundles > self.max_bundles:
            raise Unsupported(f"bundle budget {self.max_bundles} exhausted (a loop?)")
        pc = state.pc
        self.pc = pc
        bundle = code[pc]
        terms = self.terms
        flow = None
        counted = any(e != "debug" for e in bundle)
        writes: list[tuple[int, int, str, list]] = []
        stores: list[tuple[int, int, list, int]] = []
        read = lambda a: state.scratch[a] if a in state.scratch else self.initial_scratch(a)  # noqa: E731
        for engine, slots in bundle.items():
            if engine not in SLOT_LIMITS or len(slots) > SLOT_LIMITS[engine]:
                raise Unsupported(f"pc {pc}: invalid issue capacity for {engine}")
            if engine == "debug":
                continue
            for slot in slots:
                # Opcode, arity and scratch operand ranges (0..1535), as the machine requires;
                # pause is a no-op in the graded harness and has no operands.
                if not (engine == "flow" and tuple(slot) == ("pause",)):
                    try:
                        validate_slot(engine, tuple(slot))
                    except Unknown as exc:
                        raise Unsupported(f"pc {pc}: {exc}: {engine} {tuple(slot)}") from None
                slot = list(slot)
                if engine == "store":
                    base = read(slot[1])
                    for k in range(VLEN if slot[0] == "vstore" else 1):
                        stores.append((terms.store_lane_address(base, k), read(slot[2] + k), slot, slot[2] + k))
                    continue
                if engine == "flow" and slot[0] in CONTROL + ("halt",):
                    flow = slot
                    continue
                effect = _execute(terms, read, engine, slot, lambda a: self.load(state.memory, a))
                if effect is not None:
                    writes += [(d, t, engine, slot) for d, t in zip(effect[0], effect[1])]
        # Same-cycle conflicts: two slots writing one scratch word (the machine keeps the
        # last; emitted kernels must not rely on it).
        seen: dict[int, list] = {}
        for d, _, engine, slot in writes:
            if d in seen and seen[d] is not slot:
                self.findings.append(Finding("write-conflict", f"pc {pc}: s[{d}] written twice in one bundle", pc=pc))
            seen[d] = slot
        cycle_here = state.cycles
        scratch = dict(state.scratch)
        writer = dict(state.writer)
        for d, t, engine, slot in writes:
            scratch[d] = t
            writer[("s", d)] = (cycle_here, pc, engine, slot, None)
        memory = dict(state.memory)
        for addr, value, slot, src in stores:
            for word in self.store(memory, addr, value):
                writer[("m", word)] = (cycle_here, pc, "store", slot, state.writer.get(("s", src)))
        cycles = terms.binop("+", state.cycles, self.one) if counted else state.cycles

        steps = state.steps + counted
        used = tuple(len(bundle.get(e, ())) for e in ENGINES)
        issues = frozenset(tuple(a + b for a, b in zip(v, used)) for v in state.issues)

        def child(next_pc, extra=(), trail=state.trail):
            return State(next_pc, scratch, memory, state.cond + tuple(extra), cycles, trail, writer, steps, issues)

        if flow is None:
            return [child(pc + 1)]
        op = flow[0]
        if op == "halt":
            return [child(HALT)]
        if op == "jump":
            return [child(flow[1])]
        if op in ("cond_jump", "cond_jump_rel"):
            c = read(flow[1])
            target = flow[2] if op == "cond_jump" else pc + 1 + flow[2]
            const = terms.const_value(c)
            if const is not None:
                return [child(target if const else pc + 1)]
            out = []
            for nxt, extra in ((target, self.truth(c)), (pc + 1, terms.binop("==", c, self.zero))):
                if self.follow is not None and not self._model_takes(extra):
                    continue
                if self.follow is None and not self.prover.satisfiable(state.cond + (extra,)):
                    continue
                out.append(child(nxt, (extra,)))
            return out
        # jump_indirect
        t = read(flow[1])
        if terms.const_value(t) is not None:
            choices = [(terms.const_value(t), None)]
        else:
            choices = self.prover.split(t)
            if choices is not None:
                # A split's conditions cover every leaf assignment: exhaustive in any context,
                # so a later merge may drop their disjunction without asking Z3.
                self.covers.add(frozenset(c for _, c in choices))
            else:
                # Enumerated under this path's condition only: not registered (reusing it in
                # another context could weaken a merged path condition).
                choices = [(v, terms.binop("==", t, terms.const(v))) for v in self.prover.values(state.cond, t)]
        targets = [v for v, _ in choices]
        table = self.tables.get(pc)
        self._record_fork(pc, state, targets, table)
        out = []
        for target, extra in choices:
            if table is not None and target not in table and extra is not None and \
                    not self.prover.satisfiable(state.cond + (extra,)):
                continue  # an assignment of correlated leaves that no input takes
            if self.follow is not None and extra is not None and not self._model_takes(extra):
                continue
            if table is not None and target not in table:
                self._outside_table(pc, state, t, target, table)
                continue
            out.append(child(target, () if extra is None else (extra,), state.trail + ((pc, target),)))
        return out

    def _record_fork(self, pc, state, targets, table):
        cyc = self.prover.values(state.cond, state.cycles, 64)
        fork = self.forks.get(pc)
        if fork is not None:
            cyc = sorted(set(fork.cycle_values) | set(cyc))
            targets = sorted(set(fork.targets) | set(targets))
        padding = sum(1 for x in targets if 0 <= x < len(self.code) and not self.code[x])
        self.forks[pc] = Fork(pc, tuple(cyc), tuple(targets), table, padding)

    def _outside_table(self, pc, state, t, target, table):
        cond = state.cond + (self.terms.binop("==", t, self.terms.const(target)),)
        s = self.prover._solver(self.prover.full, cond)
        witness = {}
        if s.check() == z3.sat:
            witness = _witness(s.model())
        cyc = self.prover.values(state.cond, state.cycles, 64)
        self.findings.append(Finding(
            "target-outside-table",
            f"jump_indirect at pc {pc} (cycle {_fmt(cyc)}) reaches pc {target}, which is not in its "
            f"case table of {len(table)} targets [{table[0]}..{table[-1]}]",
            pc=pc, cycle=cyc[0] if cyc else None, keys=state.trail + ((pc, target),), witness=witness))

    def merge_states(self, states: list[State]) -> State:
        """One state equal to states[i] under its condition (the conditions are disjoint)."""
        terms = self.terms
        common = set(states[0].cond).intersection(*(s.cond for s in states[1:]))
        prefix = [c for c in states[0].cond if c in common]
        local = []
        for s in states:
            rest = [c for c in s.cond if c not in common]
            term = self.one
            for c in rest:
                term = c if term == self.one else terms.binop("&", term, c)
            local.append(term)

        def phi(values: list[int]) -> int:
            if all(v == values[0] for v in values):
                return values[0]
            result = values[-1]
            for guard, v in zip(reversed(local[:-1]), reversed(values[:-1])):
                result = result if v == result else terms.select(guard, v, result)
            return result

        def merged(maps: list[dict[int, int]], initial) -> dict[int, int]:
            base = maps[0]
            differ: set[int] = set()
            for other in maps[1:]:
                if other is base:
                    continue
                differ.update(k for k, v in other.items() if base.get(k, -1) != v)
                differ.update(k for k in base if k not in other)
            out = dict(base)
            for k in differ:
                out[k] = phi([m[k] if k in m else initial(k) for m in maps])
            return out

        scratch = merged([s.scratch for s in states], self.initial_scratch)
        memory = merged([s.memory for s in states], self.initial_memory)
        cycles = phi([s.cycles for s in states])
        cover = local[0]
        for g in local[1:]:
            cover = terms.binop("|", cover, g)
        cond = tuple(prefix)
        if cover != self.one and frozenset(local) not in self.covers:
            ok, _ = self.prover.valid(cond, lambda enc: enc.truth(cover))
            if not ok:
                cond = cond + (cover,)
        writer = {}
        for s in states:
            writer.update(s.writer)
        return State(states[0].pc, scratch, memory, cond, cycles, (), writer, min(s.steps for s in states),
                     frozenset().union(*(s.issues for s in states)))


def _show(terms: Terms, tid: int, depth: int = 3) -> str:
    """Terms.show, plus the live-in atom ("in", a) printed as s<a>."""
    term = terms.defs[tid]
    if term[0] == "in":
        return f"s{term[1]}"
    if term[0] == "const":
        return f"{term[1]:#x}" if term[1] > 9 else str(term[1])
    if depth == 0:
        return "…"
    return f"{term[0]}(" + ", ".join(_show(terms, t, depth - 1) for t in term[1:]) + ")"


def _fmt(values) -> str:
    values = list(values)
    if not values:
        return "?"
    return str(values[0]) if len(values) == 1 else f"{min(values)}..{max(values)}"


def _witness(model: z3.ModelRef) -> dict[str, int]:
    out = {}
    for d in model.decls():
        if d.arity() == 0 and d.name().startswith("s"):
            out[d.name()] = model[d].as_long()
    return dict(sorted(out.items(), key=lambda kv: int(kv[0][1:]) if kv[0][1:].isdigit() else 0))


# =============================================================================
# Specification and comparison
# =============================================================================


@dataclass
class Spec:
    """Expected final effects: scratch words to compare, and memory (address term -> value term).

    Memory words written by neither side are not compared; a word written by one side only
    is compared against the other side's initial memory. ``unobserved`` lists constant
    memory words that are workspace (unobserved at exit, e.g. a may-overwrite region under
    the memory contract): a word written only by the kernel is not compared there. A word in
    ``memory`` is always compared.
    """

    scratch: dict[int, int]
    memory: dict[int, int]
    cond: tuple[int, ...] = ()
    unobserved: frozenset[int] = frozenset()


def spec_from_program(machine: CfgMachine, code: list[dict], live_outs: Iterable[int]) -> Spec:
    finals = machine.run(code)
    if len(finals) != 1:
        raise Unsupported("reference program did not collapse to one final state")
    f = finals[0]
    return Spec({w: f.scratch.get(w, machine.initial_scratch(w)) for w in live_outs}, f.memory, f.cond)


def spec_from_ssa(terms: Terms, sched: dict) -> Spec:
    """Memory effects of an SSA scheduler JSON (whole kernels: scratch starts at zero)."""
    from verification.kernel_dataflow import ssa_values

    ssa = ssa_values(sched, terms)
    return Spec({}, {addr: val for addr, (val, _) in ssa.stores.items()})


class Equality:
    """Congruence first, Z3 at the pairs where congruence fails."""

    def __init__(self, terms: Terms, prover: Prover, cond: tuple[int, ...]) -> None:
        self.terms, self.prover, self.cond = terms, prover, cond
        self.memo: dict[tuple[int, int], bool] = {}

    def __call__(self, a: int, b: int):
        """(True, None) proved, (False, model) refuted, (None, reason) unknown."""
        if self._congruent(a, b):
            return True, None
        return self.prover.equal(self.cond, a, b)

    def _congruent(self, a: int, b: int) -> bool:
        if a == b:
            return True
        key = (a, b)
        if key in self.memo:
            return self.memo[key]
        self.memo[key] = False  # cycles are impossible in a DAG; guards re-entry
        ta, tb = self.terms.defs[a], self.terms.defs[b]
        ok = False
        if ta[0] == tb[0] and len(ta) == len(tb) and ta[0] not in ("const", "in"):
            ok = all(self._congruent(x, y) for x, y in zip(ta[1:], tb[1:]))
        if not ok and ta[0] != "mem" and tb[0] != "mem" and (ta[0] in ("sel",) or tb[0] in ("sel",)):
            proved, _ = self.prover.equal(self.cond, a, b, full=False)
            ok = bool(proved)
        self.memo[key] = ok
        return ok


def verify(code: list[dict], spec: Spec | Callable[[CfgMachine], Spec] | None, *, live_ins: Iterable[int] = (),
           scratch_constants: Mapping[int, int] | None = None, header: Iterable[int] = (),
           tables: Mapping[int, Iterable[int]] | None = None, merge: bool = True, order: str = "pc",
           terms: Terms | None = None, timeout_ms: int = 20_000,
           premises: Iterable[z3.BoolRef] = (), domains: Mapping[int, Iterable[int]] | None = None) -> CfgReport:
    """Prove that every feasible path of `code` ends with the effects of `spec`.

    # Arguments
    * `code` - bundles (frozen ISA); may contain jumps
    * `spec` - None (prove target domains, table coverage and cycle counts only), a Spec, or a callable building one from a fresh CfgMachine that shares the
      terms, inputs and header (e.g. ``lambda m: spec_from_program(m, ref, outs)``)
    * `live_ins` - scratch words that hold arbitrary input values at entry (others are 0)
    * `scratch_constants` - scratch words with a fixed value at entry
    * `header` - known initial memory words 0..len-1
    * `tables` - declared case table per jump_indirect pc; a target outside it is refuted
    * `merge` - merge states at rejoins (False enumerates every path)
    * `order` - "pc" (exact merging for forward-only code) or "time" (dispatch chains whose
      case tables are interleaved in code; see CfgMachine._key)
    * `premises` - Z3 facts about the inputs (live-in word ``a`` is ``z3.BitVec(f"s{a}", 32)``),
      assumed in every query; e.g. that output addresses are distinct
    * `domains` - finite value sets of live-in words (e.g. ``{a: (0, 1)}`` for a Boolean
      input); premises in every query, and known to the value-set domain, so targets that
      depend on them split without Z3 and equalities case-split on them

    # Returns
    A CfgReport: PROVED only if every path's effects equal the spec, every indirect target
    is in its declared table, and the cycle count of every path is known.
    """
    terms = terms or Terms()
    premises = list(premises)
    prover = Prover(terms, timeout_ms, premises, domains)
    machine = CfgMachine(terms, prover, live_ins=live_ins, scratch_constants=scratch_constants, header=header,
                         tables=tables, merge=merge, order=order)
    spec_machine = None
    # A PROVED rests on everything here, so every caller premise is listed too.
    assumptions = [ASSUMPTION_ARITH] + [f"premise: {p}" for p in premises]
    if domains:
        sizes = sorted({len(set(v)) for v in domains.values()})
        assumptions.append(f"premise: {len(domains)} live-in word(s) restricted to declared finite domains "
                           f"(sizes {sizes})")
    cycles_exact = True
    try:
        finals = machine.run(code)
        expected: Spec | None
        if callable(spec):
            spec_machine = machine.sibling()
            expected = cast(Callable[[CfgMachine], Spec], spec)(spec_machine)
        else:
            expected = spec
        findings = list(machine.findings)
        path_cycles = []
        all_cycles: set[int] = set()
        for final in finals:
            cyc, exact = prover.witnessed_values(final.cond, final.cycles, 256)
            cycles_exact = cycles_exact and exact
            all_cycles.update(cyc)
            if expected is not None:
                findings += _compare(machine, prover, terms, code, final, expected, tables)
            if not merge and cyc:  # an empty list: no input takes this path
                path_cycles.append((final.trail, cyc[0]))
        if not findings:
            status = "PROVED" if expected is not None else "EXPLORED"
        elif all(f.kind == "unknown" for f in findings):
            status = "UNKNOWN"
        else:
            status = "REFUTED"
    except Unsupported as exc:
        return CfgReport("UNKNOWN", [Finding("unsupported", str(exc))], [], (), [], machine.bundles,
                         machine.merged, prover.queries, assumptions, [])
    count, pairs = machine.alias_report()
    if spec_machine is not None:
        n, more = spec_machine.alias_report()
        count, pairs = count + n, pairs + more
    residual = _undischarged(prover, pairs) if count <= ALIAS_SAMPLE else pairs
    if residual:
        a, b, pc = residual[0]
        n = len(residual) if count <= ALIAS_SAMPLE else count
        assumptions.append(f"{ASSUMPTION_D}: {n} address pair(s) with an unbounded address, e.g. "
                           f"{_show(terms, a)} vs {_show(terms, b)} at pc {pc}")
    report_alias = n if residual else 0
    unproven = []
    for c in sorted(terms.unproven_bool_conds):
        ok, _ = prover.valid((), lambda enc, c=c: z3.ULE(enc(c), 1))
        if not ok:
            unproven.append(_show(terms, c))
    if unproven:
        assumptions.append(f"{len(unproven)} select condition(s) lowered to multiply_add are 0/1 (not proved)")
    return CfgReport(status, findings, sorted(machine.forks.values(), key=lambda f: f.pc), tuple(sorted(all_cycles)),
                     path_cycles, machine.bundles, machine.merged, prover.queries, assumptions, unproven,
                     cycles_exact, report_alias, tuple(sorted(set().union(*(f.issues for f in finals)))))


def _undischarged(prover: Prover, pairs, limit: int = 64) -> list[tuple[int, int, int]]:
    """Pairs whose distinctness Z3 cannot prove under the premises (all of them past `limit`)."""
    if len(pairs) > limit:
        return list(pairs)
    return [(a, b, pc) for a, b, pc in pairs
            if not prover.valid((), lambda enc, a=a, b=b: enc(a) != enc(b))[0]]


def _compare(machine, prover, terms, code, final: Final, spec: Spec, tables) -> list[Finding]:
    eq = Equality(terms, prover, final.cond + spec.cond)
    out = []
    pairs = []
    for w, want in spec.scratch.items():
        got = final.scratch.get(w, machine.initial_scratch(w))
        pairs.append((("s", w), f"s[{w}]", got, want))
    for addr in sorted(set(spec.memory) | set(final.memory)):
        if addr not in spec.memory and terms.const_value(addr) in spec.unobserved:
            continue  # workspace the specification does not observe
        got = final.memory.get(addr, machine.initial_memory(addr))
        want = spec.memory.get(addr, machine.initial_memory(addr))
        pairs.append((("m", addr), f"mem[{_show(terms, addr)}]", got, want))
    for where, label, got, want in pairs:
        proved, detail = eq(got, want)
        if proved:
            continue
        if proved is None:
            out.append(Finding("unknown", f"{label}: Z3 could not decide equality ({detail})"))
            continue
        out.append(_explain(machine, code, where, label, detail, tables))
    return out


def _explain(machine, code, where, label, model, tables) -> Finding:
    """Replay the counterexample's own path to name its keys and the cycle that wrote the word."""
    enc = machine.prover.full
    witness = _witness(model)
    tracer = machine.sibling(tables=tables, merge=False, follow=(enc, model))
    tracer.code = code
    heap = [(0, 0, State(0, {}, {}, (), machine.zero))]
    seq, last = 1, None
    while heap:
        _, _, s = heapq.heappop(heap)
        if s.pc == HALT or s.pc >= len(code):
            last = s
            break
        for n in tracer.step(code, s):
            heapq.heappush(heap, (n.pc if n.pc != HALT else len(code), seq, n))
            seq += 1
    keys, cycle, pc, how = (), None, None, "never written on this path"
    if last is not None:
        keys = last.trail
        def at(w):
            cyc_term, wpc, engine, slot, _ = w
            c = machine.terms.const_value(cyc_term)
            if c is None:
                c = model.eval(enc(cyc_term), model_completion=True).as_long()
            return c, wpc, f"cycle {c} (pc {wpc}) by {engine} {tuple(slot)}"

        w = last.writer.get(where)
        if w is not None:
            cycle, pc, text = at(w)
            how = f"written at {text}"
            if w[4] is not None:
                # The stored value: its producer is where the path first went wrong.
                cycle, pc, text = at(w[4])
                how += f"; the stored value was produced at {text}"
    key_txt = ", ".join(f"pc {p} -> {t}" for p, t in keys) or "no indirect jump"
    return Finding("wrong-effect", f"{label} differs from the spec for input {witness}; path keys: {key_txt}; {how}",
                   pc=pc, cycle=cycle, keys=keys, witness=witness)


def report_json(report: CfgReport) -> dict:
    """The machine-readable form of a report (the per-path cycle report a branching kernel's
    --validate prints; docs/research/cfg-emitter-interface.md)."""
    return {
        "status": report.status,
        "cycles": {"worst": report.cycles_max, "best": report.cycles_min, "values": list(report.cycle_values),
                   "exact": report.cycles_exact,
                   "meaning": ("worst and best are lengths of paths some input takes" if report.cycles_exact
                               else "bounds: worst <= and best >= (some values not confirmed feasible)")},
        "issues_per_path": [dict(zip(ENGINES, v)) for v in report.path_issues],
        "sites": [{"pc": f.pc, "cycle": list(f.cycle_values), "targets": len(f.targets),
                   "first": f.targets[0] if f.targets else None, "last": f.targets[-1] if f.targets else None,
                   "table": None if f.table is None else len(f.table), "into_padding": f.padding}
                  for f in report.forks],
        "path_cycles": [{"keys": [list(k) for k in trail], "cycles": c} for trail, c in report.path_cycles],
        "findings": [{"kind": f.kind, "message": f.message, "pc": f.pc, "cycle": f.cycle,
                      "keys": [list(k) for k in f.keys], "witness": f.witness} for f in report.findings],
        "assumptions": report.assumptions,
        "assumed_distinct_address_pairs": report.assumed_distinct,
        "unproven_bool_conds": report.unproven_bool_conds,
    }


def format_report(report: CfgReport, limit: int = 5) -> str:
    lines = [f"cfg dataflow replay: {report.bundles_executed} bundle executions, "
             f"{len(report.forks)} indirect jump site(s), {report.states_merged} merges, {report.z3_queries} Z3 queries"]
    for f in report.forks[:limit]:
        table = "" if f.table is None else f" (table of {len(f.table)})"
        pad = f", {f.padding} into padding" if f.padding else ""
        lines.append(f"  jump_indirect pc {f.pc} at cycle {_fmt(f.cycle_values)}: "
                     f"{len(f.targets)} target(s) {_fmt(f.targets)}{table}{pad}")
    if len(report.forks) > limit:
        lines.append(f"  … {len(report.forks) - limit} more jump sites")
    if report.cycle_values:
        n = len(report.cycle_values)
        shape = "every feasible path" if n == 1 else f"{n} distinct path lengths"
        if report.cycles_exact:
            lines.append(f"  cycles: worst {report.cycles_max}, best {report.cycles_min} ({shape}; exact: "
                         f"each value is the length of a path some input takes)")
        else:
            lines.append(f"  cycles: worst <= {report.cycles_max}, best >= {report.cycles_min} ({shape}; bounds: "
                         f"some values could not be confirmed feasible)")
    if report.ok:
        lines.append("  PROVED - every feasible path ends with the specified effects, for all inputs")
    elif report.status == "EXPLORED":
        lines.append("  EXPLORED - every path reached the end; no specification was compared")
    else:
        lines.append(f"  {report.status} - {len(report.findings)} finding(s):")
        lines += [f"  [{f.kind}] {f.message}" for f in report.findings[:limit]]
    for a in report.assumptions:
        lines.append(f"  assumes: {a}")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--kernel", required=True, help="kernel JSON (bundles under 'instrs', or a bare list)")
    ap.add_argument("--reference", help="reference program JSON with the same live-ins")
    ap.add_argument("--scheduler", help="SSA scheduler JSON (whole kernels only)")
    ap.add_argument("--live-in", type=int, action="append", default=[], help="live-in scratch word")
    ap.add_argument("--live-out", type=int, action="append", default=[], help="scratch word to compare")
    ap.add_argument("--table", action="append", default=[], help="PC:T1,T2,... declared case table")
    ap.add_argument("--no-merge", action="store_true", help="enumerate every path")
    ap.add_argument("--order", choices=("pc", "time"), default="pc", help="state scheduling (see CfgMachine._key)")
    ap.add_argument("--frozen-header", action="store_true",
                    help="initial memory starts with the frozen 7-word header of the kernel's shape")
    ap.add_argument("--limit", type=int, default=5, help="max jump sites and findings to print")
    ap.add_argument("--json", help="also write the machine-readable report (report_json) here")
    args = ap.parse_args()

    def bundles(path):
        with open(path) as f:
            data = json.load(f)
        return data["instrs"] if isinstance(data, dict) else data

    code = bundles(args.kernel)
    header = ()
    if args.frozen_header:
        from solver.finite_jump_domains import frozen_header

        with open(args.kernel) as f:
            header = frozen_header(json.load(f))
    tables = {int(p): [int(t) for t in ts.split(",")] for p, ts in (x.split(":") for x in args.table)}
    if args.reference:
        ref = bundles(args.reference)
        spec = lambda m: spec_from_program(m, ref, args.live_out)  # noqa: E731
        terms = None
    elif args.scheduler:
        with open(args.scheduler) as f:
            sched = json.load(f)
        terms = Terms()
        spec = spec_from_ssa(terms, sched)
    else:
        spec, terms = None, None
    report = verify(code, spec, live_ins=args.live_in, tables=tables, merge=not args.no_merge, order=args.order,
                    terms=terms, header=header)
    print(format_report(report, args.limit))
    if args.json:
        with open(args.json, "w") as f:
            json.dump(report_json(report), f, indent=1)
    return 0 if report.status in ("PROVED", "EXPLORED") else 1


if __name__ == "__main__":
    sys.exit(main())
