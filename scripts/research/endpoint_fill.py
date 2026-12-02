"""Endpoint fill: why the first and last cycles of a straight-line kernel idle, and what fixes it.

    python -m scripts.research.endpoint_fill KERNEL.json [--width 6] [--candidates all] [--exact]

Reads a kernel tape (bundles under ``instrs``), lifts it to a scratch read-after-write DAG
(exact per word; memory edges dropped, as in ``scripts.research.frontier_capacity``), splits
every vector op into eight lane atoms and pools the two arithmetic engines (60 lanes per
cycle). Then:

* **characterise**: arithmetic lanes and loads ready by ASAP level (head) and by height to
  the end (tail), the predecessor chain of the first value and tree vector loads, and the
  producer chains of the final stores;
* **price**: certified upper bounds on the arithmetic that can issue in the first and last
  ``width`` cycles (LP duals checked in integers by ``solver.dag_windows.verify``), the
  unavoidable idle they imply, and the conditional whole-program floor
  ``ceil((work + idle_head + idle_tail) / 60)``; with ``--exact``, the integral optimum of
  the same window relaxation (CP-SAT, must close), which is a witness that the bound is met
  by some window schedule of the relaxation;
* **candidates**: each candidate rewrite (``CANDIDATES``) is applied to the lane DAG, with its
  preconditions checked on the tape, and priced the same way.

Every bound is for the stated op graph and relaxation (lanes split, arithmetic pooled,
outside-window capacity free). A smaller idle bound is a necessary condition for a shorter
schedule, not a schedule. Floors are per emission, never bounds on the problem.
"""

from __future__ import annotations

import argparse
import json
import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from scripts.inspect_schedule import slot_effects
from scripts.research.frontier_capacity import graph_input
from solver.dag_windows.model import Graph, Window
from solver.dag_windows.prove import SCALE, prices
from solver.dag_windows.verify import window_upper

VLEN = 8
LANES = {"alu": 1, "valu": VLEN}
WIDTH = 60  # 12 ALU + 6 x 8 VALU lanes
C5 = 0xB55A4F09  # last hash stage constant: a = (a ^ C5) ^ (a >> 16)
HEADER_WORDS = 7  # fields 4, 5, 6 (forest, indices, values pointers) agree on both layouts


# ---------------------------------------------------------------------------- tape


@dataclass
class Op:
    index: int
    cycle: int
    engine: str
    slot: list
    reads: list[int]
    writes: list[int]


def load_ops(path: str) -> list[Op]:
    with open(path) as f:
        data = json.load(f)
    bundles = data["instrs"] if isinstance(data, dict) else data
    ops = []
    for cycle, bundle in enumerate(bundles):
        for engine in ("alu", "valu", "load", "store", "flow"):
            for slot in bundle.get(engine, []):
                if engine == "flow" and slot[0] in ("pause", "halt"):
                    continue
                if engine == "flow" and slot[0] not in ("add_imm", "select", "vselect"):
                    raise ValueError(f"control flow is not straight-line: {slot}")
                writes, reads = slot_effects(engine, slot)
                ops.append(
                    Op(
                        len(ops),
                        cycle,
                        engine,
                        list(slot),
                        [a + i for a, n in reads for i in range(n)],
                        [a + i for a, n in writes for i in range(n)],
                    )
                )
    return ops


# ---------------------------------------------------------------------------- lane DAG


@dataclass
class LaneDag:
    """Lane atoms: every VALU op is eight ALU-like atoms, everything else one atom."""

    ops: list[Op]
    engine: list[str | None] = field(default_factory=list)
    parents: list[set[int]] = field(default_factory=list)
    owner: list[int] = field(default_factory=list)  # op index, -1 for added nodes
    lane: list[int] = field(default_factory=list)
    op_nodes: dict[int, list[int]] = field(default_factory=dict)
    writer_of_read: dict[tuple[int, int], int] = field(default_factory=dict)  # (op, word) -> op
    notes: list[str] = field(default_factory=list)

    @classmethod
    def build(cls, ops: list[Op]) -> "LaneDag":
        d = cls(ops)
        writer: dict[int, int] = {}  # word -> node
        writer_op: dict[int, int] = {}
        by_cycle: dict[int, list[Op]] = defaultdict(list)
        for op in ops:
            by_cycle[op.cycle].append(op)
        for cycle in sorted(by_cycle):
            pending, pending_op = {}, {}
            for op in by_cycle[cycle]:
                for a in op.reads:
                    if a in writer_op:
                        d.writer_of_read[op.index, a] = writer_op[a]
                if op.engine == "valu":
                    name, dest, *args = op.slot
                    atoms = [
                        ([a if name == "vbroadcast" else a + lane for a in args], [dest + lane]) for lane in range(VLEN)
                    ]
                    eng = "alu"
                else:
                    atoms = [(op.reads, op.writes)]
                    eng = op.engine
                d.op_nodes[op.index] = []
                for lane, (reads, writes) in enumerate(atoms):
                    node = d.add(eng, {writer[a] for a in reads if a in writer}, op.index, lane)
                    d.op_nodes[op.index].append(node)
                    for a in writes:
                        if a in pending:
                            raise ValueError("two writes to one word in a bundle")
                        pending[a] = node
                        pending_op[a] = op.index
            writer.update(pending)
            writer_op.update(pending_op)
        return d

    def add(self, engine: str, parents: set[int], owner: int = -1, lane: int = 0) -> int:
        self.engine.append(engine)
        self.parents.append(set(parents))
        self.owner.append(owner)
        self.lane.append(lane)
        return len(self.engine) - 1

    def children(self) -> list[set[int]]:
        ch = [set() for _ in self.engine]
        for n, ps in enumerate(self.parents):
            if self.engine[n] is None:
                continue
            for p in ps:
                ch[p].add(n)
        return ch

    def bypass(self, node: int, replacement: set[int]) -> None:
        """Delete `node`; its readers read `replacement` instead."""
        for n, ps in enumerate(self.parents):
            if node in ps:
                ps.discard(node)
                ps.update(replacement)
        self.engine[node] = None
        self.parents[node] = set()

    def dce(self) -> int:
        """Remove non-store atoms whose result nobody reads (repeat to a fixpoint)."""
        removed = 0
        while True:
            ch = self.children()
            dead = [n for n, e in enumerate(self.engine) if e not in (None, "store") and not ch[n]]
            if not dead:
                return removed
            for n in dead:
                self.engine[n] = None
                self.parents[n] = set()
            removed += len(dead)

    def compact(self) -> tuple[list[str], list[set[int]], list[int]]:
        live = [n for n, e in enumerate(self.engine) if e is not None]
        index = {n: i for i, n in enumerate(live)}
        return ([self.engine[n] for n in live], [{index[p] for p in self.parents[n]} for n in live], live)

    def copy(self) -> "LaneDag":
        d = LaneDag(
            self.ops,
            list(self.engine),
            [set(p) for p in self.parents],
            list(self.owner),
            list(self.lane),
            self.op_nodes,
            self.writer_of_read,
            list(self.notes),
        )
        return d


# ---------------------------------------------------------------------------- bounds


def levels(engines: list[str], parents: list[set[int]]) -> tuple[list[int], list[int]]:
    """ASAP level (longest path from a root) and height (longest path to a sink)."""
    n = len(engines)
    children = [[] for _ in range(n)]
    indeg = [len(p) for p in parents]
    for i, ps in enumerate(parents):
        for p in ps:
            children[p].append(i)
    order = [i for i in range(n) if not indeg[i]]
    for i in order:
        for c in children[i]:
            indeg[c] -= 1
            if not indeg[c]:
                order.append(c)
    if len(order) != n:
        raise ValueError("cycle in the lane DAG")
    asap = [0] * n
    for i in order:
        for c in children[i]:
            asap[c] = max(asap[c], asap[i] + 1)
    height = [0] * n
    for i in reversed(order):
        for c in children[i]:
            height[i] = max(height[i], height[c] + 1)
    return asap, height


def exact_window(window: Window, timeout: float) -> tuple[int, bool]:
    """Integral optimum of the window relaxation (same rows as the LP, binary issue)."""
    from ortools.sat.python import cp_model

    g = window.graph
    m = cp_model.CpModel()
    issue = {}
    for n in window.active:
        for t in range(window.height[n], window.width):
            issue[n, t] = m.NewBoolVar("")
    done = {}  # n issued at or before t
    for n in window.active:
        acc = []
        for t in range(window.width):
            if (n, t) in issue:
                acc.append(issue[n, t])
            done[n, t] = list(acc)
        m.Add(sum(done[n, window.width - 1]) <= 1)
    for (n, t), x in issue.items():
        for p, lag in window.parents[n].items():
            before = done[p, t - lag] if t - lag >= 0 else []
            m.Add(x <= sum(before))
    usage = defaultdict(list)
    for (n, t), x in issue.items():
        for r, units in g.demand[n].items():
            usage[r, t].append(units * x)
    for (r, t), terms in usage.items():
        m.Add(sum(terms) <= g.cap[r])
    m.Maximize(sum(g.demand[n].get(window.resource, 0) * x for (n, t), x in issue.items()))
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = timeout
    solver.parameters.num_workers = 1  # WORKER_RULES: fragment solves use one worker
    status = solver.Solve(m)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise RuntimeError("exact window found no solution")
    return int(solver.ObjectiveValue()), status == cp_model.OPTIMAL


def price(
    dag: LaneDag, width: int, exact: bool = False, timeout: float = 10.0, relax=(), sides=("head", "tail")
) -> dict:
    engines, parents, _ = dag.compact()
    data = graph_input(engines, [sorted(p) for p in parents], True, tuple(relax), "endpoint lane DAG")
    graph = Graph(data)
    total = sum(LANES.get(e, 0) for e in engines)
    out = {
        "work_lanes": total,
        "loads": engines.count("load"),
        "flows": engines.count("flow"),
        "stores": engines.count("store"),
    }
    idle = 0
    for side in sides:
        win = Window(graph, "arith", side, width)
        upper = window_upper(win, SCALE, prices(win))
        out[f"{side}_upper"] = upper
        out[f"{side}_idle"] = WIDTH * width - upper
        idle += WIDTH * width - upper
        if exact:
            value, optimal = exact_window(win, timeout)
            out[f"{side}_exact"] = value
            out[f"{side}_exact_optimal"] = optimal
    out["floor"] = math.ceil((total + idle) / WIDTH)
    return out


# ---------------------------------------------------------------------------- characterise


def characterise(dag: LaneDag, depth: int = 6) -> dict:
    engines, parents, live = dag.compact()
    asap, height = levels(engines, parents)
    head, tail = [], []
    for t in range(depth):
        for prof, key in ((head, asap), (tail, height)):
            sel = [i for i in range(len(engines)) if key[i] == t]
            c = Counter(engines[i] for i in sel)
            prof.append(
                {
                    "level": t,
                    "arith_lanes": sum(LANES.get(engines[i], 0) for i in sel),
                    "load": c.get("load", 0),
                    "flow": c.get("flow", 0),
                    "store": c.get("store", 0),
                }
            )
    ops = dag.ops
    # Chains: first value/tree vector loads (by tape cycle), last final vector stores.
    node_of = {n: i for i, n in enumerate(live)}

    def chain(node: int, up: bool) -> list[str]:
        out = []
        cur = node_of[node]
        rel = parents if up else [set() for _ in engines]
        if not up:
            for i, ps in enumerate(parents):
                for p in ps:
                    rel[p].add(i)
        key = asap if up else height
        while True:
            op = ops[dag.owner[live[cur]]] if dag.owner[live[cur]] >= 0 else None
            out.append(f"c{op.cycle} {op.engine} {op.slot}" if op else "added")
            if not rel[cur]:
                return out[::-1] if up else out
            cur = max(rel[cur], key=lambda p: key[p])

    vloads = [o for o in ops if o.slot[0] == "vload"][:2]
    vstores = [o for o in ops if o.slot[0] == "vstore"][-2:]
    return {
        "head_profile": head,
        "tail_profile": tail,
        "first_vload_chains": [
            {
                "op": o.slot,
                "cycle": o.cycle,
                "asap": asap[node_of[dag.op_nodes[o.index][0]]],
                "chain": chain(dag.op_nodes[o.index][0], True),
            }
            for o in vloads
        ],
        "last_vstore_chains": [
            {
                "op": o.slot,
                "cycle": o.cycle,
                "chain": chain(
                    max(
                        dag.parents[dag.op_nodes[o.index][0]], key=lambda p: height[node_of[p]] if p in node_of else -1
                    ),
                    False,
                )
                if dag.parents[dag.op_nodes[o.index][0]]
                else [],
            }
            for o in vstores
        ],
    }


# ---------------------------------------------------------------------------- candidates


def literal(dag: LaneDag, op: Op, word: int) -> int | None:
    """The value of `word` read by `op` if a const / add_imm-from-zero wrote it, else None."""
    w = dag.writer_of_read.get((op.index, word))
    if w is None:
        return 0  # initial scratch
    src = dag.ops[w]
    if src.slot[0] == "const":
        return src.slot[2]
    if src.slot[0] == "add_imm" and dag.writer_of_read.get((w, src.slot[2])) is None:
        return src.slot[3]
    return None


def header_vload(dag: LaneDag) -> None:
    """Coalesce scalar header-field loads into one vload of words 0..7 from scratch zero.

    Precondition (checked): each removed op is a scalar `load` whose address word holds a
    literal header position (0..6). Words 4, 5, 6 are the forest, index and value pointers on
    both the frozen seven-word and local eight-word layouts; words 0..7 are in bounds on both.
    """
    loads = [
        o
        for o in dag.ops
        if o.slot[0] == "load" and (v := literal(dag, o, o.slot[2])) is not None and 0 <= v < HEADER_WORDS
    ]
    if not loads:
        dag.notes.append("header-vload: no literal header loads")
        return
    vec = dag.add("load", set())
    for o in loads:
        dag.bypass(dag.op_nodes[o.index][0], {vec})
    dag.notes.append(
        f"header-vload: {len(loads)} scalar header loads -> 1 vload "
        f"(fields {sorted(literal(dag, o, o.slot[2]) for o in loads)})"
    )


def address_copies(dag: LaneDag) -> None:
    """Bypass `+ d, s, z` (z never written: reads 0) when every reader of d reads it as a
    memory address only (load/vload address, store/vstore address)."""
    readers = defaultdict(list)
    for (r, word), w in dag.writer_of_read.items():
        readers[w, word].append(r)
    n = 0
    for o in dag.ops:
        if o.engine != "alu" or o.slot[0] not in ("+", "|", "^"):
            continue
        _, dest, a, b = o.slot
        zero = [x for x in (a, b) if dag.writer_of_read.get((o.index, x)) is None and literal(dag, o, x) == 0]
        if not zero:
            continue
        src = b if zero[0] == a else a
        rs = readers[o.index, dest]
        ok = rs and all(
            dag.ops[r].slot[0] in ("load", "vload")
            and dag.ops[r].slot[2] == dest
            or dag.ops[r].slot[0] in ("store", "vstore")
            and dag.ops[r].slot[1] == dest
            and dag.ops[r].slot[2] != dest
            for r in rs
        )
        if not ok:
            continue
        node = dag.op_nodes[o.index][0]
        dag.bypass(node, set(dag.parents[node]))
        n += 1
    dag.notes.append(f"address-copies: {n} address copies bypassed")


def _derivations(targets: set[int], limit: int = 1024, max_level: int = 8, zero: bool = True) -> dict[int, tuple]:
    """Shallowest derivation of each small target from 1 = (0 == 0) and 0, over + - << *.

    Returns value -> (level, op, a, b); level 0 is the seed 1.
    """
    best: dict[int, tuple] = {1: (0, "==", 0, 0)}
    frontier = {1}
    known = {0, 1} if zero else {1}
    level = 0
    while not targets <= set(best) | {0} and level < max_level:
        level += 1
        new = {}
        pool = sorted(known)
        fresh = frontier | ({0} if level == 1 and zero else set())
        for a in pool:
            for b in pool:
                if a not in fresh and b not in fresh:
                    continue
                for name, v in (("+", a + b), ("-", a - b), ("*", a * b), ("<<", a << b if 0 <= b < 16 else None)):
                    if v is None or abs(v) > limit or v in known or v in new:
                        continue
                    new[v] = (level, name, a, b)
        best.update(new)
        known.update(new)
        frontier = set(new)
    return best


def flow_constants(dag: LaneDag, keep=lambda v: True) -> None:
    """Issue every `const` load as a flow `add_imm` from scratch zero (same value, same
    single atom, no added work): trades LOAD slots for FLOW slots."""
    n = 0
    for o in dag.ops:
        if o.slot[0] == "const" and keep(o.slot[2]) and dag.engine[dag.op_nodes[o.index][0]] == "load":
            dag.engine[dag.op_nodes[o.index][0]] = "flow"
            n += 1
    dag.notes.append(f"flow-constants: {n} const loads -> add_imm")


def offset_chains(dag: LaneDag) -> None:
    """Address adds `+ d, B, K` (B a pointer word not written by a literal, K a literal
    multiple of 8) are rebased on an earlier address of the same base: d = d' + p with
    d' = B + (K - p) and p the largest power of two such that K - p is another offset of
    B (or 0). Same ALU work; the offset literals other than the powers of two lose their
    readers and are removed by DCE (the 880 builds its value pointers this way)."""
    sites = defaultdict(dict)  # base writer op -> offset -> add op
    for o in dag.ops:
        if o.engine != "alu" or o.slot[0] != "+":
            continue
        _, dest, a, b = o.slot
        for base, off in ((a, b), (b, a)):
            k = literal(dag, o, off)
            w = dag.writer_of_read.get((o.index, base))
            if k and k > 0 and k % 8 == 0 and w is not None and literal(dag, o, base) is None:
                sites[w, base].setdefault(k, o)
                break
    pow_node: dict[int, int] = {}
    for o in dag.ops:  # existing literal producers of powers of two
        if o.slot[0] in ("const", "add_imm") and (
            o.slot[0] == "const" or dag.writer_of_read.get((o.index, o.slot[2])) is None
        ):
            v = o.slot[2] if o.slot[0] == "const" else o.slot[3]
            if v > 0 and v & (v - 1) == 0:
                pow_node.setdefault(v, dag.op_nodes[o.index][0])
    rebased, added = 0, 0
    for (_, base), offs in sites.items():
        for k, o in sorted(offs.items()):
            p = 1 << (k.bit_length() - 1)
            while p >= 8 and (k - p) not in offs and k - p != 0:
                p >>= 1
            if p < 8 or p == k and k in pow_node and False:
                continue
            if k - p == 0:
                continue  # base + power of two: already one add of a kept literal
            if p not in pow_node:
                pow_node[p] = dag.add("load", set())
                added += 1
            node = dag.op_nodes[o.index][0]
            prev = dag.op_nodes[offs[k - p].index][0]
            dag.parents[node] = {prev, pow_node[p]}
            rebased += 1
    dag.notes.append(
        f"offset-chains: {rebased} address adds rebased on an earlier address, {added} power-of-two literals added"
    )


def _cheap_derivations(targets: set[int], madd: bool, limit: int = 1024, zero: bool = True) -> dict[int, tuple]:
    """Derive the targets with as few intermediates as possible: each round, every target
    reachable by one op (+ - * <<, and a*b+c when `madd`) from what is already built (0 and
    the seed 1 included) is built at its lowest level; when no target is reachable, the
    shallowest intermediate from `_derivations` is added (scalar mode only). `zero`: a free
    zero operand exists (the scalar zero word; there is no free zero vector). Returns
    value -> (level, op, *args)."""
    built: dict[int, tuple] = {1: (0, "==", 0, 0)}
    if zero:
        built[0] = (-1, "zero")
    todo = set(targets) - set(built)
    shallow = _derivations(todo, limit, zero=zero)
    while todo:
        found = {}
        avail = sorted(built)
        for v in todo:
            best = None
            for a in avail:
                for b in avail:
                    for name, r in (("+", a + b), ("-", a - b), ("*", a * b), ("<<", a << b if 0 <= b < 32 else None)):
                        if r == v:
                            lv = 1 + max(built[a][0], built[b][0])
                            if best is None or lv < best[0]:
                                best = (lv, name, a, b)
            if best is None and madd:  # one multiply_add, only when no binary op reaches v
                best = min(
                    (
                        (1 + max(built[a][0], built[b][0], built[c][0]), "multiply_add", a, b, c)
                        for a in avail
                        for b in avail
                        for c in avail
                        if a * b + c == v
                    ),
                    default=None,
                )
            if best is not None:
                found[v] = best
        if not found:
            # Add the shallowest missing intermediate on the way to some target.
            v = min(todo, key=lambda t: shallow.get(t, (99,))[0])
            if v not in shallow:
                break
            chain = [v]
            while chain:
                x = chain[-1]
                _, name, a, b = shallow[x]
                missing = [y for y in (a, b) if y not in built]
                if missing:
                    chain.append(missing[0])
                    continue
                built[x] = (1 + max(built[a][0], built[b][0]), name, a, b)
                todo.discard(x)
                chain.pop()
            continue
        built.update(found)
        todo -= set(found)
    built.pop(0, None)
    return built


def vector_constants(dag: LaneDag, limit: int = 1024, lane_alias: bool = False) -> None:
    """Build small broadcast constants on the vector ALU from a first-ready ones vector
    `== v, z, z` (z: eight words still zero in cycle 0), instead of `vbroadcast` of a loaded
    or immediate scalar. Each derived vector is one VALU op (8 lanes, as the broadcast it
    replaces); intermediates that are not themselves broadcast add 8 lanes each. The scalar
    literal stays if it has other readers (DCE removes it otherwise)."""
    targets = defaultdict(list)
    for o in dag.ops:
        if o.slot[0] == "vbroadcast":
            v = literal(dag, o, o.slot[2])
            if v is not None and abs(v) <= limit:
                targets[v].append(o)
    deriv = _cheap_derivations(set(targets), True, limit, zero=False)
    lanes_for: dict[int, list[int]] = {}

    def vec(v: int) -> list[int] | None:
        if v == 0:
            return None
        if v not in lanes_for:
            _, name, *args = deriv[v]
            srcs = [] if name == "==" else [x for x in map(vec, args) if x is not None]
            lanes_for[v] = [dag.add("alu", {s[lane] for s in srcs}) for lane in range(VLEN)]
        return lanes_for[v]

    replaced = 0
    for v, bcs in targets.items():
        if v not in deriv:
            continue
        for o in bcs:
            for lane, node in enumerate(dag.op_nodes[o.index]):
                dag.bypass(node, {vec(v)[lane]})
            replaced += 1
    aliased = 0
    if lane_alias:
        # A scalar literal equal to a built vector constant is lane 0 of that vector:
        # scalar readers (ALU, address operands, scalar flow) read it there, no op needed.
        readers = defaultdict(list)
        for (r, w), p in dag.writer_of_read.items():
            readers[p].append(r)
        for o in dag.ops:
            if not (
                o.slot[0] == "const" or o.slot[0] == "add_imm" and dag.writer_of_read.get((o.index, o.slot[2])) is None
            ):
                continue
            v = o.slot[2] if o.slot[0] == "const" else o.slot[3]
            node = dag.op_nodes[o.index][0]
            rs = [dag.ops[r] for r in readers[o.index]]
            scalar = all(
                r.engine in ("alu", "load", "store") or r.slot[0] in ("add_imm", "select")
                for r in rs
                if r.slot[0] != "vbroadcast"
            )
            if v in lanes_for and dag.engine[node] is not None and scalar:
                dag.bypass(node, {lanes_for[v][0]})
                aliased += 1
    extra = len(lanes_for) - len([v for v in targets if v in deriv])
    dag.notes.append(
        f"vector-constants: {replaced} broadcasts of {sorted(v for v in targets if v in deriv)} "
        f"-> {len(lanes_for)} VALU ops from a first-ready ones vector ({extra} intermediates)"
        + (f", {aliased} scalar literals read from lane 0" if lane_alias else "")
    )


# NW-B (docs/research/broadcast-constant-setup, section 3a, PR #251): literals from the header
# words 0..3 (16, 2047, 256, 10 on the benchmark shape) at ALU depth <= 2; 16 is lane 0 itself.
# Valid only under the fixed-shape contract the unrolled kernel already assumes.
HEADER_DERIVED = {16: 0, 8: 2, 16896: 2, 4097: 2, 19: 2, 33: 2, 9: 2}


def header_constants(dag: LaneDag, values=HEADER_DERIVED) -> None:
    """Literals derived on the scalar ALU from header-vector lanes (requires header-vload
    first): depth 0 reads the lane, depth d costs d ALU atoms in a chain from the header
    vload. Replaces the `const` / `add_imm` of those values."""
    vec = next(
        (
            n
            for n in range(len(dag.engine) - 1, -1, -1)
            if dag.owner[n] < 0 and dag.engine[n] == "load" and not dag.parents[n]
        ),
        None,
    )
    if vec is None:
        dag.notes.append("header-constants: needs header-vload first")
        return
    node_for, moved = {}, 0
    for o in dag.ops:
        if not (
            o.slot[0] == "const" or o.slot[0] == "add_imm" and dag.writer_of_read.get((o.index, o.slot[2])) is None
        ):
            continue
        v = o.slot[2] if o.slot[0] == "const" else o.slot[3]
        if v not in values:
            continue
        if v not in node_for:
            prev = vec
            for _ in range(values[v]):
                prev = dag.add("alu", {prev})
            node_for[v] = prev
        dag.bypass(dag.op_nodes[o.index][0], {node_for[v]})
        moved += 1
    dag.notes.append(
        f"header-constants: {moved} literals of {sorted(node_for)} from header lanes "
        f"({sum(values[v] for v in node_for)} ALU atoms)"
    )


def alu_constants(dag: LaneDag, limit: int = 1024, keep=lambda v: True) -> None:
    """Derive every small literal (|v| <= limit) on the scalar ALU from a first-ready seed
    1 = (s0 == s0) instead of a `const` load or a flow `add_imm` from zero. Large literals
    (hash constants) keep their load or immediate. Derivation atoms are shared by value."""
    sites = [
        o
        for o in dag.ops
        if (o.slot[0] == "const" or o.slot[0] == "add_imm" and dag.writer_of_read.get((o.index, o.slot[2])) is None)
    ]
    value = {o.index: (o.slot[2] if o.slot[0] == "const" else o.slot[3]) for o in sites}
    small = {o.index: v for o, v in ((o, value[o.index]) for o in sites) if abs(v) <= limit and keep(v)}
    deriv = _cheap_derivations(set(small.values()), False, limit)
    node_for: dict[int, int] = {}

    def node(v: int) -> int | None:
        if v == 0:
            return None
        if v not in node_for:
            _, name, *args = deriv[v]
            ps = set() if name == "==" else {x for x in map(node, args) if x is not None}
            node_for[v] = dag.add("alu", ps)
        return node_for[v]

    moved = Counter()
    for idx, v in small.items():
        if v not in deriv:
            continue
        dag.bypass(dag.op_nodes[idx][0], {node(v)} - {None})
        moved[dag.ops[idx].engine] += 1
    deepest = max((deriv[v][0] for v in small.values() if v in deriv), default=0)
    dag.notes.append(
        f"alu-constants: {sum(moved.values())} literals moved off {dict(moved)} onto "
        f"{len(node_for)} ALU atoms, deepest derivation level {deepest}; "
        f"{len(sites) - len(small)} large literals kept"
    )


def _c5_words(dag: LaneDag) -> set[int]:
    words = set()
    for o in dag.ops:
        if o.slot[0] == "vbroadcast":
            src = dag.writer_of_read.get((o.index, o.slot[2]))
            if src is not None and dag.ops[src].slot[0] in ("const", "add_imm") and dag.ops[src].slot[-1] % 2**32 == C5:
                words.add((o.index))
    return words


def c5_tail(dag: LaneDag, mode: str) -> None:
    """Final hash stage: out = (a ^ (a >> 16)) ^ C5 feeding only stores.

    mode "reassoc": out = (a ^ C5) ^ (a >> 16), same op count, one level shallower.
    mode "drop": remove the C5 XOR (the W3 lever, needs the tail restore to be removable).
    Lane-wise pattern check: X = Y ^ C5 with only store readers; Y = A ^ T read only by X;
    T = A >> k.
    """
    c5_ops = _c5_words(dag)
    ch = dag.children()
    n = 0
    for x in range(len(dag.engine)):
        if dag.engine[x] is None or dag.owner[x] < 0:
            continue
        ox = dag.ops[dag.owner[x]]
        if ox.slot[0] != "^" or not ch[x] or any(dag.engine[c] != "store" for c in ch[x]):
            continue
        ps = dag.parents[x]
        c5 = [p for p in ps if dag.owner[p] in c5_ops]
        rest = [p for p in ps if p not in c5]
        if len(c5) != 1 or len(rest) != 1:
            continue
        y = rest[0]
        oy = dag.ops[dag.owner[y]] if dag.owner[y] >= 0 else None
        if oy is None or oy.slot[0] != "^" or ch[y] != {x} or len(dag.parents[y]) != 2:
            continue
        tt = [p for p in dag.parents[y] if dag.owner[p] >= 0 and dag.ops[dag.owner[p]].slot[0] == ">>"]
        if len(tt) != 1:
            continue
        t = tt[0]
        a = next(iter(dag.parents[y] - {t}))
        if a not in dag.parents[t]:
            continue
        if mode == "reassoc":
            dag.parents[y] = {a, c5[0]}
            dag.parents[x] = {y, t}
        else:
            dag.bypass(x, {y})
        n += 1
    dag.notes.append(f"c5-{mode}: {n} final lanes rewritten")


CANDIDATES = {
    "header-vload": header_vload,
    "address-copies": address_copies,
    "alu-constants": alu_constants,
    "alu-offsets": lambda d: alu_constants(d, keep=lambda v: v > 8 and v % 8 == 0),
    "flow-constants": flow_constants,
    "offset-chains": offset_chains,
    "header-constants": header_constants,
    "vector-constants": vector_constants,
    "vector-constants-alias": lambda d: vector_constants(d, lane_alias=True),
    "vector-constants-64k": lambda d: vector_constants(d, limit=1 << 16),
    "large-to-flow": lambda d: flow_constants(d, keep=lambda v: abs(v) > 1024),
    "c5-reassoc": lambda d: c5_tail(d, "reassoc"),
    "c5-drop": lambda d: c5_tail(d, "drop"),
}
COMBOS = {
    "header+copies": ["header-vload", "address-copies"],
    "header+copies+offsets": ["header-vload", "address-copies", "alu-offsets"],
    "header+copies+c5-reassoc": ["header-vload", "address-copies", "c5-reassoc"],
    "header+copies+chains": ["header-vload", "address-copies", "offset-chains"],
    "header+copies+chains+c5-reassoc": ["header-vload", "address-copies", "offset-chains", "c5-reassoc"],
    "header+copies+vconst": ["header-vload", "address-copies", "vector-constants"],
    "header+copies+vconst+c5-reassoc": ["header-vload", "address-copies", "vector-constants", "c5-reassoc"],
    "hcv+alu-constants": ["header-vload", "address-copies", "vector-constants", "alu-constants"],
    "hcv+large-to-flow": ["header-vload", "address-copies", "vector-constants", "large-to-flow"],
    "hcv+alu-constants+large-to-flow": [
        "header-vload",
        "address-copies",
        "vector-constants",
        "alu-constants",
        "large-to-flow",
    ],
    "header+copies+hdrconst": ["header-vload", "address-copies", "header-constants"],
    "hcv+hdrconst": ["header-vload", "address-copies", "vector-constants", "header-constants"],
    "hcva": ["header-vload", "address-copies", "vector-constants-alias"],
    "hcva+c5-reassoc": ["header-vload", "address-copies", "vector-constants-alias", "c5-reassoc"],
    "hcv64k": ["header-vload", "address-copies", "vector-constants-64k"],
    "hcv64k+c5-reassoc": ["header-vload", "address-copies", "vector-constants-64k", "c5-reassoc"],
    "hcv+offset-chains": ["header-vload", "address-copies", "vector-constants", "offset-chains"],
    "head-all": ["header-vload", "address-copies", "alu-constants"],
    "head-all+c5-reassoc": ["header-vload", "address-copies", "alu-constants", "c5-reassoc"],
}


def greedy_constants(base: LaneDag, names: list[str], width: int = 6, limit: int = 1024) -> tuple[set, list]:
    """Choose, one literal value at a time, which small literals to derive on the scalar ALU
    (from the first-ready seed 1) on top of the rewrites `names`: accept a value when
    head idle + work strictly drops. Values are tried in order of first issue in the tape.
    Returns the accepted set and the trace [(value, head idle, work, accepted)]."""
    vals = []
    for o in sorted(base.ops, key=lambda o: o.cycle):
        if o.slot[0] == "const" or o.slot[0] == "add_imm" and base.writer_of_read.get((o.index, o.slot[2])) is None:
            v = o.slot[2] if o.slot[0] == "const" else o.slot[3]
            if abs(v) <= limit and v not in vals:
                vals.append(v)

    def score(chosen):
        dag = base.copy()
        for name in names:
            CANDIDATES[name](dag)
        if chosen:
            alu_constants(dag, limit, keep=lambda v: v in chosen)
        dag.dce()
        r = price(dag, width, sides=("head",))
        return r["head_idle"] + r["work_lanes"], r

    chosen: set = set()
    best, r = score(chosen)
    trace = [(None, r["head_idle"], r["work_lanes"], True)]
    for v in vals:
        s, r = score(chosen | {v})
        ok = s < best
        trace.append((v, r["head_idle"], r["work_lanes"], ok))
        if ok:
            chosen.add(v)
            best = s
    return chosen, trace


def apply(base: LaneDag, names: list[str]) -> LaneDag:
    dag = base.copy()
    for name in names:
        CANDIDATES[name](dag)
    removed = dag.dce()
    if removed:
        dag.notes.append(f"dce: {removed} atoms with no reader removed")
    return dag


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("kernel")
    ap.add_argument("--width", type=int, default=6)
    ap.add_argument("--candidates", default="all", help="comma list of candidate or combo names, 'all' or 'none'")
    ap.add_argument("--exact", action="store_true", help="also solve each window integrally (CP-SAT)")
    ap.add_argument("--timeout", type=float, default=10.0)
    ap.add_argument("--characterise", action="store_true")
    ap.add_argument(
        "--relax",
        nargs="+",
        choices=["load", "store", "flow"],
        default=(),
        help="drop these slot limits (mechanism ablation, not a schedule)",
    )
    ap.add_argument("--json", help="write the results here")
    args = ap.parse_args()

    base = LaneDag.build(load_ops(args.kernel))
    result = {"kernel": args.kernel, "width": args.width}
    if args.characterise:
        result["characterise"] = characterise(base)
        print(json.dumps(result["characterise"], indent=1))
    names = (
        list(CANDIDATES) + list(COMBOS)
        if args.candidates == "all"
        else []
        if args.candidates == "none"
        else args.candidates.split(",")
    )
    rows = {"base": price(base, args.width, args.exact, args.timeout, args.relax)}
    notes = {}
    for name in names:
        dag = apply(base, COMBOS.get(name, [name]))
        rows[name] = price(dag, args.width, args.exact, args.timeout, args.relax)
        notes[name] = dag.notes
    result["rows"], result["notes"] = rows, notes
    b = rows["base"]
    print(
        f"{'variant':24} {'work':>6} {'load':>5} {'flow':>4} {'head idle':>9} {'tail idle':>9} "
        f"{'floor':>5} {'d idle':>6} {'d net':>6} {'d floor':>7}" + ("  exact head/tail" if args.exact else "")
    )
    for name, r in rows.items():
        di = r["head_idle"] + r["tail_idle"] - b["head_idle"] - b["tail_idle"]
        dn = di + r["work_lanes"] - b["work_lanes"]
        line = (
            f"{name:24} {r['work_lanes']:6} {r['loads']:5} {r['flows']:4} {r['head_idle']:9} "
            f"{r['tail_idle']:9} {r['floor']:5} {di:6} {dn:6} {r['floor'] - b['floor']:7}"
        )
        if args.exact:
            line += (
                f"  {WIDTH * args.width - r['head_exact']}{'' if r['head_exact_optimal'] else '?'}"
                f"/{WIDTH * args.width - r['tail_exact']}{'' if r['tail_exact_optimal'] else '?'}"
            )
        print(line)
        for note in notes.get(name, []):
            print(f"    {note}")
    if args.json:
        with open(args.json, "w") as f:
            json.dump(result, f, indent=1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
