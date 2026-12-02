"""Add successive connected D3/D4 groups to a verified all-depth image."""

import argparse
from collections import Counter
import json
from pathlib import Path

from scripts.public_kernel_archive import MANIFEST, canonical, sha256, verify_program
from scripts.research.frozen_hash_band import census, study
from scripts.research.frozen_packet_splice import _full_replay


def grow(tape, start, stop, seconds):
    eligible = {tuple(band) for band in census(tape)["full_packet_prehash_candidates"]}
    emitted = Counter()
    solved, blocked, proofs = [], [], []
    for group in range(start, stop):
        pair = {(3, group), (4, group)}
        for bands in (pair, {(3, group)}, {(4, group)}):
            report, candidate = study(
                tape,
                bands,
                seconds,
                0,
                split_scalar=True,
                unaligned=True,
                coupled=bands & eligible,
            )
            if candidate is not None:
                tape = candidate
                emitted.update(report["emitted"])
                solved.extend(sorted(bands))
                proofs.append(report)
                if bands == pair:
                    break
            else:
                blocked.append({"bands": sorted(bands), "trials": report["trials"]})
    return tape, {"solved": solved, "blocked_attempts": blocked, "emitted": dict(emitted), "stages": proofs}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kernel", type=Path, required=True)
    parser.add_argument("--input-witness", type=Path, required=True)
    parser.add_argument("--witness", type=Path, required=True)
    parser.add_argument("--start-group", type=int, default=8)
    parser.add_argument("--stop-group", type=int, default=32)
    parser.add_argument("--seconds", type=float, default=10)
    parser.add_argument("--cases", type=int, default=32)
    args = parser.parse_args()
    if not 0 <= args.start_group < args.stop_group <= 32 or args.cases <= 0:
        parser.error("expected a nonempty group range within [0,32) and positive replay count")
    donor = verify_program(json.loads(args.kernel.read_text()), json.loads(MANIFEST.read_text())["kernels"]["880"])
    source = json.loads(args.input_witness.read_text())["instrs"]
    _full_replay(donor, source, args.cases)
    witness, report = grow(source, args.start_group, args.stop_group, args.seconds)
    report.update(
        {
            "source_sha256": sha256(canonical(source)),
            "program_sha256": sha256(canonical(witness)),
            "replay": _full_replay(donor, witness, args.cases),
        }
    )
    with args.witness.open("x") as stream:
        json.dump(
            {"forest_height": 10, "batch_size": 256, "rounds": 16, "instrs": witness}, stream, separators=(",", ":")
        )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
