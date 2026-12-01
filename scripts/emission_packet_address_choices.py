"""Measure carrying physical addresses through the first packet and deep-pointer boundaries."""

import multiprocessing
import tempfile
from itertools import islice
from pathlib import Path

from scripts.emission_memory_choices import (
    CSE_CLASSES, CSE_SIGNATURE, PACKET_ADDRESS_FLOW_BIAS, PACKET_ADDRESS_REUSE,
)
from scripts.study_bank_pointer import measure
from solver.emission_plan import plan_document


def carry_bounds(options, pointer_start_prefix):
    """Compute available prefixes for this benchmark's first two packet transitions."""
    deep = options.get("packet_groups") or 0
    shallow = (options.get("shallow_packet_groups") or [0])[0]
    target = 5 + (options.get("packet_levels") or 2)
    if options.get("packet_layout", "packed") != "packed" or options.get("index_form") != "mirrored":
        return 0, target, 0
    if not deep or target not in (7, 8):
        return 0, target, 0
    return min(shallow, deep), target, min(deep, pointer_start_prefix[target])


def propose(packet_cap, pointer_cap, slots):
    """Rank quotas by slot demand using separate and connected transition costs."""
    from ortools.sat.python import cp_model

    model = cp_model.CpModel()
    packet = model.NewIntVar(int(packet_cap > 0), packet_cap, "packet_carry")
    pointer = model.NewIntVar(int(pointer_cap > 0), pointer_cap, "pointer_carry")
    connected = model.NewIntVar(0, min(packet_cap, pointer_cap), "connected")
    model.AddMinEquality(connected, (packet, pointer))
    floor = model.NewIntVar(0, sum(slots.values()), "capacity_floor")
    # Reusing both addresses drops two additional VALU ops for every connected group.
    model.Add(60 * floor >= slots["alu"] + 8 * (slots["valu"] + packet - pointer - 2 * connected))
    model.Add(floor >= slots["flow"] + packet + pointer)
    model.Add(2 * floor >= slots["load"])
    model.Add(2 * floor >= slots["store"])
    model.Minimize((packet_cap + pointer_cap + 1) * floor - packet - pointer)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    status = solver.Solve(model)
    if status != cp_model.OPTIMAL:
        raise RuntimeError(f"packet address choice solver: {solver.StatusName(status)}")
    return solver.Value(packet), solver.Value(pointer), solver.Value(floor)


def candidates(parents, pool):
    """Try the connected scope on promising parents before isolated transitions."""
    seen = []
    for packet_enabled, pointer_enabled in ((True, True), (False, True), (True, False)):
        for parent, measured in parents:
            packet, target, pointer = carry_bounds(parent, measured["pointer_start_prefix"])
            packet = packet if packet_enabled else 0
            pointer = pointer if pointer_enabled else 0
            if not (packet or pointer):
                continue
            packet, pointer, floor = pool.apply(propose, (packet, pointer, measured["slots"]))
            prefix = [0] * 16
            prefix[5] = packet
            prefix[target] = pointer
            # Rank quotas first and measure both bias forms at the same quotas.
            bias_modes = (False, True) if target == 8 and pointer else (False,)
            for bias in bias_modes:
                if (prefix == parent.get(PACKET_ADDRESS_REUSE)
                        and bias == parent.get(PACKET_ADDRESS_FLOW_BIAS, False)):
                    continue
                # Emission changes the graph before the CSE discovery point.
                trial = parent | {PACKET_ADDRESS_REUSE: prefix, PACKET_ADDRESS_FLOW_BIAS: bias,
                                  CSE_CLASSES: None, CSE_SIGNATURE: None}
                if trial.get("address_forms"):
                    trial["address_forms"] = None  # Form keys belong to the parent graph.
                if trial not in seen:
                    seen.append(trial)
                    yield trial, floor


def search(rows, options, alternatives, budget):
    """Return the best validated plan while retaining the incumbent on cycle ties."""
    if len(rows) != 16 or any(len(row) != 32 for row in rows):
        raise ValueError("address carry search requires the 16-round, 256-lane benchmark")
    with tempfile.TemporaryDirectory() as work:
        def evaluate(trial):
            return measure(Path(work), plan_document(rows, 10, build_options=trial),
                           report_pointer_start_prefix=True)

        control = evaluate(options)
        if "cycles" not in control:
            raise ValueError(f"address carry control did not validate: {control}")
        best, winner = control, options
        proposals = []
        parents = [(options, control)]
        for parent in alternatives:
            if any(parent == existing for existing, _ in parents):
                continue
            matched = evaluate(parent)
            if "cycles" in matched:
                parents.append((parent, matched))
        with multiprocessing.get_context("spawn").Pool(1) as pool:
            for trial, floor in islice(candidates(parents, pool), budget):
                row = evaluate(trial)
                applied = row.get("applied", {}).get("packet-address-reuse")
                if ("cycles" in row and trial.get("transform")
                        and applied != sum(trial[PACKET_ADDRESS_REUSE])):
                    raise RuntimeError("emitted packet address substitutions disagree with requested coverage")
                proposals.append({"build_options": trial, "predicted_narrow_floor": floor, **row})
                if row.get("cycles", float("inf")) < best["cycles"]:
                    best, winner = row, trial
    return winner, {"seed_cycles": control["cycles"], "best_cycles": best["cycles"], "proposals": proposals}
