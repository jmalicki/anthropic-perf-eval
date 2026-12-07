"""Bound a straight-line program after lane CSE and scalar/VALU/FLOW recoding."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
from collections import Counter, defaultdict
from itertools import groupby
from pathlib import Path

from scripts.kernel_lift import CAP, VLEN
from scripts.research.scratch_order_cut import decode
from solver.finite_jump_domains import BINARY, MASK

COMMUTATIVE = {"+", "*", "^", "|", "&", "=="}


class LaneTerms:
    def __init__(self):
        self.index = {}
        self.nodes = []
        self.constants = {}

    def term(self, op, args, data=None):
        key = (op, args, data)
        if key not in self.index:
            self.index[key] = len(self.nodes)
            self.nodes.append((op, args))
        return self.index[key]

    def literal(self, value):
        value &= MASK
        node = self.term("constant", (), value)
        self.constants[node] = value
        return node

    def arithmetic(self, op, args):
        a, b = args[:2]
        ca, cb = self.constants.get(a), self.constants.get(b)
        if op == "multiply_add":
            c = args[2]
            if ca == 0 or cb == 0:
                return c
            if ca == 1 or cb == 1:
                return self.arithmetic("+", (b if ca == 1 else a, c))
            if ca == MASK or cb == MASK:
                return self.arithmetic("-", (c, b if ca == MASK else a))
            if ca is not None and cb is not None:
                return self.arithmetic("+", (self.literal(ca * cb), c))
            if self.constants.get(c) == 0:
                return self.arithmetic("*", (a, b))
            return self.term(op, (*sorted((a, b)), c))
        if op not in BINARY:
            raise ValueError(f"unsupported arithmetic operation {op}")
        if ca is not None and cb is not None:
            return self.literal(BINARY[op](ca, cb))
        if op == "-" and cb is not None:
            return self.arithmetic("+", (a, self.literal(-cb)))
        if op in COMMUTATIVE and ca is not None:
            a, b, ca, cb = b, a, cb, ca
        if (op in ("+", "^", "|", "<<", ">>") and cb == 0) or (op == "*" and cb == 1) or (op == "&" and cb == MASK):
            return a
        if (op in ("*", "&") and cb == 0) or (op in ("^", "-") and a == b):
            return self.literal(0)
        if (op == "|" and cb == MASK) or (op == "==" and a == b):
            return self.literal(MASK if op == "|" else 1)
        if op == "+" and cb is not None:
            # Every base-plus-literal that survives can start from its root.
            # Retain intermediate displacements only when they have another user.
            source, operands = self.nodes[a]
            if source == "+":
                prior = next((arg for arg in operands if arg in self.constants), None)
                if prior is not None:
                    root = next(arg for arg in operands if arg != prior)
                    return self.arithmetic("+", (root, self.literal(self.constants[prior] + cb)))
        if op in ("&", "|") and a == b:
            return a
        return self.term(op, tuple(sorted((a, b))) if op in COMMUTATIVE else (a, b))

    def select(self, cond, yes, no):
        if yes == no:
            return yes
        if cond in self.constants:
            return yes if self.constants[cond] else no
        return self.term("select", (cond, yes, no))


def lift(code, *, vector_fmas=None):
    # decode validates each issue, bundle capacity, and write ambiguity before
    # we interpret scratch versions. Every bundle reads the preceding snapshot.
    terms = LaneTerms()
    zero = terms.literal(0)
    scratch = {}
    stores = []
    load_addresses = Counter()
    ops = decode(code, split_binary=False)

    def read(word):
        return scratch.get(word, zero)

    for _, bundle in groupby(ops, key=lambda op: op.cycle):
        writes = {}
        for op in bundle:
            name, dest, *args = op.slot

            if op.engine == "store":
                address = read(dest)
                for lane in range(VLEN if name == "vstore" else 1):
                    stores.append((address, read(args[0] + lane)))
                continue
            if name in ("load", "vload"):
                address = terms.nodes[read(args[0])][0]
                load_addresses[name, address] += 1
            for lane, word in enumerate(op.writes):
                if name == "const":
                    value = terms.literal(args[0])
                elif name in ("load", "vload"):
                    value = terms.term("load", (read(args[0]),), (op.index, lane))
                elif name == "vbroadcast":
                    value = read(args[0])
                elif name in ("vselect", "select"):
                    value = terms.select(*(read(src + lane) for src in args))
                elif name == "add_imm":
                    value = terms.arithmetic("+", (read(args[0]), terms.literal(args[1])))
                elif op.engine in ("valu", "alu"):
                    value = terms.arithmetic(name, tuple(read(src + lane) for src in args))
                else:
                    raise ValueError(f"unsupported issue {op.engine} {name}")
                writes[word] = value
            if vector_fmas is not None and op.engine == "valu" and name == "multiply_add":
                vector_fmas.append(tuple(writes[word] for word in op.writes))
        scratch.update(writes)
    return terms, stores, load_addresses


def floor(code, target):
    terms, stores, load_addresses = lift(code)
    return account(terms, stores, load_addresses, target) | {"cycles": len(code)}


def live_jobs(terms, stores, live_ins):
    # The store issues one tick after its last scratch operand becomes ready.
    tail = [-1] * len(terms.nodes)
    for pair in stores:
        for operand in pair:
            tail[operand] = 1
    for node in reversed(range(len(tail))):
        if tail[node] >= 0 and node not in live_ins:
            for operand in terms.nodes[node][1]:
                tail[operand] = max(tail[operand], tail[node] + 1)

    heads = [-1] * len(tail)

    for node, (name, args) in enumerate(terms.nodes):
        if name == "constant" or node in live_ins or tail[node] < 0:
            continue
        heads[node] = max((heads[arg] + 1 for arg in args), default=0)
        if name == "load":
            continue
        if name == "select":
            kind = "select"
        elif name == "+" and any(arg in terms.constants for arg in args):
            kind = "add_immediate"
        else:
            kind = "arithmetic"
        yield node, heads[node], tail[node], kind


def account(terms, stores, load_addresses, target, *, live_ins=frozenset()):
    jobs = list(live_jobs(terms, stores, live_ins))
    demand = Counter((head, tail, kind) for _, head, tail, kind in jobs)
    operators = Counter(terms.nodes[node][0] for node, _, _, _ in jobs)
    capacities = {"arithmetic": CAP["alu"] + VLEN * CAP["valu"], "flow": CAP["flow"]}
    cuts = strongest_windows(demand, capacities)
    arithmetic = cuts.get("arithmetic")
    window_ops = Counter(
        terms.nodes[node][0]
        for node, head, tail, kind in jobs
        if arithmetic and kind == "arithmetic" and head >= arithmetic["head"] and tail >= arithmetic["tail"]
    )
    return {
        "arithmetic_window_operators": dict(sorted(window_ops.items())),
        "load_address_operators": {
            name: {op: n for (engine, op), n in sorted(load_addresses.items()) if engine == name}
            for name in ("load", "vload")
        },
        "target": target,
        "lane_capacity_per_tick": capacities["arithmetic"],
        "operators": dict(sorted(operators.items())),
        "terms": dict(sum_types(demand)),
        "strongest_windows": cuts,
        "lower_bound": max((row["lower_bound"] for row in cuts.values()), default=0),
        "target_deficit": {
            label: row["work"] - row["capacity_per_tick"] * max(0, target - row["head"] - row["tail"])
            for label, row in cuts.items()
        },
    }


def sum_types(demand):
    counts = Counter()
    for (_, _, kind), n in demand.items():
        counts[kind] += n
    return counts


def strongest_windows(demand, capacities):
    # For all jobs with head >= h and tail >= t, only H-h-t slots
    # are available. Integral packing of distinct select lanes is optimistic.
    # A tight threshold occurs at an observed head or tail. Sweep head down
    # and accumulate tail suffixes using memory linear in the sparse input.
    by_head = defaultdict(list)
    by_tail = defaultdict(Counter)
    tail_values = sorted({t for _, t, _ in demand}, reverse=True)
    for (head, tail, kind), count in demand.items():
        by_head[head].append((tail, kind, count))
    result = {}
    for h in sorted(by_head, reverse=True):
        for tail, kind, count in by_head[h]:
            by_tail[tail][kind] += count
        totals = Counter()
        for t in tail_values:
            totals.update(by_tail[t])
            mandatory = totals["arithmetic"]
            flexible = totals["add_immediate"]
            selects = totals["select"]
            flow = (selects + VLEN - 1) // VLEN
            for label, work, supply in (
                ("arithmetic", mandatory, capacities["arithmetic"]),
                ("flow", flow, capacities["flow"]),
                (
                    "coupled",
                    mandatory + flexible + flow,
                    capacities["arithmetic"] + capacities["flow"],
                ),
            ):
                if not work:
                    continue
                length = h + t + (work + supply - 1) // supply
                # When floors tie, keep the window closest to excluding the next cycle.
                margin = work - (length - 1 - h - t) * supply
                previous = result.get(label)
                if previous is None or (length, margin) > (
                    previous["lower_bound"],
                    previous["shortfall_at_previous_cycle"],
                ):
                    result[label] = {
                        "head": h,
                        "tail": t,
                        "mandatory_arithmetic": mandatory,
                        "flexible_adds": flexible,
                        "select_lanes": selects,
                        "work": work,
                        "capacity_per_tick": supply,
                        "lower_bound": length,
                        "shortfall_at_previous_cycle": margin,
                    }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tapes", nargs="+", type=Path)
    parser.add_argument("--target", type=int, default=860)
    args = parser.parse_args()
    output = {}
    for file in args.tapes:
        raw = file.read_bytes()
        data = json.loads(gzip.decompress(raw) if file.suffix == ".gz" else raw)
        record = floor(data["instrs"] if isinstance(data, dict) else data, args.target)
        output[file.name] = record | {"source_file_sha256": hashlib.sha256(raw).hexdigest()}
    print(json.dumps(output, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
