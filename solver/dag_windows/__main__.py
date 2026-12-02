"""Certify resource bounds for a finite mandatory scheduling DAG."""

import argparse
import json
from pathlib import Path

from .model import Graph
from .verify import verify


def read(path):
    return json.loads(Path(path).read_text())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    make = modes.add_parser("prove")
    make.add_argument("graph")
    make.add_argument("--resource", required=True)
    make.add_argument("--horizon", type=int, required=True)
    make.add_argument("--head", type=int, required=True)
    make.add_argument("--tail", type=int, required=True)
    make.add_argument("--witness", help="JSON object of start times, keyed by node id")
    make.add_argument("--out", required=True)
    check = modes.add_parser("verify")
    check.add_argument("graph")
    check.add_argument("certificate")
    check.add_argument("--at", type=int, help="also assess a new horizon using the same verified prices")
    args = parser.parse_args()
    try:
        graph = Graph(read(args.graph))
        if args.mode == "prove":
            from .prove import prove

            witness = read(args.witness) if args.witness else None
            cert = prove(graph, args.resource, args.horizon, args.head, args.tail, witness)
            result = verify(graph, cert)
            Path(args.out).write_text(json.dumps(cert, separators=(",", ":")) + "\n")
        else:
            result = verify(graph, read(args.certificate), horizon=args.at)
    except (ValueError, KeyError, IndexError, TypeError, AttributeError, OSError) as error:
        parser.exit(2, f"invalid input: {error}\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
