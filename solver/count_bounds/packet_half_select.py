"""Refine a typed packet-child cover against a concrete, straight-line ISA calendar.

Two parity chains use eight-word VLOADs starting two words apart. This
refinement holds all outside slots fixed and can insert parent-only bundles.
A final independent whole-memory comparison guards the proposed materialization.
"""

from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass, replace

from verification.packet_layout_frame import compare
from .child_arm_layouts import project
from .providers import Port, Provider, Work


class Unresolved(ValueError):
    pass


def footprint(engine, slot):
    op = slot[0]
    if engine == "alu":
        return (slot[1], 1), ((2, 1), (3, 1))
    if engine == "valu":
        return (slot[1], 8), tuple((pos, 1 if op == "vbroadcast" else 8) for pos in range(2, len(slot)))
    if engine == "load" and op in ("vload", "load", "const"):
        return (slot[1], 8 if op == "vload" else 1), (() if op == "const" else ((2, 1),))
    if engine == "store" and op in ("store", "vstore"):
        return None, ((1, 1), (2, 8 if op == "vstore" else 1))
    if engine == "flow" and op in ("vselect", "select", "add_imm"):
        width = 8 if op == "vselect" else 1
        return (slot[1], width), tuple((pos, width) for pos in range(2, 3 if op == "add_imm" else 5))
    raise Unresolved(f"unsupported physical slot {engine} {op}")


class Calendar:
    def __init__(self, schedule, tape, scratch_size=1536):
        self.tape = tape
        self.defs = {int(op["dest"][1:-2]): op for op in schedule["ssa_ops"] if op.get("dest")}
        self.physical = {op["id"]: op for op in schedule["ops"]}
        self.old, self.slots, self.reads, self.writes = [], {}, {}, {}
        self.uses, self.locations = defaultdict(list), {}
        last = [None] * scratch_size
        touched = set()
        for t, bundle in enumerate(tape):
            self.old.append(tuple(last))
            pending = {}
            for engine, slots in bundle.items():
                for i, slot in enumerate(slots):
                    key = (t, engine, i)
                    self.slots[key] = slot
                    self.locations[t, engine, tuple(slot)] = key
                    output, sources = footprint(engine, slot)
                    self.reads[key] = set()
                    for pos, width in sources:
                        for lane in range(width):
                            addr = slot[pos] + lane
                            self.reads[key].add(addr)
                            self.uses[last[addr]].append((key, pos, width))
                    self.writes[key] = set(range(output[0], sum(output))) if output else set()
                    for addr in self.writes[key]:
                        if addr in pending:
                            raise Unresolved("multiple writes to one scratch word")
                        pending[addr] = (key, addr - output[0])
                    touched.update(self.writes[key] | self.reads[key])
            for addr, value in pending.items():
                last[addr] = value
        self.old.append(tuple(last))
        self.fresh = max(touched, default=-1) + 1
        self.size = scratch_size

    def location(self, op_id):
        op = self.physical[op_id]
        name, *args = op["slot"]
        return self.locations[op["cycle"], op["engine"], (name, *map(int, args))]


def chain_offset(lane):
    return 16 * (lane % 2) + 2 * (lane // 2) + lane % 2


@dataclass
class Region:
    site: object
    gathers: tuple
    arms: tuple
    parent: tuple
    selector: tuple
    incoming: tuple

    def provider(self):
        operands = {Port(str(v), "u32") for v in self.site.incoming}
        operands.update(Port(str(v), "packet-v8") for v in self.site.records)
        operands.add(Port(str(self.site.condition), "predicate-v8"))
        # The local projection omits the common select; this route adds one.
        return Provider(
            f"half-select:{self.site.round}:{self.site.group}",
            tuple(sorted(operands)),
            (Port(str(self.site.output), "mixed-child-v8"),),
            Work(alu=8, flow=1),
        )


def region(cal, site):
    if site.fields != (0, 1) or len(set(site.records)) != 8:
        raise Unresolved("two adjacent child-first fields are required in each distinct packet")
    try:
        gathers = tuple(cal.location(cal.defs[v]["id"]) for v in site.records)
        arms = tuple(cal.location(v) for v in site.arm_ops)
        select = cal.location(site.output)
    except KeyError as e:
        raise Unresolved("SSA and tape bindings differ") from e
    if cal.slots[select][0] != "vselect" or any(cal.slots[k][0] != "vload" for k in gathers):
        raise Unresolved("requires eight packet gathers and an actual native whole-vector select")
    parent, incoming = [], []
    for lane, key in enumerate(gathers):
        side = [
            (field, *reader) for field in range(8) for reader in cal.uses[key, field] if reader[0] not in arms
        ]
        if len(side) != 1 or side[0][3] != 1:
            raise Unresolved("additional side fields or vector readers need preservation")
        field, consumer, pos, _ = side[0]
        if consumer[1] != "alu" or cal.slots[consumer][0] != "^":
            raise Unresolved("unrecognized parent consumer")
        parent.append((field, consumer, pos))
        addr = None
        for arm, field in enumerate(site.fields):
            xor = arms[8 * arm + lane]
            operands = cal.slots[xor]
            if xor[1] != "alu" or operands[0] != "^":
                raise Unresolved("requires scalar fused child operands")
            remaining = [x for x in operands[2:] if cal.old[xor[0]][x] != (key, field)]
            if len(remaining) != 1 or (addr is not None and addr != remaining[0]):
                raise Unresolved("the two arms require different incoming bindings")
            addr = remaining[0]
            if cal.old[xor[0]][addr] != cal.old[select[0] + 1][addr]:
                raise Unresolved("incoming XOR value needs a longer lifetime")
        incoming.append(addr)
    if cal.fresh + 48 > cal.size:
        raise Unresolved("the fixed-calendar backend needs 48 unused scratch words")
    for i in range(6):
        if gathers[i][0] >= gathers[i + 2][0]:
            raise Unresolved("overlap needs reordered VLOADs in this parity chain")
    return Region(site, gathers, arms, tuple(parent), select, tuple(incoming))


def offer_half_select(cal, sites):
    """Augment the ordinary typed cover, retaining its baseline and native recipes.

    A returned half provider still requires a successful physical refinement.
    The caller can fall back to any independently materializable baseline cover.
    """
    sites = tuple(sites)
    baseline, native = project(sites)
    alternatives, bound, unresolved = [], {}, {}
    for site in sites:
        try:
            matched = region(cal, site)
        except Unresolved as exc:
            unresolved[site.round, site.group] = str(exc)
            continue
        provider = matched.provider()
        alternatives.append(provider)
        bound[provider.id] = matched
    return replace(baseline, providers=baseline.providers + tuple(alternatives)), native, bound, unresolved


def parent_domains(cal, r, allow_insert=False):
    """Even ticks are original bundles. Odd ticks are inserted just before the next bundle."""
    ignored = set(r.arms) | {key for _, key, _ in r.parent}
    domains = []
    for lane, (field, key, raw_pos) in enumerate(r.parent):
        original = key[0]
        slot = cal.slots[key]
        dest, other = slot[1], slot[5 - raw_pos]
        start = r.gathers[lane][0]
        word = chain_offset(lane) + field
        deadline = min(
            [original]
            + [
                load[0]
                for j, load in enumerate(r.gathers)
                if j != lane and start <= load[0] and chain_offset(j) <= word < chain_offset(j) + 8
            ]
        )
        times = []
        for t in range(start + 1, deadline + 1):
            if cal.old[t][other] != cal.old[original][other]:
                continue
            foreign = [
                (cycle, engine, i)
                for cycle in range(t, original + 1)
                for engine, slots in cal.tape[cycle].items()
                for i in range(len(slots))
                if (cycle, engine, i) not in ignored
            ]
            if any(
                (q[0] < original and dest in cal.writes[q]) or (q[0] > t and dest in cal.reads[q])
                for q in foreign
            ):
                continue
            times.append(2 * t)
            if allow_insert and not any(q[0] == t and dest in cal.reads[q] for q in foreign):
                times.append(2 * t - 1)
        if not times:
            raise Unresolved("parent operand release or original destination lifetime")
        domains.append(times)
    return domains


def schedule_parents(cal, r, allow_insert=False):
    from ortools.sat.python import cp_model

    domains = parent_domains(cal, r, allow_insert)
    ignored = set(r.arms) | {key for _, key, _ in r.parent}
    model = cp_model.CpModel()
    at = defaultdict(list)
    choices = []
    for lane, times in enumerate(domains):
        row = {t: model.NewBoolVar(f"parent{lane}@{t}") for t in times}
        model.AddExactlyOne(row.values())
        for t, x in row.items():
            at[t].append(x)
        choices.append(row)
    inserted = []
    for tick, ops in at.items():
        if tick % 2:
            active = model.NewBoolVar(f"insert@{tick}")
            model.Add(sum(ops) <= 12 * active)
            inserted.append(active)
        else:
            t = tick // 2
            fixed = sum((t, "alu", i) not in ignored for i in range(len(cal.tape[t].get("alu", ()))))
            model.Add(sum(ops) <= 12 - fixed)
    model.Minimize(sum(inserted))
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    status = solver.Solve(model)
    if status != cp_model.OPTIMAL:
        raise Unresolved(f"parent calendar {solver.StatusName(status)}")
    return tuple(next(t for t, x in row.items() if solver.Value(x)) for row in choices)


def materialize(cal, r, ticks, readout=None):
    """Return a physical realization only after comparing its complete memory frame."""
    if len(ticks) != len(r.parent):
        raise Unresolved("incomplete parent calendar")
    domains = parent_domains(cal, r, allow_insert=True)
    if any(t not in domain for t, domain in zip(ticks, domains)):
        raise Unresolved("invalid parent lifetime or scratch definition")
    code = deepcopy(cal.tape)
    entries = defaultdict(list)
    for lane, ((field, key, pos), t) in enumerate(zip(r.parent, ticks)):
        load = r.gathers[lane]
        base = cal.fresh + chain_offset(lane)
        code[load[0]][load[1]][load[2]][1] = base
        op = code[key[0]][key[1]][key[2]]
        op[pos] = base + field
        entries[t].append(op)
        code[key[0]][key[1]][key[2]] = None
    for t, e, j in r.arms:
        code[t][e][j] = None
    cut, _, j = r.selector
    condition, output = cal.slots[r.selector][2], cal.slots[r.selector][1]
    even, odd = cal.fresh + 32, cal.fresh + 40
    readout = (
        readout
        if readout is not None
        else {"s0": 4 * cut - 1, "s1": 4 * cut, **{f"x{i}": 4 * cut + 1 for i in range(8)}}
    )
    code[cut]["flow"][j] = None
    scheduled = defaultdict(lambda: defaultdict(list))
    for parity, dest in enumerate((even, odd)):
        start = cal.fresh + 16 * parity
        scheduled[readout[f"s{parity}"]]["flow"].append(["vselect", dest, condition, start, start + 1])
    for lane, source in enumerate(r.incoming):
        dest = output + lane
        source_half = (odd if lane % 2 else even) + lane
        scheduled[readout[f"x{lane}"]]["alu"].append(["^", dest, source, source_half])
    result = []
    for t, bundle in enumerate(code):
        if entries[2 * t - 1]:
            result.append({"alu": entries[2 * t - 1]})
        for tick in range(4 * t - 3, 4 * t):
            if tick in scheduled:
                result.append(dict(scheduled.pop(tick)))
        bundle = {e: [v for v in ops if v is not None] for e, ops in bundle.items()}
        if entries[2 * t]:
            bundle.setdefault("alu", []).extend(entries[2 * t])
        for engine, slots in scheduled.pop(4 * t, {}).items():
            bundle.setdefault(engine, []).extend(slots)
        result.append(bundle)
    if scheduled:
        raise Unresolved("readout outside calendar")
    if compare(cal.tape, result, scratch_size=cal.size) != "PROVED":
        raise Unresolved("full physical memory equivalence unresolved")
    return result
