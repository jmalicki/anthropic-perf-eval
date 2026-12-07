"""Check all-input equivalence of a compiled register route and its actual source."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from verification.ssa_equivalence import check_temporal_equivalence


def check(original, changed):
    paths = [original / "ssa.json", changed / "ssa.json"]
    sources = [path.read_bytes() for path in paths]
    results = check_temporal_equivalence(*(json.loads(s) for s in sources), values_only=True, samples=2)
    if any(not result.ok for result in results):
        raise ValueError([result.verdict for result in results])
    return dict(
        ssa_sha256=[sha256(s).hexdigest() for s in sources],
        proofs=[
            dict(
                header_words=result.layout.forest_p,
                compared=result.compared,
                proved=result.proved_words,
                temporal=result.temporal_memory,
            )
            for result in results
        ],
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("out", type=Path)
    p.add_argument("--pair", nargs=3, action="append", required=True, metavar=("NAME", "ORIGINAL", "CHANGED"))
    args = p.parse_args()
    records = {name: check(Path(a), Path(b)) for name, a, b in args.pair}
    args.out.write_text(json.dumps(records, indent=2) + "\n")
