"""Re-emit complete canonical programs at SSA-discovered legal table placements."""

from collections import Counter
from hashlib import sha256
import json
import argparse
from pathlib import Path
from scripts.emission_record_choices import linked_placements
from solver.count_bounds.linked_packet_placement import verify_fields

ROOT = Path(__file__).resolve().parents[3]
from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import build_kernel_with_args
from solver.count_bounds.replay import simulate_samples
from solver.emission_plan import expand_plan
from verification.kernel_dataflow import check


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ssa", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    args.out.mkdir(exist_ok=True)
    plan = json.loads((ROOT / "docs/studies/stage1-graded-883-plan.json").read_text())
    records = plan["build_options"]["packet_records"]
    batch = 256
    source = json.loads(args.ssa.read_text())
    coverage, links, candidates = linked_placements(source, {"packet_records": records}, allow_values=True)
    moving = sorted(links)[0][:2]
    valid = [(d, n) for pair, d, n in candidates if pair == moving]
    unchanged = [
        (d, n)
        for (pair, d, n), rs in candidates.items()
        if pair == moving and all(r.get("lease_values") == o.get("lease_values") for r, o in zip(rs, records))
    ]
    print(
        json.dumps(
            dict(
                coverage=coverage,
                links={str(k): v for k, v in links.items()},
                moving=moving,
                legal=len(valid),
                fixed_neighbor=[a for a, b in valid if b == 0],
                shared=[a for a, b in valid if a == b],
                original_leases=len(unchanged),
            )
        ),
        flush=True,
    )
    # Emit representative orders first, then every remaining bounded candidate.
    reverse = [(a, b) for a, b in valid if b < 0 and a > 0]
    arms = [(0, 0), min((a, b) for a, b in valid if a == b and a > 0), min(reverse, key=lambda p: (-p[1], p[0]))]
    for delta, rest in arms + [a for a in valid if a not in arms]:
        schedule = args.out / "current.ssa.json"
        packet = candidates[moving, delta, rest]
        options = plan["build_options"] | dict(
            rounds=16,
            batch_size=batch,
            forest_height=10,
            packet_records=packet,
            address_forms={f"r3.g{i}": v for i, v in enumerate(plan["incumbent"]["address_encoding"])},
        )
        instrs, stats = build_kernel_with_args(
            emission_plan=expand_plan(plan, 16, 32, 10), output_json=str(schedule), verbose=False, **options
        )
        kpath = args.out / "current.kernel.json"
        save_kernel_to_json(instrs, str(kpath), 10, batch, 16, 123, values_only=True)
        kernel = json.loads(kpath.read_text())
        emitted = json.loads(schedule.read_text())
        payloads = verify_fields(source, emitted, records, packet)
        report = check(kernel, emitted)
        assert report.ok
        samples = simulate_samples(kernel, seeds=(123, 9241))
        digest = sha256(json.dumps(instrs, separators=(",", ":")).encode()).hexdigest()
        if (delta, rest) == (0, 0):
            assert digest == "4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b"
        counts = Counter()
        for bundle in instrs:
            for e, ops in bundle.items():
                counts[e] += len(ops)
        print(
            json.dumps(
                dict(
                    delta=delta,
                    neighbor=rest,
                    records=packet,
                    issues=counts,
                    arithmetic=counts["alu"] + 8 * counts["valu"],
                    verified_stage_words=payloads,
                    address_sites=dict(stats["transform_sites"]).get("affine-packet-address", 0),
                    cycles=stats["cycles"],
                    sha256=digest,
                    samples=samples,
                )
            ),
            flush=True,
        )


if __name__ == "__main__":
    main()
