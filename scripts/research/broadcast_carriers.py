"""Find and check straight-line fixed-schedule broadcast substitutions."""

import argparse
from collections import defaultdict
from copy import deepcopy
import json
from pathlib import Path

from problem import SCRATCH_SIZE, VLEN
from scripts.inspect_schedule import slot_effects
from verification.kernel_dataflow import Terms, _execute, check, format_report


def discover(kernel):
    """Track exact reaching writes and scalar values before each parallel issue."""
    terms = Terms()
    before = []
    scratch = [terms.const(0)] * SCRATCH_SIZE
    owners = [None] * SCRATCH_SIZE
    uses, slots, broadcasts = defaultdict(list), {}, {}
    touched = set()
    for pc, bundle in enumerate(kernel["instrs"]):
        before.append(scratch.copy())
        pending = {}
        for engine, insns in bundle.items():
            for j, slot in enumerate(insns):
                if engine not in {"alu", "valu", "load", "store", "flow"} or (
                    engine == "flow" and slot[0] not in {"add_imm", "select", "vselect", "pause", "halt"}
                ):
                    raise ValueError("requires ordinary straight-line issue and fully modeled scratch effects")
                key = pc, engine, j
                slots[key] = slot
                _, reads = slot_effects(engine, slot)
                for operand, (address, size) in enumerate(reads):
                    readers = set(owners[address : address + size])
                    for owner in readers - {None}:
                        uses[owner].append((key, operand, address, size, len(readers) == 1))
                    touched.update(range(address, address + size))
                if slot[0] == "vbroadcast":
                    broadcasts[key] = (scratch[slot[2]], owners[slot[2]])
                if engine == "store":
                    continue
                # Forget memory across distinct load slots, so intervening stores
                # and header layout cannot manufacture equality. Identity within
                # one slot at one address is safe.
                loaded = lambda address: terms._intern(("read", key, address))
                effect = _execute(terms, scratch.__getitem__, engine, slot, loaded)
                if effect is None:
                    continue
                dests, values, _ = effect
                for dest, value in zip(dests, values):
                    if not 0 <= dest < SCRATCH_SIZE or dest in pending:
                        raise ValueError("invalid write or ambiguous bundle")
                    pending[dest] = key, value
                    touched.add(dest)
        for dest, (owner, value) in pending.items():
            owners[dest], scratch[dest] = owner, value
    if terms.unproven_bool_conds:
        raise ValueError("unproved conditional simplification in carrier terms")
    free = sorted(set(range(SCRATCH_SIZE)) - touched)
    covered = []
    for key, (token, producer) in broadcasts.items():
        pc, _, _ = key
        _, dest, source = slots[key]
        readers = uses[key]
        if not readers:
            continue
        last = max(reader[0] for reader, *_ in readers)
        full = sum(size > 1 for _, _, _, size, _ in readers)
        # A disjoint uniform vector already present at production remains
        # useful only if all its needed lanes are available for every reader.
        snap = before[pc]
        roots = [
            a
            for a in range(SCRATCH_SIZE - VLEN + 1)
            if (a + VLEN <= dest or dest + VLEN <= a) and snap[a : a + VLEN] == [token] * VLEN
        ]
        witnesses = []
        if all(exclusive for _, _, _, _, exclusive in readers):
            for a in roots:
                if all(
                    before[reader[0]][a + addr - dest : a + addr - dest + size] == [token] * size
                    for reader, _, addr, size, _ in readers
                ):
                    witnesses.append(a)
        scalar = bool(
            producer
            and producer[1] == "alu"
            and len(uses[producer]) == 1
            and all(reader[1] == "alu" and size == 1 for reader, _, _, size, _ in readers)
        )
        covered.append(
            dict(
                pc=pc,
                slot=key[2],
                dest=dest,
                source=source,
                producer=producer,
                last=last,
                source_value=terms.const_value(token),
                vector_reads=full,
                scalar_reads=len(readers) - full,
                resident_candidates=witnesses,
                scalar_eligible=scalar,
                reads=readers,
            )
        )
    return covered, free


def reuse_resident(kernel):
    """Replace a broadcast by a disjoint live vector with the same per-read words."""
    new, replacements = deepcopy(kernel), []
    while True:
        sites, _ = discover(new)
        chosen = next(
            (
                s
                for s in sites
                if s["resident_candidates"]
                and all(new["instrs"][t][engine][i][0] != "load_offset" for (t, engine, i), *_ in s["reads"])
            ),
            None,
        )
        if chosen is None:
            return new, replacements
        base = chosen["resident_candidates"][0]
        for (t, engine, i), operand, address, _, _ in chosen["reads"]:
            slot = new["instrs"][t][engine][i]
            field = operand + (1 if engine == "store" else 2)
            if slot[field] != address:
                raise ValueError("unrecognized scratch operand")
            slot[field] = base + address - chosen["dest"]
        del new["instrs"][chosen["pc"]]["valu"][chosen["slot"]]
        replacements.append({"pc": chosen["pc"], "old": chosen["dest"], "resident": base})


def scalar_witness(kernel, sites, free):
    """Materialize single-use scalar producers through previously unused scratch."""
    new = deepcopy(kernel)
    program = new["instrs"]
    edits = []
    for site, spare in zip((s for s in sites if s["scalar_eligible"]), free):
        pc, e, j = site["producer"]
        program[pc][e][j][1] = spare
        for (use_pc, engine, r), operand, _, _, _ in site["reads"]:
            program[use_pc][engine][r][2 + operand] = spare
        edits.append((site["pc"], site["slot"], spare))
    for pc, j, _ in sorted(edits, reverse=True):
        del program[pc]["valu"][j]
    return new, edits


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("kernel", type=Path)
    ap.add_argument("ssa", type=Path)
    ap.add_argument("--reuse-resident", action="store_true", help="apply available uniform vector substitutions first")
    ap.add_argument("--out", type=Path, help="write the checked fixed-schedule scalar witness")
    args = ap.parse_args()
    kernel = json.loads(args.kernel.read_text())
    resident_edits = []
    if args.reuse_resident:
        kernel, resident_edits = reuse_resident(kernel)
    sites, free = discover(kernel)
    new, edits = scalar_witness(kernel, sites, free)
    report = check(new, json.loads(args.ssa.read_text()))
    if not report.ok or report.unproven_bool_conds:
        raise SystemExit(format_report(report))
    from solver.count_bounds.replay import simulate

    print(
        json.dumps(
            {
                "resident_replacements": resident_edits,
                "broadcasts_with_readers": len(sites),
                "globally_unused_words": free,
                "resident_vectors": [
                    (s["pc"], s["slot"], s["resident_candidates"]) for s in sites if s["resident_candidates"]
                ],
                "scalar_only": [(s["pc"], s["slot"], s["scalar_reads"]) for s in sites if not s["vector_reads"]],
                "edits": edits,
                "cycles": simulate(new),
                "dataflow": format_report(report),
            },
            indent=2,
        )
    )
    if args.out:
        args.out.write_text(json.dumps(new) + "\n")


if __name__ == "__main__":
    main()
