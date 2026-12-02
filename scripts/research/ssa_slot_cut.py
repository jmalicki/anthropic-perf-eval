"""Account for a semantic cut on a witnessed straight-line SSA lowering.

The kernel supplies physical slots and scratch RAW edges. The scheduler export
supplies SSA labels and retained memory RAW edges. Callers choose the fixed
roots, the nodes at which to stop walking, and any additional required effects.
"""

from collections import defaultdict
from dataclasses import dataclass

from problem import SLOT_LIMITS, VLEN
from scripts.inspect_schedule import Schedule, slot_effects, slot_ints

CAPACITY = {engine: cap for engine, cap in SLOT_LIMITS.items() if engine != "debug"}
FLOW_DATA = {"add_imm", "select", "vselect"}


@dataclass(frozen=True)
class Cut:
    retained: set
    replacement: set
    unused: set
    imports: set
    exports: set


def backward_reach(parents, roots, stop=()):
    """Return the backwards cone and edges crossing into it from stop nodes."""
    stop = set(stop)
    seen, crossings = set(), set()
    stack = list(set(roots) - stop)
    while stack:
        node = stack.pop()
        if node in seen:
            continue
        seen.add(node)
        for parent in parents[node]:
            if parent in stop:
                crossings.add((parent, node))
            else:
                stack.append(parent)
    return seen, crossings


def backward_cut(parents, frozen, boundary, *, effects=()):
    """Partition an issued DAG and report crossings as (producer, consumer).

    Every node is counted once. A producer shared by a frozen and a replaceable
    consumer stays frozen unless it is itself an explicit replacement output.
    """
    frozen, boundary, effects = set(frozen), set(boundary), set(effects)
    if frozen & (boundary | effects) or effects - boundary:
        raise ValueError("fixed and replaceable roots must be disjoint; effects must be replaceable")
    if (frozen | boundary) - parents.keys():
        raise ValueError("unknown root or boundary slot")
    retained, exports = backward_reach(parents, frozen, boundary)
    roots = effects | {producer for producer, _ in exports}
    replacement, imports = backward_reach(parents, roots, retained)
    return Cut(retained, replacement, parents.keys() - retained - replacement, imports, exports)


class IssuedGraph:
    """Bind every scheduled slot and trace the physical word versions it reads."""

    def __init__(self, kernel, source):
        model = Schedule(source, kernel)
        if len(model.ssa) != len(source["ssa_ops"]):
            raise ValueError("duplicate SSA id")
        self.model = model
        self.slots = {}
        physical = defaultdict(list)
        for tick, bundle in enumerate(kernel["instrs"]):
            for engine, slots in bundle.items():
                if engine == "debug":
                    continue
                if engine not in CAPACITY or len(slots) > CAPACITY[engine]:
                    raise ValueError(f"bad issue capacity at tick {tick} on {engine}")
                for index, slot in enumerate(slots):
                    if engine == "flow" and slot[0] not in FLOW_DATA:
                        raise ValueError("only straight-line graded tapes are supported")
                    key = (tick, engine, index)
                    self.slots[key] = slot
                    physical[tick, engine, tuple(slot)].append(key)
        self.owner = {}
        self.by_owner = defaultdict(list)
        for index, row in enumerate(model.lowered):
            if row["engine"] == "debug":
                continue
            signature = row["cycle"], row["engine"], tuple(slot_ints(row["slot"]))
            matches = physical.pop(signature, ())
            if len(matches) != 1:
                raise ValueError(f"lowered row has no unique physical slot: {signature}")
            (key,) = matches
            owner, _ = model.owner[index]
            self.owner[key] = owner
            self.by_owner[owner].append(key)
        if physical:
            raise ValueError("physical slots missing from the lowered schedule")

        self.parents = {key: set() for key in self.slots}
        self.scratch = defaultdict(set)
        reaching = {}
        for tick, bundle in enumerate(kernel["instrs"]):
            pending = {}
            for engine in CAPACITY:
                for index, slot in enumerate(bundle.get(engine, ())):
                    key = (tick, engine, index)
                    writes, reads = slot_effects(engine, slot)
                    for base, count in reads:
                        for word in range(base, base + count):
                            if word in reaching:
                                parent = reaching[word]
                                self.parents[key].add(parent)
                                self.scratch[parent, key].add(word)
                    for base, count in writes:
                        for word in range(base, base + count):
                            if word in pending:
                                raise ValueError(f"two writes to scratch {word} at tick {tick}")
                            pending[word] = key
            reaching.update(pending)

        self.memory = set()
        for owner, op in model.ssa.items():
            for edge in op.get("mem_deps", ()):
                if edge["kind"] != "raw":
                    continue
                loads = self.by_owner[owner]
                stores = self.by_owner[edge["source"]]
                if len(loads) != 1 or len(stores) != 1:
                    raise ValueError(f"non-atomic memory RAW edge at SSA operation {owner}")
                (load,), (store,) = loads, stores
                if store[1] != "store" or load[1] != "load" or store[0] >= load[0]:
                    raise ValueError(f"invalid store/load dependencies at SSA operation {owner}")
                self.memory.add((store, load))
                self.parents[load].add(store)

    def region(self, key):
        return self.model.ssa.get(self.owner[key], {}).get("region") or {}

    def reconstruct(self, kernel, cut):
        """Reassemble the witnessed calendar by slot coordinates."""
        bundles = [
            {engine: slots if engine == "debug" else {} for engine, slots in b.items()} for b in kernel["instrs"]
        ]
        groups = (cut.retained, cut.replacement, cut.unused)
        if set().union(*groups) != self.slots.keys() or sum(map(len, groups)) != len(self.slots):
            raise ValueError("cut is not an exhaustive partition of the tape")
        for group in groups:
            for key in sorted(group):
                tick, engine, index = key
                bundles[tick].setdefault(engine, {})[index] = self.slots[key]
        for bundle in bundles:
            for engine, slots in list(bundle.items()):
                if engine != "debug":
                    bundle[engine] = [slots[i] for i in range(len(slots))]
        return {**kernel, "instrs": bundles}


def work(keys):
    totals = dict.fromkeys(CAPACITY, 0)
    for _, engine, _ in keys:
        totals[engine] += 1
    return {**totals, "arith": totals["alu"] + VLEN * totals["valu"]}
