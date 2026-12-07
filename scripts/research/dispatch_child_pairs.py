"""Price a child-only scratch-to-memory transfer on the finite lookup ladder."""

import argparse
from dataclasses import replace
from itertools import permutations
import json
from pathlib import Path

from scripts.research import dispatch_consumer as consumer
from scripts.research import dispatch_replay as replay
from scripts.research import dispatch_rungs as rung
from scripts.research import dispatch_schedule as schedule
from scripts.research import dispatch_setup as setup
from scripts.research.dispatch_promotion import access


def child_only(program, layout):
    """Repack adjacent child ports when the case XOR already consumes the node.

    Accept a closed finite case chain, before adding any memory observers.
    Each selected row supplies two adjacent child words and a separate
    node word. Stores issue from left to right, and later stores cover the old
    padding, leaving only a single six-word disposable fringe.
    """
    covered = {pc for stage in program.stages for pc in stage}
    if any(bundle and pc not in covered for pc, bundle in enumerate(program.code)):
        raise ValueError("unexpected instruction outside the closed case chain")
    header = rung.LAYOUT_HEADERS[layout]
    start = header[5]
    ports = {}
    destinations = {}
    for group, port in sorted(program.ports.items()):
        if any(len(port[name]) != rung.VLEN for name in ("x", "c1", "c2")):
            raise ValueError("expected three complete port planes")
        children = {name: [] for name in ("c1", "c2")}
        for lane, node in enumerate(port["x"]):
            ordinal = rung.VLEN * group + lane
            old = start + 3 * ordinal
            new = start + 2 * ordinal
            first = next((f for f in (0, 1) if port["c1"][lane] == ("m", old + f)), None)
            if first is None or port["c2"][lane] != ("m", old + first + 1):
                raise ValueError("expected adjacent children in each source record")
            destinations[old] = (new, node, first)
            children["c1"].append(("m", new))
            children["c2"].append(("m", new + 1))
        ports[group] = port | children
    end = start + 2 * len(destinations) + rung.VLEN - 2
    if end > header[6] or not set(range(start, end)) <= program.workspace:
        raise ValueError("could not prove a private, physically backed child bank")

    code = list(program.code)
    constants = dict(program.constants)
    ordered = []
    cases = set()
    address_words = set()
    for stage_index, stage in enumerate(program.stages):
        stage_writes = set()
        for pc in stage:
            bundle = code[pc]
            stores = bundle.get("store", ())
            if len(stage) == 1:
                if stores or (cases and bundle):
                    raise ValueError("unexpected effect outside the closed case chain")
                continue
            if stage_index + 1 >= len(program.stages):
                raise ValueError("case has no declared successor stage")
            following = program.stages[stage_index + 1]
            flow = bundle.get("flow", ())
            if len(following) == 1:
                follows_chain = len(flow) == 1 and tuple(flow[0]) == ("jump", following[0]) and pc not in program.tables
            else:
                follows_chain = (
                    len(flow) == 1
                    and flow[0][0] == "jump_indirect"
                    and tuple(program.tables.get(pc, ())) == tuple(following)
                )
            if not follows_chain:
                raise ValueError("case must jump to the next declared stage")
            if len(stores) != 2 or bundle.get("load"):
                raise ValueError("case needs two VSTOREs and no memory observer")
            words = []
            shifts = []
            for opcode, address, source in stores:
                original = program.constants.get(address)
                if opcode != "vstore" or original not in destinations:
                    raise ValueError("unproved case record footprint")
                new, node, first = destinations[original]
                node_source = source + (0 if first == 1 else 2)
                if source < 0 or source + first + rung.VLEN > rung.SCRATCH:
                    raise ValueError("unproved full scratch view")
                uses = [op for op in bundle.get("alu", ()) if op[0] == "^" and op[1] == node and op[3] == node_source]
                if len(uses) != 1:
                    raise ValueError("case does not read the same record node")
                constants[address] = new
                address_words.add(address)
                words.append(original)
                shifts.append((opcode, address, source + first))
            stage_writes.add(tuple(words))
            code[pc] = bundle | {"store": shifts}
            cases.add(pc)
        if len(stage) > 1:
            if len(stage_writes) != 1:
                raise ValueError("every variant must write the same child pair slots")
            ordered.extend(stage_writes.pop())
    if ordered != sorted(destinations) or any(row.get("store") and pc not in cases for pc, row in enumerate(code)):
        raise ValueError("case stores do not cover all child records in overwrite order")
    # The only changed constants are immutable store destinations. Even the
    # unread tail of each physical source view must exclude these words.
    for pc, bundle in enumerate(code):
        for engine, slots in bundle.items():
            for slot in slots:
                reads, writes = access(engine, slot)
                if engine == "store" and pc in cases:
                    reads = reads[1:]
                if address_words.intersection(reads) or address_words.intersection(writes):
                    raise ValueError("store destination shared with another scratch use")
    # Repacking relies on the source stores occurring in stage order on every path.
    # A stage list alone cannot establish the destinations of the machine's jumps.
    replay.verify_all_paths(program, len(program.ports), layout=layout, source_program=program)
    return replace(
        program,
        name="child-only-chain",
        code=code,
        constants=constants,
        ports=ports,
        workspace=frozenset(range(start, end)),
    )


def lookup_fields(evidence, lookup_round):
    """Read the field order from a finite admitted canonical SSA receipt."""
    layouts = {}
    for layout in evidence["layouts"]:
        matches = [r for r in layout["records"] if r["annotation"].get("round") == lookup_round]
        if not matches:
            raise ValueError("no canonical lookups for the requested round")
        fields = set()
        for record in matches:
            flat = record["tree_origin_field_order"]
            if (
                len(flat) != 24
                or record["key_to_row"] != list(reversed(range(8)))
                or not record["known_abi_calendar_checked"]
            ):
                raise ValueError("the source must prove eight reverse-indexed live lookup rows")
            matching = {
                (root, left, right)
                for root, left, right in permutations(range(3))
                if right == left + 1
                and all(
                    flat[i + left] == 2 * flat[i + root] + 1 and flat[i + right] == 2 * flat[i + root] + 2
                    for i in range(0, len(flat), 3)
                )
            }
            if len(matching) != 1:
                raise ValueError("could not prove the ordered child pair in a source record")
            fields.update(matching)
        layouts[tuple(layout["header_pointers"])] = (fields, len(matches))
    if len(layouts) != len(rung.LAYOUT_HEADERS) or any(len(fields) != 1 for fields, _ in layouts.values()):
        raise ValueError("a unique field order is required in both ABIs")
    orders = set().union(*(fields for fields, _ in layouts.values()))
    if len(orders) != 1:
        raise ValueError("field order differs between ABIs")
    return {
        "record_fields": orders.pop(),
        "admitted_per_layout": [count for _, count in layouts.values()],
        "source_sha256": evidence["source_sha256"],
        "lookup_round": lookup_round,
    }


def measure(groups, background, budget, proof):
    from scripts.research.dispatch_choice_study import fingerprint

    fields = (0, 1, 2) if proof is None else proof["record_fields"]
    for layout in rung.LAYOUT_HEADERS:
        baseline = replay.fixture("native-gather", groups, layout=layout, record_fields=fields)
        chain = replay.fixture(
            "native-chain", groups, layout=layout, case_origin=128 + sum(background), record_fields=fields
        )
        raw = (baseline, chain, child_only(chain, layout))
        arms = {p.name: setup.charge_setup(consumer.extend(p, groups, layout)) for p in raw}
        for arm in (*arms, "open"):
            report, clocks = schedule.solve_case(
                arms if arm == "open" else {arm: arms[arm]},
                background,
                budget=budget,
                pricing=True,
                resource_groups=True,
                prefer_floor=True,
            )
            row = {"arm": arm, "layout": layout, "groups": groups, "background": background, "solver": report}
            if proof is not None:
                row["lookup_proof"] = proof
            if clocks is not None:
                program = arms[report["implementation"]]
                physical = replay.materialize(program, *clocks, report["cycles"])
                options = {
                    "layout": layout,
                    "background": background,
                    "expected_cycles": report["cycles"],
                    "source_program": program,
                }
                checked = consumer.verify_all_paths(physical, groups, **options)
                checked_replay = consumer.replay(physical, groups, **options)
                row |= {
                    "digest": fingerprint(physical),
                    "issues": checked.path_issues,
                    "observations": [
                        {k: v for k, v in case.items() if k != "pcs"} for case in checked_replay["replays"]
                    ],
                }
            print(json.dumps(row), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--groups", choices=(1, 2, 3, 4), default=1, type=int)
    parser.add_argument("--loads", default=20, type=int)
    parser.add_argument("--budget", default=2.0, type=float)
    parser.add_argument("--lookup-proof", type=Path)
    parser.add_argument("--lookup-round", type=int, default=14)
    args = parser.parse_args()
    proof = (
        None
        if args.lookup_proof is None
        else lookup_fields(json.loads(args.lookup_proof.read_text()), args.lookup_round)
    )
    measure(args.groups, (0, 0, args.loads, 0), args.budget, proof)


if __name__ == "__main__":
    main()
