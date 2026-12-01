"""Issue and place the adjusted hash and pointer bit on a supplied calendar."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import chain

from ortools.sat.python import cp_model

from problem import SCRATCH_SIZE, SLOT_LIMITS, VLEN
from scripts.inspect_schedule import Schedule, slot_effects, slot_ints


class Calendar:
    def __init__(self, kernel, graph):
        self.program = kernel["instrs"]
        self.graph = Schedule(graph, kernel)
        self.writes = defaultdict(list)
        self.reads = defaultdict(list)
        self.users = defaultdict(list)
        reaching = {}
        for t, bundle in enumerate(self.program):
            pending = {}
            for engine, slots in bundle.items():
                for j, slot in enumerate(slots):
                    key = (t, engine, j)
                    writes, reads = slot_effects(engine, slot)
                    for arg, (base, width) in enumerate(reads):
                        for word in range(base, base + width):
                            self.reads[word].append(key)
                            if word in reaching:
                                self.users[reaching[word]].append(
                                    (key, arg, base, width, word)
                                )
                    for base, width in writes:
                        for word in range(base, base + width):
                            self.writes[word].append(key)
                            pending[word] = key
            reaching.update(pending)

    def keys(self, op):
        result = []
        for row, _ in self.graph.lowered_of[op["id"]]:
            tick, engine, slot = row["cycle"], row["engine"], slot_ints(row["slot"])
            slots = self.program[tick][engine]
            if slots.count(slot) != 1:
                raise ValueError("ambiguous physical slot")
            result.append((tick, engine, slots.index(slot)))
        return result

    def slot(self, key):
        t, e, j = key
        return self.program[t][e][j]

    def address(self, op):
        return self.graph.values[op["dest"]].addr

    def inputs(self, op):
        return [
            self.graph.ssa[self.graph.values[n].definer]
            for n in self.graph.operand_names(op)
        ]

    def immediate(self, op):
        if op["opcode"] == "vbroadcast":
            (op,) = self.inputs(op)
        return (
            op["srcs"][0].get("Imm")
            if op["opcode"] in ("const", "const_choice")
            else None
        )

    def definition_ticks(self, op):
        lanes = {}
        for key in self.keys(op):
            writes, _ = slot_effects(key[1], self.slot(key))
            for base, width in writes:
                for word in range(base, base + width):
                    lanes[word - self.address(op)] = key[0]
        if set(lanes) != set(range(VLEN)):
            raise ValueError("expected one full vector")
        return lanes

    def consumers(self, op):
        return [r for key in self.keys(op) for r in self.users[key]]

    def owned(self, op, consumers):
        if set(self.graph.readers[op["dest"]]) != {use["id"] for use in consumers}:
            raise ValueError("SSA definition has additional consumers")
        if any(self.graph.readers.get(n) for n in self.graph.values[op["dest"]].lanes):
            raise ValueError("unmatched scalar alias")
        expected = set(chain.from_iterable(self.keys(use) for use in consumers))
        if any(row[0] not in expected for row in self.consumers(op)):
            raise ValueError("physical definition has additional consumers")


@dataclass
class Cone:
    source: dict
    shift: dict
    lazy: dict
    restored: dict
    bit: dict
    select: dict
    fma: dict
    constants: dict


def match(c, fma):
    _, scale, select = c.inputs(fma)
    bit, _, _ = c.inputs(select)
    lazy, one = c.inputs(bit)
    source, shift = c.inputs(lazy)
    if source["opcode"] == ">>":
        source, shift = shift, source
    (restored,) = [
        c.graph.ssa[i]
        for i in c.graph.readers[lazy["dest"]]
        if c.graph.ssa[i]["opcode"] == "^"
    ]
    prior, mask = c.inputs(restored)
    pre_shift, amount = c.inputs(shift)
    if (
        (
            select["opcode"],
            bit["opcode"],
            lazy["opcode"],
            shift["opcode"],
            source["opcode"],
        )
        != ("vselect", "&", "^", ">>", "multiply_add")
        or prior != lazy
        or pre_shift != source
    ):
        raise ValueError("different producer shape")
    if [c.immediate(v) for v in (one, scale, amount, mask)] != [1, 2, 16, 0xB55A4F09]:
        raise ValueError("different arithmetic")
    for producer, consumers in [
        (bit, [select]),
        (select, [fma]),
        (lazy, [bit, restored]),
        (shift, [lazy]),
    ]:
        c.owned(producer, consumers)
    return Cone(
        source,
        shift,
        lazy,
        restored,
        bit,
        select,
        fma,
        dict(mask=mask, amount=amount, one=one),
    )


def allocate(c, jobs, removed, reserved, source_bases):
    """Assign disjoint vector banks, guarding exterior writers and future readers."""
    options = {}
    for name, windows in jobs.items():
        earliest = min(start for start, end in windows)
        latest = max(end for start, end in windows)
        options[name] = []
        for base in range(SCRATCH_SIZE - VLEN + 1):
            if any(abs(base - b) < VLEN for b in source_bases):
                continue
            if any(
                abs(base - b) < VLEN and earliest <= end and start <= latest
                for b, start, end in reserved
            ):
                continue
            for i, (start, last) in enumerate(windows):
                word = base + i
                overwrite = next(
                    (
                        key[0]
                        for key in c.writes[word]
                        if key not in removed and key[0] >= start
                    ),
                    len(c.program) + 1,
                )
                if (
                    overwrite == start
                    or overwrite < last
                    or any(
                        start < key[0] <= overwrite and key not in removed
                        for key in c.reads[word]
                    )
                ):
                    break
            else:
                options[name].append(base)

    def assign(rest, result):
        if not rest:
            return result
        name, *tail = rest
        for base in options[name]:
            if all(abs(other - base) >= VLEN for other in result.values()):
                banks = assign(tail, dict(result, **{name: base}))
                if banks is not None:
                    return banks
        return None

    return assign(sorted(jobs, key=lambda n: len(options[n])), {})


def issue(c, cone, *, serial=False, seconds=3):
    """Find the fewest scalar issues in this cone with its original exterior."""
    nodes = (cone.shift, cone.lazy, cone.restored, cone.bit, cone.select)
    removed = set(chain.from_iterable(c.keys(n) for n in nodes))
    release = Counter((t, engine) for t, engine, j in removed)
    ((fma_tick, _, _),) = c.keys(cone.fma)
    consumers = defaultdict(list)
    for key, arg, base, width, word in c.consumers(cone.restored):
        consumers[word - c.address(cone.restored)].append(key[0])
    if set(consumers) != set(range(VLEN)):
        raise ValueError("unmatched restored-state consumer")
    deadline = [min(min(consumers[i]), fma_tick - 1) for i in range(VLEN)]
    eticks = c.definition_ticks(cone.source)
    model = cp_model.CpModel()
    lane_times = defaultdict(list)
    issues = {}
    by_resource = defaultdict(list)
    source_ticks = {
        source["id"]: c.definition_ticks(source)
        for source in [cone.source, *cone.constants.values()]
    }

    def alive(op, lane, tick):
        written = source_ticks[op["id"]][lane]
        return written < tick and not any(
            written < key[0] < tick and key not in removed
            for key in c.writes[c.address(op) + lane]
        )

    names = ("shift", "first", "state", "bit")
    deps = (
        (("shift", "first"), ("first", "state"), ("state", "bit"))
        if serial
        else (("first", "state"), ("shift", "state"), ("state", "bit"))
    )
    external = {
        "shift": [cone.source, cone.constants["amount"]],
        "first": [cone.source] if serial else [cone.source, cone.constants["mask"]],
        "state": [cone.constants["mask"]] if serial else [],
        "bit": [cone.constants["one"]],
    }
    for name in names:
        for t in range(min(eticks.values()) + 1, fma_tick):
            eligible = [
                i
                for i in range(VLEN)
                if (name == "bit" or t < deadline[i])
                and all(alive(op, i, t) for op in external[name])
            ]
            for engine, groups in [
                ("valu", [tuple(range(VLEN))] if len(eligible) == VLEN else []),
                ("alu", [(i,) for i in eligible]),
            ]:
                capacity = (
                    SLOT_LIMITS[engine]
                    - len(c.program[t].get(engine, ()))
                    + release[t, engine]
                )
                if capacity <= 0:
                    continue
                for group in groups:
                    choice = model.new_bool_var("")
                    issues[name, t, engine, group] = choice
                    by_resource[t, engine].append(choice)
                    for i in group:
                        lane_times[name, i].append((t, choice))
    for (t, eng), variables in by_resource.items():
        model.add(
            sum(variables)
            <= SLOT_LIMITS[eng] - len(c.program[t].get(eng, ())) + release[t, eng]
        )
    for lane in range(VLEN):
        ticks = {}
        for name in names:
            ops = lane_times[name, lane]
            model.add(sum(v for _, v in ops) == 1)
            ticks[name] = sum(t * v for t, v in ops)
        for a, b in deps:
            model.add(ticks[a] < ticks[b])
    model.minimize(
        sum(v for (name, t, eng, group), v in issues.items() if eng == "alu")
    )
    sl = cp_model.CpSolver()
    sl.parameters.num_workers = 1
    sl.parameters.max_time_in_seconds = seconds
    status = sl.solve(model)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return sl.status_name(status), None
    schedule = [key for key, var in issues.items() if sl.value(var)]
    return sl.status_name(status), (removed, consumers, fma_tick, schedule)


def place(c, cone, solution, reserved):
    removed, consumers, fma_tick, schedule = solution
    tick = {(name, i): t for name, t, eng, group in schedule for i in group}
    jobs = {
        name: [
            (
                tick[name, i],
                tick["state", i]
                if name in ("first", "shift")
                else max(tick["bit", i], max(consumers[i]))
                if name == "state"
                else fma_tick,
            )
            for i in range(VLEN)
        ]
        for name in ("first", "shift", "state", "bit")
    }
    banks = allocate(
        c,
        jobs,
        removed,
        reserved,
        [c.address(v) for v in (cone.source, *cone.constants.values())],
    )
    if banks is None:
        return None
    sources = {
        "first": ("^", c.address(cone.source), c.address(cone.constants["mask"])),
        "shift": (">>", c.address(cone.source), c.address(cone.constants["amount"])),
        "state": ("^", banks["first"], banks["shift"]),
        "bit": ("&", banks["state"], c.address(cone.constants["one"])),
    }
    adds = []
    for name, t, engine, lanes in schedule:
        i = lanes[0]
        op, a, b = sources[name]
        adds.append((t, engine, [op, banks[name] + i, a + i, b + i]))
    replacements = {}
    for key, arg, base, width, word in c.consumers(cone.restored):
        if not (
            key[1] in ("alu", "valu")
            and c.address(cone.restored) <= base
            and base + width <= c.address(cone.restored) + VLEN
            and c.slot(key)[arg + 2] == base
        ):
            raise ValueError("unsupported physical restored-state operand")
        repl = replacements.setdefault(key, c.slot(key).copy())
        repl[arg + 2] = banks["state"] + base - c.address(cone.restored)
    (key,) = c.keys(cone.fma)
    replacements[key] = [*c.slot(key)[:4], banks["bit"]]
    reserved.extend(
        (banks[n], min(w[0] for w in jobs[n]), max(w[1] for w in jobs[n])) for n in jobs
    )
    return dict(
        dead=sorted(removed), added=adds, replacements=list(replacements.items())
    )
