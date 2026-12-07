"""Price the branch bits used to choose a precomputed pointer on a real native graph."""

import argparse
from collections import Counter
import gzip
import hashlib
import json
from pathlib import Path

from anchor_relaxation import scaled_bit
from field_issue_cost import issue_cost
from semantic_floor import LaneTerms, account, lift


def checked_bit(terms, bit):
    if terms.nodes[bit][0] != "&" or not any(terms.constants.get(arg) == 1 for arg in terms.nodes[bit][1]):
        raise ValueError("expected a normalized hash bit")
    return bit


def branch_input(terms, node):
    first, second, _ = terms.nodes[node][1]
    (bit,) = [arg for arg in (first, second) if arg not in terms.constants]
    return checked_bit(terms, bit)


def sites(terms, packs):
    addresses = {args[0] for op, args in terms.nodes if op == "load"}
    pointers = {p for p in addresses if scaled_bit(terms, p, -4)}
    result = {}
    groups = []
    for pack in packs:
        if not pointers.intersection(pack):
            continue
        if not set(pack) <= pointers or len(set(pack)) != 8:
            raise ValueError("expected an entire eight-lane address group")
        for p in pack:
            high = terms.nodes[p][1][2]
            op, args = terms.nodes[high]
            if op == "select" and all(terms.nodes[a][0] == "load" for a in args[1:]):
                upper = checked_bit(terms, args[0])
            elif scaled_bit(terms, high, -8) and terms.nodes[args[2]][0] == "load":
                upper = branch_input(terms, high)
            else:
                raise ValueError("unrecognized upper pointer supplier")
            result[p] = (upper, branch_input(terms, p), op)
        groups.append(pack)
    if len(groups) != 32 or len(result) != 256:
        raise ValueError("could not reconstruct all 32 R7 address groups")
    return result, groups


def field_graph(source, stores, selected, mode):
    """Clone in topological order. Untouched memory-read lanes keep their distinct identities."""
    target = LaneTerms()
    ids = {}
    entry = set()
    for original, (op, args) in enumerate(source.nodes):
        if original in source.constants:
            node = target.literal(source.constants[original])
        elif original in selected:
            hi, lo, _ = selected[original]
            if mode == "given":
                node = target.term("supplied-pointer", (), original)
                entry.add(node)
            elif mode == "router":
                # One ideal issue after both bits, as cheap as a free memory read.
                node = target.term("load", (ids[hi], ids[lo]), original)
            elif mode == "registers":
                fields = [target.term("supplied-field", (), (original, i)) for i in range(4)]
                entry.update(fields)
                even = target.select(ids[hi], fields[2], fields[0])
                odd = target.select(ids[hi], fields[3], fields[1])
                node = target.select(ids[lo], odd, even)
            else:
                raise ValueError(mode)
        else:
            node = target.term(op, tuple(ids[arg] for arg in args), original)
        ids[original] = node
    return target, [(ids[a], ids[b]) for a, b in stores], entry


def audit(tape, horizon):
    packs = []
    terms, stores, addresses = lift(tape, vector_fmas=packs)
    found, groups = sites(terms, packs)

    def report(terms, stores, entry):
        stats = account(terms, stores, addresses, horizon, live_ins=entry)
        return {k: stats[k] for k in ("lower_bound", "terms", "strongest_windows", "target_deficit")}

    result = {
        "group_upper_supplier": dict(Counter(found[g[0]][2] for g in groups)),
        "original": report(terms, stores, set()),
    }
    result["physical_issues"] = issue_cost(tape, packs, groups)
    for mode in ("given", "router", "registers"):
        result[mode] = report(*field_graph(terms, stores, found, mode))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tape", type=Path)
    parser.add_argument("--horizon", type=int, default=860)
    args = parser.parse_args()
    raw = args.tape.read_bytes()
    tape = json.loads(gzip.decompress(raw) if raw.startswith(b"\x1f\x8b") else raw)
    code = tape if isinstance(tape, list) else tape["instrs"]
    digest = hashlib.sha256(json.dumps(code, separators=(",", ":")).encode()).hexdigest()
    print(json.dumps({"program_sha256": digest, "horizon": args.horizon, **audit(code, args.horizon)}, indent=2))


if __name__ == "__main__":
    main()
