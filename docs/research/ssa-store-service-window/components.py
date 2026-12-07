"""Compose guard prices only for independently extracted, disjoint native region DAGs."""

import argparse
import json
from collections import defaultdict
from hashlib import sha256
from pathlib import Path

from measure import service


def audit(paths, window):
    components = defaultdict(set)
    sources = []
    for path in paths:
        raw = path.read_bytes()
        source = json.loads(raw)
        all_ops = source["ssa_ops"]
        groups = {op["region"]["group"] for op in all_ops if op.get("region", {}).get("group") is not None}
        report = service(source, {"raw", "war", "waw"}, local=True, window=window)
        charges = {g: report["by_group"][str(g)] for g in groups}
        for g, charge in charges.items():
            components[g].add(charge)
        sources.append(dict(file=path.parent.name, sha256=sha256(raw).hexdigest(), charges=charges))
    return dict(
        window=window, sources=sources, component_menus={g: sorted(menu) for g, menu in sorted(components.items())}
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sources", nargs="+", type=Path)
    parser.add_argument("--window", type=int, nargs=2, required=True, metavar=("RELEASE", "TRAILING"))
    args = parser.parse_args()
    print(json.dumps(audit(args.sources, args.window), sort_keys=True, indent=2))
