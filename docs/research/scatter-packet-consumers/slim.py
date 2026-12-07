"""Replay the compact four-field producer with streamed P00 and native child selects."""

import argparse
import gzip
import json
from pathlib import Path

from aligned import summarize
from compact import schedule
from full import build
from replay import wire
from scripts.research import native_d5_one_anchor


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--write-stream", type=Path, help="save serialized fixed-retiming input to a new gzip file")
    parser.add_argument("--write-embedded", type=Path, help="save final colocated program to a new gzip file")
    args = parser.parse_args()
    for name, embed, extend in [("serial", False, False), ("colocated", True, False), ("extended", True, True)]:
        raw, cert = build(
            args.archive, aligned=True, stream_anchor=True, slim=native_d5_one_anchor, embed=embed, extend=extend
        )
        for stage, tape in [("raw", raw), ("strict", schedule(raw))]:
            print(json.dumps(summarize(name, stage, tape, cert)), flush=True)
        dest = args.write_stream if name == "serial" else args.write_embedded if extend else None
        if dest:
            with dest.open("xb") as stream:
                stream.write(gzip.compress(wire(raw), mtime=0))


if __name__ == "__main__":
    main()
