"""Find typed paired affine hash arms by their physical scratch versions."""

from collections import Counter, defaultdict
from dataclasses import dataclass

from problem import SCRATCH_SIZE, VLEN
from scripts.research.affine_select_repack import issue, new_operation
from scripts.research.constant_issue_repair import checked_layouts
from scripts.research.frozen_region import FrozenRegion
from scripts.research.physical_operand_sharing import operand_dialect
from verification.kernel_dataflow import _WrittenMemory
from verification.memory_alias import AliasTerms
from verification.packet_layout_frame import validate_straight_line_tape


@dataclass(frozen=True)
class Arm:
    ref: tuple[int, str, int]
    coefficients: tuple[int, int]
    multiply_position: int
    input_versions: tuple


def physical_families(kernel):
    """Find pairs joined lane-for-lane exclusively by XOR, on either issue engine."""
    tape = kernel["instrs"]
    validate_straight_line_tape(tape)
    region = FrozenRegion(tape, (), start=0, stop=len(tape))
    states = []
    for layout in checked_layouts(kernel):
        terms = AliasTerms()
        states.append((terms, _WrittenMemory(terms, layout.header()), [terms.const(0)] * SCRATCH_SIZE))
    arms = {}
    joins = defaultdict(dict)
    for tick, bundle in enumerate(tape):
        operations = []
        for engine, slots in bundle.items():
            for index, slot in enumerate(slots):
                ref = tick, engine, index
                op = new_operation(index, tick, engine, slot)
                operations.append(op)
                if engine == "valu" and slot[0] == "multiply_add":
                    for source, multiplier in ((2, 3), (3, 2)):
                        mul = uniform(states, slot[multiplier])
                        add = uniform(states, slot[4])
                        if mul is not None and add is not None and uniform(states, slot[source]) is None:
                            data = tuple(
                                (word, region.source(word, tick)) for word in range(slot[source], slot[source] + VLEN)
                            )
                            arms[ref] = Arm(ref, (mul, add), multiplier, data)
                            break
                elif engine in ("valu", "alu") and slot[0] == "^":
                    width = VLEN if engine == "valu" else 1
                    for lane in range(width):
                        words = [slot[i] + lane for i in (2, 3)]
                        refs = [region.source(word, tick) for word in words]
                        if refs[0] == refs[1] or any(producer not in arms for producer in refs):
                            continue
                        a, b = sorted(zip(refs, words, strict=True))
                        left, right = (tape[pc][eng][ix][1] for pc, eng, ix in (a[0], b[0]))
                        lane_a, lane_b = a[1] - left, b[1] - right
                        if (
                            lane_a == lane_b
                            and 0 <= lane_a < VLEN
                            and all(region.versions[word, producer] == [ref] for producer, word in (a, b))
                        ):
                            joins[a[0], b[0]][lane_a] = ref
        for terms, memory, scratch in states:
            issue(terms, memory, scratch, operations)

    families = defaultdict(list)
    for (left, right), lanes in joins.items():
        if len(lanes) != VLEN:
            continue
        a, b = sorted((arms[left], arms[right]), key=lambda arm: arm.coefficients)
        if a.input_versions == b.input_versions and a.coefficients != b.coefficients:
            families[a.coefficients, b.coefficients].append((a, b, tuple(lanes[i] for i in range(VLEN))))
    return region, families


def uniform(states, base):
    # Each layout has its own symbolic namespace. Compare evaluated word values.
    values = {terms.const_value(scratch[word]) for terms, _, scratch in states for word in range(base, base + VLEN)}
    if len(values) == 1:
        return next(iter(values))
    return None


def pure_setup(tape, ref):
    pc, engine, index = ref
    # The admitted straight-line ISA contains no trapping arithmetic.
    return engine in ("alu", "valu", "flow") or (engine == "load" and tape[pc][engine][index][0] == "const")


def cut(tape, region, pairs):
    """Return coefficient substitutions and only the now-private pure setup operations."""
    substitutions = {}
    replaced = defaultdict(set)
    for a, b, _ in pairs:
        for phase, arm in enumerate((a, b)):
            ref = arm.ref
            pc, engine, index = ref
            slot = tape[pc][engine][index]
            substitutions[ref] = (arm.multiply_position, phase)
            data_base = slot[5 - arm.multiply_position]
            data_words = set(range(data_base, data_base + VLEN))
            for base in (slot[arm.multiply_position], slot[4]):
                for word in range(base, base + VLEN):
                    if word not in data_words:
                        replaced[word, region.source(word, pc)].add(ref)
    removed = set()
    pending = {ref for _, ref in replaced if ref is not None}
    while pending:
        ref = pending.pop()
        pc = ref[0]
        if not pure_setup(tape, ref):
            continue
        writes, reads = region.effects[ref]
        if any(set(region.versions[word, ref]) - replaced[word, ref] - removed for word in writes):
            continue
        removed.add(ref)
        sources = {region.source(word, pc) for word in reads}
        sources.discard(None)
        pending.update(sources)
    return substitutions, removed


def census(kernel):
    tape = kernel["instrs"]
    region, families = physical_families(kernel)
    results = []
    for coefficients, pairs in sorted(families.items()):
        _, removed = cut(tape, region, pairs)
        results.append(
            {
                "coefficient_pairs": coefficients,
                "pairs": len(pairs),
                "join_engines": dict(Counter(joins[0][1] for _, _, joins in pairs)),
                "private_producers": dict(Counter(engine for _, engine, _ in removed)),
                "earliest_arm": min(arm.ref[0] for a, b, _ in pairs for arm in (a, b)),
            }
        )
    return results


def coefficient_targets(coefficients, base):
    targets = defaultdict(list)
    for component in range(2):
        for lane in range(VLEN + 1):
            value = coefficients[lane % 2][component]
            targets[value].append(base + component * (VLEN + 1) + lane)
    return targets


def literal_prologue(targets):
    """Seed each distinct coefficient with one LOAD, then copy by self-OR."""
    from problem import SLOT_LIMITS

    pending_seeds = list(sorted(targets))
    copies = []
    rows = []
    while pending_seeds or copies:
        seed_values = pending_seeds[: SLOT_LIMITS["load"]]
        values_to_copy = copies[: SLOT_LIMITS["alu"]]
        rows.append(
            [
                *(("load", ["const", targets[value][0], value]) for value in seed_values),
                *(("alu", ["|", dest, src, src]) for dest, src in values_to_copy),
            ]
        )
        del pending_seeds[: len(seed_values)]
        del copies[: len(values_to_copy)]
        copies.extend((dest, targets[value][0]) for value in seed_values for dest in targets[value][1:])
    return rows


def retained_coefficient_producers(tape, region, substitutions, removed, coefficients, prefix_length):
    """Map retained, uniform coefficient writers into the compacted slot numbering."""
    candidates = {}
    for (pc, engine, index), (multiplier, phase) in substitutions.items():
        slot = tape[pc][engine][index]
        for arg, value in zip((multiplier, 4), coefficients[phase], strict=True):
            words = set(range(slot[arg], slot[arg] + VLEN))
            writers = {region.source(word, pc) for word in words}
            if len(writers) != 1:
                continue
            writer = next(iter(writers))
            if writer is not None and writer not in removed and region.effects[writer][0] == words:
                tick, port, ordinal = writer
                compacted = ordinal - sum((tick, port, i) in removed for i in range(ordinal))
                candidates[tick + prefix_length, port, compacted] = value
    return candidates


def forward_scalar_coefficients(tape, candidates, targets, prefix_length):
    """Retire a remaining uniform producer when all its readers can use scalar setup words."""
    region = FrozenRegion(tape, (), start=0, stop=len(tape))
    retired = set()
    substitutions = {}
    for writer, value in candidates.items():
        if not pure_setup(tape, writer):
            continue
        target = targets[value][0]
        readers = {ref for word in region.effects[writer][0] for ref in region.versions[word, writer]}
        changes = {}
        for ref in sorted(readers):
            pc, engine, index = ref
            seed = region.source(target, pc)
            if seed is None or seed[0] >= prefix_length:
                break
            operands = operand_dialect(engine, tape[pc][engine][index])
            for arg, offset, base, width in operands:
                if not any(region.source(word, pc) == writer for word in range(base, base + width)):
                    continue
                if width != 1:
                    changes = None
                    break
                changes[ref, arg] = target - offset
            if changes is None:
                break
        else:
            retired.add(writer)
            substitutions.update(changes)
    for ((pc, engine, index), arg), base in substitutions.items():
        tape[pc][engine][index][arg] = base
    for pc, engine, index in sorted(retired, reverse=True):
        del tape[pc][engine][index]
    return Counter(engine for _, engine, _ in retired), len(substitutions)


def materialize(kernel, *, reuse_gap=0, forward_scalar_users=False):
    """Emit a literal-prologue witness and require independent ordered memory equivalence."""
    from solver.count_bounds.affine_constant_views import compact, saved_constructor, tape_digest
    from scripts.research.scratch_version_layout import ScratchLayout, allocate, verify_versions
    from verification.packet_layout_frame import compare

    original = kernel["instrs"]
    region, families = physical_families(kernel)
    if not families:
        raise ValueError("no exclusive paired affine arms with matching physical input versions")
    coefficients, pairs = max(families.items(), key=lambda item: len(item[1]))
    reserved = SCRATCH_SIZE - 2 * (VLEN + 1)
    layout = ScratchLayout(original, SCRATCH_SIZE)
    tape = layout.lower(allocate(layout, reserved, reuse_gap=reuse_gap, repack_one=True))
    checked = verify_versions(original, tape, SCRATCH_SIZE, reserved)

    # Slot identities survive recoloring; scratch operand addresses do not.
    relocated = FrozenRegion(tape, (), start=0, stop=len(tape))
    substitutions, removed = cut(tape, relocated, pairs)
    body, base = compact(tape, substitutions, removed)
    targets = coefficient_targets(coefficients, base)
    rows = literal_prologue(targets)
    prefix = [{} for _ in rows]
    inserted = saved_constructor(prefix, targets, base, rows)
    witness = dict(kernel, instrs=prefix + body)
    forwarded, scalar_uses = Counter(), 0
    if forward_scalar_users:
        candidates = retained_coefficient_producers(tape, relocated, substitutions, removed, coefficients, len(prefix))
        forwarded, scalar_uses = forward_scalar_coefficients(witness["instrs"], candidates, targets, len(prefix))
    for benchmark in checked_layouts(kernel):
        if compare(original, witness["instrs"], initial_scratch_zero=True, header=benchmark.header()) != "PROVED":
            raise ValueError(f"ordered memory proof was inconclusive on the {benchmark.forest_p}-word header")
    delta = Counter(inserted)
    delta.subtract(engine for _, engine, _ in removed)
    delta.subtract(forwarded)
    report = {
        "coefficient_pairs": coefficients,
        "pairs": len(pairs),
        "reaching_reads_checked": checked,
        "scratch_words": base + 2 * (VLEN + 1),
        "retired_setup": dict(Counter(engine for _, engine, _ in removed)),
        "constructor": inserted,
        "forwarded_scalar_operands": scalar_uses,
        "retired_shared_setup": dict(forwarded),
        "issue_delta": dict(delta),
        "arithmetic_lane_delta": delta["alu"] + VLEN * delta["valu"],
        "additional_setup_bundles": len(prefix),
        "source_sha256": tape_digest(kernel),
        "result_sha256": tape_digest(witness),
        "ordered_memory_equivalence": "PROVED",
    }
    if "physical_postpass" in witness:
        report["parent_physical_postpass"] = witness.pop("physical_postpass")
    return witness, report


def main():
    import argparse
    import json
    from pathlib import Path

    from scripts.research.affine_select_repack import read_json

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("--out", type=Path, help="emit the ordered-proof-checked literal-prologue witness")
    parser.add_argument("--reuse-gap", type=int, default=0)
    parser.add_argument(
        "--forward-scalar-users",
        action="store_true",
        help="retire shared coefficient producers with only scalar reads",
    )
    args = parser.parse_args()
    if args.forward_scalar_users and args.out is None:
        parser.error("--forward-scalar-users requires --out")
    kernel = read_json(args.kernel)
    if args.out:
        if args.out.exists():
            parser.error("output must be a new path")
        transformed, report = materialize(
            kernel,
            reuse_gap=args.reuse_gap,
            forward_scalar_users=args.forward_scalar_users,
        )
        with args.out.open("x") as output:
            output.write(json.dumps(transformed, separators=(",", ":")) + "\n")
    else:
        report = census(kernel)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
