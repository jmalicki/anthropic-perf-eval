"""Lower a selected packet bias recipe with checked reaching words."""

from bisect import bisect_right
from collections import defaultdict
from itertools import combinations

from problem import SCRATCH_SIZE, VLEN
from scripts.research.joint_packet_bias import trace_inputs
from scripts.research.scratch_version_layout import ScratchLayout, allocate, verify_versions
from verification.packet_layout_frame import validate_straight_line_tape


def _initially_conflicting(components, preferred, size):
    owners = [[] for _ in range(size)]
    movable = set(components).difference(preferred)
    for root, base in preferred.items():
        component = components[root]
        if not 0 <= base <= size - component.width:
            movable.add(root)
            continue
        for offset, span in component.spans.items():
            at_word = owners[base + offset]
            for other, occupied in at_word:
                if occupied & span:
                    movable.update((root, other))
            at_word.append((root, span))
    return movable


def _local_domains(components, fixed, movable, size):
    owners = [[] for _ in range(size)]
    occupied = [0] * size
    for root, base in fixed.items():
        for offset, span in components[root].spans.items():
            occupied[base + offset] |= span
            owners[base + offset].append((root, span))
    domains, nearby = {}, set()
    for root in sorted(movable):
        component = components[root]
        possible, blocked = [], []
        for base in range(size - component.width + 1):
            overlaps = [
                (base + offset, span) for offset, span in component.spans.items() if occupied[base + offset] & span
            ]
            if not overlaps:
                possible.append(base)
            else:
                conflicts = frozenset(other for word, span in overlaps for other, time in owners[word] if span & time)
                if len(conflicts) <= 3:
                    blocked.append((len(conflicts), base, conflicts))
        domains[root] = possible
        # Widen through a few placements with few blockers. Expansion need not
        # be exhaustive because a refusal falls back to the original recipe.
        if len(possible) < 16:
            for _, _, conflicts in sorted(blocked)[:8]:
                nearby.update(conflicts)
    return domains, nearby


def keep_near(layout, size, preferred, *, budget=1.0):
    """Pin untouched components and minimize moves in the local conflict set."""
    from ortools.sat.python import cp_model

    components = layout.components
    movable = _initially_conflicting(components, preferred, size)
    used = 0.0
    status = None
    for _ in range(3):
        fixed = {root: base for root, base in preferred.items() if root not in movable}
        domains, nearby = _local_domains(components, fixed, movable, size)
        if all(domains.values()):
            model = cp_model.CpModel()
            addresses, moves = {}, []
            for root, bases in domains.items():
                addr = model.new_int_var_from_domain(cp_model.Domain.from_values(bases), f"base-{root}")
                addresses[root] = addr
                if root in preferred:
                    moved = model.new_bool_var(f"moved-{root}")
                    model.add(addr == preferred[root]).only_enforce_if(~moved)
                    model.add_hint(moved, preferred[root] not in bases)
                    moves.append(moved)
            for a, b in combinations(addresses, 2):
                forbidden = {
                    i - j
                    for i, left in components[a].spans.items()
                    for j, right in components[b].spans.items()
                    if left & right
                }
                for offset in sorted(forbidden):
                    model.add(addresses[b] - addresses[a] != offset)
            model.minimize(sum(moves))
            solver = cp_model.CpSolver()
            solver.parameters.num_workers = 1
            solver.parameters.max_deterministic_time = budget - used
            status = solver.solve(model)
            used += solver.response_proto.deterministic_time
            if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                assignment = fixed | {root: solver.value(addr) for root, addr in addresses.items()}
                return assignment, dict(
                    status=solver.status_name(status),
                    pinned=len(fixed),
                    moved=sum(assignment[root] != base for root, base in preferred.items()),
                    new=len(components) - len(preferred),
                    deterministic_time=used,
                )
        if not nearby or used >= budget:
            break
        movable.update(nearby)
    return _guided_recolor(layout, size, preferred, movable, remaining=budget - used, used=used)


def _guided_recolor(layout, size, preferred, movable, *, remaining, used):
    """Enlarge the conflict set along one valid alternative placement."""
    from ortools.sat.python import cp_model

    overlaid = allocate(layout, size, repack_one=True)
    components = layout.components
    words = [[] for _ in range(size)]
    for root, component in components.items():
        if root in preferred and 0 <= preferred[root] <= size - component.width:
            for offset, time in component.spans.items():
                words[preferred[root] + offset].append((root, time))

    pending = sorted(movable)
    movable = set(movable)
    for root in pending:
        for offset, time in components[root].spans.items():
            for blocker, blocked in words[overlaid[root] + offset]:
                if blocker not in movable and blocked & time:
                    movable.add(blocker)
                    pending.append(blocker)

    fixed = {root: base for root, base in preferred.items() if root not in movable}
    # Possible destinations are each incumbent and each known-safe translated
    # location. Conflict-free incumbents that cannot be reached by the expansion
    # remain pinned. All-alternate is a verified feasible hint for this closure.
    model = cp_model.CpModel()
    occupy = defaultdict(list)
    flags = {}
    for root in sorted(movable):
        component = components[root]
        alt = overlaid[root]
        bases = [alt]
        inc = preferred.get(root)
        if inc is not None and inc != alt and 0 <= inc <= size - component.width:
            if not any(
                blocker in fixed and blocked & time
                for offset, time in component.spans.items()
                for blocker, blocked in words[inc + offset]
            ):
                bases.append(inc)
        if len(bases) > 1:
            changed = model.new_bool_var(f"moved-{root}")
            flags[root] = changed
            model.add_hint(changed, 1)
            flags_at_base = (changed, ~changed)
        else:
            flags_at_base = (None,)
        for base, flag in zip(bases, flags_at_base, strict=True):
            for offset, time in component.spans.items():
                row = occupy[base + offset]
                for other, blocked, blocker in row:
                    if root != other and time & blocked:
                        if flag is None and blocker is None:
                            raise ValueError("inconsistent guided scratch placement")
                        model.add_bool_or([~option for option in (flag, blocker) if option is not None])
                row.append((root, time, flag))
    assignment = fixed | {root: overlaid[root] for root in movable}
    if remaining > 0:
        model.minimize(sum(flags.values()))
        solver = cp_model.CpSolver()
        solver.parameters.num_workers = 1
        solver.parameters.max_deterministic_time = remaining
        status = solver.solve(model)
        used += solver.response_proto.deterministic_time
        if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            assignment.update({root: preferred[root] for root in flags if not solver.value(flags[root])})
    return assignment, dict(
        status="guided",
        pinned=len(fixed),
        moved=sum(assignment[root] != base for root, base in preferred.items()),
        new=len(components) - len(preferred),
        deterministic_time=used,
    )


def _preferred_addresses(old, new, logical_addresses):
    blocks = sorted(
        (base, base + old.components[i].width, old.components[i].origin) for i, base in logical_addresses.items()
    )
    start = [block[0] for block in blocks]
    preferred = {}
    for root, component in new.components.items():
        index = bisect_right(start, component.origin) - 1
        if index >= 0:
            left, right, origin = blocks[index]
            if component.origin + component.width <= right:
                preferred[root] = origin + component.origin - left
    return preferred


def _verify_reaching(code, size, identities, expected):
    _, seen = trace_inputs(code, size)
    reads = 0
    for identity, inputs in zip(identities, seen, strict=True):
        actual = tuple(tuple((identities[src], lane) if src >= 0 else (-1, 0) for src, lane in refs) for refs in inputs)
        wanted = tuple(tuple((src, lane) if src >= 0 else (-1, 0) for src, lane in refs) for refs in expected[identity])
        if actual != wanted:
            raise ValueError(f"calendar changed a reaching word for issue {identity}")
        reads += sum(map(len, inputs))
    return reads


def materialize(kernel, offers, literals, choice, *, full_recolor=False):
    code = kernel["instrs"]
    original, operands = trace_inputs(code)
    old = ScratchLayout(code, SCRATCH_SIZE)
    logical_addresses = {}
    extent = 0
    for root, component in sorted(old.components.items()):
        logical_addresses[root] = extent
        extent += component.width
    logical = old.lower(logical_addresses)
    verify_versions(code, logical, SCRATCH_SIZE, extent)
    ops, _ = trace_inputs(logical, extent)
    current = [(op.engine, list(op.slot)) for op in ops]
    expected = dict(enumerate(operands))
    retired, added = set(), []

    def vector(issue_id):
        return tuple((issue_id, lane) for lane in range(VLEN))

    for i in choice["selected"]:
        offer = offers[i]
        bias_slot = current[offer.bias][1]
        first_slot = current[offer.first][1]
        final_slot = current[i][1]
        original_bias, shifted_bias, joined_bias = extent, extent + VLEN, extent + 2 * VLEN
        extent += 3 * VLEN
        complement, join = choice["added_flow"][i]
        shift_id = len(ops) + len(added)
        join_id = shift_id + 1
        current[offer.bias] = ("flow", ["vselect", original_bias, *bias_slot[2:]])
        palette = [current[j][1][1] for j in offer.shifted_palette]
        added.extend(
            (
                (complement, "flow", ["vselect", shifted_bias, bias_slot[2], *palette]),
                (
                    join,
                    "flow",
                    ["vselect", joined_bias, final_slot[2 + offer.late_operand], shifted_bias, original_bias],
                ),
            )
        )
        current[i] = ("valu", ["multiply_add", final_slot[1], *first_slot[2:4], joined_bias])
        retired.add(offer.first)
        expected[i] = (*operands[offer.first][:2], vector(join_id))
        expected[shift_id] = (operands[offer.bias][0], *map(vector, offer.shifted_palette))
        expected[join_id] = (operands[i][offer.late_operand], vector(shift_id), vector(offer.bias))

    for i in choice["literal_loads"]:
        current[i] = ("load", ["const", current[i][1][1], literals[i]])
        expected[i] = ()

    transformed = [defaultdict(list) for _ in code]
    origins = [defaultdict(list) for _ in code]

    def emit(tick, engine, slot, identity):
        transformed[tick][engine].append(slot)
        origins[tick][engine].append(identity)

    for i, (engine, slot) in enumerate(current):
        if i in retired:
            continue
        tick = choice["calendar"][i]
        if engine == "store" or (engine == "load" and slot[0] != "const"):
            if original[i].tick != tick:
                raise ValueError("calendar moves a physical memory access")
        emit(tick, engine, slot, i)
    for i, (tick, engine, slot) in enumerate(added, len(ops)):
        emit(tick, engine, slot, i)

    identities = [i for bundle in origins for engine in sorted(bundle) for i in bundle[engine]]
    reaching_reads = _verify_reaching(transformed, extent, identities, expected)
    layout = ScratchLayout(transformed, extent)
    if full_recolor:
        colored = allocate(layout, SCRATCH_SIZE, repack_one=True)
        recolor = {"strategy": "full"}
    else:
        preferred = _preferred_addresses(old, layout, logical_addresses)
        colored, recolor = keep_near(layout, SCRATCH_SIZE, preferred)
    output = layout.lower(colored)
    validate_straight_line_tape(output)
    verify_versions(transformed, output, extent, SCRATCH_SIZE)
    return kernel | {"instrs": output}, dict(reaching_reads=reaching_reads, recolor=recolor)
