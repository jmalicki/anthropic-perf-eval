#!/usr/bin/env python3
"""Dataflow replay: prove an emitted kernel computes exactly what its SSA program computes.

The kernel is executed symbolically. Every scratch word holds a hash-consed term instead of
a number, e.g. ``^(mem[+(p, idx)], c)``. The same terms are built from the SSA ops (no
cycles, no addresses, no liveness). The kernel is correct with respect to the SSA program,
for every input, iff both store the same terms to the same memory addresses.

This is independent of the scheduler's own metadata: it uses only the SSA ops (opcode,
srcs, dest), the vector-group lane map, and the emitted instruction bundles. It therefore
catches wrong cycles, wrong bundles, premature address reuse, wrong operand addresses and
same-cycle write conflicts, and names the first place the kernel computes a value the SSA
program never does.

Scalar stores and programs that reload written memory use separate functional memories
for the SSA and bundle executions. With full-tree benchmark shape metadata, both layouts are checked
under their header and zero-index assumptions. A store base may be a tree of selects over
fixed addresses. The portable replay supports writes through the output values on each layout.
Simultaneous writes with overlapping possible targets fail replay.

What it does not prove: that the SSA program equals the reference kernel (run --validate
for that), and that select conditions lowered to multiply_add are 0/1 (those are checked
structurally and listed if not recognisably boolean).

Usage:
    uv run generate_ssa_kernel.py --rounds 2 --use-greedy --output-json sched.json --save-kernel kern.json
    uv run python -m verification.kernel_dataflow --kernel kern.json --scheduler sched.json
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from functools import cache

VLEN = 8
MASK = 2**32
COMMUTATIVE = {"+", "*", "^", "&", "|", "=="}


def _cdiv(a: int, b: int) -> int:
    return (a + b - 1) // b


_FOLD = {
    "+": lambda a, b: a + b,
    "-": lambda a, b: a - b,
    "*": lambda a, b: a * b,
    "//": lambda a, b: a // b,
    "cdiv": _cdiv,
    "^": lambda a, b: a ^ b,
    "&": lambda a, b: a & b,
    "|": lambda a, b: a | b,
    "<<": lambda a, b: a << b,
    ">>": lambda a, b: a >> b,
    "%": lambda a, b: a % b,
    "<": lambda a, b: int(a < b),
    "==": lambda a, b: int(a == b),
}


class Terms:
    """Hash-consed term store shared by the SSA side and the kernel side.

    Both sides must build terms through the same constructors so that every normalisation
    (constant folding, commutative ordering, select lowering) applies identically.
    """

    def __init__(self) -> None:
        self._ids: dict[tuple, int] = {}
        self.defs: list[tuple] = []
        # Conditions of selects that were recovered from c*(t-f)+f and are not provably 0/1.
        self.unproven_bool_conds: set[int] = set()

    def _intern(self, term: tuple) -> int:
        tid = self._ids.get(term)
        if tid is None:
            tid = len(self.defs)
            self._ids[term] = tid
            self.defs.append(term)
        return tid

    def const(self, value: int) -> int:
        return self._intern(("const", value % MASK))

    def const_value(self, tid: int) -> int | None:
        term = self.defs[tid]
        return term[1] if term[0] == "const" else None

    def binop(self, op: str, a: int, b: int) -> int:
        if op not in _FOLD:
            raise ValueError(f"unknown binary op {op!r}")
        ca, cb = self.const_value(a), self.const_value(b)
        if ca is not None and cb is not None and not (op in ("//", "cdiv", "%") and cb == 0):
            return self.const(_FOLD[op](ca, cb))
        # (x - y) + y = x and (x + y) - y = x, modulo 2^32. Emission precomputes select
        # deltas as t - f and rebuilds t as f + delta; both spellings must be one term.
        if op == "+":
            for diff, other in ((a, b), (b, a)):
                dterm = self.defs[diff]
                if dterm[0] == "-" and dterm[2] == other:
                    return dterm[1]
        if op == "-":
            aterm = self.defs[a]
            if aterm[0] == "+" and b in aterm[1:]:
                return aterm[2] if aterm[1] == b else aterm[1]
        # x == x is 1 whatever x holds: the ones vector `z == z` (rule vector-constants) reads
        # scratch words 0..8, which hold any values; each lane compares a word with itself.
        if a == b:
            if op == "==":
                return self.const(1)
            if op == "^":
                return self.const(0)
            if op == "&":
                return a
        if op in COMMUTATIVE and b < a:
            a, b = b, a
        return self._intern((op, a, b))

    def is_bool(self, tid: int) -> bool:
        term = self.defs[tid]
        if term[0] == "const":
            return term[1] in (0, 1)
        if term[0] in ("==", "<"):
            return True
        if term[0] == "&":
            return self.const_value(term[1]) == 1 or self.const_value(term[2]) == 1
        if term[0] == "%" and self.const_value(term[2]) == 2:
            return True
        if term[0] == "sel":
            return self.is_bool(term[2]) and self.is_bool(term[3])
        return False

    def select(self, cond: int, if_true: int, if_false: int) -> int:
        value = self.const_value(cond)
        if value is not None:
            return if_true if value != 0 else if_false
        return self._intern(("sel", cond, if_true, if_false))

    def store_lane_address(self, base: int, lane: int) -> int:
        if lane == 0:
            return base
        term = self.defs[base]
        if term[0] == "sel":
            _, condition, yes, no = term
            return self.select(condition, self.store_lane_address(yes, lane), self.store_lane_address(no, lane))
        return self.binop("+", base, self.const(lane))

    def fma(self, a: int, b: int, c: int) -> int:
        """a * b + c, with the SelectChoice FMA lowering recognised.

        ``cond * (t - f) + f`` is how a select is lowered onto the vector ALU. It equals
        ``select(cond, t, f)`` when cond is 0 or 1, so it is normalised to the select term.
        """
        ca, cb, cc = self.const_value(a), self.const_value(b), self.const_value(c)
        if ca is not None and cb is not None and cc is not None:
            return self.const(ca * cb + cc)
        for cond, delta in ((a, b), (b, a)):
            dterm = self.defs[delta]
            if dterm[0] == "-" and dterm[2] == c and self.is_bool(cond):
                return self.select(cond, dterm[1], c)
            # A constant delta gives a Boolean select with true arm base + delta modulo 2**32.
            if dterm[0] == "const" and self.is_bool(cond):
                return self.select(cond, self.binop("+", c, delta), c)
        # A shared symbolic delta has the same interpretation with a proven Boolean
        # condition. Leave ordinary multipliers untouched.
        for cond, delta in ((a, b), (b, a)):
            if self.is_bool(cond) and self.const_value(cond) is None:
                return self.select(cond, self.binop("+", c, delta), c)
        if b < a:
            a, b = b, a
        return self._intern(("fma", a, b, c))

    def mem(self, addr: int) -> int:
        return self._intern(("mem", addr))

    def live_in(self, vid: int, lane: int) -> int:
        """Lane `lane` of live-in value `vid` of a cut sub-program: an unknown input word."""
        return self._intern(("live_in", f"v{vid}[{lane}]"))

    def show(self, tid: int, depth: int = 3) -> str:
        term = self.defs[tid]
        if term[0] == "const":
            return f"{term[1]:#x}" if term[1] > 9 else str(term[1])
        if term[0] == "live_in":
            return f"live_in({term[1]})"
        if depth == 0:
            return "…"
        return f"{term[0]}(" + ", ".join(self.show(t, depth - 1) for t in term[1:]) + ")"


# =============================================================================
# SSA side
# =============================================================================


class InvalidStorePadding(ValueError):
    """A padding declaration attempts to hide a defined SSA value."""


@dataclass
class SsaValues:
    """Terms the SSA program computes, and the memory writes it performs."""

    names: dict[int, str] = field(default_factory=dict)  # term id -> "v123[lane] (where)"
    stores: dict[int, tuple[int, str]] = field(default_factory=dict)  # addr term -> (value term, where)
    undefined_vregs: list[int] = field(default_factory=list)
    padding_stores: dict[int, dict[int, int]] = field(default_factory=dict)
    source_view_padding: set[int] = field(default_factory=set)
    demanded_selects: dict[int, tuple[int, list[int]]] = field(default_factory=dict)
    # Term of each value computed (vid -> lanes): a cut's live-ins are seeded from it.
    values: dict[int, list[int]] = field(default_factory=dict)
    # Cut sub-program: scratch word -> (value term, name) each live-out must hold at the end.
    live_outs: dict[int, tuple[int, str]] = field(default_factory=dict)


def _vreg_id_width(name: str) -> tuple[int, int]:
    """`v12_v` -> (12, 8); `v7_s` -> (7, 1)."""
    return int(name[1:].split("_")[0]), (VLEN if name.endswith("_v") else 1)


def subprogram_boundary(sched: dict) -> tuple[dict, dict]:
    """Live-ins (`name -> {ready, addr}`) and live-outs (`name -> addr`) of a cut sub-program's
    scheduler JSON; both empty for a whole kernel."""
    sub = sched.get("subprogram") or {}
    return sub.get("live_ins", {}), sub.get("live_outs", {})


def _where(op: dict) -> str:
    info = op.get("source_info") or {}
    parts = [f"op {op['id']} {op['opcode']}"]
    for key in ("round", "phase", "group"):
        if info.get(key) is not None:
            parts.append(f"{key}={info[key]}")
    return " ".join(parts)


def normalize_ssa_placement(sched: dict) -> dict:
    """Resolve native emit-only cycle sentinels before filtering dead scheduled operations."""
    ops = sched["ssa_ops"]
    placement = sched.get("ssa_placement")
    if placement == "unplaced":
        if any(op.get("cycle") not in (-1, None) for op in ops):
            raise ValueError("unplaced SSA contains an operation with an assigned or invalid cycle")
        if any(op.get("cycle") == -1 or "cycle" not in op for op in ops):
            return {**sched, "ssa_ops": [{**op, "cycle": None} for op in ops]}
    elif placement is not None:
        raise ValueError(f"unknown SSA placement {placement!r}")
    elif any(op.get("cycle") is not None and op["cycle"] < 0 for op in ops) and not any(
        op.get("cycle") is not None and op["cycle"] >= 0 for op in ops
    ):
        raise ValueError("SSA has negative cycles without any assigned cycle and placement is ambiguous. Re-export the source or schedule")
    return sched


def ssa_values(sched: dict, terms: Terms, memory: _WrittenMemory | None = None,
               context: dict | None = None) -> SsaValues:
    """Build the term of every SSA value, lane by lane.

    `context`: for a cut sub-program, the whole program's scheduler JSON. A live-in it defines
    gets the term of that definition (built from the whole program's values, memory as opaque
    words) instead of an unknown word, so relations such as a select delta being t - f hold.
    """
    sched = normalize_ssa_placement(sched)
    read_word = memory.load if memory is not None else terms.mem
    ops = sched["ssa_ops"]
    out = SsaValues()
    def_op: dict[int, dict] = {}
    for op in ops:
        if op.get("dest"):
            vid = int(op["dest"][1:].split("_")[0])
            # ConstChoice may list an AddImm alternative with the same dest; first wins.
            def_op.setdefault(vid, op)

    live_in_names, live_out_names = subprogram_boundary(sched)
    live_in_width = dict(_vreg_id_width(name) for name in live_in_names)
    # Definitions outside the cut, from the whole program (first definition wins, as above).
    own_ids = {op["id"] for op in sched["ssa_ops"]}
    outer_def: dict[int, dict] = {}
    for op in (context or {}).get("ssa_ops", ()):
        if op.get("dest"):
            outer_def.setdefault(int(op["dest"][1:].split("_")[0]), op)

    if "vector_group_lanes" not in sched or "ssa_ops" not in sched:
        raise ValueError("scheduler JSON lacks ssa_ops/vector_group_lanes; regenerate it with the "
                         "current scheduler_rs (--output-json)")
    groups = {int(k): v for k, v in sched["vector_group_lanes"].items()}
    assembled_live_ins = {
        group
        for group, lanes in groups.items()
        if group in live_in_width and group not in outer_def and all(lane in outer_def for lane in lanes)
    }
    lane_of: dict[int, tuple[int, int]] = {}
    for group, lanes in groups.items():
        if group not in assembled_live_ins and (group in def_op or group in live_in_width or group in outer_def):
            # Read group: each lane is a slice of an input or a vector definition.
            for k, lane in enumerate(lanes):
                lane_of[lane] = (group, k)

    cache: dict[int, list[int]] = {}

    def operand(src) -> list[int]:
        if "Imm" in src:
            return [terms.const(src["Imm"])]
        return value(src["VReg"]["id"])

    def lanes_of(src, n: int) -> list[int]:
        tids = operand(src)
        return tids if len(tids) == n else tids * n

    def value(vid: int) -> list[int]:
        if vid in cache:
            return cache[vid]
        if vid in lane_of:
            group, k = lane_of[vid]
            result = [value(group)[k]]
        elif vid in def_op:
            if memory is not None and def_op[vid]["opcode"] in ("load", "vload") and def_op[vid] is not op:
                raise ValueError("memory-aware SSA replay requires load definitions before their uses")
            result = compute(def_op[vid])
            where = _where(def_op[vid])
            for k, tid in enumerate(result):
                out.names.setdefault(tid, f"v{vid}[{k}] ({where})" if len(result) > 1 else f"v{vid} ({where})")
        elif vid in outer_def and vid not in def_op:
            # A live-in of a cut, or a value it is built from: the whole program's definition.
            result = compute(outer_def[vid])
            for k, tid in enumerate(result):
                out.names.setdefault(tid, f"v{vid}[{k}] (outside the cut)" if len(result) > 1 else f"v{vid} (outside)")
        elif vid in assembled_live_ins:
            result = [value(lane)[0] for lane in groups[vid]]
        elif vid in live_in_width:  # cut sub-program: an input in scratch at the start
            result = [terms.live_in(vid, k) for k in range(live_in_width[vid])]
            for k, tid in enumerate(result):
                out.names.setdefault(tid, f"live-in v{vid}[{k}]")
        elif vid in groups:  # write group: assembled from scalar lanes
            result = [value(lane)[0] for lane in groups[vid]]
        else:  # reserved zero VReg: scratch[0], never written
            out.undefined_vregs.append(vid)
            result = [terms.const(0)]
        cache[vid] = result
        out.values[vid] = result
        return result

    def compute(op: dict) -> list[int]:
        opcode, srcs = op["opcode"], op["srcs"]
        width = VLEN if op["dest"].endswith("_v") else 1
        if opcode in ("const_choice", "const"):
            return [terms.const(srcs[0]["Imm"])]
        if opcode == "vector_literal_splat":
            return [terms.const(srcs[0]["Imm"])] * VLEN
        if opcode == "vbroadcast":
            return operand(srcs[0]) * VLEN
        if opcode == "load":
            return [read_word(operand(srcs[0])[0])]
        if opcode == "vload":
            base = operand(srcs[0])[0]
            return [read_word(terms.binop("+", base, terms.const(k))) for k in range(VLEN)]
        if opcode == "add_imm":
            return [terms.binop("+", operand(srcs[0])[0], operand(srcs[1])[0])]
        if opcode == "multiply_add":
            a, b, c = (lanes_of(s, width) for s in srcs)
            return [terms.fma(a[k], b[k], c[k]) for k in range(width)]
        if opcode == "alternating_splat":
            words = [operand(src) for src in srcs]
            if width != VLEN or len(words) != VLEN + VLEN // 2 or any(len(word) != 1 for word in words):
                raise ValueError(f"invalid alternating splat layout at op {op['id']}")
            mask = [terms.const_value(word[0]) for word in words[:VLEN]]
            carrier = [word[0] for word in words[VLEN:]]
            if any(bit is None or (bit != 0) != (lane % 2 == 0) for lane, bit in enumerate(mask)):
                raise ValueError(f"invalid alternating splat predicate at op {op['id']}")
            if any(word != carrier[0] for word in carrier):
                raise ValueError(f"alternating splat uses unequal carrier words at op {op['id']}")
            return [carrier[0]] * VLEN
        if opcode == "demanded_packet_select":
            cond = operand(srcs[0])
            encoded = srcs[-1]["Imm"]
            parity = encoded % 2
            offset = 6 if encoded >= 2 else 0
            packets = [operand(src) for src in srcs[1:-1]]
            if encoded not in (0, 1, 2, 3) or len(packets) != VLEN // 2:
                raise ValueError(f"invalid demanded packet select at op {op['id']}")
            # SSA has no value on the other parity. The compiler checks that
            # those lanes have no users, and the physical replay checks stores.
            results = [terms.select(cond[k], *packets[k // 2][offset:offset+2]) if k % 2 == parity
                       else terms.const(0) for k in range(VLEN)]
            if op["id"] in own_ids:  # a select of the whole program outside a cut is not this kernel's
                out.demanded_selects[op["id"]] = (parity, results)
            return results
        if opcode in ("select_choice", "vselect", "select"):
            c, t, f = (lanes_of(s, width) for s in srcs)
            return [terms.select(c[k], t[k], f[k]) for k in range(width)]
        if opcode in _FOLD:
            a, b = (lanes_of(s, width) for s in srcs)
            return [terms.binop(opcode, a[k], b[k]) for k in range(width)]
        raise ValueError(f"SSA opcode {opcode!r} not modelled (op {op['id']})")

    sys.setrecursionlimit(max(sys.getrecursionlimit(), 100_000))
    for op in ops:
        view = op.get("vstore_view")
        padding = op.get("vstore_padding")
        if "vstore_view" in op and (
            op["opcode"] != "vstore" or type(view) is not int or not 0 <= view <= VLEN - 2
            or padding is not None or len(op["srcs"]) != 2
            or op["srcs"][1].get("VReg", {}).get("width") != "vector"
        ):
            raise InvalidStorePadding(f"invalid demanded VSTORE view at op {op['id']}")
        if "vstore_padding" in op and (
            op["opcode"] != "vstore" or type(padding) is not int or not 0 < padding < 1 << VLEN
        ):
            raise InvalidStorePadding(f"invalid VSTORE padding declaration at op {op['id']}")
        if op["cycle"] is not None and op["cycle"] < 0:
            continue  # dead op, never emitted
        if op["opcode"] == "vstore":
            base = operand(op["srcs"][0])[0]
            if view is not None:
                demanded = operand(op["srcs"][1])
                if len(demanded) != VLEN:
                    raise InvalidStorePadding(f"invalid demanded VSTORE source at op {op['id']}")
                arbitrary = {k: terms.live_in(-1 - op["id"], k) for k in range(2, VLEN)}
                out.padding_stores[op["id"]] = arbitrary
                out.source_view_padding.update(arbitrary.values())
                vals = demanded[view:view + 2] + list(arbitrary.values())
            elif padding is not None:
                source = op["srcs"][1].get("VReg", {})
                vector = source.get("id")
                if (
                    source.get("width") != "vector"
                    or vector not in groups
                    or vector in def_op
                    or vector in live_in_width
                    or vector in outer_def
                ):
                    raise InvalidStorePadding(f"invalid padded VSTORE source at op {op['id']}")
                lanes = groups[vector]
                if len(lanes) != VLEN or len(set(lanes)) != VLEN:
                    raise InvalidStorePadding(f"invalid padded VSTORE source lanes at op {op['id']}")
                ignored = [k for k in range(VLEN) if padding & (1 << k)]
                for k in ignored:
                    lane = lanes[k]
                    if (
                        lane == 0
                        or lane in def_op
                        or lane in lane_of
                        or lane in groups
                        or lane in live_in_width
                        or lane in outer_def
                    ):
                        raise InvalidStorePadding(f"padded VSTORE op {op['id']} masks defined lane {k}")
                arbitrary = {k: terms.live_in(-1 - op["id"], k) for k in ignored}
                out.padding_stores[op["id"]] = arbitrary
                vals = [arbitrary[k] if k in arbitrary else value(lane)[0] for k, lane in enumerate(lanes)]
            else:
                vals = operand(op["srcs"][1])
            for k in range(VLEN):
                target = terms.store_lane_address(base, k)
                out.stores[target] = (vals[k], _where(op))
                if memory is not None:
                    memory.store(target, vals[k])
        elif op["opcode"] == "store":
            target, val = (operand(src)[0] for src in op["srcs"])
            out.stores[target] = (val, _where(op))
            if memory is not None:
                memory.store(target, val)
        elif op.get("dest"):
            value(int(op["dest"][1:].split("_")[0]))
    for name, addr in live_out_names.items():
        if addr is None:
            raise ValueError(f"live-out {name} has no scratch address")
        vid, width = _vreg_id_width(name)
        for k, tid in enumerate(value(vid)[:width]):
            out.live_outs[addr + k] = (tid, f"{name}[{k}]")
    # Seed the whole boundary block even when only one scalar lane is read.
    for vid in sorted(assembled_live_ins):
        value(vid)
    # Only the reserved zero VReg may be read without a definition.
    if len(set(out.undefined_vregs)) > 1:
        raise ValueError(f"SSA program reads {len(set(out.undefined_vregs))} undefined VRegs "
                         f"(e.g. {sorted(set(out.undefined_vregs))[:5]}); expected only the zero VReg")
    return out


# =============================================================================
# Kernel side
# =============================================================================


@dataclass
class Finding:
    kind: str
    cycle: int
    message: str


@dataclass
class Report:
    findings: list[Finding]
    cycles: int
    kernel_ops: int
    ssa_values: int
    unproven_bool_conds: list[str]

    memory_assumptions: str = ""

    @property
    def ok(self) -> bool:
        return not self.findings


def _execute(terms: Terms, read, engine: str, slot: list, read_word=None) -> tuple[list[int], list[int], list[list[int]]] | None:
    """Symbolically execute one slot against the pre-cycle state.

    Returns (written addresses, result terms, operand addresses per result), or None for
    slots with no scratch effect (stores are handled by the caller; pause/halt do nothing).
    Entry k of the third list holds, in operand order, the addresses read to produce
    result k, so a diagnostic can name the exact lane that went wrong.
    """
    read_word = terms.mem if read_word is None else read_word
    name = slot[0]
    lanes = range(VLEN)
    if engine == "alu":
        _, d, a, b = slot
        return [d], [terms.binop(name, read(a), read(b))], [[a, b]]
    if engine == "valu":
        d = slot[1]
        dests = [d + k for k in lanes]
        if name == "vbroadcast":
            return dests, [read(slot[2])] * VLEN, [[slot[2]]] * VLEN
        if name == "multiply_add":
            _, _, a, b, c = slot
            return (dests, [terms.fma(read(a + k), read(b + k), read(c + k)) for k in lanes],
                    [[a + k, b + k, c + k] for k in lanes])
        _, _, a, b = slot
        return dests, [terms.binop(name, read(a + k), read(b + k)) for k in lanes], [[a + k, b + k] for k in lanes]
    if engine == "load":
        d = slot[1]
        if name == "const":
            return [d], [terms.const(slot[2])], [[]]
        if name == "load":
            return [d], [read_word(read(slot[2]))], [[slot[2]]]
        if name == "load_offset":
            return [d + slot[3]], [read_word(read(slot[2] + slot[3]))], [[slot[2] + slot[3]]]
        if name == "vload":
            base = read(slot[2])
            return ([d + k for k in lanes],
                    [read_word(terms.binop("+", base, terms.const(k))) for k in lanes], [[slot[2]]] * VLEN)
    if engine == "flow":
        if name in ("pause", "halt"):
            return None
        d = slot[1]
        if name == "add_imm":
            return [d], [terms.binop("+", read(slot[2]), terms.const(slot[3]))], [[slot[2]]]
        if name == "select":
            _, _, c, a, b = slot
            return [d], [terms.select(read(c), read(a), read(b))], [[c, a, b]]
        if name == "vselect":
            _, _, c, a, b = slot
            return ([d + k for k in lanes],
                    [terms.select(read(c + k), read(a + k), read(b + k)) for k in lanes],
                    [[c + k, a + k, b + k] for k in lanes])
    raise ValueError(f"{engine} slot {slot} not modelled (the kernel must be straight-line)")


class _Replay:
    """Kernel state during symbolic execution: a term and a last writer per scratch word."""

    def __init__(self, terms: Terms, ssa: SsaValues) -> None:
        self.terms = terms
        self.ssa = ssa
        self.zero = terms.const(0)
        self.scratch: dict[int, int] = {}  # absent = never written = 0
        self.writer: dict[int, tuple[int, str, list]] = {}

    def read(self, addr: int) -> int:
        return self.scratch.get(addr, self.zero)

    def name(self, tid: int) -> str:
        if tid in self.ssa.names:
            return self.ssa.names[tid]
        kind = "constant" if self.terms.const_value(tid) is not None else "non-SSA value"
        return f"{kind} {self.terms.show(tid)}"

    def describe(self, addr: int) -> str:
        what = self.name(self.read(addr))
        if addr in self.writer:
            cycle, engine, slot = self.writer[addr]
            return f"s[{addr}] = {what}  [written at cycle {cycle} by {engine} {slot}]"
        return f"s[{addr}] = {what}  [never written]"

    def commit(self, cycle: int, writes: list[tuple[int, int, str, list]]) -> list[Finding]:
        """Apply end-of-cycle writes; two different slots writing one address conflict."""
        findings = []
        seen: dict[int, tuple[str, list]] = {}
        for addr, tid, engine, slot in writes:
            if addr in seen and seen[addr][1] is not slot:
                findings.append(Finding(
                    "write-conflict", cycle,
                    f"cycle {cycle}: s[{addr}] is written twice in one cycle, by {seen[addr][0]} "
                    f"{seen[addr][1]} and {engine} {slot}"))
            seen[addr] = (engine, slot)
            self.scratch[addr] = tid
            self.writer[addr] = (cycle, engine, slot)
        return findings


def _near_miss(terms: Terms, ssa: SsaValues, tid: int) -> str:
    """If an SSA value differs from `tid` in exactly one operand, say which operand."""
    term = terms.defs[tid]
    for cand, name in ssa.names.items():
        other = terms.defs[cand]
        if other[0] != term[0] or len(other) != len(term):
            continue
        diff = [i for i in range(1, len(term)) if other[i] != term[i]]
        if len(diff) == 1:
            want = ssa.names.get(other[diff[0]]) or terms.show(other[diff[0]])
            return f" Closest SSA value is {name}: it differs only in operand {diff[0]}, which should be {want}."
    return ""


class _WrittenMemory:
    """Functional word memory for fixed writes and selections among fixed words."""

    def __init__(self, terms, header):
        from verification.memory_alias import ValueSets

        self.terms = terms
        self.possible = ValueSets(terms)
        self.words = {i: terms.const(value) for i, value in enumerate(header)}
        self.written = set()
        # Both layouts guarantee memory through the end of the values region.
        self.end = header[6] + header[2] if header else None
        if header:
            self.words.update(dict.fromkeys(range(header[5], header[6]), terms.const(0)))

    def destinations(self, address):
        def fixed_words(term):
            dest = self.terms.const_value(term)
            if dest is not None:
                return {dest}
            node = self.terms.defs[term]
            if node[0] != "sel":
                raise ValueError("symbolic stores require a select between fixed addresses")
            if self.end is None:
                raise ValueError("conditional stores require a known layout and fixed address arms")
            return fixed_words(node[2]) | fixed_words(node[3])

        words = tuple(sorted(fixed_words(address)))
        if self.end is not None and any(word >= self.end for word in words):
            raise ValueError(f"store outside the supported memory range [0, {self.end}): {words}")
        return words

    def store(self, address, value):
        words = self.destinations(address)
        self.written.update(words)
        if len(words) == 1:
            self.words[words[0]] = value
            return
        terms = self.terms

        @cache
        def restrict(term, condition, truth):
            node = terms.defs[term]
            if node[0] != "sel":
                return term
            _, cond, yes, no = node
            if cond == condition:
                return restrict(yes if truth else no, condition, truth)
            return terms.select(cond, restrict(yes, condition, truth), restrict(no, condition, truth))

        def update(target, word, old):
            dest = terms.const_value(target)
            if dest is not None:
                return value if dest == word else old
            _, cond, yes, no = terms.defs[target]
            return terms.select(cond,
                                update(yes, word, restrict(old, cond, True)),
                                update(no, word, restrict(old, cond, False)))

        for word in words:
            self.words[word] = update(address, word, self.load(terms.const(word)))

    def load(self, address):
        dest = self.terms.const_value(address)
        if dest is not None:
            return self.words.get(dest, self.terms.mem(address))
        candidates = sorted(self.candidate_words(address))
        if candidates and self.covers_address(address, len(candidates)):
            # At least one equality must hold. The remaining known word is
            # therefore the fallback after all explicit tests fail.
            result = self.words[candidates.pop(0)]
        else:
            result = self.terms.mem(address)
        for word in candidates:
            result = self.terms.ite_eq(address, self.terms.const(word), self.words[word], result)
        return result

    def candidate_words(self, address):
        possible = self.possible.get(address)
        return self.words if possible is None else self.words.keys() & possible

    def covers_address(self, address, n_candidates):
        possible = self.possible.get(address)
        return possible is not None and len(possible) == n_candidates


def _reads_written_memory(sched, instrs):
    stored = False
    for op in sched["ssa_ops"]:
        if op.get("cycle") is not None and op["cycle"] < 0:
            continue
        if op["opcode"] in ("store", "vstore"):
            stored = True
        elif stored and op["opcode"] in ("load", "vload"):
            return True
    stored = False
    for bundle in instrs:
        # Loads read at the start of a cycle. Only previous bundles have committed.
        if stored and any(slot[0] in ("load", "load_offset", "vload") for slot in bundle.get("load", [])):
            return True
        if bundle.get("store"):
            stored = True
    return False


def _has_scalar_store(sched, instrs):
    # Even without later loads, the final word depends on the order between
    # a conditional scalar write and a fixed write to one of its arms.
    return (any(op["opcode"] == "store" and (op.get("cycle") is None or op["cycle"] >= 0)
                for op in sched["ssa_ops"])
            or any(slot[0] == "store" for bundle in instrs for slot in bundle.get("store", [])))


def check(kernel: dict | list, sched: dict, context: dict | None = None) -> Report:
    """Replay the kernel symbolically and compare with the SSA program.

    # Arguments
    * `kernel` - Kernel JSON from --save-kernel (or a bare list of bundles)
    * `sched` - Scheduler JSON from --output-json (needs `ssa_ops`, `vector_group_lanes`)

    # Returns
    A Report whose findings are ordered by cycle; the first is the earliest point at which
    the kernel departs from the SSA program.
    """
    sched = normalize_ssa_placement(sched)
    instrs = kernel["instrs"] if isinstance(kernel, dict) else kernel
    if sched.get("subprogram"):
        # A cut's store addresses derive from live-in pointers, which the memory model cannot
        # bound. Memory is opaque words: each load and store is matched by its address term,
        # but the order of a store and a later load of the same word is not replayed (the
        # schedule's memory edges are the model's to keep).
        report = _check(instrs, sched, Terms(), context=context)
        report.memory_assumptions = ("cut sub-program: memory as opaque words; loads and stores matched by "
                                     "address term, store-to-load order not replayed")
        return report
    if _reads_written_memory(sched, instrs) or _has_scalar_store(sched, instrs):
        from solver.memory_contract.benchmark import HEADER_SHAPE_FIELDS, perfect_tree_shape, require_matching_shape
        from verification.memory_alias import AliasTerms

        opts = sched.get("run_options") or {}
        headers = [()]
        if all(opts.get(k) is not None for k in ("forest_height", "batch_size", "rounds")):
            shape = perfect_tree_shape(opts["forest_height"], opts["batch_size"], opts["rounds"])
            try:
                require_matching_shape(shape, opts, "scheduler run_options")
                require_matching_shape(shape, sched, "scheduler")
                if isinstance(kernel, dict):
                    require_matching_shape(shape, kernel, "kernel")
            except ValueError as exc:
                return Report([Finding("benchmark-shape", 0, str(exc))], len(instrs), 0, 0, [])
            n_nodes, batch_size = shape["n_nodes"], shape["batch_size"]
            prefix = tuple(shape[k] for k in HEADER_SHAPE_FIELDS)
            upstream_indices = 7 + n_nodes
            local_indices = 8 + n_nodes
            local_values = local_indices + batch_size
            headers = [
                prefix + (7, upstream_indices, upstream_indices + batch_size),
                prefix + (8, local_indices, local_values, local_values + batch_size),
            ]
        for header in headers:
            try:
                terms = AliasTerms()
                report = _check(instrs, sched, terms, _WrittenMemory(terms, header), _WrittenMemory(terms, header))
            except ValueError as exc:
                return Report([Finding("unsupported-memory", 0, str(exc))], len(instrs), 0, 0, [])
            if not report.ok:
                return report
        if headers != [()]:
            report.memory_assumptions = "for benchmark headers and zero initial indices on both 7- and 8-word layouts"
        return report
    return _check(instrs, sched, Terms())


def _check(instrs, sched, terms, ssa_memory=None, kernel_memory=None, context=None):
    try:
        ssa = ssa_values(sched, terms, ssa_memory, context)
    except InvalidStorePadding as exc:
        return Report([Finding("invalid-store-padding", 0, str(exc))], len(instrs), 0, 0, [])
    state = _Replay(terms, ssa)
    # A cut sub-program starts with its live-ins in scratch at their addresses.
    for name, spec in subprogram_boundary(sched)[0].items():
        if spec.get("addr") is None:
            raise ValueError(f"live-in {name} has no scratch address")
        vid, width = _vreg_id_width(name)
        held = ssa.values.get(vid) or [terms.live_in(vid, k) for k in range(width)]
        for k in range(width):
            state.scratch[spec["addr"] + k] = held[k]

    # Non-SSA terms computed by the kernel and not yet shown to be lowering temporaries
    # (a temporary is consumed by an op that produces an SSA value).
    foreign: dict[int, tuple[int, str, list, str, list[str]]] = {}
    kernel_stores: dict[int, tuple[int, int, list]] = {}
    findings: list[Finding] = []
    n_ops = 0
    demands = {}
    if ssa.demanded_selects:
        for physical in sched.get("ops", ()):
            expected = ssa.demanded_selects.get(physical["id"])
            if expected is not None and physical["opcode"] == "vselect":
                opcode, *args = physical["slot"]
                key = (physical["cycle"], (opcode, *map(int, args)))
                demands[key] = expected
        if len(demands) != len(ssa.demanded_selects):
            findings.append(Finding("missing-select", 0, "missing demanded packet select binding"))

    padding = {}
    if ssa.padding_stores:
        for physical in sched.get("ops", ()):
            arbitrary = ssa.padding_stores.get(physical["id"])
            if arbitrary is not None and physical["opcode"] == "vstore":
                opcode, *args = physical["slot"]
                key = (physical["cycle"], (opcode, *map(int, args)))
                padding[key] = arbitrary
        if len(padding) != len(ssa.padding_stores):
            findings.append(Finding("missing-store", 0, "missing padded VSTORE binding"))

    if ssa.source_view_padding and kernel_memory is None:
        findings.append(Finding("view-padding", 0, "VSTORE source view needs a closed main-memory proof"))

    @cache
    def is_view_padding(tid):
        term = terms.defs[tid]
        if term[0] in ("const", "mem", "live_in"):
            return tid in ssa.source_view_padding
        return any(is_view_padding(child) for child in term[1:])

    def read_memory(address):
        word = kernel_memory.load(address)
        if ssa.source_view_padding and is_view_padding(word):
            findings.append(Finding("view-padding", cycle, "LOAD can observe VSTORE source-view padding"))
        return word

    for cycle, bundle in enumerate(instrs):
        memory_writes = []
        written_in_bundle = set()
        writes: list[tuple[int, int, str, list]] = []
        for engine, slots in bundle.items():
            if engine == "debug":
                continue
            for slot in slots:
                n_ops += 1
                if engine == "store":
                    _, addr, src = slot
                    base = state.read(addr)
                    slot_words = set()
                    arbitrary = padding.pop((cycle, tuple(slot)), {}) if padding else {}
                    scratch_size = (sched.get("run_options") or {}).get("scratch_size", 1536)
                    if arbitrary and not 0 <= src <= scratch_size - VLEN:
                        findings.append(Finding("scratch-bounds", cycle, "padded VSTORE source is outside scratch"))
                    for k in range(VLEN if slot[0] == "vstore" else 1):
                        target = terms.store_lane_address(base, k)
                        val = arbitrary[k] if k in arbitrary else state.read(src + k)
                        kernel_stores[target] = (val, cycle, slot)
                        if kernel_memory is not None:
                            slot_words.update(kernel_memory.destinations(target))
                            memory_writes.append((target, val))
                    # A single VSTORE chooses its base once. Its lanes only
                    # overlap across mutually exclusive address arms.
                    if written_in_bundle.intersection(slot_words):
                        findings.append(Finding("memory-write-conflict", cycle,
                                                "two store slots may write the same word"))
                    written_in_bundle.update(slot_words)
                    continue
                effect = _execute(terms, state.read, engine, slot, read_memory if kernel_memory else None)
                if effect is None:
                    continue
                dests, results, operands = effect
                demand = demands.pop((cycle, tuple(slot)), None) if engine == "flow" and demands else None
                for lane, (dest, tid) in enumerate(zip(dests, results)):
                    writes.append((dest, tid, engine, slot))
                    if demand is not None:
                        parity, expected = demand
                        if lane % 2 != parity:
                            continue
                        if tid != expected[lane]:
                            findings.append(Finding("wrong-select", cycle,
                                                    f"{slot} lane {lane} differs from its packet SSA result"))
                    if tid in ssa.names or terms.const_value(tid) is not None:
                        for addr in operands[lane]:
                            foreign.pop(state.read(addr), None)
                    elif tid not in foreign:
                        where = f" lane {lane}" if len(dests) > 1 else ""
                        foreign[tid] = (cycle, engine, slot, where, [state.describe(a) for a in operands[lane]])
        if kernel_memory is not None:
            for target, val in memory_writes:
                kernel_memory.store(target, val)
        findings += state.commit(cycle, writes)

    for cycle, slot in padding:
        findings.append(Finding("missing-store", cycle, f"padded VSTORE {slot} did not issue"))
    for cycle, slot in demands:
        findings.append(Finding("missing-select", cycle, f"demanded select {slot} did not issue"))
    for tid, (cycle, engine, slot, where, held) in foreign.items():
        findings.append(Finding(
            "foreign-value", cycle,
            f"cycle {cycle}: {engine} {slot}{where} computes a value no SSA op computes: {terms.show(tid)}."
            + _near_miss(terms, ssa, tid)
            + "".join(f"\n      operand {i + 1}: {h}" for i, h in enumerate(held))))

    for target, (want, where) in ssa.stores.items():
        got = kernel_stores.get(target)
        if got is None:
            findings.append(Finding("missing-store", len(instrs),
                                    f"SSA {where} stores to mem[{terms.show(target)}]; the kernel never does"))
        elif got[0] != want:
            findings.append(Finding(
                "wrong-store", got[1],
                f"cycle {got[1]}: {got[2]} stores {state.name(got[0])} to mem[{terms.show(target)}]; "
                f"SSA {where} stores {state.name(want)}"))
    for target, (_, cycle, slot) in kernel_stores.items():
        if target not in ssa.stores:
            findings.append(Finding("extra-store", cycle,
                                    f"cycle {cycle}: {slot} stores to mem[{terms.show(target)}]; no SSA op does"))

    for addr, (want, name) in sorted(ssa.live_outs.items()):
        got = state.read(addr)
        if got != want:
            findings.append(Finding(
                "wrong-live-out", len(instrs),
                f"live-out {name} at scratch {addr} holds {state.name(got)} at the end; SSA computes {state.name(want)}"))

    if kernel_memory is not None:
        for word in sorted(ssa_memory.written | kernel_memory.written):
            addr = terms.const(word)
            value = kernel_memory.load(addr)
            if ssa.source_view_padding and is_view_padding(value):
                findings.append(Finding("view-padding", len(instrs), f"VSTORE source-view padding survives at word {word}"))
            if ssa_memory.load(addr) != value:
                findings.append(Finding("wrong-final-memory", len(instrs),
                                        f"final value at physical word {word} differs from SSA"))

    findings.sort(key=lambda f: f.cycle)
    return Report(
        findings=findings,
        cycles=len(instrs),
        kernel_ops=n_ops,
        ssa_values=len(ssa.names),
        unproven_bool_conds=sorted(terms.show(t) for t in terms.unproven_bool_conds),
    )


def explain_cycle(kernel: dict | list, sched: dict, cycle: int) -> list[str]:
    """Describe what each operand of each slot in `cycle` held when the cycle began."""
    instrs = kernel["instrs"] if isinstance(kernel, dict) else kernel
    if _reads_written_memory(sched, instrs):
        raise ValueError("cycle explanation does not model these main-memory writes; use check()")
    terms = Terms()
    state = _Replay(terms, ssa_values(sched, terms))
    for c, bundle in enumerate(instrs[:cycle]):
        writes = []
        for engine, slots in bundle.items():
            if engine in ("debug", "store"):
                continue
            for slot in slots:
                effect = _execute(terms, state.read, engine, slot)
                if effect is not None:
                    writes += [(dest, tid, engine, slot) for dest, tid in zip(effect[0], effect[1])]
        state.commit(c, writes)
    lines = []
    for engine, slots in instrs[cycle].items():
        if engine == "debug":
            continue
        for slot in slots:
            lines.append(f"{engine} {slot}")
            if engine == "store":
                width = VLEN if slot[0] == "vstore" else 1
                per_lane = [[slot[1], slot[2] + k] for k in range(width)]
            else:
                effect = _execute(terms, state.read, engine, slot)
                per_lane = effect[2] if effect is not None else []
                if effect is not None:
                    # Name the SSA value this slot produces, so a slot can be traced to its op.
                    made = [state.name(tid) for tid in effect[1]]
                    lines.append(f"    -> {made[0]}" + (f" … {made[-1]}" if len(made) > 1 and made[-1] != made[0] else ""))
            shown: set[int] = set()
            for lane, addrs in enumerate(per_lane):
                for addr in addrs:
                    if addr not in shown:
                        shown.add(addr)
                        lines.append(f"    {state.describe(addr)}")
    return lines


def format_report(report: Report, limit: int = 5) -> str:
    head = (f"dataflow replay: {report.kernel_ops} kernel ops over {report.cycles} bundles "
            f"against {report.ssa_values} SSA values")
    if report.ok:
        qualifier = report.memory_assumptions or "for all inputs"
        lines = [head, f"  PROVED - final stored words match the SSA program {qualifier}"]
    else:
        lines = [head, f"  FAILED - {len(report.findings)} finding(s); earliest first:"]
        lines += [f"  [{f.kind}] {f.message}" for f in report.findings[:limit]]
        if len(report.findings) > limit:
            lines.append(f"  … {len(report.findings) - limit} more (later findings are usually consequences)")
    if report.unproven_bool_conds:
        lines.append(f"  note: {len(report.unproven_bool_conds)} select condition(s) lowered to multiply_add "
                     f"are not structurally 0/1, e.g. {report.unproven_bool_conds[0]}")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--kernel", required=True, help="kernel JSON from --save-kernel")
    ap.add_argument("--scheduler", required=True, help="scheduler JSON from --output-json")
    ap.add_argument("--explain-cycle", type=int, help="show what each operand address held before this cycle")
    ap.add_argument("--limit", type=int, default=5, help="max findings to print")
    args = ap.parse_args()
    with open(args.kernel) as f:
        kernel = json.load(f)
    with open(args.scheduler) as f:
        sched = json.load(f)
    if args.explain_cycle is not None:
        print("\n".join(explain_cycle(kernel, sched, args.explain_cycle)))
        return 0
    report = check(kernel, sched)
    print(format_report(report, args.limit))
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
