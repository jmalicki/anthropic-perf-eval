"""How each kernel turns a loaded packet into the selected child's hash input (NW-A census).

For round r and group g (lanes 8g..8g+7) the *consumer slice* is every executed operation
between the packet data and the round-r hash input of those lanes:

- endpoints: the producer of the ``x`` operand of each lane's round-r head FMA (the hash input,
  i.e. state XOR selected child);
- walk backwards along data and select-condition edges through loads (and through stores whose
  word is reloaded: routing through memory), selects and arithmetic;
- stop at live-ins: hash or parity anchors (incoming state, branch bits), address arithmetic,
  constants, broadcasts, tree preprocessing and initial memory (packet tables);
- add the root XOR: round r-1 node XORs of the same lanes that read a load in the slice.

For each slice it reports the issued operations by engine (each executed slot once, with the
lanes of the group it serves), the chain depth from the incoming state and from the branch bit
to the hash input (operations on the longest dependency path), and the issue span. ``census``
tabulates the distinct forms per kernel and round. Built on scripts/lane_role_attribution.py.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

from scripts.lane_role_attribution import ADDR, COND, DATA, classify, run

ENGINES = ("alu", "valu", "load", "store", "flow")
STOP_ROLES = {
    "hash",
    "hash C5 repair",
    "parity",
    "index/address",
    "constant/setup",
    "broadcast",
    "tree preprocessing",
    "dispatch key",
}


def instance(g, n):
    """(engine, cycle, slot index) of the executed slot node n belongs to, or None."""
    kind = g.kind[n]
    info = g.info[n]
    if kind == "store":
        return ("store",) + info[6]
    if kind in ("alu", "valu", "load", "flow") and info is not None:
        return (info[1],) + info[5]
    return None


class Trace:
    def __init__(self, path: Path, seed: int = 123):
        raw = json.loads(path.read_text())
        self.program = [{e: [list(s) for s in ss] for e, ss in b.items()} for b in raw["instrs"]]
        self.m, layout, values = run(self.program, seed)
        self.roles, _ = classify(self.m, layout, values)
        g = self.m.g
        self.consumers = defaultdict(list)
        for c, preds in enumerate(g.preds):
            for p, e in preds:
                self.consumers[p].append((c, e))
        # first anchor instance of each (label, round, lane)
        self.anchor: dict[tuple, int] = {}
        for n in self.m.arith:
            for label, r, lane in self.m.sigs.get(n, ()):
                self.anchor.setdefault((label, r, lane), n)

    def hash_input(self, r, lane):
        n = self.anchor.get(("head FMA", r, lane))
        if n is None:
            return None
        g = self.m.g
        state = [p for p, _ in g.preds[n] if g.taint[p] & 1]
        return state[0] if len(state) == 1 else None

    def node_xor(self, r, lane):
        for label in ("node true and raw", "node lazy and encoded", "node lazy and raw"):
            n = self.anchor.get((label, r, lane))
            if n is not None:
                return n
        return None

    def is_stop(self, n):
        g = self.m.g
        kind = g.kind[n]
        if kind in ("init", "const"):
            return "memory" if kind == "init" else "constant"
        if n in self.roles:
            role = self.roles[n][0]
            if role in STOP_ROLES:
                return {"hash": "state", "hash C5 repair": "state", "parity": "bit"}.get(role, "pointer/constant")
        return None

    def slice(self, r, group):
        nodes = self.slice_nodes(r, group)
        if nodes is None:
            return None
        inside, roots, ends, live, sinks = nodes
        summary = self._summarize(inside, roots, ends, live)
        summary["sink_stores"] = len({instance(self.m.g, n) for n in sinks})
        summary["store_address"] = self._store_address(inside)
        return summary

    def slice_instances(self, r, group):
        """Executed slots (engine, cycle, slot index) of the consumer slice, root XORs included."""
        inside, roots, *_ = self.slice_nodes(r, group)
        g = self.m.g
        return sorted(
            {instance(g, n) for n in inside | roots if instance(g, n) is not None}, key=lambda k: (k[1], k[0], k[2])
        )

    def slice_nodes(self, r, group):
        g = self.m.g
        lanes = range(8 * group, 8 * group + 8)
        ends = [self.hash_input(r, lane) for lane in lanes]
        if any(e is None for e in ends):
            return None
        inside: set[int] = set()
        live = Counter()
        stack = list(ends)
        while stack:
            n = stack.pop()
            if n in inside:
                continue
            kind = self.is_stop(n)
            if kind:
                live[kind] += 1
                continue
            if g.kind[n] == "store" and not g.taint[n] & 1:
                live["table"] += 1  # input-independent table built earlier: memory live-in
                continue
            inside.add(n)
            for p, e in g.preds[n]:
                if e == ADDR:
                    continue  # pointers are live-ins
                stack.append(p)
        # root XORs of the previous round that read packets loaded in the slice
        roots = set()
        loads = {instance(g, n) for n in inside if g.kind[n] == "load"}
        for lane in lanes:
            x = self.node_xor(r - 1, lane)
            if x is None:
                continue
            for p, e in g.preds[x]:
                if g.kind[p] == "load" and instance(g, p) in loads:
                    roots.add(x)
        # Routing stores whose word never reaches the hash on this input (e.g. the arm a bit sends
        # to a sink address) are still issued: add every store of a word loaded in the slice.
        sinks = set()
        reloads = [
            instance(g, n)[1]
            for n in inside
            if g.kind[n] == "load" and any(p in inside and g.kind[p] == "store" for p, _ in g.preds[n])
        ]
        if reloads:
            last = max(reloads)
            for n, kind in enumerate(g.kind):
                if kind == "load" and g.info[n] is not None and instance(g, n) in loads:
                    for c, e in self.consumers[n]:
                        if g.kind[c] == "store" and e == DATA and c not in inside and instance(g, c)[1] < last:
                            sinks.add(c)
        inside |= sinks
        return inside, roots, ends, live, sinks

    def _store_address(self, inside):
        """Arithmetic and flow that compute the addresses of routing stores (outside the slice proper)."""
        g = self.m.g
        stack = [p for n in inside if g.kind[n] == "store" for p, e in g.preds[n] if e == ADDR]
        seen, insts = set(), defaultdict(set)
        while stack:
            n = stack.pop()
            if n in seen or g.kind[n] in ("init", "const"):
                continue
            seen.add(n)
            role = self.roles.get(n, (None,))[0]
            if role in ("hash", "hash C5 repair", "parity", "node xor"):
                continue
            key = instance(g, n)
            if key is not None and g.taint[n] & 1:
                insts[key[0]].add(key)
            if g.taint[n] & 1:
                stack.extend(p for p, _ in g.preds[n])
        return {e: len(insts[e]) for e in ENGINES if insts[e]}

    def _summarize(self, inside, roots, ends, live):
        g = self.m.g
        insts = defaultdict(set)
        lanes_per = Counter()
        for n in inside | roots:
            key = instance(g, n)
            if key is not None:
                insts[key[0]].add(key)
                lanes_per[key] += 1
        issue = {e: len(insts[e]) for e in ENGINES}
        cycles = [k[1] for e in insts for k in insts[e]]
        # chain depth: longest path (in slots) from a state / bit live-in to each endpoint
        order = sorted(inside)
        from_state, from_bit = {}, {}
        for n in order:
            best_s = best_b = None
            for p, e in g.preds[n]:
                if e == ADDR:
                    continue
                if p in inside:
                    if p in from_state:
                        best_s = max(best_s or 0, from_state[p])
                    if p in from_bit:
                        best_b = max(best_b or 0, from_bit[p])
                else:
                    kind = self.is_stop(p)
                    if kind == "state":
                        best_s = max(best_s or 0, 0)
                    elif kind == "bit":
                        best_b = max(best_b or 0, 0)
            step = 0 if g.kind[n] == "store" else 1  # a store plus its reload counts as one hop (the load)
            if best_s is not None:
                from_state[n] = best_s + step
            if best_b is not None:
                from_bit[n] = best_b + step
        partial = {e: sum(1 for k in insts[e] if lanes_per[k] < 8) for e in ("valu", "flow")}
        return {
            "issue": issue,
            "root_xor_lanes": len(roots),
            "vector_slots_with_unused_lanes": partial,
            "depth_from_state": max((from_state.get(e, 0) for e in ends), default=0),
            "depth_from_bit": max((from_bit.get(e, 0) for e in ends), default=0),
            "span": [min(cycles), max(cycles)] if cycles else None,
            "live_ins": dict(live),
            "opcodes": dict(
                Counter(
                    op
                    for op, _ in {
                        (g.info[n][4] if g.kind[n] != "store" else g.info[n][5], instance(g, n))
                        for n in inside | roots
                        if instance(g, n) is not None
                    }
                )
            ),
        }


def form_key(s):
    i = s["issue"]
    return (i["alu"], i["valu"], i["load"], i["store"], i["flow"], s["depth_from_state"], s["depth_from_bit"])


def census(paths, rounds, seed):
    out = {}
    for path in paths:
        t = Trace(path, seed)
        name = path.name.split(".")[0]
        out[name] = {}
        for r in rounds:
            forms = defaultdict(list)
            samples = {}
            for group in range(32):
                s = t.slice(r, group)
                if s is None:
                    forms[("unresolved",)].append(group)
                    continue
                key = form_key(s)
                forms[key].append(group)
                samples.setdefault(key, s)
            out[name][r] = [
                {
                    "alu/valu/load/store/flow": list(k[:5]) if k[0] != "unresolved" else None,
                    "depth_state": k[5] if len(k) > 5 else None,
                    "depth_bit": k[6] if len(k) > 6 else None,
                    "groups": gs,
                    "sample": samples.get(k),
                }
                for k, gs in sorted(forms.items(), key=lambda kv: -len(kv[1]))
            ]
    return out


def markdown(result):
    lines = [
        "| Kernel | Round | Groups | ALU/VALU/LOAD/STORE/FLOW per group | Lanes (ALU + 8 VALU) | "
        "Depth state→hash input | Depth bit→hash input | Opcodes (sample group) |",
        "|---|---:|---:|---|---:|---:|---:|---|",
    ]
    for name, rounds in result.items():
        for r, forms in rounds.items():
            for f in forms:
                v = f["alu/valu/load/store/flow"]
                if v is None:
                    lines.append(f"| {name} | {r} | {len(f['groups'])} | unresolved | | | | |")
                    continue
                ops = ", ".join(f"{k} {c}" for k, c in sorted(f["sample"]["opcodes"].items()))
                sa = f["sample"].get("store_address")
                if sa:
                    ops += "; store addresses: " + ", ".join(f"{e} {c}" for e, c in sa.items())
                lines.append(
                    f"| {name} | {r} | {len(f['groups'])} | {'/'.join(map(str, v))} | {v[0] + 8 * v[1]} | "
                    f"{f['depth_state']} | {f['depth_bit']} | {ops} |"
                )
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("kernel", type=Path, nargs="+")
    parser.add_argument("--rounds", type=int, nargs="+", default=[4, 6, 15])
    parser.add_argument("--seed", type=int, default=123)
    parser.add_argument("--markdown", action="store_true")
    args = parser.parse_args()
    result = census(args.kernel, args.rounds, args.seed)
    print(markdown(result) if args.markdown else json.dumps(result, indent=1, default=str))


if __name__ == "__main__":
    main()
