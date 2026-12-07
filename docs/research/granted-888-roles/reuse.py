from collections import defaultdict
from itertools import combinations, groupby

from problem import SCRATCH_SIZE
from scripts.research.affine_select_repack import issue
from scripts.research.constant_issue_repair import checked_layouts, checked_ops
from verification.kernel_dataflow import _WrittenMemory
from verification.memory_alias import AliasTerms

# Retiring an instruction must not remove a possible fault. These ISA
# arithmetic operations are total on one word or a vector of words.
TOTAL = {"+", "-", "*", "^", "&", "|", "==", "<", "multiply_add", "vbroadcast"}


def sources(op):
    code = op.slot[0]
    e = op.engine
    if e == "alu":
        return [(2, 1, 0), (3, 1, 0)]
    if e == "valu":
        return [(2, 1, 0)] if code == "vbroadcast" else [(i, 8, 0) for i in range(2, len(op.slot))]
    if e == "load":
        if code == "const":
            return []
        return [(2, 1, op.slot[-1] if code == "load_offset" else 0)]
    if e == "store":
        return [(1, 1, 0), (2, 8 if code == "vstore" else 1, 0)]
    if code == "add_imm":
        return [(2, 1, 0)]
    if code in ("select", "vselect"):
        return [(i, 8 if code == "vselect" else 1, 0) for i in (2, 3, 4)]
    raise ValueError(op.slot)


def measure(tape, target_ops):
    ops = checked_ops(tape)
    # This map follows original reaching versions. Alternatives are evaluated in the original tape.
    states = []
    for layout in checked_layouts(tape):
        terms = AliasTerms()
        states.append((terms, _WrittenMemory(terms, layout.header()), [terms.const(0)] * SCRATCH_SIZE))
    writers = [None] * SCRATCH_SIZE
    candidates = {
        op.index: [] for op in ops if op.index in target_ops and op.engine in {"alu", "valu"} and op.slot[0] in TOTAL
    }
    values = {}
    for _, group in groupby(ops, key=lambda op: op.cycle):
        bundle = list(group)
        replicas = None
        for op in bundle:
            for pos, width, offset in sources(op):
                base = op.slot[pos] + offset
                actual = tuple(writers[base : base + width])
                supplying = {i for i in actual if i in candidates}
                if not supplying:
                    continue
                if replicas is None:
                    replicas = defaultdict(list)
                    for i, pair in enumerate(zip(*(s[2] for s in states), strict=True)):
                        replicas[pair].append(i)
                for defn in supplying:
                    check = tuple(tuple(s[2][base : base + width]) for s in states)
                    equal = [
                        (alt - offset, sorted((i for i in set(writers[alt : alt + width]) if i is not None)))
                        for alt in replicas[check[0][0], check[1][0]]
                        if alt != base
                        and alt - offset >= 0
                        and alt + width <= SCRATCH_SIZE
                        and defn not in writers[alt : alt + width]
                        and all(
                            tuple(s[2][alt : alt + width]) == expect for s, expect in zip(states, check, strict=True)
                        )
                    ]
                    candidates[defn].append((op.index, pos, equal))
        for s in states:
            issue(*s, bundle)
        for op in bundle:
            if op.index in candidates:
                values[op.index] = [
                    [terms.const_value(scratch[word]) for word in sorted(op.writes)] for terms, _, scratch in states
                ]
            for addr in op.writes:
                writers[addr] = op.index
    return ops, candidates, values


def replace_maximum(ops, candidates):
    """Choose a maximum collection of individually rebindable setup issues.

    A replacement must read originally reaching versions, none of which
    the same variant may retire. Allow a vanished consumer to disappear too.
    """
    eligible = [i for i, readers in candidates.items() if readers and all(offers for _, _, offers in readers)]
    best = (0, set(), {})
    tested = 0
    weights = {i: 8 if ops[i].engine == "valu" else 1 for i in eligible}
    for n in range(len(eligible) + 1):
        for combination in combinations(eligible, n):
            tested += 1
            removed = set(combination)
            weight = sum(weights[i] for i in removed)
            if weight <= best[0]:
                continue
            bindings = {}
            for i in combination:
                for reader, operand, offers in candidates[i]:
                    if reader in removed:
                        continue
                    valid = {base for base, writers in offers if removed.isdisjoint(writers)}
                    key = (reader, operand)
                    bindings[key] = bindings.get(key, valid) & valid
            if all(bindings.values()):
                best = (weight, removed, {key: min(words) for key, words in bindings.items()})
    return best[1], best[2], tested


def bind_slot(op, edits):
    return [edits.get((op.index, pos), word) for pos, word in enumerate(op.slot)]


def materialize(tape, ops, removed, edits):
    """Keep the issue calendar and every main-memory operation."""
    rewritten = [{} for _ in tape["instrs"]]
    for op in ops:
        if op.index in removed:
            continue
        rewritten[op.cycle].setdefault(op.engine, []).append(bind_slot(op, edits))
    assert all(rewritten), "fixed calendar must keep at least one issue per tick"
    return tape | {"instrs": rewritten}
