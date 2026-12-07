"""Verify round-9 and round-10 address and value provenance in matched tapes."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
from unittest.mock import patch

import trace
from scripts import lane_role_attribution as attr
from upstream.tests.frozen_problem import HASH_STAGES

MASK = (1 << 32) - 1
HASH_MASK = HASH_STAGES[5][1]


class ValueTrace(trace.Trace):
    def __init__(self, *args):
        super().__init__(*args)
        self.values = {}

    def step(self, bundle, core):
        super().step(bundle, core)
        for i, token in enumerate(self.sp):
            if token not in self.values:
                self.values[token] = core.scratch[i]


def reaches(machine, roles):
    graph = machine.g
    targets = {}
    for node, role in roles.items():
        if role[:2] not in (("node xor", 9), ("node xor", 10)):
            continue
        stage = role[1]
        item = trace.item_for(machine, node, stage)
        parts = [p for p, edge in graph.preds[node] if edge == attr.DATA]
        (payload,) = [p for p in parts if graph.kind[p] == "load"]
        (previous,) = [p for p in parts if p != payload]
        address, backing = [p for p, _ in graph.preds[payload]]
        if (stage, item) in targets:
            raise ValueError("duplicate terminal payload")
        targets[stage, item] = node, payload, address, backing, previous
    if set(targets) != {(stage, i) for stage in (9, 10) for i in range(256)}:
        raise ValueError("could not bind all logical node XORs")
    return targets


def counts(graph, nodes):
    operations = Counter(trace.operation(graph, n) for n in nodes)
    events = {trace.event(graph, n): trace.operation(graph, n) for n in nodes}
    return {"lanes": dict(operations), "issues": dict(Counter(events.values()))}


def inspect(machine, roles, heaps, entry, reference):
    graph, val = machine.g, machine.values
    users = defaultdict(set)
    for n, inputs in enumerate(graph.preds):
        for p, _ in inputs:
            users[p].add(n)

    def parts(n):
        return tuple(p for p, _ in graph.preds[n])

    def op(n):
        return trace.operation(graph, n).split(":")[-1]

    def require(condition, reason):
        if not condition:
            raise ValueError(reason)

    nodes = reaches(machine, roles)
    b = entry[4]
    groups = defaultdict(set)
    guarded_hist = Counter()
    tail_shape = Counter()
    for item in range(256):
        i7, i9, i10 = (heaps[k][item] for k in (7, 9, 10))
        q, bit = i9 - 4 * i7 - 3, i10 - 2 * i9 - 1
        require(0 <= q < 4 and bit in (0, 1), "invalid logical coordinate")
        for stage, heap, lane in (
            (9, i9, 3 if reference else 7),
            (10, i10, 0 if reference else 7),
        ):
            _, payload, address, backing, _ = nodes[stage, item]
            absolute = b + heap
            require(
                graph.kind[backing] == "init" and graph.info[backing] == ("mem", absolute, "tree"),
                "terminal payload does not read original tree",
            )
            require(
                val[payload] == entry[absolute]
                and val[address] + lane == absolute
                and trace.lane(graph, payload) == lane,
                "terminal read does not match logical node",
            )
            require(
                op(payload) == ("load" if reference and stage == 10 else "vload"),
                "terminal read width changed",
            )

        _, _, a9, _, _ = nodes[9, item]
        mix10, _, a10, _, true_hash = nodes[10, item]
        r9_bias, a7 = parts(a9) if reference else reversed(parts(a9))
        if reference:
            require(
                op(a9) == "-" and op(a7) == "vload" and val[a7] == 1022 - 4 * i7 and val[r9_bias] == 1029 + q,
                "reference R9 coordinate changed",
            )
        else:
            require(
                op(a9) == "+" and val[a7] == b + 1535 + 4 * i7 and val[r9_bias] == (-1539 + q) & MASK,
                "dual16 R9 coordinate changed",
            )

        low, high1, high0 = parts(r9_bias)
        require(
            all(op(n) == "vselect" for n in (r9_bias, high1, high0)),
            "R9 palette is not a select tree",
        )
        require(parts(high1)[0] == parts(high0)[0], "upper R9 predicate is not shared")
        groups["r9_palette"].update((r9_bias, high1, high0))
        groups["r9_palette_predicates"].update((low, parts(high1)[0]))
        groups["r9_address"].add(a9)
        groups["r10_address"].add(a10)
        groups["r10_address_consumers"].update(users[a10])
        require(op(a10) == "multiply_add", "terminal coordinate is not FMA")
        carry, two, addend = parts(a10)
        require(
            carry == a9 and val[two] == 2,
            "terminal FMA does not consume the original R9 carry",
        )
        if reference:
            parity = addend
            require(
                parts(parity)[0] == true_hash and val[parity] == bit,
                "reference terminal parity does not use true R9 state",
            )
            early, shift = parts(true_hash)
            if op(early) == ">>":
                early, shift = shift, early
            fma, mask = parts(early)
            if op(fma) != "multiply_add":
                fma, mask = mask, fma
            require(
                op(early) == "^" and val[mask] == HASH_MASK,
                "reference tail does not fold the real mask",
            )
        else:
            parity, yes, no = parts(addend)
            require(
                op(addend) == "vselect" and val[yes] == 8 - b and val[no] == 9 - b,
                "terminal bias selector shape changed",
            )
            lazy, mask = parts(true_hash)
            if lazy != parts(parity)[0]:
                lazy, mask = mask, lazy
            require(
                parts(parity)[0] == lazy and val[parity] == 1 - bit and val[mask] == HASH_MASK,
                "native parity is not the lazy bit",
            )
            require(
                users[lazy] == {parity, true_hash} and users[true_hash] == {mix10},
                "lazy or restored XOR has another use",
            )
            early = lazy
            fma, shift = parts(lazy)
            if op(fma) == ">>":
                fma, shift = shift, fma
            guarded_hist[trace.event(graph, parity)[0] - trace.event(graph, true_hash)[0] > 0] += 1
            groups["r10_bias_select"].add(addend)

        require(
            op(fma) == "multiply_add"
            and op(shift) == ">>"
            and op(parity) == "&"
            and parts(shift)[0] == fma
            and val[parts(shift)[1]] == 16
            and val[parts(parity)[1]] == 1,
            "unexpected exact terminal hash DAG",
        )
        tail_shape[
            (
                trace.operation(graph, early),
                trace.operation(graph, true_hash),
                trace.operation(graph, shift),
            )
        ] += 1
        groups["r10_parity"].add(parity)
        groups["r9_true_hash"].add(true_hash)
    return {
        "cycles": machine.cycle,
        "cohorts": {k: counts(graph, v) for k, v in groups.items()},
        "tail_mix": {"/".join(k): v for k, v in tail_shape.items()},
        "native_restore_precedes_old_parity": guarded_hist[True] if not reference else None,
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("reference", type=Path)
    p.add_argument("dual16", type=Path)
    args = p.parse_args()
    receipt = {}
    with patch.object(trace, "Trace", ValueTrace):
        for label, sha in (("reference", trace.REFERENCE), ("dual16", trace.DUAL16)):
            tape = trace.read(getattr(args, label), sha)
            rows = []
            for seed in (123, 9241):
                m, _, roles, heaps, entry, frame = trace.run(tape, seed)
                rows.append({"seed": seed, "frame": frame} | inspect(m, roles, heaps, entry, label == "reference"))
            receipt[label] = {"sha256": sha, "runs": rows}
    print(json.dumps(receipt, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
