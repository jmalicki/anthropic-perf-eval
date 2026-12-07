"""Price and verify same-calendar setup aliases after the banked 888 grants."""

from argparse import ArgumentParser
from collections import Counter, defaultdict
from hashlib import sha256
from pathlib import Path
import json
import sys

from reuse import bind_slot, materialize, measure, replace_maximum

from scripts import lane_role_attribution as atr
from scripts.research.affine_select_repack import verify_same_memory
from scripts.research.constant_issue_repair import checked_ops, instruction_digest
from scripts.research.d5_d9_reload_frontier import Donor, bind_861
from scripts.memory_contract_report import report

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ssa-gather-fields"))
from discover import Index  # noqa: E402
from grant_frontier import address_groups  # noqa: E402
from packed_forwarding import Physical, discover, live_slice, lookup_ports  # noqa: E402
from packed_placement import Layout, recorded_shape  # noqa: E402

SEEDS = (123, 9241)
SOURCE = "223cdc2f2ba31b22ae06508f7117579a18b08062ff258d45afabf5d746bb4e10"
KERNEL = "60f8f2cc2f33750e479681a719ea42aba96dbcf7424dbde320a8732b5b2782de"
REFERENCE = "e25422b9281428cbde21b50e12606a9d672e9c34ecf706ed186b18c98572b4d4"


def histograms(tape, live=None):
    counts = []
    targets = []
    for seed in SEEDS:
        machine, layout, values = atr.run(tape, seed)
        roles, _ = atr.classify(machine, layout, values)
        table = Counter()
        candidate_refs = set()
        for node, (role, rnd, opcode, engine, *_) in roles.items():
            pc, _, si, _, *_ = machine.g.info[node]
            ref = pc, engine, si
            if live is not None and ref not in live:
                continue
            table[role, rnd, engine, opcode] += 1
            if role in ("constant/setup", "broadcast"):
                candidate_refs.add(ref)
        by_role = Counter()
        for (role, _, _, _), n in table.items():
            by_role[role] += n
        counts.append(
            {
                "seed": seed,
                "roles": dict(sorted(by_role.items())),
                "detail": [[*key, n] for key, n in sorted(table.items(), key=lambda x: str(x[0]))],
            }
        )
        targets.append(candidate_refs)
    return counts, set.intersection(*targets)


def lookup_grants(source, physical):
    shape = recorded_shape(source)
    records = [discover(source, Layout.from_params(*shape, upstream=upstream))["records"] for upstream in (False, True)]
    assert records[0] == records[1] and len(records[0]) == 16
    _, mix, loads, inputs = lookup_ports(physical, records[0])
    index = Index(source)
    by_round = {rnd: address_groups(index, physical, rnd) for rnd in (5, 7, 9)}
    assert {rnd: len(groups) for rnd, groups in by_round.items()} == {5: 32, 7: 0, 9: 32}
    return (mix | loads).union(*(g for groups in by_round.values() for g in groups.values())), inputs


def live_scratch(physical):
    """Count physically resident versions at each bundle's read boundary."""
    events = Counter()
    for (_, writer), readers in physical.users.items():
        # A new version cannot reach reads in its own write bundle.
        events[0 if writer is None else writer[0] + 1] += 1
        events[max(ref[0] for ref in readers) + 1] -= 1
    live = peak = 0
    for tick in range(len(physical.tape)):
        live += events[tick]
        peak = max(peak, live)
    highest = max(max(written | read, default=-1) for written, read in physical.effects.values())
    return {"peak_read_boundary": peak, "highest_address": highest}


def donor_setup(path, expected):
    rows = []
    for seed in SEEDS:
        d = Donor(path, 861, seed)
        groups = bind_861(d)
        reverse = defaultdict(set)
        for t, sources in d.operands.items():
            for _, p, _ in sources:
                if p is not None:
                    reverse[p].add(t[:3])
        hits = {}
        for position, (pc, slot) in d.slots.items():
            if position[1] != "alu" or slot[0] != "+":
                continue
            ref = (*position, 0)
            value = d.values[ref]
            if value in expected:
                hits.setdefault(value, []).append(
                    {
                        "pc": pc,
                        "tick": position[0],
                        "slot": slot,
                        "direct_uses": [
                            {"pc": d.slots[pos][0], "tick": pos[0], "engine": pos[1], "slot": d.slots[pos][1]}
                            for pos in sorted(reverse[ref])
                        ],
                    }
                )
        staged = {d.load_address[lane.pointer][4][:3] for group in groups for lane in group}
        suppliers = {d.operand((*store, 0), 0) for store in staged}
        rows.append(
            {
                "seed": seed,
                "absolute_setup_matches": hits,
                "actual_r7_pointer_stores": len(staged),
                "paid_r7_store_address_definitions": len(suppliers),
                "first_setup_addresses": [
                    {"value": d.values[t], "pc": d.slots[t[:3]][0], "slot": d.op(t), "direct": len(reverse[t])}
                    for t in sorted(suppliers)[:8]
                ],
            }
        )
    return rows


def main():
    cli = ArgumentParser(description=__doc__)
    for arg in ("ssa", "kernel", "reference", "output"):
        cli.add_argument(arg, type=Path)
    args = cli.parse_args()
    source_raw, kernel_raw = args.ssa.read_bytes(), args.kernel.read_bytes()
    assert sha256(source_raw).hexdigest() == SOURCE and sha256(kernel_raw).hexdigest() == KERNEL
    source, tape = json.loads(source_raw), json.loads(kernel_raw)
    public = json.loads(args.reference.read_bytes())["instrs"]
    assert instruction_digest(public) == REFERENCE
    physical = Physical(source, tape["instrs"])
    free, inputs = lookup_grants(source, physical)
    live = live_slice(physical, free, inputs)
    native_rows, kept_refs = histograms(tape["instrs"], live)
    donor_rows, _ = histograms(public)
    assert all(sum(row["roles"].values()) == 51420 for row in native_rows)
    # checked_ops numbers issues in the same order as this physical iteration.
    indices = {ref: i for i, ref in enumerate(physical.effects)}
    source_ids = {ref: i for i, ref in physical.refs.items()}
    pinned_targets = {indices[ref] for ref in kept_refs}
    ops, candidates, literals = measure(tape, pinned_targets)
    removed, edits, tested = replace_maximum(ops, candidates)
    rewritten = materialize(tape, ops, removed, edits)
    old, new = checked_ops(tape), checked_ops(rewritten)
    verify_same_memory(tape, new, [op.cycle for op in new], old)
    args.output.mkdir()
    dest = args.output / "witness.json"
    dest.write_text(json.dumps(rewritten, separators=(",", ":")))
    # Keep the original SSA-to-issue identities for grants and boundary roots.
    # Only this diagnostic positional map is projected onto the edited tape.
    rebound_ops = []
    for row in source["ops"]:
        pos = indices[physical.refs[row["id"]]]
        if pos not in removed:
            rebound_ops.append(row | {"slot": bind_slot(ops[pos], edits)})
    rebound = Physical(source | {"ops": rebound_ops}, rewritten["instrs"])
    mapped_grants = {rebound.refs[source_ids[ref]] for ref in free}
    mapped_roots = {rebound.refs[source_ids[ref]] for ref in inputs}
    rebound_counts = Counter(ref[1] for ref in live_slice(rebound, mapped_grants, mapped_roots))
    residual_lanes = rebound_counts["alu"] + 8 * rebound_counts["valu"]
    checked = report(dest, spec=source["run_options"]["memory_contract"], layouts="all")
    assert checked["ok"], checked["violations"]
    counts_before = Counter(op.engine for op in old)
    counts_after = Counter(op.engine for op in new)
    explanations = []
    id_by_index = {indices[ref]: i for ref, i in source_ids.items()}
    for i in sorted(removed):
        op = ops[i]
        source_id = id_by_index[i]
        explanations.append(
            {
                "producer": i,
                "ssa_id": source_id,
                "source_info": physical.ssa[source_id].get("source_info"),
                "pc": op.cycle,
                "engine": op.engine,
                "slot": op.slot,
                "writes": sorted(op.writes),
                "value_by_header_7_and_8": literals[i],
                "aliased_operands": [
                    {
                        "reader_pc": ops[read].cycle,
                        "reader_slot": ops[read].slot,
                        "operand": pos,
                        "new_word": edits[read, pos],
                        "supplier_issues": [
                            {"pc": ops[writer].cycle, "slot": ops[writer].slot, "issue": writer}
                            for base, writers in offers
                            if base == edits[read, pos]
                            for writer in writers
                        ],
                    }
                    for read, pos, offers in candidates[i]
                    if (read, pos) in edits
                ],
            }
        )
    same_ports = all(counts_after[engine] == counts_before[engine] for engine in ("valu", "load", "store", "flow"))
    assert same_ports and len(rewritten["instrs"]) == len(tape["instrs"])
    expected = {word for i in removed for word in literals[i][0] if word is not None}
    print(
        json.dumps(
            {
                "native": native_rows,
                "donor": donor_rows,
                "identities": {
                    "source": SOURCE,
                    "kernel": KERNEL,
                    "donor": REFERENCE,
                    "witness": instruction_digest(rewritten["instrs"]),
                },
                "setup_search": {"targets": len(pinned_targets), "sets_tested": tested, "removed": explanations},
                "donor_supply": donor_setup(args.reference, expected),
                "original_ports": counts_before,
                "witness_ports": counts_after,
                "replays": [[row["layout"], row["seed"]] for row in checked["samples"]],
                "remaining_lanes_after_grants": residual_lanes,
                "scratch_before": live_scratch(physical),
                "scratch_after": live_scratch(rebound),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
