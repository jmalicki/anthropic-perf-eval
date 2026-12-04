"""Compare the physical 880 and native 883 tapes and build a native clock hint."""

import argparse
import gzip
import json
from collections import Counter, defaultdict, deque
from hashlib import sha256
from itertools import groupby
from pathlib import Path

from endpoint import WEIGHT, close_bounds, objective_cap, read_model, require, tighten
from joint_flow import active, hint_values, in_domain, replay
from ortools.sat import cp_model_pb2
from physical880_hint_trial import CLOCK_HINT_SHA, HORIZON, SOURCE_SHA
from prefix import task_list

from verification.kernel_dataflow import COMMUTATIVE, _execute, _WrittenMemory
from verification.memory_alias import AliasTerms, MemLayout

HERE = Path(__file__).parent
NATIVE_SCHEDULE_SHA = "f3853800d6767eaef7c6e4a3681a318f07dd1fa874b0ab4af18b7acf79cbc655"
NATIVE_TAPE_SHA = "4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b"
DONOR_TAPE_SHA = "98fd3b71b24a49beb43809840dd21fd42f6946bfbe6cfcd9fafad7b792877c7c"


def canonical(value):
    return json.dumps(value, separators=(",", ":")).encode()


def load_tape(path, expected):
    data = json.loads(read_model(path))
    layout = MemLayout.from_metadata(data, require_complete=True)
    require(
        layout == MemLayout() and data["values_only"],
        "unexpected tape shape or contract",
    )
    code = data["instrs"]
    require(sha256(canonical(code)).hexdigest() == expected, "ordered tape digest changed")
    return [(t, e, tuple(s)) for t, bundle in enumerate(code) for e, ops in bundle.items() for s in ops], layout


def trace(slots, terms, header):
    """Execute bundle snapshots with the repository's symbolic scratch and memory rules."""
    memory = _WrittenMemory(terms, header)
    zero, scratch = terms.const(0), {}
    roles = []

    def read(address):
        return scratch.get(address, zero)

    for tick, same_tick in groupby(slots, key=lambda row: row[0]):
        updates, stores = {}, []
        for _, engine, slot in same_tick:
            opcode = slot[0]
            if engine == "store":
                _, pointer, source = slot
                width = 8 if opcode == "vstore" else 1
                result = tuple((terms.store_lane_address(read(pointer), i), read(source + i)) for i in range(width))
                stores.extend(result)
                operands = ()
            else:
                effect = _execute(terms, read, engine, slot, memory.load)
                require(effect is not None, f"unexpected non-issue at tick {tick}")
                destinations, result, reads = effect
                require(
                    not updates.keys() & set(destinations),
                    f"overlapping writes at tick {tick}",
                )
                updates.update(zip(destinations, result, strict=True))
                operands = tuple(tuple(read(i) for i in args) for args in reads)
                if opcode in COMMUTATIVE:
                    operands = tuple(tuple(sorted(args)) for args in operands)
                elif opcode == "multiply_add":
                    operands = tuple((*sorted(args[:2]), args[2]) for args in operands)
            roles.append((engine, opcode, tuple(result), operands))
        scratch.update(updates)
        for address, value in stores:
            memory.store(address, value)
    return roles, memory


def shifted_role(roles):
    """Split a vector binary role into its eight scalar representations."""
    if any(len(role[2]) != 8 or any(len(args) != 2 for args in role[3]) for role in roles):
        return ()
    return tuple(tuple(("alu", role[1], (role[2][lane],), (role[3][lane],)) for role in roles) for lane in range(8))


def vector_role(lanes):
    """Recover a vector role from eight scalar slots in native lane order."""
    return tuple(
        (
            "valu",
            roles[0][1],
            tuple(role[2][0] for role in roles),
            tuple(role[3][0] for role in roles),
        )
        for roles in zip(*lanes, strict=True)
    )


def compare_shift_modes(model, native_clocks, original, improved, donor):
    """Count complete opposite-mode packets whose exact operands and effects are present."""
    native_roles = {index: key for key, slots in original.items() for index in slots}
    names = {var.name for var in model.variables}
    scalarized, vectorized = [], []
    shifted = defaultdict(dict)
    for i, clock in enumerate(native_clocks):
        name = model.variables[clock].name
        role = native_roles[i]
        if name.startswith("alu_c"):
            op, lane = map(int, name.removeprefix("alu_c").split("_"))
            shifted[op][lane] = role
        elif role[0][0] == "valu" and f"shift_{name.removeprefix('c')}" in names:
            alternatives = shifted_role(role)
            partners = [improved.get(lane, ()) for lane in alternatives]
            if len(partners) == 8 and all(len(x) == 1 for x in partners) and len({x[0] for x in partners}) == 8:
                scalarized.append((name, [donor[x[0]][0] for x in partners]))
    for op, lanes in sorted(shifted.items()):
        require(
            set(lanes) == set(range(8)),
            "source shift has incomplete physical lane roles",
        )
        desired = vector_role([lanes[lane] for lane in range(8)])
        partners = improved.get(desired, ())
        if len(partners) == 1:
            vectorized.append((f"shift_{op}", donor[partners[0]][0]))
    return {
        "reference_vector_donor_eight_scalar_lanes": len(scalarized),
        "reference_vector_donor_split_across_ticks": sum(len(set(dates)) > 1 for _, dates in scalarized),
        "reference_eight_scalar_lanes_donor_vector": len(vectorized),
        "scalarized_matches": scalarized,
        "vectorized_matches": vectorized,
    }


def join_roles(model, native_clocks, native, donor, layout):
    frozen = layout.header()
    local = [*frozen[:4], frozen[4] + 1, frozen[5] + 1, frozen[6] + 1, layout.size + 1]
    native_keys, donor_keys, stores = [], [], []
    for header in (frozen, local):
        terms = AliasTerms()
        left, native_memory = trace(native, terms, header)
        right, donor_memory = trace(donor, terms, header)
        require(
            native_memory.written == donor_memory.written,
            "tapes have different final write addresses",
        )
        equal = {word for word in native_memory.written if native_memory.words[word] == donor_memory.words[word]}
        stores.append(
            {
                "header_words": header[4],
                "written_words": len(native_memory.written),
                "equal_index_terms": sum(header[5] <= word < header[6] for word in equal),
                "equal_value_terms": sum(word >= header[6] for word in equal),
            }
        )
        native_keys.append(left)
        donor_keys.append(right)

    def occurrences(keys):
        result = defaultdict(list)
        for index, key in enumerate(zip(*keys, strict=True)):
            result[key].append(index)
        return result

    left, right = occurrences(native_keys), occurrences(donor_keys)
    common = left.keys() & right.keys()
    matches = sorted(
        (items[0], right[key][0]) for key, items in left.items() if len(items) == len(right.get(key, ())) == 1
    )
    return matches, {
        "max_exact_role_matches_with_multiplicity": sum(min(len(left[key]), len(right[key])) for key in common),
        "unambiguous_exact_roles": len(matches),
        "final_written_terms": stores,
        "opposite_shift_mode_packets": compare_shift_modes(model, native_clocks, left, right, donor),
    }


def bind_source_slots(model, slots, schedule, values):
    """Bind the lowered active resource slots to original native CP-SAT clock indices."""
    names = {var.name: i for i, var in enumerate(model.variables)}
    ssa_index = {op["id"]: i for i, op in enumerate(schedule["ssa_ops"])}
    require(len(ssa_index) == len(schedule["ssa_ops"]), "ambiguous source SSA operation ID")
    shifted = {
        op * 1000 + lane: (idx, lane)
        for op, idx in ssa_index.items()
        if str(op) in schedule["shifted_alu_cycles"]
        for lane in range(8)
    }
    require(not shifted.keys() & ssa_index.keys(), "ambiguous lowered scalar ID")
    tasks = Counter((r.removeprefix("cumul_"), i) for r, i, g in task_list(model) if g is None or active([g], values))
    bound = {}
    for lowered in schedule["ops"]:
        tick, engine, op_id = lowered["cycle"], lowered["engine"], lowered["id"]
        opcode, *args = lowered["slot"]
        key = tick, engine, (opcode, *map(int, args))
        if op_id in shifted:
            original, lane = shifted[op_id]
            clock = names[f"alu_c{original}_{lane}"]
        else:
            clock = names[f"c{ssa_index[op_id]}"]
        require(
            key not in bound and values[clock] == tick,
            "physical slot does not match native clock hint",
        )
        bound[key] = clock
    require(
        Counter((key[1], i) for key, i in bound.items()) == tasks,
        "source interval/slot inventory differs",
    )
    require(
        len(bound) == len(slots) and set(bound) == set(slots),
        "source schedule differs from verified tape",
    )
    return [bound[slot] for slot in slots], tasks


def compulsory_lanes(model):
    demand = Counter()
    for resource, _, guard in task_list(model):
        demand[guard] += WEIGHT.get(resource, 0)
    bits = {max(guard, ~guard) for guard in demand if guard is not None}
    return demand[None] + sum(min(demand[i], demand[~i]) for i in bits)


def project_hint(model, proposed):
    """Keep donor dates jointly consistent with the native signed clock relaxation."""
    decision = cp_model_pb2.CpModelProto()
    decision.CopyFrom(model)
    objective_cap(decision, HORIZON)
    n = len(decision.variables)
    _, _, source_bounds, ordinary, _, _ = tighten(decision)
    bounds = source_bounds.copy()
    successors = defaultdict(list)
    violations = []
    for target, edges in sorted(ordinary.items()):
        for before, lag in sorted(edges):
            successors[before].append((target, lag))
            if target in proposed and before in proposed and proposed[target] < proposed[before] + lag:
                violations.append(
                    {
                        "before": decision.variables[before].name,
                        "after": decision.variables[target].name,
                        "lag": lag,
                        "before_date": proposed[before],
                        "after_date": proposed[target],
                    }
                )

    def include(clock, date):
        changed, queue = {}, deque()

        def raise_bound(vertex, value):
            if value <= bounds[vertex]:
                return True
            if value > -bounds[(vertex + n) % (2 * n)]:
                return False
            changed.setdefault(vertex, bounds[vertex])
            bounds[vertex] = value
            queue.append(vertex)
            return True

        if raise_bound(clock, date) and raise_bound(n + clock, -date):
            while queue:
                before = queue.popleft()
                if not all(raise_bound(after, bounds[before] + lag) for after, lag in successors[before]):
                    break
            else:
                return True
        for vertex, previous in changed.items():
            bounds[vertex] = previous
        return False

    accepted, rejected = {}, []
    for clock, date in sorted(proposed.items(), key=lambda item: (item[1], item[0])):
        bad_domain = not in_domain(date, model.variables[clock].domain)
        if bad_domain or not include(clock, date):
            rejected.append(
                {
                    "clock": model.variables[clock].name,
                    "donor_date": date,
                    "initial_source_hull": [
                        source_bounds[clock],
                        -source_bounds[clock + n],
                    ],
                    "reason": "source variable domain" if bad_domain else "signed clock closure",
                }
            )
        else:
            accepted[clock] = date
    checked = source_bounds.copy()
    for clock, date in accepted.items():
        checked[clock], checked[n + clock] = date, -date
    require(
        close_bounds(checked, ordinary, {}) == bounds,
        "simultaneous hint closure did not replay",
    )
    return accepted, rejected, violations


def study(source_path, native_path, schedule_path, donor_path):
    raw = read_model(source_path)
    require(sha256(raw).hexdigest() == SOURCE_SHA, "original native model changed")
    schedule_raw = read_model(schedule_path)
    require(sha256(schedule_raw).hexdigest() == NATIVE_SCHEDULE_SHA, "native schedule differs from the pinned control")
    model = cp_model_pb2.CpModelProto.FromString(raw)
    values = hint_values(model)
    require(
        not replay(model, values)["violations"],
        "original source incumbent failed replay",
    )
    native, layout = load_tape(native_path, NATIVE_TAPE_SHA)
    donor, _ = load_tape(donor_path, DONOR_TAPE_SHA)
    native_counts, donor_counts = (Counter(engine for _, engine, _ in slots) for slots in (native, donor))
    required, available = (
        compulsory_lanes(model),
        donor_counts["alu"] + 8 * donor_counts["valu"],
    )
    require(required > available, "expected a native workload mismatch")
    native_clocks, tasks = bind_source_slots(model, native, json.loads(schedule_raw), values)
    matches, evidence = join_roles(model, native_clocks, native, donor, layout)
    proposed = {native_clocks[left]: donor[right][0] for left, right in matches}
    require(len(proposed) == len(matches), "ambiguous source clock")
    accepted, rejected, violations = project_hint(model, proposed)
    by_engine = Counter(engine for engine, clock in tasks if clock in accepted)
    require(
        sum(by_engine.values()) == len(accepted),
        "accepted clock missing from resource census",
    )
    hint = canonical(
        {
            "source_sha256": SOURCE_SHA,
            "horizon": HORIZON,
            "hint": sorted(accepted.items()),
        }
    )
    require(sha256(hint).hexdigest() == CLOCK_HINT_SHA, "lineage no longer reproduces the checked clock hint")
    advances = Counter(values[i] - date for i, date in accepted.items())
    return {
        "source_sha256": SOURCE_SHA,
        "native_schedule_sha256": sha256(schedule_raw).hexdigest(),
        "native_tape_sha256": NATIVE_TAPE_SHA,
        "donor_tape_sha256": DONOR_TAPE_SHA,
        "native_issue_counts": dict(native_counts),
        "donor_issue_counts": dict(donor_counts),
        "compulsory_native_arithmetic_lanes": required,
        "all_donor_arithmetic_lanes": available,
        "same_resource_transplant_lane_deficit": required - available,
        **evidence,
        "native_bound_physical_slots": len(native_clocks),
        "rejected_clock_hints": rejected,
        "proposed_plain_lag_violations": violations,
        "accepted_clock_hints": len(accepted),
        "hint_issue_counts": dict(by_engine),
        "accepted_hint_changes_date": len(accepted) - advances[0],
        "accepted_advances_by_tick": dict(sorted(advances.items())),
        "accepted_before_tick_14": sum(date < 14 for date in accepted.values()),
        "accepted_at_tick_879_or_later": sum(date >= 879 for date in accepted.values()),
        "source_bound_hint_sha256": sha256(hint).hexdigest(),
    }, hint


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=HERE / "native-control.pb.gz")
    parser.add_argument("--native-tape", type=Path, required=True)
    parser.add_argument("--native-schedule", type=Path, required=True)
    parser.add_argument(
        "--donor-tape",
        type=Path,
        default=HERE.parent / "packed-pooled-880/kernel.json.gz",
    )
    parser.add_argument("--write-hint", type=Path)
    args = parser.parse_args()
    report, hint = study(args.source, args.native_tape, args.native_schedule, args.donor_tape)
    print(json.dumps(report, indent=2))
    if args.write_hint:
        with args.write_hint.open("xb") as out:
            out.write(gzip.compress(hint, mtime=0) if args.write_hint.suffix == ".gz" else hint)


if __name__ == "__main__":
    main()
