"""Prove the word served by each matched bank reload in source order."""

import argparse
from functools import cache
import hashlib
from itertools import product
import json
from pathlib import Path

from verification.kernel_dataflow import ssa_values
from verification.ssa_equivalence import Layout, NormTerms, _TemporalMemory, well_formed

HISTORICAL_SOURCES = (
    "01b0834762a15ee8362d139793fd2e32a0e1227b6b656cfbcdd7206d3887870d",
    "d4bbde45da387d01dffa04c0f0329525f264d43e0155fb5d9e686a66dd210fe1",
)


def reg(operand):
    return operand["VReg"]["id"]


def dest(op):
    return int(op["dest"][1:].split("_")[0])


class Source:
    def __init__(self, sched, layout):
        ops = well_formed(sched, "bank route")["ssa_ops"]
        assert [op["id"] for op in ops] == sorted({op["id"] for op in ops})
        self.by_id = {op["id"]: op for op in ops}
        self.defs = {dest(op): op for op in ops if op.get("dest")}
        self.lanes = {int(key): val for key, val in sched["vector_group_lanes"].items()}
        self.owners = {
            alias: (owner, lane)
            for owner, lanes in self.lanes.items()
            for lane, alias in enumerate(lanes)
            if alias not in self.defs
        }
        self.layout = layout
        self.terms = NormTerms(layout, layout.sample_images(2, 123), temporal_memory=True)
        self.memory = _TemporalMemory(self.terms)
        self.values = ssa_values(well_formed(sched, "bank route"), self.terms, self.memory).values
        assert not self.terms.traps, self.terms.traps

    def expression(self, scratch, lane=0):
        """Recover a select tree with fixed physical addresses at its leaves."""
        if scratch in self.owners:
            return self.expression(*self.owners[scratch])
        op = self.defs.get(scratch)
        if op and op["opcode"] == "vselect":
            pred, yes, no = map(reg, op["srcs"])
            pred_value = self.values[pred][lane]
            assert self.terms.is_bool(pred_value), (pred, lane)
            return ((pred, lane), self.expression(yes, lane), self.expression(no, lane))
        if scratch in self.lanes and scratch not in self.defs:
            return self.expression(self.lanes[scratch][lane])
        values = self.values[scratch]
        value = self.terms.const_value(values[lane])
        assert value is not None, (scratch, lane, self.terms.show(values[lane]))
        return value

    def stages(self, round_index, group):
        """Check all actual stores/reload of one private narrow cohort."""
        kind = "node_xor" if round_index == 6 else "tree_access:gather"
        stage = [
            op
            for op in self.by_id.values()
            if (r := op.get("region"))
            and r.get("round") == round_index
            and r.get("group") == group
            and r["kind"] == kind
        ]
        stores = [op for op in stage if op["opcode"] == "store"]
        reloads = [op for op in stage if op["opcode"] == "vload" and stores and stores[0]["id"] < op["id"]]
        assert len(reloads) == 1 and len(stores) == (16 if round_index == 6 else 32)
        [reload] = reloads
        store_ids = [op["id"] for op in stores]
        # There is no store from another preparation interposed before the
        # reload and no extra write by this preparation after the reload.
        assert store_ids == list(range(store_ids[0], reload["id"])), (round_index, group)
        base = self.expression(reg(reload["srcs"][0]))
        assert isinstance(base, int)
        addresses = [self.expression(reg(op["srcs"][0])) for op in stores]
        payloads = [reg(op["srcs"][1]) for op in stores]
        assert addresses[:8] == list(range(base, base + 8))
        possible = [set().union(*(leaves(addr) for addr in addresses[lane::8])) for lane in range(8)]
        assert all(a.isdisjoint(b) for i, a in enumerate(possible) for b in possible[i + 1 :])
        return {
            "base": base,
            "addresses": addresses,
            "payloads": payloads,
            "range": sorted(set.union(*possible)),
            "reload": dest(reload),
            "reload_id": reload["id"],
            "stores": store_ids,
        }

    def paired_signatures(self, stages, interns):
        """Substitute each verified reload by the same symbolic vector input."""
        cuts = {stage["reload"]: key for key, stage in stages}
        bank_stores = {id_ for _, stage in stages for id_ in stage["stores"]}
        external = [
            op
            for op in self.by_id.values()
            if (
                op["opcode"] in {"load", "vload", "store", "vstore"}
                and op["id"] not in bank_stores
                and (not op.get("dest") or dest(op) not in cuts)
            )
        ]
        load_index = {dest(op): i for i, op in enumerate(external) if op.get("dest")}

        def node(*key):
            return interns.setdefault(key, len(interns))

        def operand(source):
            if "VReg" in source:
                return value(reg(source))
            return node("immediate", source["Imm"])

        @cache
        def value(scratch):
            if scratch in cuts:
                return node("prepared-result", cuts[scratch])
            if scratch in self.owners:
                owner, lane = self.owners[scratch]
                return node("lane", value(owner), lane)
            if scratch in self.lanes and scratch not in self.defs:
                return node("assembled", *(value(lane) for lane in self.lanes[scratch]))
            if scratch == 0 and scratch not in self.defs:
                return node("zero")
            op = self.defs[scratch]
            args = tuple(operand(source) for source in op["srcs"])
            if scratch in load_index:
                return node(op["opcode"], "external", load_index[scratch], *args)
            return node(op["opcode"], op["dest"].split("_")[1], *args)

        signature = [node(op["opcode"], *(operand(source) for source in op["srcs"])) for op in external]
        inputs = {}
        for key, stage in stages:
            predicates_ = sorted({vid for expr in stage["addresses"] for vid, _ in predicates(expr)})
            inputs[key] = {v: value(v) for v in stage["payloads"] + predicates_}
        return signature, inputs

    def prove_observers(self, stages):
        stage_writes = {id_: leaves(expr) for stage in stages for id_, expr in zip(stage["stores"], stage["addresses"])}
        stage_loads = {stage["reload_id"] for stage in stages}
        dirty = set()
        touched = set()
        disjoint_reads = 0
        restore_writes = 0
        for id_, op in self.by_id.items():
            if id_ in stage_writes:
                dirty.update(stage_writes[id_])
                touched.update(stage_writes[id_])
                continue
            if id_ in stage_loads or not dirty:
                continue
            opcode = op["opcode"]
            if opcode not in {"load", "vload", "store", "vstore"}:
                continue
            address = self.values[reg(op["srcs"][0])][0]
            width = 8 if opcode in {"vload", "vstore"} else 1
            base = self.terms.const_value(address)
            if opcode == "vstore" and base is not None and dirty.intersection(range(base, base + width)):
                assert (op.get("region") or {}).get("kind", "none") == "none", (id_, base)
                assert set(range(base, base + width)) <= set(self.layout.value_words())
                restore_writes += 1
                dirty.difference_update(range(base, base + width))
                continue
            finite = self.memory.possible.get(address)
            if finite is None:
                lo, hi = self.terms.iv[address]
                may_touch = any(lo <= word < hi + width for word in dirty)
            else:
                may_touch = any(word in dirty for base in finite for word in range(base, base + width))
            assert not may_touch, (
                id_,
                op.get("region"),
                self.terms.show(address),
                self.terms.iv[address],
                sorted(dirty),
            )
            disjoint_reads += opcode in {"load", "vload"}
        assert not dirty, sorted(dirty)
        return {
            "touched_span": [min(touched), max(touched) + 1],
            "touched_words": len(touched),
            "outside_disjoint_reads": disjoint_reads,
            "covering_final_stores": restore_writes,
        }


def leaves(expr):
    if isinstance(expr, int):
        return {expr}
    return leaves(expr[1]) | leaves(expr[2])


def predicates(expr):
    if isinstance(expr, int):
        return set()
    return {expr[0]} | predicates(expr[1]) | predicates(expr[2])


def address_when(expr, assignment):
    return expr if isinstance(expr, int) else address_when(expr[1 if assignment[expr[0]] else 2], assignment)


def choices(a, b, round_index, group):
    proved = []
    for lane in range(8):
        expressions = a["addresses"][lane::8] + b["addresses"][lane::8]
        keys = sorted(set().union(*(predicates(expr) for expr in expressions)))
        assert len(keys) == round_index - 5 and all(k == lane for _, k in keys)
        for values in product((False, True), repeat=len(keys)):
            assignment = dict(zip(keys, values))

            def reaching(stage):
                held = None
                for expr, payload in zip(stage["addresses"][lane::8], stage["payloads"][lane::8]):
                    if address_when(expr, assignment) == stage["base"] + lane:
                        held = payload
                assert held is not None
                return held

            expected, actual = reaching(a), reaching(b)
            if expected != actual:
                raise AssertionError(
                    f"bank reload round {round_index} group {group} lane {lane} "
                    f"under {assignment} reaches v{actual}, expected v{expected}"
                )
            proved.append([lane, keys, values, expected])
    return proved


def main():
    if not __debug__:
        raise SystemExit("bank route verification requires Python assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("private", type=Path)
    parser.add_argument("exchange", type=Path)
    parser.add_argument("--bad-writer", action="store_true", help="replace the first exchanged default payload")
    parser.add_argument("--historical", action="store_true", help="verify the two archival file SHA256s")
    args = parser.parse_args()
    inputs = [p.read_bytes() for p in (args.private, args.exchange)]
    sources = tuple(hashlib.sha256(payload).hexdigest() for payload in inputs)
    if args.historical:
        assert sources == HISTORICAL_SOURCES, sources
    a, b = map(json.loads, inputs)
    options = b["run_options"]
    for source in (a, b):
        assert [source["run_options"][key] for key in ("forest_height", "batch_size", "rounds")] == [10, 256, 16]

    def children(sched):
        return sorted(
            {
                op["region"]["group"]
                for op in sched["ssa_ops"]
                if op["opcode"] == "store"
                and (op.get("region") or {}).get("round") == 6
                and (op.get("region") or {}).get("kind") == "node_xor"
            }
        )

    groups = children(a)
    assert groups == children(b) and len(groups) == 12
    plan = json.loads(Path("docs/studies/stage1-graded-888-plan.json").read_bytes())
    assert groups == sorted(
        group for phase, group in plan["build_options"]["packet_child_shared_bank_sites"] if phase == 6
    )
    if args.bad_writer:
        stores = [
            op
            for op in b["ssa_ops"]
            if op["opcode"] == "store"
            and (op.get("region") or {}).get("round") == 6
            and op["region"].get("group") == groups[0]
        ]
        assert stores[0]["srcs"][1] != stores[1]["srcs"][1]
        stores[0]["srcs"][1] = stores[1]["srcs"][1]

    result = {"sources": sources, "child_groups": groups, "by_header": {}}
    for header in (7, 8):
        layout = Layout.from_params(
            options["rounds"], options["batch_size"], options["forest_height"], upstream=(header == 7)
        )
        private, exchange = Source(a, layout), Source(b, layout)
        rows = {}
        original, swapped = [], []
        for r in (6, 7):
            for g in groups if r == 6 else range(options["batch_size"] // 8):
                left, right = private.stages(r, g), exchange.stages(r, g)
                assert all(w in layout.value_words() for w in left["range"] + right["range"])
                proved = choices(left, right, r, g)
                rows.setdefault(g, {})[r] = {
                    "left": left["base"],
                    "right": right["base"],
                    "checks": len(proved),
                    "truth_sha256": hashlib.sha256(json.dumps(proved).encode()).hexdigest(),
                }
                original.append(((r, g), left))
                swapped.append(((r, g), right))
        interns = {}
        signature_a, inputs_a = private.paired_signatures(original, interns)
        signature_b, inputs_b = exchange.paired_signatures(swapped, interns)
        assert len(signature_a) == len(signature_b)
        assert signature_a == signature_b, next(
            (i, x, y) for i, (x, y) in enumerate(zip(signature_a, signature_b)) if x != y
        )
        assert inputs_a == inputs_b, [key for key in inputs_a if inputs_a[key] != inputs_b[key]]
        result["by_header"][header] = {
            "route_sha256": hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest(),
            "checks": sum(case["checks"] for row in rows.values() for case in row.values()),
            "external_memory_accesses": len(signature_a),
            "distinct_expression_nodes": len(interns),
            "frame": {
                "original": private.prove_observers([stage for _, stage in original]),
                "exchange": exchange.prove_observers([stage for _, stage in swapped]),
            },
        }
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
