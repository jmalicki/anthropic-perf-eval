"""Compare native fixed-instruction one-group deep cones using physical D10 bindings."""

import argparse
from collections import defaultdict
import json
from pathlib import Path

from scripts.research import deep_cone_rung
from scripts.research.public_d5_d9_cone import closure, trace


def d10_loads(tape, ssa):
    groups = defaultdict(list)
    placed = {op["id"]: op for op in ssa["ops"]}
    for op in ssa["ssa_ops"]:
        if op["opcode"] != "vload" or op["source_info"]["round"] != 10:
            continue
        phys = placed[op["id"]]
        tick, engine = phys["cycle"], phys["engine"]
        slot = [phys["slot"][0], *map(int, phys["slot"][1:])]
        matches = [i for i, issued in enumerate(tape[tick][engine]) if issued == slot]
        if len(matches) != 1:
            raise ValueError("ambiguous physical D10 slot")
        groups[op["source_info"]["group"]].append((tick, engine, matches[0]))
    if set(groups) != set(range(32)) or any(len(slots) != 8 for slots in groups.values()):
        raise ValueError("expected one D10 VLOAD per item")
    return groups


def native_trace(groups):
    def bound(instrs, cycles, seed, **kwargs):
        ledger = {}
        trace(instrs, cycles, seed, ledger_only=True, capture=ledger, all_select_arms=True)
        tails = set().union(*ledger["tails"].values())
        words = defaultdict(dict)
        for token, raw in ledger["load_address"].items():
            words[token[:3]][raw[0]] = token
        bindings = {}
        for group, slots in groups.items():
            for lane, slot in enumerate(slots):
                item = 8 * group + lane
                address = ledger["memory"][4] + ledger["reference"][10, item, "idx"]
                source = words[slot][address]
                if source not in closure(ledger["parents"], ledger["d10_nodes"][item], tails):
                    raise ValueError(f"wrong D10 node version for item {item}")
                bindings[item] = source
        return trace(instrs, cycles, seed, d10_bindings=bindings, **kwargs)

    return bound


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tape", type=Path)
    parser.add_argument("--ssa", type=Path, help="bind ambiguous D10 addresses on the dual-field tape before padding")
    args = parser.parse_args()
    code = json.loads(args.tape.read_bytes())["instrs"]
    if args.ssa:
        deep_cone_rung.trace = native_trace(d10_loads(code, json.loads(args.ssa.read_bytes())))
    for window in ((5, 7), (7, 9)):
        print(json.dumps(deep_cone_rung.run(args.tape, len(code), window, 1, deterministic_time=2)), flush=True)


if __name__ == "__main__":
    main()
