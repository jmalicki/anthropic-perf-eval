"""Observe one four-lane parity stream of the pinned 880 and a matched native packet control."""

import argparse
import hashlib
import json
from pathlib import Path
import random

from solver.count_bounds.child_arm_layouts import discover
from solver.count_bounds.packet_half_select import Calendar
from upstream.tests import frozen_problem as f


PUBLIC = "a96e06214ef8eb9417ceb8ef0163f9b57b40c3cd8b99b98f5a70b256ad71b1d9"


class Capture(f.Machine):
    def step(self, bundle, core):
        if self.cycle in self.wanted:
            self.snapshots[self.cycle] = (
                core.scratch[:],
                {
                    slot[1]: self.mem[core.scratch[slot[2]] : core.scratch[slot[2]] + 8]
                    for slot in bundle.get("load", ())
                    if slot[0] == "vload"
                },
            )
        super().step(bundle, core)


def snapshots(tape, tree, inputs, ticks):
    machine = Capture(f.build_mem_image(tree, inputs), tape, f.DebugInfo({}))
    machine.wanted, machine.snapshots = set(ticks), {}
    machine.enable_pause = machine.enable_debug = False
    machine.run()
    return machine.snapshots


def reference(tree, inputs, lane):
    value, idx = inputs.values[lane], 0
    for _ in range(3):
        value = f.myhash(tree.values[idx] ^ value)
        idx = 2 * idx + 1 + (value & 1)
    parent = tree.values[idx]
    value = f.myhash(parent ^ value)
    child = tree.values[2 * idx + 1 + (value & 1)]
    return parent, child, value


def compare_parity(public, native, cal, site, parity, seed):
    random.seed(seed)
    tree = f.Tree.generate(10)
    inputs = f.Input.generate(tree, 256, 16)
    reads = [cal.location(cal.defs[v]["id"]) for v in site.records]
    ns = cal.location(site.output)
    (parent_field,) = set(range(3)).difference(site.fields)
    parents = [cal.uses[k, parent_field] for k in reads]
    if any(len(uses) != 1 for uses in parents):
        raise ValueError("unexpected native parent liveness")
    parent_cycles = [uses[0][0][0] for uses in parents]
    ncap = snapshots(native, tree, inputs, [k[0] for k in reads] + parent_cycles + [ns[0], ns[0] + 1])
    pcap = snapshots(public, tree, inputs, range(37, 55))
    rows = []
    bit_values = set()
    ps = 51 + parity
    # This client pins one observed site. The generic schedule generator uses
    # no public coordinates, register numbers or score thresholds.
    cfg = public[ps]["flow"][0]
    for j in range(4):
        lane = 2 * j + parity
        load, base = 37 + j, (742, 714)[parity] + 2 * j
        packet = pcap[load][1][base]
        root = next(slot for slot in public[load + 1]["alu"] if slot[0] == "^" and base + 2 in slot[2:])
        state = pcap[ps][0]
        bit = int(bool(state[cfg[2] + 2 * j]))
        bit_values.add(bit)
        child = state[cfg[3 if bit else 4] + 2 * j]
        x = next(slot for slot in public[ps + 1]["alu"] if slot[0] == "^" and cfg[1] + 2 * j in slot[2:])
        target = x[1]
        nk = reads[lane]
        nwords = ncap[nk[0]][1][cal.slots[nk][1]]
        ncond = cal.slots[ns][2] + lane
        nbit = int(bool(ncap[ns[0]][0][ncond]))
        nchild = nwords[site.fields[0 if nbit else 1]]
        p, c, incoming = reference(tree, inputs, lane)
        encoded = 0xB55A4F09
        if not (
            packet[2] == nwords[parent_field] == p ^ encoded
            and child == nchild == c ^ encoded
            and pcap[load + 1][0][base + 2]
            == ncap[parent_cycles[lane]][0][cal.slots[nk][1] + parent_field]
            == packet[2]
            and pcap[ps + 2][0][target] == c ^ incoming
            and ncap[ns[0] + 1][0][cal.slots[ns][1] + lane] == c ^ incoming
        ):
            raise ValueError("captured inputs, parent read or final XOR diverge from reference")
        rows.append(
            {
                "lane": lane,
                "public_load": load,
                "public_parent": load + 1,
                "public_child_select": ps,
                "public_child_xor": ps + 1,
                "native_load": nk[0],
                "native_parent": parent_cycles[lane],
                "native_arm_xors": [cal.location(site.arm_ops[a * 8 + lane])[0] for a in (0, 1)],
                "native_select": ns[0],
                "public_parent_dest": root[1],
            }
        )
    return {
        "seed": seed,
        "parity": parity,
        "native_child_fields": site.fields,
        "native_parent_field": parent_field,
        "observed_branch_values": sorted(bit_values),
        "lanes": rows,
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("public", type=Path)
    p.add_argument("native", type=Path)
    p.add_argument("ssa", type=Path)
    p.add_argument("--parity", choices=("even", "odd", "both"), default="even")
    args = p.parse_args()
    public = json.loads(args.public.read_text())["instrs"]
    if (
        hashlib.sha256(json.dumps(public, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        != PUBLIC
    ):
        raise ValueError("public fixture digest differs")
    native = json.loads(args.native.read_text())["instrs"]
    schedule = json.loads(args.ssa.read_text())
    cal = Calendar(schedule, native)
    (site,) = [s for s in discover(schedule) if (s.round, s.group) == (4, 0) and s.fields in ((0, 1), (1, 2))]
    parities = (0, 1) if args.parity == "both" else (int(args.parity == "odd"),)
    print(
        json.dumps(
            [compare_parity(public, native, cal, site, a, seed) for a in parities for seed in (1, 7)],
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
