"""Sound finite-set reachability for a synchronized scalar-PC SIMD program.

Data memory starts unconstrained outside a caller-supplied known header. Scratch
starts zero. Memory and scratch join word by word across alternative PCs.
Successful single-core frozen-machine execution is the time metric.
"""

import argparse
import hashlib
import itertools
import json
import operator
from collections import Counter
from functools import lru_cache
from pathlib import Path

from upstream.tests.frozen_problem import SCRATCH_SIZE, SLOT_LIMITS, VLEN

MASK = 2**32 - 1
LIMIT = 128
TOP = None
ZERO = frozenset({0})
BINARY = {
    "+": operator.add,
    "-": operator.sub,
    "*": operator.mul,
    "^": operator.xor,
    "&": operator.and_,
    "|": operator.or_,
    "==": operator.eq,
    "<": operator.lt,
    "//": operator.floordiv,
    "%": operator.mod,
    "cdiv": lambda a, b: (a + b - 1) // b,
    "<<": lambda a, b: a << b if b < 32 else 0,
    ">>": lambda a, b: a >> b if b < 32 else 0,
}
OPS = {**BINARY, "multiply_add": lambda a, b, c: a * b + c}


class Unknown(Exception):
    """The current abstract domain cannot justify a certificate."""


@lru_cache(maxsize=32768)
def validate_slot(engine, slot):
    if not slot:
        raise Unknown("empty instruction")
    op, *args = slot
    if not all(type(a) is int for a in args):
        raise Unknown("non-integer instruction operand")
    if engine in ("alu", "valu") and op in BINARY:
        widths = [VLEN if engine == "valu" else 1] * 3
    elif engine == "valu" and op == "multiply_add":
        widths = [VLEN] * 4
    elif engine == "valu" and op == "vbroadcast":
        widths = [VLEN, 1]
    elif engine == "load" and op == "load_offset" and len(args) == 3:
        dest, address, offset = args
        args, widths = [dest + offset, address + offset], [1, 1]
    else:
        widths = {
            ("load", "const"): [1, 0],
            ("load", "load"): [1, 1],
            ("load", "vload"): [VLEN, 1],
            ("flow", "add_imm"): [1, 1, 0],
            ("flow", "select"): [1] * 4,
            ("flow", "vselect"): [VLEN] * 4,
            ("flow", "jump"): [0],
            ("flow", "jump_indirect"): [1],
            ("flow", "cond_jump"): [1, 0],
            ("flow", "cond_jump_rel"): [1, 0],
            ("flow", "halt"): [],
            ("store", "store"): [1, 1],
            ("store", "vstore"): [1, VLEN],
        }.get((engine, op))
    if widths is None or len(args) != len(widths):
        raise Unknown(f"unsupported instruction {engine}/{op}")
    if any(w and not 0 <= a <= SCRATCH_SIZE - w for a, w in zip(args, widths)):
        raise Unknown(f"invalid scratch operand {engine}/{op}")


def singleton(val):
    return frozenset({val & MASK})


def join(a, b):
    if a is TOP or b is TOP:
        return TOP
    result = a | b
    return result if len(result) <= LIMIT else TOP


@lru_cache(maxsize=16384)
def arithmetic(op, args):
    if op not in OPS:
        raise Unknown(f"unsupported arithmetic {op}")
    if op in ("==", "<") and TOP in args:
        return frozenset((0, 1))
    if TOP in args:
        if op in ("*", "&") and ZERO in args:
            return ZERO
        return TOP
    if op in ("//", "%", "cdiv") and 0 in args[1]:
        return TOP
    if any(len(a) > 16 for a in args) and sum(len(a) > 1 for a in args) > 1:
        return TOP
    values = set()
    for operands in itertools.product(*args):
        values.add(OPS[op](*operands) & MASK)
        if len(values) > LIMIT:
            return TOP
    return frozenset(values)


def choose(cond, a, b):
    if cond == ZERO:
        return b
    if cond is not TOP and 0 not in cond:
        return a
    return join(a, b)


def read_mem(memory, addresses, offset):
    if addresses is TOP:
        return TOP
    result = frozenset()
    for a in addresses:
        result = join(result, memory.get(a + offset))
    return result


def memory_after(bundle, state, memory):
    out = memory.copy()
    for op, pointer, source in bundle.get("store", []):
        addresses = state[pointer]
        if addresses is TOP:
            out.clear()
        else:
            for addr in addresses:
                for lane in range(VLEN if op == "vstore" else 1):
                    key = addr + lane
                    val = state[source + lane]
                    if len(addresses) > 1:
                        val = join(out.get(key), val)
                    if val is TOP:
                        out.pop(key, None)
                    else:
                        out[key] = val
    return out


def transfer(engine, s, state, memory):
    op, *a = s
    if engine in ("alu", "valu"):
        lanes = VLEN if engine == "valu" else 1
        if op == "vbroadcast":
            return {a[0] + i: state[a[1]] for i in range(lanes)}
        return {
            a[0] + i: arithmetic(op, tuple(state[src + i] for src in a[1:]))
            for i in range(lanes)
        }
    if engine == "load":
        if op == "const":
            return {a[0]: singleton(a[1])}
        if op == "vload":
            return {a[0] + i: read_mem(memory, state[a[1]], i) for i in range(VLEN)}
        if op in ("load", "load_offset"):
            offset = a[2] if op == "load_offset" else 0
            return {a[0] + offset: read_mem(memory, state[a[1] + offset], 0)}
    if engine == "flow":
        if op == "add_imm":
            return {a[0]: arithmetic("+", (state[a[1]], singleton(a[2])))}
        if op in ("select", "vselect"):
            return {
                a[0] + i: choose(state[a[1] + i], state[a[2] + i], state[a[3] + i])
                for i in range(VLEN if op == "vselect" else 1)
            }
        if op in ("jump", "jump_indirect", "halt", "cond_jump", "cond_jump_rel"):
            return {}
    if engine == "store" and op in ("store", "vstore"):
        return {}
    raise Unknown(f"unsupported instruction {engine}/{op}")


def next_pcs(pc, bundle, state):
    flow = bundle.get("flow", [])
    if len(flow) > 1:
        raise Unknown("more than one FLOW instruction")
    if flow:
        op, *a = flow[0]
        if op == "jump_indirect":
            if state[a[0]] is TOP:
                raise Unknown(f"unbounded target pc={pc} scratch={a[0]}")
            return set(state[a[0]])
        if op == "jump":
            return {a[0]}
        if op == "halt":
            return {None}
        if op in ("cond_jump", "cond_jump_rel"):
            cond = state[a[0]]
            target = a[1] if op == "cond_jump" else pc + 1 + a[1]
            result = set()
            if cond is TOP or cond != ZERO:
                result.add(target)
            if cond is TOP or 0 in cond:
                result.add(pc + 1)
            return result
    return {pc + 1}


def analyse(code, max_steps=1000, header=()):
    if type(max_steps) is not int or max_steps < 0:
        raise ValueError("max_steps must be a nonnegative integer")
    if any(type(value) is not int or not 0 <= value <= MASK for value in header):
        raise ValueError("header words must be unsigned 32-bit integers")
    state = [ZERO] * SCRATCH_SIZE
    pcs, jumps = {0}, []
    memory = {i: singleton(v) for i, v in enumerate(header)}
    maximum = minimum = 0
    exit_minimum = exit_maximum = None
    widths = Counter()
    try:
        for step in range(max_steps + 1):
            running = {pc for pc in pcs if pc is not None and pc < len(code)}
            if running != pcs:
                exit_minimum = (
                    minimum if exit_minimum is None else min(exit_minimum, minimum)
                )
                exit_maximum = (
                    maximum if exit_maximum is None else max(exit_maximum, maximum)
                )
            if not running:
                return {
                    "status": "PROVED",
                    "lower_cycles": exit_minimum,
                    "upper_cycles": exit_maximum,
                    "steps": step,
                    "widths": {str(w): n for w, n in sorted(widths.items())},
                    "indirect": jumps,
                }
            if min(running) < 0:
                raise Unknown("negative program counter")
            if step == max_steps:
                raise Unknown("step budget exhausted")
            pcs = running
            successors, pending = set(), {}
            writes = Counter()
            cached_slots = {}
            charges = []
            indirect = {}
            indirect_targets = set()
            next_memory = None
            for pc in sorted(pcs):
                b = code[pc]
                for engine, slots in b.items():
                    if engine not in SLOT_LIMITS or len(slots) > SLOT_LIMITS[engine]:
                        raise Unknown(f"invalid issue capacity at PC {pc}")
                    if engine != "debug":
                        for slot in slots:
                            validate_slot(engine, tuple(slot))
                branch_memory = memory_after(b, state, memory)
                if next_memory is None:
                    next_memory = branch_memory
                else:
                    next_memory = {
                        a: value
                        for a in next_memory.keys() & branch_memory.keys()
                        if (value := join(next_memory[a], branch_memory[a])) is not TOP
                    }
                target = next_pcs(pc, b, state)
                successors.update(target)
                if b.get("flow") and b["flow"][0][0] == "jump_indirect":
                    reg = b["flow"][0][1]
                    indirect[str(reg)] = len(target)
                    indirect_targets.update(target)
                charges.append(int(any(e != "debug" for e in b)))
                local = {}
                for engine, slots in b.items():
                    if engine == "debug":
                        continue
                    for slot in slots:
                        key = engine, tuple(slot)
                        if key not in cached_slots:
                            cached_slots[key] = transfer(engine, slot, state, memory)
                        local.update(cached_slots[key])
                for word, val in local.items():
                    writes[word] += 1
                    pending[word] = join(pending[word], val) if word in pending else val
            if indirect:
                jumps.append(
                    {
                        "step": step,
                        "pc_count": len(pcs),
                        "registers": indirect,
                        "targets": sorted(indirect_targets),
                    }
                )
            for word, val in pending.items():
                state[word] = (
                    val if writes[word] == len(pcs) else join(state[word], val)
                )
            memory = next_memory
            widths[len(pcs)] += 1
            minimum += min(charges)
            maximum += max(charges)
            pcs = successors
    except Unknown as exc:
        return {
            "status": "UNKNOWN",
            "step": step,
            "reason": str(exc),
            "indirect": jumps,
        }


def frozen_header(kernel):
    height, batch, rounds = (
        kernel[key] for key in ("forest_height", "batch_size", "rounds")
    )
    if (
        not all(type(v) is int and v >= 0 for v in (height, batch, rounds))
        or height >= 31
    ):
        raise ValueError("invalid frozen problem dimensions")
    nodes = (1 << (height + 1)) - 1
    return [rounds, nodes, batch, height, 7, 7 + nodes, 7 + nodes + batch]


def certify(code, *, header=(), max_steps=1000):
    result = analyse(code, max_steps, header)
    encoded = json.dumps(code, separators=(",", ":")).encode()
    return {
        "schema": "finite-jump-domains/v1",
        "instruction_sha256": hashlib.sha256(encoded).hexdigest(),
        "known_memory_prefix": list(header),
        "max_steps": max_steps,
        "assumptions": [
            "one-core",
            "scratch-initially-zero",
            "unsigned-word-memory",
            "in-bounds-memory-accesses",
            "defined-arithmetic",
            "debug-disabled",
        ],
        **result,
    }


def verify(code, certificate, *, header=(), max_steps=1000):
    actual = certify(code, header=header, max_steps=max_steps)
    if actual["status"] != "PROVED" or actual != certificate:
        raise ValueError("incomplete or inconsistent certificate")
    return actual


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("--frozen-header", action="store_true")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--verify", type=Path)
    parser.add_argument("--max-steps", type=int, default=1000)
    args = parser.parse_args()
    kernel = json.loads(args.kernel.read_text())
    code = kernel["instrs"]
    opts = {
        "header": frozen_header(kernel) if args.frozen_header else [],
        "max_steps": args.max_steps,
    }
    if args.verify:
        proof = verify(code, json.loads(args.verify.read_text()), **opts)
    else:
        proof = certify(code, **opts)
    if args.out:
        args.out.write_text(json.dumps(proof, separators=(",", ":")) + "\n")
    for event in proof["indirect"]:
        print(
            event["step"],
            event["registers"],
            len(event["targets"]),
            min(event["targets"]),
            max(event["targets"]),
        )
    print(json.dumps({k: v for k, v in proof.items() if k != "indirect"}))
    return int(proof["status"] != "PROVED")


if __name__ == "__main__":
    raise SystemExit(main())
