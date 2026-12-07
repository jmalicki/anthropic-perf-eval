"""Bind the same typed producer and mux output identities across native builds."""

from collections import defaultdict
from pathlib import Path
import json


def source(folder):
    return json.loads((Path(folder) / "unplaced.json").read_bytes())["ssa_ops"]


def key(o):
    return tuple(
        json.dumps(o.get(k), sort_keys=True, separators=(",", ":"))
        for k in ("engine", "opcode", "dest", "srcs", "mem_loc", "source_info", "region")
    )


def lookup(ops):
    idx = defaultdict(list)
    for i, o in enumerate(ops):
        idx[key(o)].append(i)
    return idx


def site_token(o):
    return (o["dest"], json.dumps(o.get("source_info"), sort_keys=True), json.dumps(o.get("region"), sort_keys=True))


def match(forced, opened):
    fkey, okey = lookup(forced), lookup(opened)
    direct = {tu[0]: fkey[k][0] for k, tu in okey.items() if len(tu) == len(fkey.get(k, ())) == 1}
    seen = {site_token(o): i for i, o in enumerate(forced) if o["opcode"] == "multiply_add"}
    sites = {
        i: seen[site_token(o)]
        for i, o in enumerate(opened)
        if o["opcode"] == "select_choice" and o.get("fma_only_deps") and site_token(o) in seen
    }
    return direct, sites
