"""Measure scalar, forced vector and open CP-SAT schedules for split-date addressable lanes."""

from collections import Counter
import json
import random

import problem
from upstream.tests import frozen_problem
from scripts.kernel_lift import Graph, scratch_edges
from scripts.research.constant_issue_repair import checked_ops
from scripts.research.retiming_revectorization import reaching_octets
from scripts.reschedule_kernel import cpsat, emit
from verification.packet_layout_frame import compare


def workload(pressure, forced=False):
    output = [["+", i, 16 + i, 24 + i] for i in range(8)]
    extra_alu = [["+", 64 + i, 32, 33] for i in range(17)] if pressure == "alu" else []
    extra_valu = [["vbroadcast", 96 + 8 * i, 34] for i in range(12)] if pressure == "valu" else []
    code = [
        {"alu": output[:4] + extra_alu[:8], "valu": extra_valu[:6]},
        {"alu": output[4:] + extra_alu[8:16], "valu": extra_valu[6:]},
        {"store": [["vstore", 48, 0]], "alu": extra_alu[16:]},
    ]
    if forced:
        for row in code[:2]:
            row["alu"] = row["alu"][4:]
        code[2]["valu"] = [output[0]]
        code.append({"store": code[2].pop("store")})
    return [{e: s for e, s in bundle.items() if s} for bundle in code]


def solve(code, mode):
    ops = checked_ops(dict(instrs=code))
    edges, raw = scratch_edges(ops)
    g = Graph(ops, edges, 0, raw, {})
    times, shifted, r = cpsat(
        g,
        [op.cycle for op in ops],
        1.0,
        60,
        workers=1,
        seed=0,
        log=False,
        optional_octets=reaching_octets(ops) if mode == "open" else None,
    )
    if r["status"] != "OPTIMAL" or times is None:
        raise ValueError(r)
    fusions = r.get("revectorized", ())
    candidate = emit(g, times, shifted, fusions)
    return candidate, dict(
        incumbent=r["objective"], bound=r["bound"], dtime=r["deterministic_time"], fused=len(fusions)
    )


def check(code, original):
    if compare(original, code) != "PROVED":
        raise ValueError("symbolic comparison failed")
    for sim in (problem, frozen_problem):
        for seed in (123, 9241):
            rng = random.Random(seed)
            scratch = [rng.getrandbits(32) for _ in range(sim.SCRATCH_SIZE)]
            scratch[48] = 3
            ram = [rng.getrandbits(32) for _ in range(32)]
            finals = []
            for branch in (original, code):
                m = sim.Machine(ram[:], branch, sim.DebugInfo({}), n_cores=1)
                m.cores[0].scratch[:] = scratch
                m.enable_pause = m.enable_debug = False
                m.run()
                finals.append((m.mem, m.cores[0].scratch))
            if finals[0] != finals[1] or m.cycle != len(code):
                raise ValueError("physical cycles or memory/scratch differ")
            expected = [(a + b) & 0xFFFFFFFF for a, b in zip(scratch[16:24], scratch[24:32])]
            if m.mem[3:11] != expected:
                raise ValueError("computed vector sum differs")


def main():
    report = {}
    for pressure in ("alu", "valu"):
        original = workload(pressure)
        ops = checked_ops(dict(instrs=original))
        assert len(reaching_octets(ops)) == 1
        (group,) = reaching_octets(ops)
        assert len({ops[i].cycle for i in group}) == 2
        rows = {}
        for mode in ("original", "forced", "open"):
            code = workload(pressure, forced=mode == "forced")
            candidate, row = solve(code, mode)
            check(candidate, original)
            rows[mode] = row | dict(
                issues=dict(sum((Counter({e: len(s) for e, s in b.items()}) for b in candidate), Counter()))
            )
        report[pressure] = rows
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
