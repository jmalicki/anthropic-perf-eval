"""Load a witnessed straight-line machine schedule and verify block transfer."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from scripts.inspect_schedule import SHIFT_LANE_FACTOR
from scripts.kernel_lift import CAP
from verification.kernel_dataflow import Terms, _execute

ARITH = {"^", ">>", "&", "-", "+", "*", "|", "<<", "<", "==", "%", "//"}


def key(cycle, engine, slot):
    return (cycle, engine, tuple(slot))


def split_slot(slot, lane):
    return [slot[0], *(int(x) + lane for x in slot[1:])]


def load(kernel_path, scheduler_path, *, boundary_pauses=False):
    kernel = json.loads(kernel_path.read_bytes())
    if boundary_pauses:
        pause = {"flow": [["pause"]]}
        code = kernel["instrs"]
        if len(code) < 3 or code[0] != pause or code[-1] != pause:
            raise ValueError("expected exactly a pause-only bundle at each boundary")
        kernel = kernel | {"instrs": code[1:-1]}
    schedule = json.loads(scheduler_path.read_bytes())
    machine = [key(t, e, slot) for t, bundle in enumerate(kernel["instrs"])
               for e, slots in bundle.items() for slot in slots]
    source = {key(o["cycle"], o["engine"], [o["opcode"], *map(int, o["slot"][1:])]): o
              for o in schedule["ops"]}
    if len(source) != len(machine) or len(source) != len(schedule["ops"]) or set(machine) != set(source):
        raise ValueError("physical slots do not match the scheduler calendar one-to-one")
    if any(e not in CAP or (e == "flow" and s[0] not in ("vselect", "add_imm", "select")) for _, e, s in machine):
        raise ValueError("physical region requires a straight-line issue calendar")
    # Lowered scheduler metadata sometimes reports only vector base words (e.g.
    # vselect). Decode every machine slot; retain scheduler rows for provenance only.
    terms = Terms()
    zero = terms.const(0)
    for k in machine:
        _, e, slot = k
        if e == "store":
            name, addr, value = slot
            if name not in ("vstore", "store"):
                raise ValueError(f"unsupported store {name}")
            reads = {addr, *(value + i for i in range(8 if name == "vstore" else 1))}
            writes = []
        else:
            writes, _, operands = _execute(terms, lambda _:zero, e, slot)
            reads = {w for lane in operands for w in lane}
        source[k] = {**source[k], "reads":sorted(reads), "writes":list(writes)}
    vregs = {int(re.search(r"id: (\d+)", k)[1]): v for k, v in schedule["vreg_to_addr"].items()}
    ssa = {o["id"]: o for o in schedule["ssa_ops"]}
    splits = {}
    for sid, cycles in schedule["shifted_alu_cycles"].items():
        o = ssa[int(sid)]
        if (o["engine"] != "valu" or o["opcode"] not in ARITH or len(cycles) != 8
                or o["cycle"] != max(cycles) or len(o["srcs"]) != 2
                or any(src.get("VReg", {}).get("width") != "vector" for src in o["srcs"])):
            raise ValueError(f"unrecognized split vector {sid}")
        vector = [o["opcode"], vregs[int(o["dest"][1:].split("_")[0])],
                  *(vregs[x["VReg"]["id"]] for x in o["srcs"])]
        keys = [key(t, "alu", split_slot(vector, lane)) for lane, t in enumerate(cycles)]
        if any(k not in source or k in splits or source[k]["id"] != int(sid) * SHIFT_LANE_FACTOR + lane
               for lane, k in enumerate(keys)):
            raise ValueError(f"split vector {sid} has unmatched or ambiguous physical lanes")
        for k in keys:
            splits[k] = (int(sid), vector, min(cycles))
    return kernel, machine, source, splits


class Syntax:
    """Intern exact terms, without arithmetic simplifications or select/fma rewrites."""
    def __init__(self):
        self.nodes = {}

    def node(self, *args):
        if args not in self.nodes:
            self.nodes[args] = len(self.nodes)
        return self.nodes[args]

    def const(self, n):
        return self.node("const", n % 2**32)

    def binop(self, op, x, y):
        return self.node("bin", op, x, y)

    def fma(self, x, y, z):
        return self.node("fma", x, y, z)

    def select(self, c, x, y):
        return self.node("select", c, x, y)


def transfer(block, syntax):
    # Unmentioned scratch words pass through unchanged. Log stores in source order.
    # Reads use the memory version at cycle entry, before same-bundle stores commit.
    scratch = {}
    memory = syntax.node("memory_in")
    for bundle in block:
        if any(len(slots) > CAP[e] for e,slots in bundle.items()):
            return None
        stores, writes = [], {}
        def read(word):
            return scratch.get(word, syntax.node("scratch_in",word))
        for engine, slots in bundle.items():
            for slot in slots:
                if engine == "store":
                    op, pointer, value = slot
                    assert op in ("store", "vstore")
                    stores.append((read(pointer), tuple(read(value+i) for i in range(8 if op=="vstore" else 1))))
                    continue
                effect = _execute(syntax, read, engine, slot, lambda addr:syntax.node("read",memory,addr))
                dests, results, _ = effect
                for d, v in zip(dests,results):
                    if d in writes:
                        raise ValueError(f"conflicting bundle writes to scratch word {d}")
                    writes[d] = v
        for addr, values in stores:
            memory = syntax.node("store",memory,addr,values)
        scratch.update(writes)
    return scratch, memory


def same(original, altered):
    terms = Syntax()
    return transfer(original,terms) == transfer(altered,terms)
