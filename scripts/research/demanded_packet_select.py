"""Lay out and schedule a native VSELECT for a packet fragment's demanded lanes."""

from collections import Counter, defaultdict
from dataclasses import dataclass

from ortools.sat.python import cp_model

from scripts.research.frozen_region import FrozenRegion, ScratchPort
from upstream.tests.frozen_problem import SCRATCH_SIZE, VLEN


@dataclass(frozen=True)
class PacketLane:
    pointer: ScratchPort
    state: ScratchPort
    predicate: ScratchPort
    root: ScratchPort
    child: ScratchPort
    load: tuple[int, str, int]

    @property
    def load_issue(self):
        return self.load[0]


@dataclass(frozen=True)
class SelectView:
    dest: int
    predicate: int
    offsets: tuple[int, ...]


def select_views(predicate_words, dest_words, *, width=VLEN, scratch_size=SCRATCH_SIZE):
    """Find full-width views in which each demanded input and output share a lane."""
    if (not dest_words or len(predicate_words) != len(dest_words)
            or len(set(dest_words)) != len(dest_words)):
        return
    delta = predicate_words[0] - dest_words[0]
    if any(predicate - dest != delta
           for predicate, dest in zip(predicate_words, dest_words, strict=True)):
        return
    for base in range(max(0, max(dest_words) - width + 1), min(dest_words) + 1):
        if min(base, base + delta) >= 0 and max(base, base + delta) + width <= scratch_size:
            yield SelectView(base, base + delta, tuple(word - base for word in dest_words))


def _reserve_issue(model, intervals, engine, clock, name):
    intervals[engine].append(model.new_fixed_size_interval_var(clock, 1, name))


def _within(model, clock, port):
    model.add(clock >= port.first_issue)
    model.add(clock <= port.last_issue)


def _pin_hazards(model, lanes, roots, select, view):
    """Preserve the original version order when physical ABI ports alias."""
    writes = defaultdict(list)
    inputs = [(lane.pointer, lane.load_issue) for lane in lanes]
    inputs += [(lane.state, clock) for lane, clock in zip(lanes, roots, strict=True)]
    inputs += [(lane.predicate, select) for lane in lanes]
    for lane, clock in zip(lanes, roots, strict=True):
        writes[lane.root.word].append((lane.root.producer, clock, max(ref[0] for ref in lane.root.readers)))
    select_ref, = {lane.child.producer for lane in lanes}
    last_reads = {lane.child.word: max(ref[0] for ref in lane.child.readers) for lane in lanes}
    for word in range(view.dest, view.dest + VLEN):
        writes[word].append((select_ref, select, last_reads.get(word, 0)))
    for port, read in inputs:
        for origin, write, _ in writes[port.word]:
            if port.producer is not None and origin[0] < port.producer[0]:
                model.add(write < port.producer[0])
            else:
                model.add(write >= read)
    for updates in writes.values():
        ordered = sorted(updates, key=lambda entry: entry[0])
        for (_, early, last_read), (_, late, _) in zip(ordered, ordered[1:]):
            model.add(late >= early + 1)
            model.add(late >= last_read)


def write_safe_select_issues(region, lanes, view, allowed):
    # Include all destination lanes, even when no value is demanded from them.
    # At a dead lane, a write may consume only an unobserved scratch version.
    live_through = {lane.child.word: max(ref[0] for ref in lane.child.readers) for lane in lanes}
    for word in range(view.dest, view.dest + VLEN):
        last_read = live_through.get(word, 0)
        blocked = tuple(region.outside_lifetimes(word))
        allowed = [tick for tick in allowed if all(
            max(tick + 1, last_read) < first or tick + 1 > last
            for first, last in blocked
        )]
        if not allowed:
            return [], word

    return allowed, None


def _solve_view(region, lanes, view, bases, caps, seconds, fields):
    left, right, root = fields
    window = region.window
    model = cp_model.CpModel()
    scratch = model.new_int_var_from_domain(cp_model.Domain.from_values(bases), "packet_view")
    earliest = max(window.start, *(max(lane.load_issue + 1, lane.predicate.first_issue,
                                       lane.child.first_issue) for lane in lanes))
    latest = min(window.stop - 1, *(min(lane.predicate.last_issue, lane.child.last_issue)
                                    for lane in lanes))
    allowed = list(range(earliest, latest + 1))
    if not allowed:
        return {"status": "NO_COMMON_SELECT_CYCLE"}, None

    allowed, blocked_word = write_safe_select_issues(region, lanes, view, allowed)
    if not allowed:
        return {"status": "OUTSIDE_SCRATCH_CONFLICT", "word": blocked_word}, None

    select = model.new_int_var_from_domain(cp_model.Domain.from_values(allowed), "select")
    end = model.new_int_var(window.start + 1, window.stop, "end")
    model.add(end >= select + 1)
    intervals = defaultdict(list)
    _reserve_issue(model, intervals, "flow", select, "select")

    roots = []
    for i, lane in enumerate(lanes):
        issue = lane.load_issue
        if not (window.start <= issue < window.stop and lane.pointer.first_issue <= issue <= lane.pointer.last_issue):
            return {"status": "PACKET_READ_OUTSIDE_WINDOW", "word": lane.pointer.word}, None
        _reserve_issue(model, intervals, "load", issue, f"packet:{i}")
        result = model.new_int_var(window.start, window.stop - 1, f"root:{i}")
        _reserve_issue(model, intervals, "alu", result, f"root:{i}")
        model.add(end >= result + 1)
        model.add(result >= issue + 1)
        _within(model, result, lane.root)
        _within(model, result, lane.state)
        roots.append(result)

    # Translation of the whole view leaves packet-to-packet overlap unchanged.
    # Check all full-width writes, and protect the three demanded fields until
    # their last reads. A later load may overwrite them in their reader's bundle.
    for i, (lane, offset) in enumerate(zip(lanes, view.offsets, strict=True)):
        for other, other_offset in zip(lanes, view.offsets, strict=True):
            if lane is other or abs(other_offset - offset) >= VLEN:
                continue
            if lane.load_issue == other.load_issue:
                return {"status": "SAME_BUNDLE_PACKET_WRITE_COLLISION"}, None
            if lane.load_issue < other.load_issue:
                if any(other_offset <= offset + field < other_offset + VLEN for field in (left, right)):
                    model.add(select <= other.load_issue)
                if other_offset <= offset + root < other_offset + VLEN:
                    model.add(roots[i] <= other.load_issue)

    _pin_hazards(model, lanes, roots, select, view)
    window.add_capacity(model, intervals, caps)
    model.minimize(end * SCRATCH_SIZE + scratch)
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = seconds
    solver.parameters.num_workers = 1
    status = solver.solve(model)
    report = {"status": solver.status_name(status), "write_safe_select_issues": allowed}
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return report, None

    arm = solver.value(scratch)
    packet_bases = [arm + offset - left for offset in view.offsets]
    root_issues = [solver.value(clock) for clock in roots]
    select_issue = solver.value(select)
    code = [(lane.load_issue, "load", ("vload", base, lane.pointer.word))
            for lane, base in zip(lanes, packet_bases, strict=True)]
    code += [(pc, "alu", ("^", lane.root.word, lane.state.word, base + root))
             for lane, base, pc in zip(lanes, packet_bases, root_issues, strict=True)]
    code.append((select_issue, "flow", ("vselect", view.dest, view.predicate, arm + right - left, arm)))
    return {
        **report, "packet_bases": packet_bases, "root_issues": root_issues,
        "select_issue": select_issue, "select_sources": [arm + right - left, arm],
        "last_issue": solver.value(end) - 1, "span": solver.value(end) - window.start,
        "packet_scratch_words": len({word for base in packet_bases for word in range(base, base + VLEN)}),
    }, code


def packet_view_bases(free, view, *, fields=(0, 1, 2)):
    """Return source-view addresses with a legal full-width packet footprint."""
    left, right, _ = fields
    unavailable = set(range(view.dest, view.dest + VLEN))
    unavailable.update(range(view.predicate, view.predicate + VLEN))
    available = set(free) - unavailable
    return [
        base for base in range(SCRATCH_SIZE - VLEN + 1)
        if 0 <= base + right - left <= SCRATCH_SIZE - VLEN
        and all(base + offset - left + i in available for offset in view.offsets for i in range(VLEN))
    ]


def lower_packet_vector(region, lanes, caps, seconds, *, fields=(0, 1, 2), free=None):
    """Try fixed-time packet reads plus a masked-by-demand native vector select.

    Each packet read is permitted at its supplied original issue and pointer
    version. Select views have arbitrary demanded offsets, including gaps.
    Packet temporaries use scratch free from outside liveness for the whole
    window. Pinned dest writes are checked at their individual issue cycles.
    """
    if len(set(fields)) != 3 or any(not 0 <= word < VLEN for word in fields):
        raise ValueError("three distinct fields must fit within one packet")
    if len({lane.child.producer for lane in lanes}) != 1:
        return {"status": "INCOMPATIBLE_CHILD_ORIGINS"}, None
    views = tuple(select_views([lane.predicate.word for lane in lanes],
                               [lane.child.word for lane in lanes]))
    if not views:
        return {"status": "INCOMPATIBLE_PORT_VIEWS"}, None
    if free is None:
        free = region.outside_scratch(SCRATCH_SIZE)
    failures = []
    solutions = []
    for view in views:
        bases = packet_view_bases(free, view, fields=fields)
        if not bases:
            failures.append({"status": "NO_CONTIGUOUS_SCRATCH_VIEW", "view": view})
            continue
        report, code = _solve_view(region, lanes, view, bases, caps, seconds, fields)
        report["view"] = view
        if code is None:
            failures.append(report)
        else:
            solutions.append((report, code))
    if not solutions:
        return {"status": "NO_WITNESS", "views": failures}, None
    report, code = min(solutions, key=lambda pair: (pair[0]["span"], pair[0]["select_sources"][1]))
    timed_out = (any(result["status"] == "UNKNOWN" for result in failures)
                 or any(result["status"] != "OPTIMAL" for result, _ in solutions))
    return {**report, "status": "FEASIBLE" if timed_out else "OPTIMAL", "rejected_views": failures}, code


def _verify_donor_lane(tape, region, lane, fields):
    left, right, root = fields
    load, xor, select = lane.load, lane.root.producer, lane.child.producer
    if not {load, xor, select} <= region.selected:
        raise ValueError("donor formulas must come from selected operations")

    def operation(ref):
        pc, engine, index = ref
        return engine, tape[pc][engine][index]

    load_engine, (load_op, base, pointer) = operation(load)
    xor_engine, (xor_op, root_dest, a, b) = operation(xor)
    sel_engine, (select_op, child_base, bit_base, right_base, left_base) = operation(select)
    offset = lane.child.word - child_base
    if not (
        (load_engine, load_op, pointer) == ("load", "vload", lane.pointer.word)
        and region.source(pointer, load[0]) == lane.pointer.producer
        and (xor_engine, xor_op, root_dest) == ("alu", "^", lane.root.word)
        and {a, b} == {base + root, lane.state.word}
        and region.source(base + root, xor[0]) == load
        and region.source(lane.state.word, xor[0]) == lane.state.producer
        and (sel_engine, select_op) == ("flow", "vselect")
        and 0 <= offset < VLEN
        and bit_base + offset == lane.predicate.word
        and region.source(lane.predicate.word, select[0]) == lane.predicate.producer
        and right_base + offset == base + right and left_base + offset == base + left
        and region.source(base + right, select[0]) == load
        and region.source(base + left, select[0]) == load
    ):
        raise ValueError(f"donor packet formula or read permission differs at {load}")


def verify_splice(tape, region, lanes, report, code, caps, *, fields=(0, 1, 2)):
    return verify_splices(tape, region, [(lanes, report, code)], caps, fields=fields)


def verify_splices(tape, region, replacements, caps, *, fields=(0, 1, 2), load_permitted=None):
    """Check a simultaneous substitution and every outside read of the full tape."""
    left, right, root = fields
    new_tape = [{} for _ in tape]
    keep = {}
    for old in sorted(region.effects):
        if old in region.selected:
            continue
        pc, engine, index = old
        slots = new_tape[pc].setdefault(engine, [])
        keep[old] = (pc, engine, len(slots))
        slots.append(tape[pc][engine][index])

    emitted = []
    expected = {}
    donor_slots = set()
    for lanes, report, code in replacements:
        if len(code) != 2 * len(lanes) + 1:
            raise ValueError("replacement must contain one load and XOR per lane and one VSELECT")
        refs = []
        for pc, engine, slot in code:
            slots = new_tape[pc].setdefault(engine, [])
            refs.append((pc, engine, len(slots)))
            slots.append(slot)
            if len(slots) > caps[engine]:
                raise ValueError(f"splice oversubscribes {engine} at {pc}")
        n = len(lanes)
        for i, lane in enumerate(lanes):
            _verify_donor_lane(tape, region, lane, fields)
            donor_slots.update((lane.load, lane.root.producer, lane.child.producer))
            for port, ref in ((lane.root, refs[n + i]), (lane.child, refs[-1])):
                key = (port.word, port.producer)
                if key in expected:
                    raise ValueError(f"multiple replacements for scratch version {key}")
                expected[key] = ref
        emitted.append((lanes, report, code, refs))
    if donor_slots != region.selected:
        raise ValueError("substitution must account for all selected donor operations")
    new_refs = tuple(ref for _, _, _, refs in emitted for ref in refs)
    new = FrozenRegion(new_tape, new_refs, start=region.window.start, stop=region.window.stop,
                       terminal_words=region.terminal_words)
    if any(not 0 <= word < SCRATCH_SIZE for ref in new_refs
           for words in new.effects[ref] for word in words):
        raise ValueError("physical operand outside machine scratch")

    def target(word, origin):
        if origin in region.selected:
            key = (word, origin)
            if key not in expected:
                raise ValueError(f"no replacement for observed donor version {key}")
            return expected[key]
        return keep[origin] if origin is not None else None

    cross_inputs = 0
    moved_loads = 0
    for lanes, report, code, refs in emitted:
        n = len(lanes)
        select = refs[-1]
        view = report["view"]
        rhs, lhs = report["select_sources"]
        if code[-1][1:] != ("flow", ("vselect", view.dest, view.predicate, rhs, lhs)):
            raise ValueError("invalid physical VSELECT")
        for i, (lane, base, offset) in enumerate(zip(lanes, report["packet_bases"], view.offsets, strict=True)):
            vload, xor = refs[i], refs[n + i]
            required = ((lane.pointer, vload[0]), (lane.state, xor[0]), (lane.predicate, select[0]))
            memory_safe = (vload[0] == lane.load_issue if load_permitted is None
                           else load_permitted(lane.load, vload[0]))
            if not (
                memory_safe
                and code[i][1:] == ("load", ("vload", base, lane.pointer.word))
                and code[n + i][1:] == ("alu", ("^", lane.root.word, lane.state.word, base + root))
                and view.dest + offset == lane.child.word and view.predicate + offset == lane.predicate.word
                and rhs + offset == base + right and lhs + offset == base + left
                and all(new.source(port.word, pc) == target(port.word, port.producer) for port, pc in required)
                and new.source(base + root, xor[0]) == vload
                and new.source(rhs + offset, select[0]) == vload
                and new.source(lhs + offset, select[0]) == vload
            ):
                raise ValueError(f"physical packet version mismatch at {lane.load}")
            cross_inputs += sum(port.producer in region.selected for port, _ in required)
            moved_loads += vload[0] != lane.load_issue

    # Induct over the full tape: outside operands keep their version, all stores
    # are unchanged, and the new loads keep the pointer and its packet version.
    outside_reads = 0
    for (word, origin), readers in region.versions.items():
        for reader in readers:
            if reader in region.selected:
                continue
            if new.source(word, reader[0]) != target(word, origin):
                raise ValueError(f"outside read of word {word} at {reader} changed scratch version")
            outside_reads += 1
    return new_tape, {"outside_reads": outside_reads, "cross_candidate_inputs": cross_inputs,
                      "moved_loads": moved_loads}
