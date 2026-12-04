"""Report D3 contacts and observed packet-load windows on the released 880 tape."""

from collections import Counter, defaultdict
import gzip
import json
from pathlib import Path

from scripts.lane_role_attribution import T_VALUE, classify, run
from scripts.research.affine_select_repack import layouts
from scripts.research.constant_issue_repair import checked_ops
from scripts.research.dead_packet_store_lanes import state
from verification.memory_alias import AliasTerms

TAPE = Path(__file__).resolve().parents[1] / "packed-pooled-880/kernel.json.gz"
D3_STARTS = tuple(range(0, 24, 3))


def finite_d3_contacts(tape):
    ops = checked_ops(tape)
    for layout in layouts(tape, require_complete=True):
        header = layout.header()
        memory, events = state(ops, AliasTerms(), header)
        counts = Counter()
        for _, _, opcode, base in events:
            if opcode != "vload":
                continue
            starts = tuple(sorted(address - header[5] for address in (memory.possible.get(base) or ())))
            if len(starts) > 1 and set(starts).intersection(D3_STARTS):
                counts[starts] += 1
        if counts != {D3_STARTS: 512}:
            raise ValueError(f"Unexpected D3 contacts under header {header[4]}: {counts}")
        print(json.dumps({"header_words": header[4], "d3_loads": counts[D3_STARTS], "d3_starts": D3_STARTS}))


def packet_load_clocks(tape):
    for seed in (123, 9241):
        simulation, layout, values = run(tape["instrs"], seed)
        roles, _ = classify(simulation, layout, values)
        graph = simulation.g
        ticks = defaultdict(list)
        for node, kind in enumerate(graph.kind):
            if kind != "load" or graph.info[node][4] != "vload" or graph.info[node][3] != 0:
                continue
            address, payload = (edge[0] for edge in graph.preds[node])
            if graph.kind[payload] != "store" or not graph.taint[address] & T_VALUE:
                continue
            offset = graph.info[payload][1] - (values - tape["batch_size"])
            if 0 <= offset < 504:
                _, round_number, *_ = roles[address]
                ticks[round_number].append(graph.info[node][5][0])
        print(
            json.dumps(
                {
                    "seed": seed,
                    "packet_loads": {
                        r: {"count": len(ticks[r]), "first_tick": min(ticks[r]), "last_tick": max(ticks[r])}
                        for r in (3, 5, 7, 14)
                    },
                }
            )
        )


def main():
    with gzip.open(TAPE) as source:
        tape = json.load(source)
    finite_d3_contacts(tape)
    packet_load_clocks(tape)


if __name__ == "__main__":
    main()
