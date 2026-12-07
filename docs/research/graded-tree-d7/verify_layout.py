"""Relate every demanded native memory read to its moved physical supplier."""

from collections import defaultdict

from geometry import s
from scripts.research.affine_select_repack import affine_terms, issue, phased_slots
from scripts.research.constant_issue_repair import checked_layouts, checked_ops
from scripts.research.frame_provenance import Word, bundle_effect, commit, constant
from verification.kernel_dataflow import _WrittenMemory
from verification.memory_alias import AliasTerms
from verification.scratch_lane_demand import load_demand

META = {"forest_height": 10, "batch_size": 256, "rounds": 16}


class AddressTerms(AliasTerms):
    def __init__(self):
        super().__init__()
        self.affine = affine_terms(self)

    def select(self, cond, yes, no):
        value = super().select(cond, yes, no)
        if self.defs[value][0] != "sel":
            return value
        yes_form = self.affine(yes)
        no_form = self.affine(no)
        bias = no_form[0]

        def relative(form):
            value = self.const(form[0] - bias)
            for atom, weight in form[1]:
                summand = atom if weight == 1 else self.binop("*", atom, self.const(weight))
                value = self.binop("+", value, summand)
            return value

        inner = super().select(cond, relative(yes_form), relative(no_form))
        return self.binop("+", inner, self.const(bias))

    def fma(self, a, b, c):
        folded = super().fma(a, b, c)
        if self.defs[folded][0] != "fma":
            return folded
        product = self.binop("*", min(a, b), max(a, b))
        return self.binop("+", product, c)


def abstract(tape, h, observe):
    slab = h + 2047
    fields = [16, 2047, 256, 10, h, slab, slab + 256, slab + 512][:h]
    memory = [constant(x) for x in fields] + [Word(origin=i) for i in range(h, slab + 512)]
    memory[slab : slab + 256] = [constant(0)] * 256
    scratch = [constant(0)] * 1536
    for tick, bundle in enumerate(tape):
        observe(tick, scratch, memory)
        commit(bundle_effect(bundle, scratch, memory, tick=tick), scratch, memory)


def verify(before, after, old_to_new, kinds, bank_offsets):
    old_masks = load_demand(before)
    by_old = defaultdict(list)
    by_new = defaultdict(list)
    for prior, dst in old_to_new.items():
        t, engine, i = prior
        if engine != "load" or before[t][engine][i][0] == "const":
            continue
        assert dst[1] == engine
        kind = kinds.get(prior, "raw")
        mask = old_masks[t, before[t][engine][i][1]]
        mask &= {"d3": 7, "d5": 31, "d7": 224}.get(kind, 255)
        if not mask:
            continue
        row = prior, dst, kind, mask
        by_old[t].append(row)
        by_new[dst[0]].append(row)

    def load(tape, ref):
        t, e, i = ref
        return tape[t][e][i]

    def narrowed(prior, actual):
        return load(before, prior)[0] == "vload" and load(after, actual)[0] == "load"

    for layout in checked_layouts(META):
        h = layout.forest_p
        slab = h + 2047
        p7_delta = (h - 1) - s.anchor
        phase = {}
        unknown = set()

        def take(t, scratch, memory):
            for prior, _, _, mask in by_old[t]:
                old = load(before, prior)
                addrs = scratch[old[2]].values
                assert addrs
                lanes = tuple(i for i in range(8 if old[0] == "vload" else 1) if mask & (1 << i))
                phase[prior] = {p: tuple(memory[p + i] for i in lanes) for p in addrs}, lanes

        abstract(before, h, take)

        def shift(prior, kind):
            if kind in ("d3", "d5"):
                return 2032
            if kind == "d7":
                return p7_delta
            if kind == "bank":
                pos, target = bank_offsets[prior]
                return slab + target - (h + pos)
            return 0

        count = defaultdict(int)

        def check(t, scratch, memory):
            for prior, actual, kind, _ in by_new[t]:
                op = load(after, actual)
                expected, lanes = phase[prior]
                addrs = scratch[op[2]].values
                delta = shift(prior, kind)
                scalar = narrowed(prior, actual)
                if scalar:
                    assert kind == "raw" and lanes == (7,)
                address_delta = delta + (7 if scalar else 0)
                assert addrs == {a + address_delta for a in expected}, (
                    prior,
                    actual,
                    kind,
                    delta,
                    len(expected),
                    len(addrs),
                    sorted(expected)[:4],
                    sorted(addrs)[:4],
                )
                count[kind] += len(expected)
                for p, items in expected.items():
                    for lane, old in zip(lanes, items, strict=True):
                        new = memory[p + delta + lane]
                        if kind == "bank":
                            assert old.values and new.values == {a + p7_delta for a in old.values}, (
                                prior,
                                lane,
                                old,
                                new,
                            )
                        elif kind == "d5" and lane in (3, 4):
                            assert old.const is not None and new.const == old.const + p7_delta, (prior, lane, old, new)
                        elif old.origin is None and old.const is None:
                            unknown.add((prior, lane))
                        else:
                            assert old == new, (prior, actual, kind, p, lane, old, new)

        abstract(after, h, check)
        assert not unknown, sorted(unknown)[:12]

        terms = AddressTerms()
        affine = terms.affine
        original_memory = _WrittenMemory(terms, layout.header())
        scratch = [terms.const(0)] * 1536
        prior_addr, prior_lane = {}, {}
        ops = checked_ops(META | {"instrs": before})
        bundles = dict(phased_slots(ops, [n.cycle for n in ops]))
        for t in range(len(before)):
            for prior, _, _, _ in by_old[t]:
                prior_addr[prior] = scratch[load(before, prior)[2]]
            issue(terms, original_memory, scratch, bundles.get(t, ()))
            for prior, _, _, _ in by_old[t]:
                prior_lane[prior] = scratch[load(before, prior)[1] : load(before, prior)[1] + 8]
        candidate_memory = _WrittenMemory(terms, layout.header())
        scratch = [terms.const(0)] * 1536
        ops = checked_ops(META | {"instrs": after})
        bundles = dict(phased_slots(ops, [n.cycle for n in ops]))
        for t in range(len(after)):
            for prior, actual, kind, _ in by_new[t]:
                delta = shift(prior, kind) + (7 if narrowed(prior, actual) else 0)
                expected = terms.binop("+", prior_addr[prior], terms.const(delta))
                found = scratch[load(after, actual)[2]]
                assert affine(expected) == affine(found), (
                    prior,
                    actual,
                    kind,
                    [(n, terms.defs[n]) for _, pairs in (affine(expected), affine(found)) for n, _ in pairs][:6],
                )
            issue(terms, candidate_memory, scratch, bundles.get(t, ()))
            # After proving the address relation and exact data field of
            # every read, normalize equivalent syntax under the two layouts.
            for prior, actual, kind, _ in by_new[t]:
                actual_dest = load(after, actual)[1]
                for lane in phase[prior][1]:
                    v = prior_lane[prior][lane]
                    if kind == "bank" or kind == "d5" and lane in (3, 4):
                        v = terms.binop("+", v, terms.const(p7_delta))
                    if kind == "bank":
                        assert affine(v) == affine(scratch[actual_dest + lane]), (prior, lane)
                    scratch[actual_dest + (0 if narrowed(prior, actual) else lane)] = v
        for address in range(slab + 256, slab + 512):
            word = terms.const(address)
            assert original_memory.load(word) == candidate_memory.load(word), (h, address)
        print("exact symbolic final Values", h, dict(count), flush=True)
