"""Compile and replay shared code-selected shallow tree operands on the frozen ISA.

Each cohort uses two or three vector groups. Family j owns lane j % VLEN of
each group. The scalar XOR destination stays physically fixed throughout all
16 rounds, which lets each case serve both visits at depths three and four.
"""

import argparse
from collections import Counter
from pathlib import Path
import random, json
import problem
from upstream.tests import frozen_problem as frozen

V = 8
N = 256
G = 32
IDX = 0
VAL = 256
TMP = 512
TARGET = 768
BASE = 896
BONE = 1024
BFOREST = 1152
TABLE = 1280
VA = 1432
IA = 1464
HP = 1500
RET = 1507
SCR = 1508
FOREST = 1512


def chunks(xs, n):
    for i in range(0, len(xs), n):
        yield xs[i : i + n]


def build(kind):
    ds = kind != "gather"
    bias = kind.startswith("biased")
    arity = 3 if "triple" in kind else 2
    groups = [list(range(start, min(G, start + arity))) for start in range(0, G, arity)]
    bank = {g[-1]: 8 * k for k, g in enumerate(groups)}
    families = []
    for cohort, gs in enumerate(groups):
        size = len(gs)
        scale = sum(16**i for i in range(size))
        lo = 7 * scale
        hi = 30 * scale
        for lane in range(8):
            families.append((gs, lane, lo, hi))
    num = len(families)
    carry = "carry" in kind
    carried = {g for gs in groups for g in gs[:2]} if carry else set()
    code = []
    phase = []
    where = "startup"
    fix = []

    def push(bundle):
        phase.append(where)
        code.append(bundle)

    def emit(e, ops):
        for batch in chunks(list(ops), {"load": 2, "store": 2, "alu": 12, "valu": 6, "flow": 1}[e]):
            push({e: batch})

    def group(e, f, items=range(G)):
        emit(e, [f(g) for g in items])

    def v(op, out, a, b):
        group("valu", lambda g: (op, out + 8 * g, a + 8 * g, b(g)))

    cset = [0, 1, 2, 16]
    stages = []
    for op, a, join, sh, b in frozen.HASH_STAGES:
        if (op, join, sh) == ("+", "+", "<<"):
            mul = 1 + (1 << b)
            cset.extend([mul, a])
            stages.append(("fma", mul, a))
        else:
            cset.extend([a, b])
            stages.append((op, a, join, sh, b))
    cset = list(dict.fromkeys(cset))
    CV = {x: 1304 + 8 * i for i, x in enumerate(cset)}
    assert max(CV.values()) + 8 <= VA
    # Read the three pointers from the actual runtime header on both layouts.
    emit("load", [("const", HP + i, 4 + i) for i in range(3)])
    emit("load", [("load", HP + i, HP + i) for i in range(3)])
    emit("load", [("const", CV[x], x) for x in cset])
    emit("valu", [("vbroadcast", CV[x], CV[x]) for x in cset])
    emit("valu", [("vbroadcast", FOREST, HP)])
    # Two contiguous vector addresses per group. Identical contract on the control.
    for g in range(G):
        emit("flow", [("add_imm", VA + g, HP + 2, 8 * g), ("add_imm", IA + g, HP + 1, 8 * g)])
    emit("load", [op for g in range(G) for op in [("vload", VAL + 8 * g, VA + g), ("vload", IDX + 8 * g, IA + g)]])
    if ds:
        for j in range(num):
            if j % 2 == 0:
                fix.append((len(code), j))
                push({"load": [("const", BASE + j, 0), ("const", BASE + j + 1, 0)]})
        for off in (0, 8, 16):
            emit("flow", [("add_imm", SCR, HP, 7 + off)])
            emit("load", [("vload", TABLE + off, SCR)])
    if bias:
        for i in range(0, num, 8):
            emit("valu", [("-", BONE + i, CV[1], BASE + i), ("-", BFOREST + i, FOREST, BASE + i)])
        group("valu", lambda g: ("+", IDX + 8 * g, IDX + 8 * g, BASE + bank[g]), bank)
    # The frozen problem starts all lanes at the root and wraps after depth ten.
    for r in range(16):
        where = f"lookup{r}"
        if ds and r in [3, 4, 14, 15]:
            for acc in range(1, arity):
                group(
                    "valu",
                    lambda k: (
                        "multiply_add",
                        TARGET + 8 * k,
                        (IDX + 8 * groups[k][0]) if acc == 1 else TARGET + 8 * k,
                        CV[16],
                        IDX + 8 * groups[k][acc],
                    ),
                    [k for k, g in enumerate(groups) if acc < len(g)],
                )
            if not bias:
                group("valu", lambda k: ("+", TARGET + 8 * k, TARGET + 8 * k, BASE + 8 * k), range(len(groups)))
            pc = len(code)
            emit("load", [("const", RET, pc + 2)])
            emit("flow", [("jump_indirect", TARGET)])
        else:
            v("+", TMP, IDX, lambda g: BFOREST + bank[g] if bias and g in bank else FOREST)
            emit("load", [("load", TMP + i, TMP + i) for i in range(N)])
            v("^", VAL, VAL, lambda g: TMP + 8 * g)
        where = f"hash{r}"
        for stage in stages:
            if stage[0] == "fma":
                _, m, a = stage
                group("valu", lambda g: ("multiply_add", VAL + 8 * g, VAL + 8 * g, CV[m], CV[a]))
            else:
                op, a, join, sh, b = stage
                for start in (0, 16):
                    for gg in chunks(list(range(start, start + 16)), 3):
                        emit(
                            "valu",
                            [
                                item
                                for g in gg
                                for item in [
                                    (op, TMP + 8 * g, VAL + 8 * g, CV[a]),
                                    (sh, TARGET + 8 * (g - start), VAL + 8 * g, CV[b]),
                                ]
                            ],
                        )
                    group(
                        "valu",
                        lambda g: (join, VAL + 8 * g, TMP + 8 * g, TARGET + 8 * (g - start)),
                        range(start, start + 16),
                    )
        where = f"index{r}"
        if r == 10:
            group("valu", lambda g: ("+", IDX + 8 * g, BASE + bank[g] if bias and g in bank else CV[0], CV[0]))
            continue
        group("valu", lambda g: ("&", TMP + 8 * g, VAL + 8 * g, CV[1]))
        group(
            "valu",
            lambda g: (
                "multiply_add",
                IDX + 8 * g,
                IDX + 8 * g,
                CV[2],
                BONE + bank[g] if bias and g in bank else CV[1],
            ),
            [g for g in range(G) if r not in (4, 15) or g not in carried],
        )
        v("+", IDX, IDX, lambda g: TMP + 8 * g)
    where = "output"
    if bias:
        group("valu", lambda g: ("-", IDX + 8 * g, IDX + 8 * g, BASE + bank[g]), bank)
    emit("store", [o for g in range(G) for o in [("vstore", VA + g, VAL + 8 * g), ("vstore", IA + g, IDX + 8 * g)]])
    emit("flow", [("halt",)])
    family_start = len(code)
    if ds:
        from itertools import product

        # Each family has disjoint legal codes for the two depths. Positions between
        # legal codes are holes and a checked execution must never fetch them.
        cursor = family_start
        bases = []
        for gs, lane, lo, hi in families:
            bases.append(cursor - lo)
            cursor += hi - lo + 1
        for addr, j in fix:
            code[addr]["load"] = [("const", BASE + k, bases[k]) for k in (j, j + 1)]
        where = "shared cases"
        for j, (gs, lane, low, high) in enumerate(families):
            fam = [None] * (high - low + 1)
            dest = [VAL + g * 8 + lane for g in gs]
            jump = ("jump_indirect", TARGET + j + 1 if j < num - 1 else RET)
            for lo, n in [(7, 8), (15, 16)]:
                for ids in product(range(lo, lo + n), repeat=len(gs)):
                    ix = 0
                    for v in ids:
                        ix = 16 * ix + v
                    ix -= low
                    assert fam[ix] is None
                    case = {"alu": [("^", d, d, TABLE + i - 7) for d, i in zip(dest, ids)], "flow": [jump]}
                    # A case knows the exact parent index before the hash determines its next bit.
                    # Its LOAD ports can materialize two constant successor bases for the later update.
                    if carry and lo == 15:
                        case["load"] = [
                            ("const", IDX + 8 * g + lane, 2 * i + 1 + (bases[j] if bias and g in bank else 0))
                            for g, i in zip(gs[:2], ids)
                        ]
                    fam[ix] = case
            code.extend(fam)
            phase.extend([where] * len(fam))
    return code, phase, family_start


def check(kind, output_dir=None):
    code, phase, first = build(kind)
    for mod in (frozen, problem):

        class Count(mod.Machine):
            def step(self, instr, core):
                counts[phase[core.pc - 1], "fetch"] += 1
                for engine, slots in instr.items():
                    counts[phase[core.pc - 1], engine] += len(slots)
                if not instr:
                    raise AssertionError(("invalid case", core.pc))
                super().step(instr, core)

        for seed in (123, 9241):
            random.seed(seed)
            tree = mod.Tree.generate(10)
            inp = mod.Input.generate(tree, 256, 16)
            mem = mod.build_mem_image(tree, inp)
            expect = list(mod.reference_kernel2(mem.copy()))[-1]
            counts = Counter()
            machine = Count(mem, code, mod.DebugInfo({}))
            machine.run()
            assert machine.mem == expect, (
                kind,
                mod.__name__,
                seed,
                next(i for i, (a, b) in enumerate(zip(machine.mem, expect)) if a != b),
            )
            print(
                "replay",
                kind,
                mod.__name__,
                seed,
                "cycles",
                machine.cycle,
                "layout",
                len(code),
                "used_cases",
                counts["shared cases", "fetch"],
                flush=True,
            )
            if mod is frozen and seed == 123:
                report = dict(
                    code_bundles=len(code),
                    case_base=first,
                    emitted_cases=sum(bool(c) for c in code[first:]),
                    peak_address=FOREST + 7,
                    cycles=machine.cycle,
                    counts={p: dict((k, v) for (a, k), v in counts.items() if a == p) for p in set(phase)},
                )
                if output_dir is not None:
                    output_dir.mkdir(exist_ok=True, parents=True)
                    (output_dir / f"{kind}.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")


KINDS = (
    "gather",
    "direct",
    "biased",
    "direct-triple",
    "biased-triple",
    "direct-carry",
    "direct-triple-carry",
    "biased-triple-carry",
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", nargs="*", help="one or more variants: " + ", ".join(KINDS))
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    for kind in args.kind or KINDS:
        if kind not in KINDS:
            parser.error("unknown variant " + kind)
        check(kind, args.output_dir)


if __name__ == "__main__":
    main()
