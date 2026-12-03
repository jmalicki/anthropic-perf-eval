"""Propose shorter vector recipes on a scheduled SSA tape using two-layout samples."""

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
import json
from pathlib import Path
from random import Random
from typing import cast

import numpy as np

import problem
from upstream.tests import frozen_problem
from verification.kernel_dataflow import Terms, _WrittenMemory, ssa_values


class SampleTerms:
    def __init__(self, memories):
        self.samples = np.asarray(memories, dtype=np.uint32).T.copy()
        self.columns = np.arange(len(memories))
        self.values = []
        self.constants = {}

    def result(self, values):
        self.values.append(values)
        return len(self.values) - 1

    def const(self, value):
        value &= 0xFFFFFFFF
        if value not in self.constants:
            self.constants[value] = self.result(np.full(len(self.columns), value, np.uint32))
        return self.constants[value]

    def binop(self, opcode, a, b):
        op = {
            "+": np.add,
            "-": np.subtract,
            "*": np.multiply,
            "^": np.bitwise_xor,
            "&": np.bitwise_and,
            "|": np.bitwise_or,
            "<<": np.left_shift,
            ">>": np.right_shift,
            "==": np.equal,
            "<": np.less,
            "//": np.floor_divide,
            "%": np.remainder,
        }[opcode]
        return self.result(op(self.values[a], self.values[b]).astype(np.uint32))

    def fma(self, a, b, c):
        return self.binop("+", self.binop("*", a, b), c)

    def select(self, c, a, b):
        return self.result(np.where(self.values[c], self.values[a], self.values[b]))

    def load(self, addr):
        return self.result(self.samples[self.values[addr], self.columns])

    mem = load

    def store(self, addr, value):
        self.samples[self.values[addr], self.columns] = self.values[value]

    def store_lane_address(self, addr, lane):
        return self.binop("+", addr, self.const(lane))


def sample_memories(shape):
    rounds, batch, height = shape
    memories = []

    def inputs(seed):
        random = Random(seed)
        return (
            [random.getrandbits(30) for _ in range((1 << (height + 1)) - 1)],
            [random.getrandbits(30) for _ in range(batch)],
        )

    for seed in (123, 9241):
        tree, values = inputs(seed)
        memories.append(problem.build_mem_image(problem.Tree(height, tree), problem.Input([0] * batch, values, rounds)))
    for seed in (123, 9241):
        tree, values = inputs(seed)
        memories.append(
            frozen_problem.build_mem_image(
                frozen_problem.Tree(height, tree), frozen_problem.Input([0] * batch, values, rounds)
            )
        )
    # Independent numeric simulations share an array; pad only unreachable addresses.
    size = max(map(len, memories))
    return [memory + [0] * (size - len(memory)) for memory in memories]


PURE = {
    "+",
    "-",
    "*",
    "^",
    "&",
    "|",
    ">>",
    "<<",
    "==",
    "<",
    "multiply_add",
    "vselect",
    "select",
    "select_choice",
    "vbroadcast",
    "add_imm",
}


@dataclass(frozen=True)
class Node:
    ident: int
    issue: int
    completion: int
    last_use: int
    value: np.ndarray
    key: bytes
    logical: int


def parse(sched):
    ops = [op for op in sched["ssa_ops"] if op.get("cycle", -1) >= 0]
    sources = {op["id"]: {src["VReg"]["id"] for src in op["srcs"] if "VReg" in src} for op in ops}

    def vid(op):
        return int(op["dest"].split("_")[0][1:])

    definitions = {vid(op): op for op in reversed(ops) if op.get("dest")}
    groups = {int(k): members for k, members in sched["vector_group_lanes"].items()}
    scalars = {lane: group for group, members in groups.items() if group in definitions for lane in members}

    def owners(id_):
        if id_ in definitions:
            return {id_}
        if id_ in scalars:
            return {scalars[id_]}
        return {lane for lane in groups.get(id_, ()) if lane in definitions}

    children = {op["id"]: set().union(*(owners(id_) for id_ in sources[op["id"]])) for op in ops}
    op_dest = {op["id"]: vid(op) for op in ops if op.get("dest")}
    # Choice-mode dependencies may represent implicit delta uses omitted from srcs.
    for op in ops:
        for dep in (*op["dep_ids"], *op.get("fma_only_deps", ()), *op.get("vselect_only_deps", ())):
            if dep in op_dest:
                children[op["id"]].update(owners(op_dest[dep]))
    users = defaultdict(set)
    for oid, srcs in children.items():
        for src in srcs:
            users[src].add(oid)
    return ops, definitions, children, users


def run(sched, selected, include_select, shape):
    terms = SampleTerms(sample_memories(shape))
    # ssa_values uses the numeric term and load/store interfaces shared by these adapters.
    vals = ssa_values(sched, cast(Terms, terms), memory=cast(_WrittenMemory, terms)).values
    ops, defs, children, users = parse(sched)
    ranges = {v["id"]: v for v in sched["vregs"] if v["width"] == "vector" and not v["is_dead"]}
    lanes = {int(k): v for k, v in sched["shifted_alu_cycles"].items()}
    storage = {}
    for v, row in ranges.items():
        op = defs.get(v)
        if not op or v not in vals or len(vals[v]) != 8:
            continue
        if op["opcode"] == "demanded_packet_select":
            continue  # non-demanded lanes are not usable as full-vector operands
        value = np.stack([terms.values[k] for k in vals[v]]).ravel()
        cycle = op["cycle"]
        storage[v] = Node(
            v, cycle, max(lanes.get(op["id"], (cycle,))), row["interval_end"], value, value.tobytes(), op["id"]
        )
    count = Counter()
    cases = []
    for v, target in storage.items():
        op = defs[v]
        info = op.get("source_info") or {}
        if not users[v] or op["opcode"] not in PURE:
            continue
        if selected == "address" and info.get("phase") not in (
            "tree_access",
            "branch",
            "load_data",
            "store_data",
            "init",
            "valu_selection_init",
        ):
            continue
        if not any(defs[i]["opcode"] in PURE and users[i] == {op["id"]} for i in children[op["id"]]):
            continue  # no single-target net deletion possible
        count["targets"] += 1
        pool = [n for n in storage.values() if n.completion < target.issue <= n.last_use]
        count["live operands"] += len(pool)
        aliases = defaultdict(list)
        for n in pool:
            aliases[n.key].append(n)
        if not pool:
            continue

        def dead(keep):
            targets = {op["id"]}
            pending = [op["id"]]
            removed = {v}
            while pending:
                for src in children[pending.pop()] - keep - removed:
                    if defs[src]["opcode"] in PURE and users[src] <= targets:
                        removed.add(src)
                        oid = defs[src]["id"]
                        targets.add(oid)
                        pending.append(oid)
            return removed

        found = {}

        def record(opcode, *nodes):
            ids = tuple(n.ident for n in nodes)
            if opcode in ("+", "*", "^", "&", "|") and ids[0] > ids[1]:
                return
            removed = dead(set(ids))
            if len(removed) - (opcode != "alias") < 1:
                return
            found[opcode, ids] = sorted(removed)

        for a in aliases.get(target.key, ()):
            record("alias", a)
        for a in pool:
            for opcode, need in (
                ("^", target.value ^ a.value),
                ("+", target.value - a.value),
                ("-", a.value - target.value),
            ):
                for b in aliases.get(need.tobytes(), ()):
                    record(opcode, a, b)

        operands = np.stack([n.value for n in pool])
        # First demand two independent input samples and two vector lanes; test the full
        # fingerprint only on surviving pairs to avoid constructing an N² × 32 tensor.
        cols = [0, 1, 4, 5]
        slim = operands[:, cols]
        for opcode, binary in (
            ("*", np.multiply),
            ("&", np.bitwise_and),
            ("|", np.bitwise_or),
            (">>", np.right_shift),
            ("<<", np.left_shift),
        ):
            matching = (binary(slim[:, None, :], slim[None, :, :]) == target.value[cols]).all(axis=-1)
            for i, j in zip(*np.nonzero(matching)):
                if opcode in "*&|" and i > j:
                    continue
                if np.array_equal(binary(operands[i], operands[j]), target.value):
                    record(opcode, pool[i], pool[j])

        # Algebraic lookup for c in a*b+c. Search all products, including broadcast strides;
        # require an already-live c. Avoid materializing a large full-signature product table.
        # First-coordinate reachability is a cheap rejection filter for random values.
        initial = target.value[0] - (slim[:, 0, None] * slim[None, :, 0])
        active_addends = np.unique(slim[:, 0])
        matching = np.triu(np.isin(initial, active_addends))
        for i, j in zip(*np.nonzero(matching)):
            need = target.value - operands[i] * operands[j]
            for c in aliases.get(need.tobytes(), ()):
                record("multiply_add", pool[i], pool[j], c)
        if include_select:
            active = operands != 0
            for i, mask in enumerate(active):
                if mask.all() or not mask.any():
                    continue
                # Each arm can be checked independently on the samples where it is selected.
                yes = np.nonzero((operands[:, mask] == target.value[mask]).all(axis=-1))[0]
                no = np.nonzero((operands[:, ~mask] == target.value[~mask]).all(axis=-1))[0]
                for j in yes:
                    for k in no:
                        if j != k:
                            record("vselect", pool[i], pool[j], pool[k])
        if found:
            count["targets with matches"] += 1
            count["raw recipes"] += len(found)
            cases.append(
                dict(
                    target=v,
                    op=op,
                    pool=len(pool),
                    recipes=[
                        (k[0], k[1], gone)
                        for k, gone in sorted(found.items(), key=lambda item: (-len(item[1]), item[0]))
                    ],
                )
            )
        if count["targets"] % 100 == 0:
            print("progress", dict(count), flush=True)
    return dict(counts=count, cases=cases)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("ssa", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--targets", choices=("address", "all"), default="address")
    p.add_argument("--include-select", action="store_true")
    p.add_argument("--shape", type=int, nargs=3, metavar=("ROUNDS", "BATCH", "HEIGHT"))
    a = p.parse_args()
    sched = json.loads(a.ssa.read_text())
    options = sched.get("run_options", {})
    shape = a.shape or [options.get(name) for name in ("rounds", "batch_size", "forest_height")]
    if any(type(x) is not int or x <= 0 for x in shape):
        p.error("provide --shape ROUNDS BATCH HEIGHT for exports without complete run options")
    result = run(sched, a.targets, a.include_select, shape)
    a.output.write_text(json.dumps(result, indent=2) + "\n")
    print(result["counts"])
