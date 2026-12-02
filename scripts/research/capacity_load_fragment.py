"""capacity_load row on a hand-built fragment (mirrors model.rs: the row and the makespan tie).

Run: `uv run python scripts/research/capacity_load_fragment.py` (1 worker, 10 s per solve).

Seven ConstChoice ops 1..7. Ops 1, 2 are binary (Load | AddImm: one literal y_i = add_imm).
Ops 3..7 are N-way (Load | AddImm | ALU derivation from 1 and 2): one literal per encoding.
Machine: load 2, flow 1, alu 12. ALU derivations wait one cycle after both operands.

The schedule: 1 and 2 load at cycle 0, 3..7 on the ALU at cycle 1. Makespan 2, every engine
within capacity. The row `2*makespan + sum(binary add_imm) >= load_count` (load_count = 7, all
ConstChoices sit on the Load engine) reads 4 + 0 >= 7: the valid schedule is cut.
"""

import sys

from ortools.sat.python import cp_model

FIXED = {1: ("load", 0), 2: ("load", 0), 3: ("alu", 1), 4: ("alu", 1), 5: ("alu", 1), 6: ("alu", 1), 7: ("alu", 1)}


def build(row: str, fixed: bool):
    m = cp_model.CpModel()
    H = 8
    cyc = {i: m.new_int_var(0, H - 1, f"c{i}") for i in range(1, 8)}
    enc = {}
    for i in range(1, 8):
        names = ["load", "add_imm"] + (["alu"] if i >= 3 else [])
        enc[i] = {n: m.new_bool_var(f"{n}{i}") for n in names}
        m.add_exactly_one(enc[i].values())
    ivs = {"load": [], "add_imm": [], "alu": []}
    for i in range(1, 8):
        for n, b in enc[i].items():
            ivs[n].append(m.new_optional_fixed_size_interval_var(cyc[i], 1, b, f"iv_{n}{i}"))
        if "alu" in enc[i]:
            for j in (1, 2):  # derivation reads constants 1 and 2
                m.add(cyc[i] >= cyc[j] + 1).only_enforce_if(enc[i]["alu"])
    m.add_cumulative(ivs["load"], [1] * len(ivs["load"]), 2)
    m.add_cumulative(ivs["add_imm"], [1] * len(ivs["add_imm"]), 1)
    m.add_cumulative(ivs["alu"], [1] * len(ivs["alu"]), 12)
    makespan = m.new_int_var(0, H, "makespan")
    # model.rs section 10: makespan = max_cycle + 1 (tied to the last cycle)
    max_cycle = m.new_int_var(0, H - 1, "max_cycle")
    m.add_max_equality(max_cycle, list(cyc.values()))
    m.add(makespan == max_cycle + 1)
    load_count = 7
    y_binary = sum(enc[i]["add_imm"] for i in (1, 2))
    if row == "current":  # model.rs: 2*makespan + y >= load_count, y = binary add_imm literals
        m.add(2 * makespan + y_binary >= load_count)
    elif row == "corrected":  # y also counts every N-way op that does not load
        m.add(2 * makespan + y_binary + sum(1 - enc[i]["load"] for i in range(3, 8)) >= load_count)
    if fixed:
        for i, (n, c) in FIXED.items():
            m.add(cyc[i] == c)
            m.add(enc[i][n] == 1)
    m.minimize(makespan)
    s = cp_model.CpSolver()
    s.parameters.num_workers = 1
    s.parameters.max_time_in_seconds = 10
    st = s.solve(m)
    return s.status_name(st), (s.value(makespan) if st in (cp_model.OPTIMAL, cp_model.FEASIBLE) else None)


if __name__ == "__main__":
    for row in ("current", "none", "corrected"):
        for fixed in (True, False):
            status, ms = build(row, fixed)
            print(f"row={row:9s} fixed={str(fixed):5s} -> {status} makespan={ms}")
    sys.exit(0)
