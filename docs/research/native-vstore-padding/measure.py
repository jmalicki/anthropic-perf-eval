"""Build both native padding arms, check lowering, and compare outputs on both ABIs."""

import argparse
import json
from collections import Counter
from hashlib import sha256
from pathlib import Path

from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import build_kernel_with_args
from scripts.memory_contract_report import report
from solver.emission_plan import expand_plan
from verification.kernel_dataflow import _WrittenMemory, check, ssa_values
from verification.memory_alias import AliasTerms


def build(arm, plan, output):
    opts = plan["build_options"] | dict(
        forest_height=10,
        batch_size=256,
        rounds=16,
        memory_contract="graded",
        address_forms={f"r3.g{i}": form for i, form in enumerate(plan["incumbent"]["address_encoding"])},
    )
    parent, middle, target = [dict(record) for record in opts["packet_records"]]
    parent.update(stride=4, offset=64)
    middle.update(
        offset=0,
        anchor=dict(field=3, target_depth=7, half_anchors=False, chain_setup_offsets=True),
        bilinear=dict(source_offset=64, source_stride=4, strides=[-32, 32]),
    )
    target.update(offset=0, stride=4, lease_values=False, tree_resident=0, lookup="anchor", digit_flow=False)
    opts.update(
        packet_records=[parent, middle, target],
        packet_address_reuse_prefix=[32 if r == 9 else 0 for r in range(16)],
        packet_address_full_bias_sites=[[9, g] for g in range(32)],
    )
    if arm == "padding":
        opts["transform"] = [*opts["transform"], "dead-vstore-padding"]
    schedule = output / f"{arm}.ssa.json"
    kernel = output / f"{arm}.kernel.json"
    tape, stats = build_kernel_with_args(
        emission_plan=expand_plan(plan, 16, 32, 10), output_json=str(schedule), verbose=False, **opts
    )
    save_kernel_to_json(tape, kernel, 10, 256, 16, 123, memory_contract="graded")
    record = json.loads(kernel.read_bytes())
    schedule_data = json.loads(schedule.read_bytes())
    proof = check(record, schedule_data)
    assert proof.ok, proof.findings[:5]
    physical = report(kernel, layouts="all")
    assert physical["ok"], physical["violations"]
    ports = Counter(engine for bundle in tape for engine, ops in bundle.items() for _ in ops)
    counts = dict(
        cycles=len(tape),
        tape_sha256=sha256(json.dumps(tape, separators=(",", ":"), sort_keys=True).encode()).hexdigest(),
        ports=ports,
        weighted_arithmetic=ports["alu"] + 8 * ports["valu"],
        peak_scratch=stats["peak_live"],
        max_address=stats["max_addr"],
        replayed=[[sample["layout"], sample["seed"]] for sample in physical["samples"]],
    )
    return schedule_data, counts


def compare(base, changed):
    receipts = {}
    for header in (7, 8):
        nodes, batch = 2047, 256
        indices = header + nodes
        values = indices + batch
        image = (16, nodes, batch, 10, header, indices, values)
        if header == 8:
            image += (values + batch,)
        terms = AliasTerms()
        prior = ssa_values(base, terms, _WrittenMemory(terms, image))
        updated = ssa_values(changed, terms, _WrittenMemory(terms, image))
        assert prior.stores.keys() == updated.stores.keys()
        changed_words = {
            terms.const_value(key) for key, (value, _) in updated.stores.items() if value != prior.stores[key][0]
        }
        tree_padding = {header + word for word in range(3, 511, 4)}
        assert changed_words & set(range(header, indices)) == tree_padding
        assert header + 511 not in changed_words
        assert all(word is not None and header <= word < values for word in changed_words)
        lanes = sum(word.bit_count() for op in changed["ssa_ops"] if (word := op.get("vstore_padding", 0)))
        assert len(changed_words) == lanes == 135
        receipts[str(header)] = dict(
            tree_padding=len(tree_padding),
            index_padding=lanes - len(tree_padding),
            preserved_tree_word=511,
            live_values=batch,
            store_footprint_unchanged=True,
        )
    return receipts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.mkdir()
    plan = json.loads(Path("docs/studies/stage1-graded-883-plan.json").read_bytes())
    base, baseline = build("baseline", plan, args.output)
    changed, padding = build("padding", plan, args.output)
    evidence = dict(baseline=baseline, padding=padding, symbolic=compare(base, changed))
    (args.output / "receipt.json").write_text(json.dumps(evidence, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
