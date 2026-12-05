"""Rebuild and exhaustively audit every potential memory conflict on each arm."""

import json
import os
import sys
from pathlib import Path

import scripts.research

if os.environ.get("RETIMING_RESEARCH_PATH"):
    scripts.research.__path__.append(os.environ["RETIMING_RESEARCH_PATH"])

from fused_comparison import read_source, route
from retiming_control import digest

from alias_retime import audit_graph, make_graph


def main():
    archive, report_path, out = map(Path, sys.argv[1:4])
    original, ssa = read_source(archive)
    report = json.loads(report_path.read_bytes())
    rows = []
    for label in ("original", "direct", "banked"):
        tape = (
            original
            if label == "original"
            else route(original, ssa, report, fold_suffix=True, bank=label == "banked")[
                0
            ]
        )
        graph, traces = make_graph(tape)
        rows.append(
            {
                "arm": label,
                "source_sha256": digest(tape),
                "operations": graph.n,
                "memory_edges": len(graph.memory),
                "audit": audit_graph(graph, traces),
            }
        )
    with out.open("x") as f:
        json.dump(rows, f, indent=2)


if __name__ == "__main__":
    main()
