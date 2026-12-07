"""Recover actual lowered opcode at each of the 32 pinned mux outputs."""

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from map_mux import source, match
from scripts.inspect_schedule import slot_effects


def lowered_mix(schedule, targets):
    by_dst = {o["dest"]: o for o in schedule["ssa_ops"] if o["dest"] is not None}
    writes = defaultdict(list)
    for o in schedule["ops"]:
        writes[o["cycle"]].append(o)
    results = {}
    for group, value in sorted(targets.items()):
        op = by_dst[value]
        base = schedule["vreg_to_addr"][f"VReg {{ id: {int(value[1:-2])}, width: Vector }}"]
        hits = []
        for concrete in writes[op["cycle"]]:
            e, slot = concrete["engine"], concrete["slot"]
            if e not in ("flow", "valu") or slot[0] not in ("vselect", "multiply_add"):
                continue
            stores, _ = slot_effects(e, slot)
            if stores == [(base, 8)]:
                hits.append((concrete, slot))
        assert len(hits) == 1, (group, value, op["cycle"], hits)
        concrete, slot = hits[0]
        results[group] = {"cycle": concrete["cycle"], "opcode": slot[0], "out": value}
    return results


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("forced", type=Path)
    ap.add_argument("opened", type=Path)
    ap.add_argument("folders", nargs="+", type=Path)
    args = ap.parse_args()
    f, o = source(args.forced), source(args.opened)
    _, ms = match(f, o)
    targets = {o[i]["source_info"]["group"]: o[i]["dest"] for i in ms}
    assert set(targets) == set(range(32))
    for folder in args.folders:
        s = json.loads((folder / "ssa.json").read_bytes())
        observed = lowered_mix(s, targets)
        counts = Counter(x["opcode"] for x in observed.values())
        print(
            json.dumps(
                dict(arm=folder.name, cycles=s["total_cycles"], bound=s.get("lb_cycles"), mix=counts, sites=observed)
            )
        )


if __name__ == "__main__":
    main()
