"""Trace the public 861 bank version from each descriptor through both address consumers."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import random

from scripts import lane_role_attribution as roles
from scripts.public_hash_trace import signatures
from upstream.tests import frozen_problem as fp

DIGEST = "e25422b9281428cbde21b50e12606a9d672e9c34ecf706ed186b18c98572b4d4"
MASK = (1 << 32) - 1
C5 = fp.HASH_STAGES[-1][1]


class Trace(roles.TraceMachine):
    def __init__(self, *args):
        super().__init__(*args)
        self.word_values = {self.scratch_init: 0}
        self.load_addresses = {}

    def step(self, instr, core):
        begin = len(self.g.kind)
        previous = core.scratch[:]
        super().step(instr, core)
        for addr, node in enumerate(self.sp):
            if node >= begin:
                self.word_values[node] = core.scratch[addr]
        for node in range(begin, len(self.g.kind)):
            kind = self.g.kind[node]
            if kind == "load":
                _, _, slot_index, lane, opcode, _ = self.g.info[node]
                slot = instr["load"][slot_index]
                self.load_addresses[node] = previous[slot[2] + (lane if opcode == "load_offset" else 0)] + (
                    lane if opcode == "vload" else 0
                )
            elif kind == "store":
                self.word_values[node] = self.mem[self.g.info[node][1]]

    def data(self, node):
        return [p for p, edge in self.g.preds[node] if edge == roles.DATA]

    def address(self, node):
        (writer,) = [p for p, edge in self.g.preds[node] if edge == roles.ADDR]
        return writer

    def describe(self, node):
        g = self.g
        if g.kind[node] == "store":
            _, address, pc, si, lane, opcode, (tick, _) = g.info[node]
        elif g.kind[node] == "load":
            pc, _, si, lane, opcode, (tick, _) = g.info[node]
            address = self.load_addresses[node]
        elif g.kind[node] in ("alu", "valu", "flow"):
            pc, _, si, lane, opcode, (tick, _) = g.info[node]
            address = None
        elif g.kind[node] in ("const",):
            return dict(node=node, kind=g.kind[node], value=self.word_values.get(node))
        else:
            return dict(node=node, kind=g.kind[node], info=g.info[node])
        return dict(
            node=node,
            kind=g.kind[node],
            pc=pc,
            slot=si,
            lane=lane,
            opcode=opcode,
            tick=tick,
            address=address,
            value=self.word_values.get(node),
        )

    def upstream(self, node):
        if self.g.kind[node] != "load":
            raise ValueError(("not a load", self.describe(node)))
        (store,) = self.data(node)
        if self.g.kind[store] != "store":
            raise ValueError(("not sourced from store", self.describe(node), self.describe(store)))
        (payload,) = self.data(store)
        return store, payload

    def node_operand(self, token, value):
        candidates = [p for p in self.data(token) if self.word_values[p] == value]
        if len(candidates) != 1:
            raise ValueError(
                ("ambiguous node operand", self.describe(token), value, [self.describe(p) for p in candidates])
            )
        return candidates[0]

    def selected_load(self, node):
        if self.g.kind[node] == "load":
            return node
        if self.g.kind[node] == "flow" and self.g.info[node][4] in ("select", "vselect"):
            (cond,) = [p for p, edge in self.g.preds[node] if edge == roles.COND]
            yes, no = self.data(node)
            return self.selected_load(yes if self.word_values[cond] else no)
        if self.g.kind[node] in ("alu", "valu") and self.g.info[node][4] == "^":
            a, b = self.data(node)
            if self.word_values[a] == C5:
                return self.selected_load(b)
            if self.word_values[b] == C5:
                return self.selected_load(a)
        raise ValueError(("cannot recover node from", self.describe(node)))


def study(program, seed):
    random.seed(seed)
    forest = fp.Tree.generate(10)
    inp = fp.Input.generate(forest, 256, 16)
    memory = fp.build_mem_image(forest, inp)
    expected, output = signatures(forest, inp)
    roles.extra_signatures(forest, inp, expected)
    tree, idx, val = memory[4:7]
    layout = lambda a: "header" if a < tree else "tree" if a < idx else "indices" if a < val else "values"
    m = Trace(memory, program, layout, expected)
    m.run()
    assert m.cycle == 861 and m.mem[val : val + 256] == output
    reference = {}
    list(fp.reference_kernel2(memory[:], reference))
    tags = {}
    for node, names in m.sigs.items():
        for label, r, item in names:
            if r not in (5, 6, 7, 8, 9) or label not in (
                "node true and raw",
                "node lazy and encoded",
                "node lazy and raw",
            ):
                continue
            value = reference[r, item, "node_val"] ^ (C5 if label == "node lazy and encoded" else 0)
            actual = m.selected_load(m.node_operand(node, value))
            old = tags.setdefault((r, item), actual)
            assert old == actual, (r, item, m.describe(actual), m.describe(old))
    assert len(tags) == 5 * 256
    writes = {}
    for node, kind in enumerate(m.g.kind):
        if kind == "store":
            writes.setdefault(m.g.info[node][1], []).append(node)
    cases = []
    for i in range(256):
        r7_node = tags[7, i]
        r7_address = m.address(r7_node)
        r7_save, r7_field = m.upstream(r7_address)
        r9_node = tags[9, i]
        r9_address = m.address(r9_node)
        assert m.g.info[r9_address][4] == "-"
        r9_selected, r9_rank = m.data(r9_address)
        r9_save, r9_field = m.upstream(r9_rank)
        r5_node = tags[5, i]
        r6_node = tags[6, i]
        r8_node = tags[8, i]
        r6_save, r6_field = m.upstream(r6_node)
        lo, hi = m.g.info[r6_node][5][0], m.g.info[r7_address][5][0]
        exchange = []
        for write in writes[m.load_addresses[r7_address]]:
            outcome = m.describe(write)
            if lo <= outcome["tick"] < hi:
                outcome["word_source"] = m.describe(m.data(write)[0])
                outcome["addr_source"] = m.describe(m.address(write))
                exchange.append(outcome)
        idx5, idx6, idx7, idx9 = (reference[r, i, "idx"] for r in (5, 6, 7, 9))
        early, late = idx6 - (2 * idx5 + 1), idx7 - (2 * idx6 + 1)
        suffix = idx9 - (4 * idx7 + 3)
        assert m.g.info[r7_field][3] == 5 - 2 * late + early
        assert r7_address == r9_rank
        assert m.load_addresses[r6_node] == m.load_addresses[r7_address]
        assert m.g.info[r7_node][5] == m.g.info[r8_node][5]
        assert m.word_values[r7_address] == tree + 507 - 4 * (idx7 - 127)
        assert m.word_values[r9_selected] == 2 * tree + 507 + 511 - 3 + suffix
        assert m.word_values[r9_address] == tree + idx9 - 3
        case = dict(
            i=i,
            idx={r: reference[r, i, "idx"] for r in (5, 6, 7, 8, 9)},
            r5=m.describe(r5_node),
            r6=m.describe(r6_node),
            p6save=m.describe(r6_save),
            p6field=m.describe(r6_field),
            exchange=exchange,
            r7=m.describe(r7_node),
            r8=m.describe(r8_node),
            r9=m.describe(r9_node),
            p7=m.describe(r7_address),
            p7save=m.describe(r7_save),
            p7field=m.describe(r7_field),
            p9=m.describe(r9_address),
            p9select=m.describe(r9_selected),
            p9rank=m.describe(r9_rank),
            p9save=m.describe(r9_save),
            p9field=m.describe(r9_field),
            rank_same_reload=r7_address == r9_rank,
            rank_same_store=r7_save == r9_save,
            rank_same_field=r7_field == r9_field,
            rank_same_reload_issue=m.g.info[r7_address][5] == m.g.info[r9_rank][5],
            rank_same_source_issue=m.g.info[r7_field][5] == m.g.info[r9_field][5],
            p7_store_addr=m.describe(m.address(r7_save)),
            p9_store_addr=m.describe(m.address(r9_save)),
            p7_reload_addr=m.describe(m.address(r7_address)),
            p9_reload_addr=m.describe(m.address(r9_rank)),
            p9_select_sources=[m.describe(p) for p, _ in m.g.preds[r9_selected]],
        )
        cases.append(case)
    return cases


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("kernel", type=Path)
    p.add_argument("--seed", type=int, default=1)
    args = p.parse_args()
    program = json.loads(args.kernel.read_bytes())["instrs"]
    assert sha256(json.dumps(program, separators=(",", ":")).encode()).hexdigest() == DIGEST
    print(json.dumps(study(program, args.seed), indent=2))


if __name__ == "__main__":
    main()
