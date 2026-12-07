"""Check actual scalar scratch identities, stored pointers and reachability of all D5 rows."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from problem import myhash
from verification.kernel_dataflow import ssa_values
from verification.ssa_equivalence import Layout, NormTerms, _TemporalMemory, well_formed


def operand(op, position):
    return op["srcs"][position]["VReg"]["id"]


def audit(schedule, upstream):
    source = well_formed(schedule, "landmarks")
    layout = Layout.from_params(16, 256, 10, upstream=upstream)
    terms = NormTerms(layout, layout.sample_images(2, 0), temporal_memory=True)
    memory = _TemporalMemory(terms)
    last = max(
        i
        for i, op in enumerate(source["ssa_ops"])
        if op["opcode"] == "vstore" and (op.get("source_info") or {}).get("phase") == "load_data"
    )
    setup = source | {"ssa_ops": source["ssa_ops"][: last + 1]}
    values = ssa_values(setup, terms, memory).values
    groups = source["vector_group_lanes"]
    stores, payloads = {}, {}
    for op in setup["ssa_ops"]:
        if op["opcode"] != "vstore":
            continue
        address = operand(op, 0)
        word = terms.const_value(values[address][0])
        if layout.indices_p <= word < layout.indices_p + 384:
            stores[word] = address
        if layout.indices_p + 384 <= word < layout.indices_p + 512:
            for lane, reg in enumerate(groups[str(operand(op, 1))]):
                if (word + lane - layout.indices_p - 384) % 4 == 1:
                    payloads[word + lane] = reg
    shared = []
    for row in range(32):
        home = layout.indices_p + 384 + 4 * row + 1
        landmark = layout.indices_p + 12 * (row + 1)
        if terms.const_value(memory.words[home]) != landmark:
            raise ValueError(f"incorrect D5 pointer at row {row}")
        if stores.get(landmark) == payloads[home]:
            shared.append(row)
    producers = {int(op["dest"][1:].split("_")[0]): op for op in source["ssa_ops"] if op.get("dest")}
    aliases = {lane: int(vector) for vector, lanes in groups.items() for lane in lanes}
    origins = Counter()
    for op in source["ssa_ops"]:
        region = op.get("region") or {}
        if (
            region.get("round") == 7
            and region.get("group") is not None
            and op["opcode"] == "-"
            and op["engine"] == "alu"
        ):
            reg = operand(op, 0)
            producer = producers.get(reg) or producers[aliases[reg]]
            origins[producer["opcode"]] += 1
    return {"header_words": layout.forest_p, "identical_register_rows": shared, "scalar_address_sources": origins}


def row_witnesses():
    # A single fixed, legal tree suffices: every node is zero. Choose the incoming
    # value independently for any selected lane. No probability argument is needed.
    witnesses = {}
    for initial in range(65536):
        value, row = initial, 0
        for _ in range(5):
            value = myhash(value)
            row = 2 * row + (value & 1)
        witnesses.setdefault(row, initial)
        if len(witnesses) == 32:
            return [witnesses[row] for row in range(32)]
    raise ValueError("missing D5 row witness")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("schedule", type=Path)
    blob = p.parse_args().schedule.read_bytes()
    print(
        json.dumps(
            {
                "ssa_sha256": sha256(blob).hexdigest(),
                "zero_tree_inputs": row_witnesses(),
                "layouts": [audit(json.loads(blob), u) for u in (False, True)],
            },
            indent=2,
        )
    )
