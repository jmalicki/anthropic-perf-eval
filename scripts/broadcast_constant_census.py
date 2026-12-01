"""Enumerate every broadcast and constant-setup op of a kernel, with its cycle and whether that cycle binds.

    uv run python -m scripts.broadcast_constant_census artifacts/nwb/895.kernel.json \
        --native-schedule artifacts/nwb/895.ssa.json --json out.json
    uv run python -m scripts.broadcast_constant_census artifacts/public-kernels/880.kernel.json
    uv run python -m scripts.broadcast_constant_census K1 K2 ... --names 895 880 864 --markdown

Uses the shadow machine of ``scripts.lane_role_attribution`` (same roles, same rule
order) and keeps only the lanes it calls ``broadcast`` or ``constant/setup``. Lanes are
grouped per executed slot (cycle, engine, slot index); for a native kernel with its
scheduler JSON each slot is joined to its SSA op (id, phase, round, opcode).

Per slot it reports:

- ``use``: the first consumer class, in the priority order of the lane audit:
  hash constant > node/select table > gather/packet address (a load address or a
  select condition) > store address > parity.
- ``idle_lanes``: arithmetic lanes left unused in that cycle (60 minus 12 ALU minus
  8 per VALU slot). A slot in a cycle with idle lanes is ``window=idle``: removing it
  frees nothing anybody was waiting for in that cycle. Otherwise ``window=full``.
- for native ops: the cycle of the first consumer (``first_use``) from the scheduler
  JSON, i.e. how much slack the constant had.

This is executed work on one sampled input (seed 123 by default). Constants do not
depend on the input; the role assignment is seed-stable for 895/880/864/865
(lane audit), so one seed suffices here.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import sys

from scripts import lane_role_attribution as lra

ALU_W, VALU_W, VLEN = 12, 6, 8
LANES_PER_CYCLE = ALU_W + VALU_W * VLEN
SETUP_ROLES = ("broadcast", "constant/setup")
USE_ORDER = (
    "hash constant",
    "node/select table",
    "gather/packet address",
    "store address",
    "parity",
    "other",
)


def use_class(label: str) -> str:
    parts = set(label.split("+"))
    if "hash" in parts:
        return "hash constant"
    if "node" in parts:
        return "node/select table"
    if parts & {"load-addr", "cond"}:
        return "gather/packet address"
    if "store-addr" in parts:
        return "store address"
    if "parity" in parts:
        return "parity"
    return "other"


def idle_by_cycle(program):
    return [
        LANES_PER_CYCLE - len(b.get("alu", ())) - VLEN * len(b.get("valu", ()))
        for b in program
    ]


def native_ops(schedule_path: Path):
    d = json.loads(schedule_path.read_text())
    ops = {o["id"]: o for o in d["ssa_ops"]}
    consumers = defaultdict(list)
    for o in d["ssa_ops"]:
        for p in o["dep_ids"]:
            consumers[p].append(o)
    return ops, consumers


def census(kernel: Path, seed: int = 123, schedule: Path | None = None):
    raw = json.loads(kernel.read_text())
    program = [{e: [list(s) for s in ss] for e, ss in b.items()} for b in raw["instrs"]]
    m, layout, values = lra.run(program, seed)
    roles, _flow = lra.classify(m, layout, values)
    idle = idle_by_cycle(program)
    sources = None
    ops = consumers = None
    if schedule is not None:
        from scripts.native_lane_attribution import lane_sources

        sources = lane_sources(kernel, schedule)
        ops, consumers = native_ops(schedule)
    slots: dict[tuple, dict] = {}
    for n, (role, rnd, op, engine, taint, label) in roles.items():
        if role not in SETUP_ROLES:
            continue
        pc, eng, si, lane, _ = m.g.info[n]
        key = (pc, eng, si)
        s = slots.get(key)
        if s is None:
            slot = program[pc][eng][si]
            s = slots[key] = {
                "cycle": pc,
                "engine": eng,
                "slot": slot,
                "opcode": op,
                "role": role,
                "round": rnd,
                "lanes": 0,
                "uses": Counter(),
                "taint": lra.taint_name(taint),
                "idle_lanes": idle[pc],
                "window": "idle" if idle[pc] > 0 else "full",
            }
            if sources is not None:
                src = sources.get((pc, eng, tuple(slot), lane))
                if src:
                    phase, ssa_round, ssa_id, _region = src
                    o = ops[ssa_id]
                    cs = consumers.get(ssa_id, [])
                    s.update(
                        ssa_id=ssa_id,
                        phase=phase,
                        ssa_round=ssa_round,
                        dest=o.get("dest"),
                        n_consumers=len(cs),
                        first_use=min((c["cycle"] for c in cs), default=None),
                        consumer_kinds=Counter(
                            f"{c['opcode']}@{(c.get('source_info') or {}).get('phase')}"
                            f"/r{(c.get('source_info') or {}).get('round')}"
                            for c in cs
                        ).most_common(3),
                        srcs=o.get("srcs"),
                    )
        s["lanes"] += 1
        s["uses"][use_class(label)] += 1
    rows = sorted(
        slots.values(), key=lambda s: (s["cycle"], s["engine"], str(s["slot"]))
    )
    for s in rows:
        s["use"] = max(s["uses"], key=lambda u: (s["uses"][u], -USE_ORDER.index(u)))
        s["uses"] = dict(s["uses"])
    return {
        "kernel": str(kernel),
        "seed": seed,
        "cycles": len(program),
        "rows": rows,
        "summary": summarize(rows),
    }


def summarize(rows):
    by = defaultdict(Counter)
    for s in rows:
        for u, lanes in s["uses"].items():
            by[(s["role"], s["window"])][u] += lanes
    total = Counter()
    full = Counter()
    for (role, window), c in by.items():
        for u, v in c.items():
            total[u] += v
            if window == "full":
                full[u] += v
    n_bcast = sum(1 for s in rows if s["opcode"] == "vbroadcast")
    n_bcast_full = sum(
        1 for s in rows if s["opcode"] == "vbroadcast" and s["window"] == "full"
    )
    return {
        "lanes_by_use": dict(total),
        "lanes_by_use_in_full_cycles": dict(full),
        "lanes": sum(total.values()),
        "lanes_in_full_cycles": sum(full.values()),
        "broadcasts": n_bcast,
        "broadcasts_in_full_cycles": n_bcast_full,
        "by_role_window": {f"{r}|{w}": dict(c) for (r, w), c in sorted(by.items())},
    }


def markdown(results, names):
    out = [
        "| Kernel | broadcasts | (in full cycles) | lanes | (in full cycles) | "
        + " | ".join(USE_ORDER)
        + " |",
        "|---|" + "---:|" * (4 + len(USE_ORDER)),
    ]
    for name, r in zip(names, results):
        s = r["summary"]
        out.append(
            f"| {name} | {s['broadcasts']} | {s['broadcasts_in_full_cycles']} | {s['lanes']} | "
            f"{s['lanes_in_full_cycles']} | "
            + " | ".join(
                f"{s['lanes_by_use'].get(u, 0)} ({s['lanes_by_use_in_full_cycles'].get(u, 0)})"
                for u in USE_ORDER
            )
            + " |"
        )
    out += ["", "Use cells: all lanes (lanes in cycles with no idle arithmetic lane)."]
    return "\n".join(out)


def rows_markdown(r):
    native = any("ssa_id" in s for s in r["rows"])
    head = "| cycle | idle | engine | opcode | lanes | role | use | round |"
    if native:
        head += " SSA id | phase | first use | consumers |"
    out = [
        head,
        "|" + "---|" * head.count("|")[:-1]
        if False
        else "|" + "---|" * (head.count("|") - 1),
    ]
    for s in r["rows"]:
        line = (
            f"| {s['cycle']} | {s['idle_lanes']} | {s['engine']} | {s['opcode']} | {s['lanes']} | "
            f"{s['role']} | {s['use']} | {s['round']} |"
        )
        if native:
            kinds = ", ".join(f"{k}×{v}" for k, v in s.get("consumer_kinds", []))
            line += f" {s.get('ssa_id')} | {s.get('phase')} | {s.get('first_use')} | {s.get('n_consumers')}: {kinds} |"
        out.append(line)
    return "\n".join(out)


def main():
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("kernel", type=Path, nargs="+")
    p.add_argument(
        "--native-schedule", type=Path, help="scheduler JSON of the first kernel"
    )
    p.add_argument("--seed", type=int, default=123)
    p.add_argument("--names", nargs="+")
    p.add_argument(
        "--markdown", action="store_true", help="summary table across kernels"
    )
    p.add_argument(
        "--rows", action="store_true", help="per-slot table of each kernel (markdown)"
    )
    p.add_argument("--json", type=Path, help="write the full result here")
    a = p.parse_args()
    results = []
    for i, k in enumerate(a.kernel):
        results.append(census(k, a.seed, a.native_schedule if i == 0 else None))
        print(f"{k}: {results[-1]['summary']['lanes']} setup lanes", file=sys.stderr)
    names = a.names or [k.name.split(".")[0] for k in a.kernel]
    if a.json:
        a.json.write_text(json.dumps(results, indent=1, default=str))
    if a.markdown:
        print(markdown(results, names))
    if a.rows:
        for name, r in zip(names, results):
            print(f"\n### {name}\n")
            print(rows_markdown(r))
    if not (a.markdown or a.rows or a.json):
        print(json.dumps(results, indent=1, default=str))


if __name__ == "__main__":
    main()
