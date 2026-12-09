"""Allocate explicitly versioned physical operands across a fixed issue calendar."""

from collections import Counter, defaultdict, deque
from dataclasses import dataclass

from scripts.research.frozen_region import straight_line_slot_effects
from scripts.research.scratch_version_layout import Component, allocate, scratch_fields


@dataclass
class Operand:
    field: int
    adjust: int
    words: tuple[int | None, ...]
    write: bool


@dataclass
class Instruction:
    tick: int
    engine: str
    slot: list
    operands: list[Operand]

    def word(self, field, lane=0):
        [operand] = [o for o in self.operands if o.field == field]
        return operand.words[lane]


class BindingConflict(ValueError):
    def __init__(self, words, last_phase, chain):
        self.words = words
        self.last_phase = last_phase
        self.chain = chain
        super().__init__(f"simultaneously live versions {words} share a relative component position")


class VersionProgram:
    def __init__(self, tape, size):
        self.instructions = {}
        self.origins = list(range(size))
        self.initial = size
        state = list(range(size))
        for tick, bundle in enumerate(tape):
            writes = {}
            for engine, slots in bundle.items():
                for index, slot in enumerate(slots):
                    dest, sources = straight_line_slot_effects(engine, slot)
                    operands = []
                    for i, (field, adjust) in enumerate(scratch_fields(engine, slot)):
                        begin, width = (dest + sources)[i]
                        is_write = i < len(dest)
                        if is_write:
                            lane = tuple(self.new_word(w) for w in range(begin, begin + width))
                            assert writes.keys().isdisjoint(range(begin, begin + width))
                            writes.update(zip(range(begin, begin + width), lane, strict=True))
                        else:
                            lane = tuple(state[begin : begin + width])
                        operands.append(Operand(field, adjust, lane, is_write))
                    self.instructions[tick, engine, index] = Instruction(tick, engine, list(slot), operands)
            for word, version in writes.items():
                state[word] = version

    def new_word(self, origin):
        version = len(self.origins)
        self.origins.append(origin)
        return version

    def add(self, tick, engine, slot, writes, reads):
        dest, sources = straight_line_slot_effects(engine, slot)
        assert tuple(n for _, n in dest) == tuple(len(group) for group in writes)
        assert tuple(n for _, n in sources) == tuple(len(group) for group in reads)
        operands = [
            Operand(field, adjust, tuple(group), i < len(writes))
            for i, ((field, adjust), group) in enumerate(zip(scratch_fields(engine, slot), writes + reads, strict=True))
        ]
        index = len(self.instructions)
        while (tick, engine, index) in self.instructions:
            index += 1
        self.instructions[tick, engine, index] = Instruction(tick, engine, list(slot), operands)
        return tick, engine, index

    def mask_dead_reads(self):
        """Preserve all memory addresses and potentially faulting operand lanes."""
        live = set()
        required = {}
        source_order = sorted(self.instructions.values(), key=lambda op: op.tick, reverse=True)
        # The version identities already encode simultaneous read-before-write
        # semantics. An input version can only be produced on an earlier tick.
        for inst in source_order:
            outputs = [o for o in inst.operands if o.write]
            unconditional = inst.engine in ("store", "load") or inst.slot[0] in ("//", "cdiv", "%", "<<", ">>")
            if not unconditional:
                [output] = outputs
                width = len(output.words)
                mask = tuple(v in live for v in output.words)
            for operand in inst.operands:
                if operand.write:
                    continue
                if unconditional:
                    words = operand.words
                elif len(operand.words) == 1:
                    words = operand.words if any(mask) else (None,)
                else:
                    assert len(operand.words) == width
                    words = tuple(v if needed else None for v, needed in zip(operand.words, mask, strict=True))
                required[id(operand)] = words
                live.update(v for v in words if v is not None)
        drop = 0
        for inst in self.instructions.values():
            for operand in inst.operands:
                if not operand.write:
                    words = required[id(operand)]
                    drop += sum(a is not None and b is None for a, b in zip(operand.words, words, strict=True))
                    operand.words = words
        return drop

    def phases(self):
        birth, death = {}, {}
        for inst in self.instructions.values():
            for op in inst.operands:
                for v in op.words:
                    if v is None:
                        assert not op.write
                        continue
                    if op.write:
                        assert v not in birth, f"version {v} has two producers"
                        birth[v] = 2 * inst.tick + 1
                    else:
                        death[v] = max(death.get(v, 0), 2 * inst.tick)
        for v in death.keys() - birth.keys():
            if v >= self.initial:
                raise ValueError(f"version {v} is read without a producer")
            birth[v] = 0
        for v, lo in birth.items():
            hi = death.setdefault(v, lo)
            if hi < lo:
                raise ValueError(f"version {v} is last read at phase {hi} before its birth at {lo}")
        return birth, death

    def pressure(self):
        changes = Counter()
        birth, death = self.phases()
        for v, lo in birth.items():
            changes[lo] += 1
            changes[death[v] + 1] -= 1
        pressure, live = {}, 0
        for phase, delta in sorted(changes.items()):
            live += delta
            pressure[phase] = live
        return max((n, phase) for phase, n in pressure.items())

    def resolve(self, size, *, priority=None, collect=False):
        birth, death = self.phases()
        links = defaultdict(dict)
        mounts = defaultdict(list)
        for ref, inst in self.instructions.items():
            for op in inst.operands:
                lanes = [(i, v) for i, v in enumerate(op.words) if v is not None]
                if not lanes:
                    continue
                first, root = lanes[0]
                mounts[root].append((-first, len(op.words) - first - 1))
                for (a, x), (b, y) in zip(lanes, lanes[1:]):
                    links[x][(y, b - a)] = (ref, op.field)
                    links[y][(x, a - b)] = (ref, op.field)

        components, coords = {}, {}
        conflicts = []
        group = {}
        for root in birth:
            if root in group:
                continue
            group[root] = root
            pos = {root: 0}
            pending = [root]
            while pending:
                v = pending.pop()
                for other, delta in links[v]:
                    wanted = pos[v] + delta
                    if other in pos:
                        if pos[other] != wanted:
                            raise ValueError(f"inconsistent contiguous operands at versions {v}, {other}")
                        continue
                    group[other] = root
                    pos[other] = wanted
                    pending.append(other)
            low = min(at + delta for v, at in pos.items() for delta, _ in (mounts[v] or [(0, 0)]))
            high = max(at + delta for v, at in pos.items() for _, delta in (mounts[v] or [(0, 0)]))
            spans = defaultdict(int)
            owners = defaultdict(list)
            preferred = Counter()
            for v, relative in pos.items():
                offset = relative - low
                mask = (1 << (death[v] + 1)) - (1 << birth[v])
                if spans[offset] & mask:
                    old = next(w for other, w in owners[offset] if other & mask)
                    chain = self.binding_chain(v, old, links)
                    err = BindingConflict((old, v), min(death[old], death[v]), chain)
                    if not collect:
                        raise err
                    conflicts.append(err)
                spans[offset] |= mask
                owners[offset].append((mask, v))
                coords[v] = offset
                preferred[self.origins[v] - offset] += mask.bit_count()
            components[root] = Component(max(0, preferred.most_common(1)[0][0]), high - low + 1, dict(spans))
        self.components = components
        if collect:
            return conflicts
        assignment = allocate(self, size, repack_one=True) if priority is None else priority(components, size)
        return {v: assignment[group[v]] + offset for v, offset in coords.items()}

    @staticmethod
    def binding_chain(start, end, links):
        reverse = {start: None}
        q = deque([start])
        while q:
            v = q.popleft()
            if v == end:
                break
            for (following, shift), (ref, field) in links[v].items():
                if following not in reverse:
                    reverse[following] = (v, shift, ref, field)
                    q.append(following)
        trace = []
        node = end
        while node != start:
            earlier, shift, ref, field = reverse[node]
            trace.append((earlier, node, shift, ref, field))
            node = earlier
        return trace[::-1]

    def lower(self, scratch, horizon):
        out = [{} for _ in range(horizon)]
        known = {}
        checked = 0
        rows = defaultdict(list)
        for inst in self.instructions.values():
            rows[inst.tick].append(inst)
        for t in range(horizon):
            pending = {}
            for inst in rows[t]:
                slot = inst.slot.copy()
                for op in inst.operands:
                    lead, first = next(((i, v) for i, v in enumerate(op.words) if v is not None), (0, None))
                    base = 0 if first is None else scratch[first] - lead
                    assert base >= 0
                    slot[op.field] = base - op.adjust
                    for i, v in enumerate(op.words):
                        if v is None:
                            assert not op.write
                            continue
                        word = base + i
                        assert scratch[v] == word
                        if op.write:
                            assert word not in pending
                            pending[word] = v
                        elif known.get(word, -1) != (v if v >= self.initial else -1):
                            raise ValueError(f"changed operand version {v} at tick {t}")
                        else:
                            checked += 1
                out[t].setdefault(inst.engine, []).append(slot)
            known.update(pending)
        return out, checked
