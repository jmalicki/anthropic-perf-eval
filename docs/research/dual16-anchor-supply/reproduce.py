"""Build and verify the ten-group alternative on the pinned competitive program."""

import argparse
import json
from pathlib import Path
import sys

import problem
from upstream.tests import frozen_problem
from suppliers import HERE, audit, setup
from build import lower
from check import contracts
from overlap import check_layout
from balance import shift
from native import common
from replay import run, prove


def main():
    if not __debug__:
        raise RuntimeError("run with assertions enabled")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-source", type=Path)
    parser.add_argument("--reschedule", type=Path, help="fresh directory for output of the stock pooled placer")
    args = parser.parse_args()
    path = HERE.parent / "interleaved-pooled-retiming/dual16-887.json.gz"
    source = setup.read_tape(path, setup.DUAL16_SHA)
    raw, description = lower(source)
    graph, groups = audit(source, problem, 123)
    proof = [contracts(source, description, graph, groups, h) for h in (7, 8)]
    shared, sharing = common(raw)
    paid, moves = shift(shared)
    assert len(moves) == 7 and setup.count(paid) == dict(alu=10510, valu=5193, store=621, load=1720, flow=860)
    digest = setup.digest(paid)
    assert digest == "e661c7490379ff60f0dc09039cdd0b3f4671aa6902bbb67b740b9c6139671523"
    result = dict(
        source_digest=setup.DUAL16_SHA,
        source=setup.count(source),
        raw=setup.count(raw),
        shared=setup.count(shared),
        paid=setup.count(paid),
        paid_digest=digest,
        paid_cycles=len(paid),
        bank=description,
        proof=proof,
        overlap=check_layout(graph, groups),
        shared_slots=sharing["removed"],
        rebound=moves,
        frames=[prove(paid, h) for h in (7, 8)],
        replays=[run(m, paid, s) for m in (problem, frozen_problem) for s in (1, 67, 123, 9241)],
    )
    if args.write_source:
        with args.write_source.open("x") as f:
            json.dump(paid, f, separators=(",", ":"))
    if args.reschedule:
        if not args.write_source:
            parser.error("--reschedule needs --write-source")
        sys.path[:0] = [
            str(HERE.parent / name)
            for name in ("interleaved-pooled-retiming", "scatter-alias-retiming", "ssa-gather-fields")
        ]
        from compare import run as schedule

        schedule(args.write_source, digest, args.reschedule, "stock")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
