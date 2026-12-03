"""Replay paired D9/D10 readouts on both physical VM layouts."""

from collections import Counter
import random
from typing import Any, cast
from scripts.research.deep_xor_domains import Emitter, C5
import problem
from upstream.tests import frozen_problem as frozen


def baseline(e, starts, incoming):
    raw = e.allocate(64)
    out = e.allocate()
    for lane in range(0, 8, 2):
        e.program.append({"load": [("vload", raw + 8 * j, starts + j) for j in (lane, lane + 1)]})
    e.program.append({"alu": [("^", out + j, incoming + j, raw + 8 * j + 7) for j in range(8)]})
    return out


def paired(e, starts, bits, incoming, gap=1):
    stride = gap + 1
    raw = [e.allocate(16) for _ in range(stride)]
    out = e.allocate()
    port = []
    # In each scratch stream, the earlier issue writes the higher address.
    # The next overlapping VLOAD leaves that issue's high payloads untouched.
    for q in reversed(range(8)):
        no_dep = not e.program[-1].get("load") or len(e.program[-1]["load"]) == 2
        if no_dep:
            e.program.append({"load": []})
        e.program[-1]["load"].append(("vload", raw[q % stride] + q, starts + q))
    for p in range(stride):
        selected = e.allocate()
        e.emit("flow", "vselect", selected, bits, raw[p] + 7 - gap, raw[p] + 7)
        port.append(selected)
    e.program.append({"alu": [("^", out + j, incoming + j, port[j % stride] + j) for j in range(8)]})
    return out


def banked(e, starts, bits, incoming, bank):
    on, off, keep = bank
    raw = e.allocate(128)
    chosen = e.allocate()
    picked = e.allocate()
    out = e.allocate()
    for i in range(0, 8, 2):
        e.program.append({"load": [("vload", raw + 16 * j, starts + j) for j in (i, i + 1)]})
    e.emit("flow", "vselect", chosen, bits, on, off)
    for j in range(0, 8, 2):
        e.emit("store", "vstore", chosen + j, raw + 16 * j + 6)
    for pairs in (
        [(on + j, raw + 16 * j + 7) for j in range(1, 8, 2)],
        [(chosen + j, raw + 16 * j + 6) for j in range(1, 8, 2)],
    ):
        for i in range(0, len(pairs), 2):
            e.program.append({"store": [("store", ptr, src) for ptr, src in pairs[i : i + 2]]})
    e.emit("load", "vload", picked, on)
    e.emit("valu", "^", out, incoming, picked)
    return out


def program(defer, banks, reuse):
    e = Emitter()
    region, lazy8, c, c_minus = e.allocate(), e.allocate(), e.allocate(), e.allocate()
    bank = []
    if banks:
        on, off, bases = e.allocate(), e.allocate(), e.allocate()
        saved = e.allocate(24)
        for i in range(3):
            e.emit("load", "vload", saved + 8 * i, bases + i)
        bank = [on, off, bases]
    mask = e.constant(C5)
    one = e.constant(1)
    truth8 = e.vector("^", lazy8, mask)
    b8 = e.vector("&", lazy8, one)
    if defer:
        x9 = banked(e, region, b8, truth8, bank) if banks else paired(e, region, b8, truth8)
    else:
        selected9 = e.vector("-", region, b8)
        x9 = baseline(e, selected9, truth8)
    lazy9 = e.lazy_hash(x9)
    truth9 = e.vector("^", lazy9, mask)
    b9 = e.vector("&", lazy9, one)
    bias = e.allocate()
    e.emit("flow", "vselect", bias, b8 if defer and not reuse else b9, c_minus, c)
    address = e.vector("multiply_add", region if defer else selected9, e.constant(2), bias)
    x10 = (
        banked(e, address, b9, truth9, bank)
        if banks
        else paired(e, address, b8 if reuse else b9, truth9, 2 if reuse else 1)
        if defer
        else baseline(e, address, truth9)
    )
    if banks:
        for i in range(3):
            e.emit("store", "vstore", bases + i, saved + 8 * i)
    return e, (region, lazy8, c, c_minus), (x9, x10, address, b8, b9), bank


def replay(defer, banks=False, reuse=False, cases=64):
    em, inputs, outputs, bank = program(defer, banks, reuse)
    if em.top > frozen.SCRATCH_SIZE:
        raise ValueError("fragment exceeds the scratch frame")
    rng = random.Random(97522)
    coverage = Counter()
    layouts: tuple[tuple[int, Any], ...] = ((7, frozen), (8, problem))
    for header, model in layouts:
        for case in range(cases):
            tree = [rng.getrandbits(32) for _ in range(2047)]
            i8 = [255, 510, *rng.sample(range(256, 510), 6)] if case % 2 else rng.sample(range(255, 511), 8)
            h8 = [rng.getrandbits(32) for _ in i8]
            initial = [0] * header + tree + [rng.getrandbits(32) for _ in range(24)]
            bank_base = header + 2047

            simulator = cast(Any, model)
            machine = simulator.Machine(initial, em.program, simulator.DebugInfo({}))
            core = machine.cores[0]
            sc = machine.cores[0].scratch
            source = (
                [header + 2 * i + 2 - 7 for i in i8],
                [h ^ C5 for h in h8],
                [9 - header] * 8,
                [((9 - header) - (2 if defer and not reuse else 1)) % 2**32] * 8,
            )
            for base, rows in zip(inputs, source, strict=True):
                sc[base : base + 8] = rows
            if banks:
                on, off, bases = bank
                first = bank_base + 1
                sc[on : on + 8] = [first + i for i in range(8)]
                sc[off : off + 8] = [first + (i - 1 if i % 2 == 0 else 14 + i // 2) for i in range(8)]
                sc[bases : bases + 3] = [bank_base + i * 8 for i in range(3)]
            for bundle in em.program:
                for opcode, _, ptr in bundle.get("load", ()):
                    if opcode == "vload":
                        address = sc[ptr]
                        assert (
                            header <= address <= header + 2047 - 8 or banks and bank_base <= address <= bank_base + 16
                        )
                for opcode, ptr, _ in bundle.get("store", ()):
                    width = 8 if opcode == "vstore" else 1
                    assert banks and bank_base <= sc[ptr] <= bank_base + 24 - width
                machine.step(bundle, core)
            observed = list(zip(*(sc[r : r + 8] for r in outputs)))
            expected = []
            for i, h in zip(i8, h8, strict=True):
                j = 2 * i + 1 + (h & 1)
                x = h ^ tree[j]
                yh = frozen.myhash(x)
                q = 2 * j + 1 + (yh & 1)
                b8 = 1 - (h & 1)
                b9 = 1 - (yh & 1)
                expected.append((x, yh ^ tree[q], header + q + (2 * b8 if reuse else b9 if defer else 0) - 7, b8, b9))
                coverage[b8, b9] += 1
            assert observed == expected and machine.mem == initial
    return dict(
        ops=Counter(e for b in em.program for e, ops in b.items() for _ in ops), coverage=dict(coverage), scratch=em.top
    )


if __name__ == "__main__":
    for defer, banks, reuse in ((False, False, False), (True, False, False), (True, True, False), (True, False, True)):
        print(defer, banks, reuse, replay(defer, banks, reuse))
