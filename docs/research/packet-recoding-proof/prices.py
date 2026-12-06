"""Replay the exact resource-price certificates on the two published binaries."""

from dataclasses import asdict
import gzip
from hashlib import sha256
import json
from pathlib import Path

from scripts.research.retiming_price_certificate import Certificate, Graph, verify

STUDY = Path(__file__).resolve().parent


def check():
    sources = json.loads((STUDY / "compiler.json").read_bytes())
    result = {}
    for program, price in (("dual16-887", "dual16-price"), ("rebound-885", "rebound-price")):
        name = f"{program}.json.gz"
        data = (STUDY.parent / "interleaved-pooled-retiming" / name).read_bytes()
        if sha256(data).hexdigest() != sources[name]["source_file_sha256"]:
            raise ValueError(f"unexpected input {name}")
        code = json.loads(gzip.decompress(data))
        graph = Graph.from_tape(
            {"instrs": code}, project_valu_shift=True, independent_lanes=True, dependency_scope="scratch-dataflow"
        )
        for demand in graph.demand:
            # Grant every original scalar issue access to the entire arithmetic pool.
            demand.pop("alu", None)
        cert = Certificate.from_json(json.loads((STUDY / f"{price}.json").read_bytes()))
        if cert.earlier < max(graph.cycles) or cert.later < cert.horizon - 1:
            raise ValueError("price must leave every clock free across the target horizon")
        checked = verify(graph, cert)
        if checked.status != "capacity_infeasible":
            raise ValueError(checked)
        result[program] = {"lower_bound": cert.horizon + 1, **asdict(checked)}
    return result


if __name__ == "__main__":
    print(json.dumps(check(), indent=2, sort_keys=True))
