"""Test the reviewed even public-880 packet menus in their original issue calendar."""

import argparse
import json
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from random import Random

from upstream.tests import frozen_problem
from upstream.tests.frozen_problem import SCRATCH_SIZE, VLEN
from scripts.public_kernel_archive import verify_program
from scripts.research import blind_reduced_kernel as blind
from scripts.research.demanded_packet_select import PacketLane, lower_packet_vector, verify_splice
from scripts.research.frozen_region import FrozenRegion
from scripts.research.literal_fragment import warm_memory, warm_word
from scripts.research.reduced_exact import BASE, backward_slots, extract, solve
from scripts.research.spec_packet_choice import lower_choices
from solver.count_bounds.issue_window import IssueWindow


def slot_at(tape, ref):
    pc, engine, index = ref
    return tape[pc][engine][index]


def _boolean_version(tape, region, word, pc):
    producer = region.source(word, pc)
    if producer is None or producer[1] != "valu":
        return False
    op, dest, *args = slot_at(tape, producer)
    if op != "&":
        return False
    for arg in args:
        mask = region.source(arg + word - dest, producer[0])
        if mask is None or mask[1] != "valu":
            continue
        broadcast = slot_at(tape, mask)
        if broadcast[0] == "==" and broadcast[2] == broadcast[3]:
            return True
        if broadcast[0] != "vbroadcast":
            continue
        constant = region.source(broadcast[2], mask[0])
        if constant is not None and constant[1] == "load":
            load = slot_at(tape, constant)
            if load[0] == "const" and load[2] == 1:
                return True
    return False


def bind_packet(tape, region, spec):
    """Verify the pinned donor's physical def-use edges implement the warm ABI."""
    (select,) = (ref for ref in region.refs if ref[1] == "flow")
    opcode, dst, bit, right, left = slot_at(tape, select)
    if opcode != "vselect":
        raise ValueError("the donor needs a single VSELECT")
    ports = {}
    loads = {}
    for i, pointer in enumerate(spec["pointer_words"]):
        (load,) = (
            ref
            for ref in region.refs
            if ref[1] == "load" and slot_at(tape, ref)[0] == "vload" and slot_at(tape, ref)[2] == pointer
        )
        loads[i] = load
        packet = slot_at(tape, load)[1]
        root = packet + 2
        (x,) = (
            ref
            for ref in region.refs
            if ref[1] == "alu"
            and slot_at(tape, ref)[0] == "^"
            and root in slot_at(tape, ref)[2:]
            and region.source(root, ref[0]) == load
        )
        out, a, b = slot_at(tape, x)[1:]
        lane = 2 * i
        if (
            left + lane != packet
            or right + lane != packet + 1
            or any(region.source(word, select[0]) != load for word in (left + lane, right + lane))
            or not _boolean_version(tape, region, bit + lane, select[0])
        ):
            raise ValueError(f"warm child formula or Boolean proof failed for lane {i}")
        ports.update(
            {f"p{i}": pointer, f"s{i}": b if a == root else a, f"b{i}": bit + lane, f"x{i}": out, f"c{i}": dst + lane}
        )
    return ports, loads


def _try_menu(kernel, values, inputs, outputs, issue, caps, seconds):
    result, plan = blind.schedule(
        kernel,
        caps,
        seconds,
        workers=1,
        issue_window=issue,
        input_windows={
            next(values[name].words()): (port.first_issue, port.last_issue) for name, port in inputs.items()
        },
        output_windows={
            next(values[name].words()): (port.first_issue, port.last_issue) for name, port in outputs.items()
        },
    )
    if plan is not None:
        result["last_issue"] = issue.start + result["cycles"] - 1
        result["forms"] = dict(Counter(form for _, form in plan))
        result["issue_counts"] = {
            pc: dict(Counter(op.engine for timed in plan.values() for time, op in timed if time == pc))
            for pc in range(issue.start, result["last_issue"] + 1)
        }
    return result


def _port_record(port, region, *, is_output=False):
    first = max(region.window.start, port.first_issue)
    last = min(region.window.stop - 1, port.last_issue)
    native = [port.producer] if is_output else port.readers
    result = {
        **asdict(port),
        "anchored_issue_window": [first, last],
        "slack": [{"slot": ref, "earlier": ref[0] - first, "later": last - ref[0]} for ref in native],
    }
    if is_output:
        result["same_bundle_old_readers"] = [
            ref for ref in region.readers[port.word] if ref not in region.selected and ref[0] == port.producer[0]
        ]
    else:
        result["native_version_last_read_issue"] = min(
            (ref[0] for ref in region.writers[port.word] if ref[0] >= port.first_issue),
            default=len(region.store_epochs) - 1,
        )
    return result


def _full_replay(original, splice, cases):
    if len(original) != len(splice):
        raise ValueError("a frozen splice must preserve the bundle positions")
    machine = frozen_problem
    programs = (original, splice)
    counted = [sum(any(engine != "debug" for engine in bundle) for bundle in tape) for tape in programs]
    cycles = None
    for seed in range(cases):
        rng = Random(f"frozen packet splice {seed}")
        bits = 30 if seed % 2 == 0 else 32
        tree = machine.Tree(10, [rng.getrandbits(bits) for _ in range(2047)])
        inputs = machine.Input([0] * 256, [rng.getrandbits(bits) for _ in range(256)], 16)
        memory = machine.build_mem_image(tree, inputs)
        memory_images = []
        for tape, expected in zip(programs, counted, strict=True):
            replay = machine.Machine(memory, tape, machine.DebugInfo({}))
            replay.enable_pause = replay.enable_debug = False
            replay.run()
            if replay.cycle != expected:
                raise ValueError(f"frozen replay cycle mismatch at seed {seed}: {replay.cycle}")
            cycles = replay.cycle
            memory_images.append(replay.mem)
        if memory_images[0] != memory_images[1]:
            raise ValueError(f"full final memory differs at seed {seed}")
        machine.reference_kernel(tree, inputs)
        output = memory[6]
        if memory_images[1][output : output + len(inputs.values)] != inputs.values:
            raise ValueError(f"reference traversal differs at seed {seed}")
    return {"cases": cases, "cycles": cycles, "observable": "full final memory and reference values"}


def study(tape, spec, seconds, *, start=None, stop=None, cases=0):
    refs = tuple(map(tuple, backward_slots(tape, spec)))
    original = [ref[0] for ref in refs]
    region = FrozenRegion(
        tape, refs, start=min(original) if start is None else start, stop=max(original) + 1 if stop is None else stop
    )
    window = region.window
    ops, edges = extract(tape, spec)
    bounds = list(region.donor_bounds(tape))

    # Establish the native placement under actual capacities before offering alternatives.
    donor_replay = solve(ops, edges, BASE, seconds, issue_window=window, bounds=bounds, fixed_times=original)
    if donor_replay.get("times") != original:
        raise ValueError(f"native donor calendar failed: {donor_replay}")
    donor = solve(ops, edges, BASE, seconds, issue_window=window, bounds=bounds)

    fragment, _, _ = warm_word()
    ports, loads = bind_packet(tape, region, spec)
    all_inputs, all_outputs = list(region.live_ins()), list(region.live_outs())
    inputs = {name: next(port for port in all_inputs if port.word == ports[name]) for name in fragment.inputs}
    outputs = {name: next(port for port in all_outputs if port.word == ports[name]) for name in fragment.outputs}
    if set(outputs.values()) != set(all_outputs) or any(
        sum(other.word == port.word for other in all_inputs) != 1 for port in inputs.values()
    ):
        raise ValueError("warm ABI does not preserve every outside observation or input version")

    packet_kernel = blind.warm_packet()
    values = {
        f"{prefix}{i}": blind.Port(port, blind.PACKET_COUNT).lane(i)
        for prefix, port in (("p", blind.PACKETS), ("s", blind.PARENT_STATE), ("b", blind.BRANCH))
        for i in range(blind.PACKET_COUNT)
    }
    values.update(zip(fragment.outputs, packet_kernel.outputs, strict=True))

    # Each wide candidate is admitted at the donor's pointer and width. The timing
    # solve may move reads across store epochs, a relaxation for ruling out a splice.
    predicates = frozenset(name for name in inputs if name.startswith("b"))
    inferred, inferred_values, groups = lower_choices(
        fragment,
        ports,
        warm_memory(ports),
        boolean_inputs=predicates,
    )
    if len(groups) != len(loads):
        raise ValueError("the compiler did not infer all donor packet alternatives")
    empty = IssueWindow(window.start, tuple({} for _ in window.outside))
    menus = {"packet_with_scalar_mux": (packet_kernel, values), "inferred": (inferred, inferred_values)}
    four_flow = {**BASE, "flow": 4}
    controls = {
        "frozen": (window, BASE),
        "no_outside_issue": (empty, BASE),
        "four_flow_with_outside_issue": (window, four_flow),
        "four_flow_no_outside_issue": (empty, four_flow),
    }
    results = {
        name: {
            label: _try_menu(kernel, values, inputs, outputs, issue, caps, seconds)
            for label, (issue, caps) in controls.items()
        }
        for name, (kernel, values) in menus.items()
    }
    lanes = [
        PacketLane(inputs[f"p{i}"], inputs[f"s{i}"], inputs[f"b{i}"], outputs[f"x{i}"], outputs[f"c{i}"], loads[i])
        for i in range(len(loads))
    ]
    vector, code = lower_packet_vector(region, lanes, BASE, seconds)
    if code is not None:
        splice, proof = verify_splice(tape, region, lanes, vector, code, BASE)
        vector["physical_proof"] = {
            **proof,
            "packet_reads": len(lanes),
            "memory_order": "original pointer version and issue",
        }
        vector["replay"] = _full_replay(tape, splice, cases) if cases else {"cases": 0}
    if "view" in vector:
        vector["view"] = asdict(vector["view"])
    for failure in vector.get("views", vector.get("rejected_views", ())):
        if "view" in failure:
            failure["view"] = asdict(failure["view"])

    free_scratch = set(region.outside_scratch(SCRATCH_SIZE))
    return {
        "program_sha256": spec["program_sha256"],
        "anchors": [window.start, window.stop],
        "region_slots": refs,
        "native": donor_replay,
        "donor_reschedule": donor,
        "donor_issue_bounds": bounds,
        "full_physical_live_ins": [_port_record(port, region) for port in all_inputs],
        "inputs": {name: _port_record(port, region) for name, port in inputs.items()},
        "outputs": {name: _port_record(port, region, is_output=True) for name, port in outputs.items()},
        "issue_capacities": BASE,
        "outside_issue": dict(enumerate(window.outside, window.start)),
        "free_issue": {
            pc: {engine: cap - outside.get(engine, 0) for engine, cap in BASE.items()}
            for pc, outside in enumerate(window.outside, window.start)
        },
        "scratch": {
            "whole_window_free_words": len(free_scratch),
            "whole_window_vload_bases": sum(set(range(base, base + VLEN)) <= free_scratch for base in free_scratch),
            "scalar_candidate_allocation": "unchecked",
        },
        "memory": {
            "packet_read_permissions": [
                {
                    "pointer": ports[f"p{i}"],
                    "offsets": [0, VLEN - 1],
                    "native_issue": ref[0],
                    "native_store_epoch": region.store_epochs[ref[0]],
                }
                for i, ref in loads.items()
            ],
            "outside_store_slots": sum(outside.get("store", 0) for outside in window.outside),
            "scalar_candidate_store_order": "relaxed",
        },
        "menus": results,
        "demanded_vector": vector,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kernel", type=Path, required=True)
    parser.add_argument("--seconds", type=float, default=10)
    parser.add_argument("--cases", type=int, default=16, help="whole 880 replay cases for the physical witness")
    parser.add_argument("--start", type=int)
    parser.add_argument("--stop", type=int)
    args = parser.parse_args()
    if args.seconds <= 0 or args.cases < 0:
        parser.error("--seconds must be positive and --cases must be nonnegative")
    data = json.loads(args.kernel.read_text())
    spec = json.loads(Path(__file__).with_name("reduced_880_even.json").read_text())
    verify_program(data, {"program_sha256": spec["program_sha256"]})
    print(
        json.dumps(
            study(data["instrs"], spec, args.seconds, start=args.start, stop=args.stop, cases=args.cases), indent=2
        )
    )


if __name__ == "__main__":
    main()
