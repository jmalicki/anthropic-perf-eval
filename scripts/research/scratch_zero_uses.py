"""Uses of scratch word 0 and of initially-zero words in a straight-line kernel tape.

For a kernel JSON (``{"instrs": [...]}`` or a bare list of bundles) this reports:

* every read of scratch word 0, by (engine, opcode, operand word position), with the
  cycle range;
* every write to word 0;
* the words never written (they hold 0 for the whole run);
* for each ``add_imm``, which word it reads and whether that word was still unwritten at
  that cycle (scratch starts all zero, so such a word is a zero source);
* the number of ``const`` loads.

Used by docs/research/s0-reservation.md. Read-only; no simulator run.

    python -m scripts.research.scratch_zero_uses kernel.json [kernel2.json ...]
"""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict

VLEN = 8


def _vec(base: int) -> list[int]:
    return list(range(base, base + VLEN))


def reads_writes(engine: str, slot: list) -> tuple[list[int], list[int]]:
    """Scratch words read and written by one slot (memory addresses excluded)."""
    op = slot[0]
    a = [int(x) for x in slot[1:]]
    if engine == "alu":
        return [a[1], a[2]], [a[0]]
    if engine == "valu":
        if op == "vbroadcast":
            return [a[1]], _vec(a[0])
        if op == "multiply_add":
            return _vec(a[1]) + _vec(a[2]) + _vec(a[3]), _vec(a[0])
        return _vec(a[1]) + _vec(a[2]), _vec(a[0])
    if engine == "load":
        if op == "const":
            return [], [a[0]]
        if op == "load":
            return [a[1]], [a[0]]
        if op == "vload":
            return [a[1]], _vec(a[0])
        if op == "load_offset":
            return [a[1] + a[2]], [a[0] + a[2]]
    if engine == "store":
        if op == "store":
            return [a[0], a[1]], []
        if op == "vstore":
            return [a[0]] + _vec(a[1]), []
    if engine == "flow":
        if op == "add_imm":
            return [a[1]], [a[0]]
        if op == "select":
            return a[1:4], [a[0]]
        if op == "vselect":
            return _vec(a[1]) + _vec(a[2]) + _vec(a[3]), _vec(a[0])
        if op in ("cond_jump", "cond_jump_rel", "jump_indirect", "trace_write"):
            return [a[0]], []
        if op == "coreid":
            return [], [a[0]]
    return [], []


def report(path: str, scratch_size: int = 1536) -> dict:
    with open(path) as f:
        data = json.load(f)
    bundles = data["instrs"] if isinstance(data, dict) else data
    first_write: dict[int, int] = {}
    s0_reads: Counter = Counter()
    s0_cycles: dict[tuple, list[int]] = defaultdict(list)
    s0_writes = 0
    for cycle, bundle in enumerate(bundles):
        for engine, slots in bundle.items():
            for slot in slots:
                reads, writes = reads_writes(engine, slot)
                for pos, word in enumerate(reads):
                    if word == 0:
                        s0_reads[(engine, slot[0], pos)] += 1
                        s0_cycles[(engine, slot[0], pos)].append(cycle)
                for word in writes:
                    first_write.setdefault(word, cycle)
                    s0_writes += word == 0
    add_imm_sources: Counter = Counter()
    add_imm_from_unwritten = 0
    for cycle, bundle in enumerate(bundles):
        for slot in bundle.get("flow", []):
            if slot[0] == "add_imm":
                src = int(slot[2])
                add_imm_sources[src] += 1
                add_imm_from_unwritten += first_write.get(src, len(bundles)) >= cycle
    consts = sum(1 for b in bundles for s in b.get("load", []) if s[0] == "const")
    never = [w for w in range(scratch_size) if w not in first_write]
    return {
        "kernel": path,
        "bundles": len(bundles),
        "s0_reads": [
            {
                "engine": e,
                "op": o,
                "word_pos": p,
                "count": n,
                "first_cycle": min(s0_cycles[(e, o, p)]),
                "last_cycle": max(s0_cycles[(e, o, p)]),
            }
            for (e, o, p), n in s0_reads.most_common()
        ],
        "s0_writes": s0_writes,
        "never_written": len(never),
        "never_written_low": [w for w in never if w < 16],
        "add_imm": sum(add_imm_sources.values()),
        "add_imm_sources": dict(add_imm_sources.most_common(6)),
        "add_imm_from_unwritten_word": add_imm_from_unwritten,
        "const_loads": consts,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("kernels", nargs="+")
    args = parser.parse_args()
    for path in args.kernels:
        print(json.dumps(report(path), indent=1))


if __name__ == "__main__":
    main()
