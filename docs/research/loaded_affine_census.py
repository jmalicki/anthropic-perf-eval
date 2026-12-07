"""Inspect the pinned full native SSA's nested VSELECT input representations."""

import argparse
from collections import Counter
import gzip
from hashlib import sha256
import json
from pathlib import Path

SOURCE = "84b67184f2f5983588e585be863c43c7d9969cec7283f91088943a5c341cf43b"


def reg(src):
    value = src.get("VReg")
    return (value["id"], value["width"]) if value else None


def dest(op):
    value = op.get("dest")
    if not value:
        return None
    number, width = value[1:].split("_")
    return int(number), {"s": "scalar", "v": "vector"}[width]


def main(path, expected_sha256=SOURCE):
    raw = gzip.decompress(path.read_bytes()) if path.suffix == ".gz" else path.read_bytes()
    digest = sha256(raw).hexdigest()
    if digest != expected_sha256:
        raise ValueError("unexpected native SSA digest")
    ops = json.loads(raw)["ssa_ops"]
    definitions = {}
    for op in ops:
        key = dest(op)
        if key in definitions:
            raise ValueError("SSA has duplicate destination")
        if key:
            definitions[key] = op
    rounds, shapes, palettes = Counter(), Counter(), []
    for root in ops:
        if (root["engine"], root["opcode"]) != ("flow", "vselect") or len(root["srcs"]) != 3:
            continue
        yes, no = (definitions.get(reg(root["srcs"][i])) for i in (1, 2))
        if not yes or not no or any((op["engine"], op["opcode"]) != ("flow", "vselect") for op in (yes, no)):
            continue
        if reg(yes["srcs"][0]) != reg(no["srcs"][0]):
            continue
        values = [definitions.get(reg(op["srcs"][i])) for op in (no, yes) for i in (2, 1)]
        shape = tuple((op["engine"], op["opcode"]) if op else ("undef", "lane") for op in values)
        shapes[repr(shape)] += 1
        round_no = (root.get("region") or {}).get("round")
        rounds[str(round_no)] += 1
        scalar = [definitions.get(reg(op["srcs"][0])) if op and op["opcode"] == "vbroadcast" else None for op in values]
        if not all(op and (op["engine"], op["opcode"]) == ("alu", "-") for op in scalar):
            continue
        subtrahends = [reg(op["srcs"][1]) for op in scalar]
        constants = [definitions.get(reg(op["srcs"][0])) for op in scalar]
        if len(set(subtrahends)) != 1 or not all(op and op["opcode"] in ("const", "const_choice") for op in constants):
            continue
        offsets = [op["srcs"][0]["Imm"] & 0xFFFFFFFF for op in constants]
        if (offsets[3] - offsets[2] - offsets[1] + offsets[0]) & 0xFFFFFFFF:
            continue
        palettes.append(dict(root_id=root["id"], round=round_no, offsets=offsets, common_subtrahend=subtrahends[0]))
    print(
        json.dumps(
            dict(
                source_sha256=digest,
                op_count=len(ops),
                nested_vselects=sum(rounds.values()),
                by_round=rounds,
                arm_shapes=shapes,
                scalar_sub_palettes=palettes,
            ),
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--expected-sha256", default=SOURCE, help="SHA-256 of the uncompressed SSA")
    args = parser.parse_args()
    main(args.source, args.expected_sha256)
