"""Rebuild full sourced five-field tapes, verify scratch and replay both ABIs."""

import argparse
import json
from pathlib import Path

from aligned import summarize
from compact import schedule
from full import build
from scripts.research import native_d5_five_fields as five

GROUPS = (1, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12)
ARMS = {
    "one": ((), False),
    "conditional": (GROUPS, False),
    "dual": ((1, 4, 6, 8, 10, 12, 14, 16, 18, 20, 22), True),
    "dual16": (GROUPS + (13, 14, 15, 16, 17), True),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("arm", choices=ARMS)
    args = parser.parse_args()
    groups, dual = ARMS[args.arm]
    tape, cert = build(
        args.archive,
        aligned=True,
        slim=five,
        stream_anchor=True,
        interleaved=True,
        d9_groups=range(32),
        two_anchor_groups=iter(groups),
        dual_reload=dual,
    )
    for stage, body in (("raw", tape), ("compacted", schedule(tape))):
        record = summarize(args.arm, stage, body, cert)
        record["two_anchor_groups"] = groups
        print(json.dumps(record), flush=True)


if __name__ == "__main__":
    main()
