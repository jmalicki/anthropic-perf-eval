"""Reconstruct source-paid four-, two- and single-field packet consumer controls."""

import argparse
import gzip
import json
from pathlib import Path
from aligned import summarize
from full import build
from replay import wire
from compact import schedule


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--write-stream", type=Path, help="save the native child-select arm in a new gzip file")
    args = parser.parse_args()
    for name, fields, stream in [("one-field", 1, False), ("two-field", 2, False), ("stream", 1, True)]:
        raw, cert = build(args.archive, aligned=True, uniform_sink=True, pointer_fields=fields, stream_anchor=stream)
        for stage, tape in [("raw", raw), ("strict", schedule(raw))]:
            print(json.dumps(summarize(name, stage, tape, cert)), flush=True)
        if not stream:
            projected = schedule(raw, dead_sink_offset=167)
            print(json.dumps(summarize(name, "projected", projected, cert)), flush=True)
        if stream and args.write_stream:
            with args.write_stream.open("xb") as out:
                out.write(gzip.compress(wire(raw), mtime=0))


if __name__ == "__main__":
    main()
