"""Project native packet child consumers into typed Stage 1 alternatives.

Local work omits the common select, pointer setup and surrounding graph.
The bank options require a native lifetime certificate and a fitting allocation.
"""

from collections import defaultdict
from dataclasses import dataclass

from .providers import Port, Problem, Provider, Work, validate_cover


@dataclass(frozen=True)
class PacketChild:
    round: int
    group: int
    output: int
    condition: int
    records: tuple[int, ...]
    incoming: tuple[int, ...]
    fields: tuple[int, int]
    arm_ops: tuple[int, ...]


def _sources(op):
    return tuple(source["VReg"]["id"] for source in op["srcs"] if "VReg" in source)


def discover(schedule):
    """Recover the same original record and same XOR operand on both arms of every lane."""
    ops = schedule["ssa_ops"]
    groups = {int(k): tuple(v) for k, v in schedule["vector_group_lanes"].items()}
    parent = {}
    for base, words in groups.items():
        for i, word in enumerate(words):
            if word in parent:
                raise ValueError("ambiguous scalar lane ownership")
            parent[word] = base, i
    declared = {op["id"]: int(op["dest"][1:-2]) for op in ops if op.get("dest")}
    readers = defaultdict(set)
    for op in ops:
        dependencies = (declared[d] for d in op.get("dep_ids", ()) if d in declared)
        for operand in (*_sources(op), *dependencies):
            readers[operand].add(op["id"])
            for word in groups.get(operand, ()):
                readers[word].add(op["id"])
    # Some scheduler captures omit auxiliary operands. Reject annotated uses
    # involving keep-live or debug pinning rather than assuming removability.
    for op in ops:
        if op.get("keep_live") or op.get("trace_id") is not None:
            return []

    defs = {int(op["dest"][1:-2]): op for op in ops if op.get("dest")}

    def xor_inputs(v):
        op = defs.get(v)
        if op is None or op["engine"] != "alu" or op["opcode"] != "^":
            return ()
        return _sources(op)

    def lane_pair(a, b):
        left, right = xor_inputs(a), xor_inputs(b)
        shared = set(left).intersection(right)
        if len(set(left)) != 2 or len(set(right)) != 2 or len(shared) != 1:
            return None
        (value,) = shared
        (la,) = (v for v in left if v != value)
        (lb,) = (v for v in right if v != value)
        if la not in parent or lb not in parent:
            return None
        rec, ia = parent[la]
        other, ib = parent[lb]
        if rec != other or (defs.get(rec) or {}).get("opcode") != "vload" or ia == ib:
            return None
        return rec, value, ia, ib

    sites = []
    for op in ops:
        region = op.get("region") or {}
        if op["opcode"] not in ("select_choice", "vselect") or region.get("kind") != "node_xor":
            continue
        operands = _sources(op)
        if len(operands) != 3:
            continue
        bit, left, right = operands
        if len(groups.get(left, ())) != 8 or len(groups.get(right, ())) != 8:
            continue
        words = groups[left] + groups[right]
        if len(set(words)) != 16 or any(readers[w] != {op["id"]} for w in words):
            continue
        rows = [lane_pair(a, b) for a, b in zip(groups[left], groups[right])]
        if any(row is None for row in rows):
            continue
        fields = {row[2:] for row in rows}
        if len(fields) == 1 and region.get("group") is not None and region.get("round") is not None:
            sites.append(
                PacketChild(
                    region["round"],
                    region["group"],
                    op["id"],
                    bit,
                    tuple(row[0] for row in rows),
                    tuple(row[1] for row in rows),
                    fields.pop(),
                    tuple(defs[w]["id"] for w in words),
                )
            )
    return sites


def project(sites):
    """Return the count relaxation and its materialization map for chosen disjoint sites."""
    inputs, outputs, providers, baseline, recipes = set(), [], [], [], {}
    owned = set()
    for site in sites:
        footprint = set(site.arm_ops) | {site.output}
        if len(footprint) != 17 or owned.intersection(footprint):
            raise ValueError("packet child providers require disjoint, complete XOR/select footprints")
        owned.update(footprint)
        prefix = f"packet-child:{site.round}:{site.group}"
        output = Port(str(site.output), "mixed-child-v8")
        operands = tuple(
            sorted(
                {Port(str(v), "u32") for v in site.incoming}
                | {Port(str(v), "packet-v8") for v in site.records}
                | {Port(str(site.condition), "predicate-v8")}
            )
        )
        inputs.update(operands)
        outputs.append(output)
        for mask in range(4):
            packed = mask.bit_count()
            work = (
                Work(alu=16, valu=0) if mask == 0 else Work(alu=8 * (2 - packed), valu=1, store=8 * packed, load=packed)
            )
            name = f"{prefix}:{mask}"
            providers.append(Provider(name, operands, (output,), work))
            recipes[name] = (site.round, site.group, mask)
            if mask == 0:
                baseline.append(name)
    problem = Problem(tuple(sorted(inputs)), tuple(outputs), tuple(providers), tuple(baseline))
    return problem, recipes


def materialize(problem, recipes, cover):
    """The native pass rechecks exclusive ownership and the physical memory lease."""
    validate_cover(problem, cover)
    return {"child_arm_banks": [recipes[k] for k in cover if recipes[k][2]]}


def retained_packet_order(starts, live_fields, width):
    """Return a legal write order, or None, for fixed overlapping scratch placements.

    Each producer writes a full packet once. All specified words must still
    contain that packet's field after every producer has issued.
    """
    if type(width) is not int or width < 1 or len(starts) != len(live_fields):
        raise ValueError("invalid packet width or field rows")
    pending = {i: set() for i in range(len(starts))}
    for i, (start, fields) in enumerate(zip(starts, live_fields)):
        if type(start) is not int or start < 0:
            raise ValueError("invalid packet base")
        for field in fields:
            if type(field) is not int or not 0 <= field < width:
                raise ValueError("field outside packet")
            word = start + field
            for j, base in enumerate(starts):
                if i != j and base <= word < base + width:
                    pending[i].add(j)
    order = []
    while pending:
        available = [i for i, predecessors in pending.items() if not predecessors]
        if not available:
            return None
        for i in available:
            del pending[i]
        for predecessors in pending.values():
            predecessors.difference_update(available)
        order.extend(available)
    return tuple(order)
