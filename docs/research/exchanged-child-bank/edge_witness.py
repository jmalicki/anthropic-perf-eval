"""Check retained two-edge timing witnesses in a fixed emitted memory graph."""
import collections
import json
import sys


def certify(ops):
    by_id = {op["id"]: op for op in ops}
    incoming = {
        op["id"]: {edge["source"]: (edge["kind"], edge["latency"])
                   for edge in op.get("mem_deps", [])}
        for op in ops
    }
    def round_of(node):
        return by_id[node].get("region", {}).get("round")

    counts = collections.Counter()
    frozen = set()
    examples = {}
    certificates = []
    for kind in ("raw", "war", "waw"):
        for target in incoming:
            if round_of(target) != 7:
                continue
            for source, (mode, lag) in list(incoming[target].items()):
                if mode != kind or round_of(source) != 6:
                    continue
                counts[kind, "original"] += 1
                if (source, target) in frozen:
                    continue
                for middle, (_, second) in incoming[target].items():
                    first = incoming[middle].get(source)
                    if first is None or first[1] + second < lag:
                        continue
                    if kind == "raw" and (round_of(middle) != 7 or by_id[middle]["opcode"] != "store"):
                        continue
                    certificates.append((source, middle, target, lag))
                    break
                else:
                    continue
                frozen.update(((source, middle), (middle, target)))
                del incoming[target][source]
                counts[kind, "removed"] += 1
                examples.setdefault(kind, [source, middle, target])
    for source, middle, target, lag in certificates:
        assert incoming[middle][source][1] + incoming[target][middle][1] >= lag
    return {"counts": {" ".join(k): v for k, v in counts.items()}, "examples": examples}


def check_refills(ops):
    by_id = {op["id"]: op for op in ops}
    definitions = {op["dest"]: op for op in ops if op.get("dest")}
    observed = []
    for read in ops:
        if read.get("region", {}).get("round") != 7 or read["opcode"] != "vload":
            continue
        raw = [by_id[e["source"]] for e in read.get("mem_deps", []) if e["kind"] == "raw"]
        if not any(op.get("region", {}).get("round") == 6 for op in raw):
            continue
        base = read["srcs"][0]["VReg"]["id"]
        offsets = set()
        for store in raw:
            if store.get("region") != read["region"] or store["opcode"] != "store":
                continue
            addr = definitions.get(f"v{store['srcs'][0]['VReg']['id']}_s")
            if not addr or addr["opcode"] != "+" or addr["srcs"][0]["VReg"]["id"] != base:
                continue
            off = addr["srcs"][1]["VReg"]["id"]
            if off:
                scalar = definitions.get(f"v{off}_s")
                if not scalar or scalar["opcode"] != "const_choice":
                    continue
                off = scalar["srcs"][0]["Imm"]
            offsets.add(off)
        assert set(range(8)) <= offsets, (read["id"], offsets)
        observed.append(read["id"])
    return observed


if __name__ == "__main__":
    with open(sys.argv[1]) as source:
        ops = json.load(source)["ssa_ops"]
    result = certify(ops)
    result["fully_refilled_reads"] = check_refills(ops)
    print(json.dumps(result, indent=2))
