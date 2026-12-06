"""Fuse a case result with its unique straight-line XOR consumer on a full tape."""

from argparse import ArgumentParser
from collections import defaultdict
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path

import problem
from scripts.inspect_schedule import slot_effects
from scripts.research import full_wide_finite_lookup as wide
from solver.control_dispatch.boundary import bounds, check, solve_region


def scratch_versions(stages):
    """Index word versions at bundle entry and all their original observers."""
    current, defs, users, dated = {}, {}, defaultdict(list), {}
    for tick, stage in enumerate(stages):
        updates = {}
        for op in stage:
            dated[op.key] = tick, op
            defs[op.key] = {word: current.get(word) for word in op.reads}
            for word, provider in defs[op.key].items():
                users[word, provider].append(op.key)
            for word in op.writes:
                if word in updates:
                    raise ValueError("ambiguous scratch definition")
                updates[word] = op.key
        current.update(updates)
    return defs, users, dated


def move_reads(study, op, moves):
    if op.engine not in {"alu", "valu"}:
        raise ValueError("XOR result has a non-arithmetic observer")
    _, ranges = slot_effects(op.engine, op.slot)
    patched = list(op.slot)
    for i, (base, size) in enumerate(ranges, start=2):
        old = list(range(base, base + size))
        new = [moves.get(word, word) for word in old]
        if new != list(range(new[0], new[0] + size)):
            raise ValueError("XOR result rebinding splits a packed reader")
        patched[i] = new[0]
    result = study.issue(op.key, op.engine, patched, op.orig)
    if result.writes != op.writes:
        raise ValueError("rebinding changed an observer's outputs")
    return result


def fuse_consumers(study, stages, region, root_words, zero, exit_pc):
    """Reuse each root copy's physical port for its XOR and rebind readers by version.

    Memory, other case definitions, and surviving ordinary scratch operand
    versions are unchanged. The caller supplies linked, exhaustive case tables.
    """
    defs, users, dated = scratch_versions(stages)
    family_dates = [dated[f"family_{i}"][0] for i in range(len(region["families"]))]
    first_case = family_dates[0]
    prepare = first_case - 1
    entry_op = next(op for op in stages[prepare] if op.slot[0] == "jump_indirect")
    zero_writers = {}
    for family in range(len(family_dates)):
        key = f"family_{family}"
        zero_writers[key] = defs[key][zero]
    if len(set(zero_writers.values())) != 1 or dated[next(iter(zero_writers.values()))][1].slot != ("const", zero, 0):
        raise ValueError("case copy zero has a different reaching definition")

    removed, readers, rules = set(), defaultdict(dict), {}
    proof = []
    for family, tick in enumerate(family_dates):
        key = f"family_{family}"
        case = dated[key][1]
        for root in sorted(case.writes & root_words):
            observers = users[root, key]
            if len(observers) != 1:
                raise ValueError("case root has a non-unique observer")
            (xor_key,) = observers
            _, xor = dated[xor_key]
            name, dest, left, right = xor.slot
            if xor.engine != "alu" or name != "^" or (left == root) == (right == root):
                raise ValueError("root case definition needs one scalar XOR consumer")
            hash_word = right if left == root else left
            writer = defs[xor_key][hash_word]
            if writer is None:
                raise ValueError("XOR has no reaching input writer")
            writer_date, producer = dated[writer]
            if writer_date >= prepare:
                raise ValueError("XOR input is unavailable at dispatch entry")
            if hash_word in region["case_outputs"] | region["temporary"] | set(region["keys"]):
                raise ValueError("dispatch construction may clobber the XOR input")
            if any(hash_word in op.writes for stage in stages[prepare : tick + 1] for op in stage):
                raise ValueError("XOR input's case-entry version differs from the consumer")
            downstream = users[dest, xor_key]
            if not downstream:
                raise ValueError("fused XOR needs a live result")
            for use in downstream:
                if root in dated[use][1].reads:
                    raise ValueError("observer already reads the scratch result port")
                readers[use][dest] = root
            removed.add(xor_key)
            rules[root] = (hash_word, key, dest, xor_key)
            proof.append(
                dict(
                    root=root,
                    family=key,
                    hash_input=hash_word,
                    hash_producer=producer.orig,
                    producer_source_stage=writer_date,
                    consumer=xor.orig,
                    direct_destination=dest,
                    direct_conflicts=[
                        [i, op.orig]
                        for i in range(tick + 1, dated[xor_key][0] + 1)
                        for op in stages[i]
                        if (dest in op.reads or dest in op.writes) and op.key != xor_key
                    ],
                    readers=[dated[use][1].orig for use in downstream],
                )
            )
    if set(rules) != root_words or removed & readers.keys():
        raise ValueError("incomplete or cyclic root fusion")

    changed_families = []
    for family, cases in enumerate(region["families"]):
        key = f"family_{family}"
        expected = {root for root, rule in rules.items() if rule[1] == key}
        changed = []
        for case in cases:
            bundle, found = [], set()
            for slot in case["alu"]:
                op, dest, table_word, rhs = slot
                if dest not in expected:
                    bundle.append(slot)
                    continue
                if op != "+" or rhs != zero or dest in found:
                    raise ValueError("case has an unexpected root copy")
                bundle.append(("^", dest, table_word, rules[dest][0]))
                found.add(dest)
            if found != expected:
                raise ValueError("case lacks a uniform root port")
            changed.append({"alu": bundle, "flow": case["flow"]})
        changed_families.append(changed)

    changed_stages = [
        [
            replace(op, reads=op.reads | {rule[0] for rule in rules.values() if rule[1] == op.key})
            if op.key.startswith("family_")
            else move_reads(study, op, readers[op.key])
            if op.key in readers
            else op
            for op in stage
            if op.key not in removed
        ]
        for stage in stages
    ]
    changed_defs, _, _ = scratch_versions(changed_stages)
    # An old XOR observer must see the same lane of the new fused family.
    # All other surviving operands retain exactly their reaching writer.
    root_by_consumer = {xor_key: (root, family) for root, (_, family, _, xor_key) in rules.items()}
    for key, found in changed_defs.items():
        expected = {}
        for word, writer in defs[key].items():
            if writer in removed:
                rebound, family = root_by_consumer[writer]
                if readers[key].get(word) != rebound:
                    raise ValueError("missing exact source-version rewrite")
                expected[rebound] = family
            else:
                expected[word] = writer
        if key.startswith("family_"):
            expected.update(
                {
                    hash_word: defs[xor_key][hash_word]
                    for hash_word, family, _, xor_key in rules.values()
                    if family == key
                }
            )
        if found != expected:
            raise ValueError(f"reaching scratch versions changed for {key}")

    # Before the splice, stages and tape PCs agree. After it, each original
    # straight-line bundle maps to exactly one stage regardless of occupancy.
    suffix = [
        {engine: [tuple(slot) for slot in slots] for engine, slots in bundle.items()} for bundle in region["suffix"]
    ]
    for i in range(family_dates[-1] + 1, len(stages)):
        bundle = defaultdict(list)
        for op in changed_stages[i]:
            bundle[op.engine].append(op.slot)
        suffix[i - family_dates[-1] - 1] = dict(bundle)
    if len(suffix) != len(stages) - family_dates[-1] - 1 or exit_pc != region["old_bases"][-1] + wide.PAIR_CASES:
        raise ValueError("case suffix has an inconsistent layout")
    return (
        dict(region, families=changed_families, suffix=suffix),
        changed_stages,
        dict(
            entry=entry_op.pc_base,
            root_words=sorted(root_words),
            lane_proofs=proof,
            rewritten_static_cases=sum(map(len, changed_families)),
            output="reuse-case-root-port",
        ),
    )


def run(original, retained, placement, out, *, solve):
    study = wide.boundary_study()
    region = wide.discover(retained, placement)
    prior, _, _, exit_pc = study.trial_stages(original, retained, placement, retained=True)
    roles = placement["scratch_bases"]
    root = set(range(roles["root"], roles["root"] + problem.VLEN))
    fused, fused_stages, fusion = fuse_consumers(study, prior, region, root, roles["scalars"], exit_pc)
    tapes, bases, spans, shapes = {"original": original}, {"original": []}, {"original": 0}, {}
    for name, source in (("copy", region), ("fused", fused)):
        for width in (2, 4):
            arm = f"{name}{width}"
            tapes[arm], shapes[arm] = wide.relink(source, width)
            bases[arm], spans[arm] = shapes[arm]["case_bases"], 8**width
    samples = wide.replay(tapes, bases, spans)
    for width in (2, 4):
        old = [r for r in samples if r["arm"] == f"copy{width}"]
        new = [r for r in samples if r["arm"] == f"fused{width}"]
        for a, b in zip(old, new, strict=True):
            assert (a["abi"], a["seed"], a["path"]) == (b["abi"], b["seed"], b["path"])
            assert {**a["issues"], "alu": a["issues"]["alu"] - problem.VLEN} == b["issues"]
    for name, tape in tapes.items():
        if name != "original":
            write(out / f"serial-{name}.json", tape)

    results = []
    if solve:
        begin, end = 845, 874
        proved_memory = study.old_addresses(original)
        unchanged = study.assign_memory(study.original_stages(original), proved_memory, placement)
        arms, parts = [], {}
        for name in tapes:
            if name == "original":
                stages = unchanged
            else:
                source_stages = fused_stages if name.startswith("fused") else prior
                stage_replacement = wide.replacement_stages(
                    study, source_stages, tapes[name], len(region["keep"]), bases[name], spans[name]
                )
                stages = study.assign_memory(stage_replacement, proved_memory, placement)
            stop = end + len(stages) - len(unchanged)
            if stages[:begin] + stages[stop:] != unchanged[:begin] + unchanged[end:]:
                # Equivalent exterior operation/slot rows still have the same
                # map, even when the changed region makes their memory proof conservative.
                def exterior(rows):
                    return [[(op.key, op.engine, op.slot) for op in row] for row in rows]

                assert exterior(stages[:begin] + stages[stop:]) == exterior(unchanged[:begin] + unchanged[end:])
            arm, parts[name], _ = study.graph(stages, begin=begin, split_end=stop, name=name)
            check(arm, arm.hint, stop - begin, study.CAPS)
            arms.append(arm)
        horizon = max(max(arm.hint) + 1 for arm in arms)
        for fixed in (*tapes, None):
            result, dates = solve_region(arms, study.CAPS, horizon=horizon, budget=2, fixed=fixed, metrics=True)
            row = dict(arm=fixed or "open", **result)
            if fixed:
                row["arm_sha256"] = wide.arm_digest(next(arm for arm in arms if arm.name == fixed))
            if dates is not None:
                selected = result["selected"]
                width = int(selected[-1]) if selected != "original" else None
                emitted = wide.emit_regional(
                    region,
                    original,
                    tapes[selected],
                    parts[selected],
                    dates,
                    result["cycles"],
                    begin,
                    end,
                    bases[selected],
                    spans[selected],
                    width,
                )
                chosen_bases = []
                if width:
                    (entry,) = [
                        tick
                        for op, tick in zip(parts[selected], dates, strict=True)
                        if op.engine == "flow" and op.slot[0] == "jump_indirect"
                    ]
                    chosen_bases = [begin + entry + 1 + i * spans[selected] for i in range(len(bases[selected]))]
                witnesses = wide.replay(
                    {"original": original, "selected": emitted},
                    {"original": [], "selected": chosen_bases},
                    {"original": 0, "selected": spans[selected]},
                )
                rows = [w for w in witnesses if w["arm"] == "selected"]
                total = len(original) - (end - begin) + result["cycles"]
                assert all(w["cycles"] == total for w in rows)
                row.update(total_cycles=total, sha256=wide.digest(emitted), replays=rows)
                write(out / f"regional-{fixed or 'open'}.json", emitted)
            if fixed:
                row["floor"] = bounds(next(arm for arm in arms if arm.name == fixed), study.CAPS)
            results.append(row)
            print({k: row[k] for k in ("arm", "selected", "cycles", "bound", "deterministic_time")}, flush=True)
    return dict(fusion=fusion, serial_arms=shapes, samples=samples, regional=results)


def write(path, obj):
    with path.open("x") as stream:
        json.dump(obj, stream, separators=(",", ":"))
        stream.write("\n")


def main():
    if not __debug__:
        raise ValueError("run with assertions enabled")
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("placement", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--solve", action="store_true")
    args = parser.parse_args()
    inputs = Path("docs/research/dispatch-choice-schedule/full-inputs")
    original = wide.read_pinned(inputs / "renamed-original.json.gz", wide.BASE)
    retained = wide.read_pinned(inputs / "retained-trial.json.gz", wide.TRIAL)
    study = wide.boundary_study()
    placement = json.loads(args.placement.read_bytes())
    projection = json.dumps({k: placement[k] for k in study.PLACEMENT_FIELDS}, sort_keys=True, separators=(",", ":"))
    if sha256(projection.encode()).hexdigest() != study.PLACEMENT:
        raise ValueError("unexpected pinned placement receipt")
    args.out.mkdir()
    receipt = run(original, retained, placement, args.out, solve=args.solve)
    write(args.out / "receipt.json", receipt)


if __name__ == "__main__":
    main()
