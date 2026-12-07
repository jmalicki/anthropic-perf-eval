"""Lower complete small root-to-leaf traversals with matched D6 child routes."""

import argparse
from collections import Counter
import json
from pathlib import Path

import problem
from scripts.research.public_861_child_slice import SELECT_LANES, bundles, descriptor
from solver.count_bounds.memory_effects import Layout
from solver.count_bounds.memory_provider import NativeMemory, Window, checked_provider, lower_frozen
from solver.count_bounds.providers import Port, Problem, Provider, Work, solve, validate_cover
from solver.count_bounds.replay import simulate_samples


def build(height, batch, *, banked):
    """Build machine instructions from the ISA header and raw, zero-index input."""
    if height not in (6, 7) or batch not in (8, 16):
        raise ValueError("the reduced diagnostic supports heights 6/7 and batches 8/16")
    n = (1 << (height + 1)) - 1
    sinks = (7, 7, 7, 7) if batch == 8 else (0, 1, 2, 3)
    route, inputs, addresses, packets, table, flags, selected, cover, payload, state, mixed, entry, _ = descriptor(sinks)

    def layout(header):
        indices, values = header + n, header + n + batch
        owned = ((indices, indices + 15),
                 *((values + sink, values + sink + 1) for sink in sorted(set(sinks))))
        return Layout(str(header), values + batch, {"bank": indices + 1, "values": values},
                      owned, discard=owned)

    layouts = tuple(map(layout, (7, 8)))
    epoch_length = len(route.epoch.members[0])
    provider = checked_provider("reduced-bank", route,
                                window=Window("input-borrow-until-final-store", 0, epoch_length, layouts, entry, "L"),
                                inputs=inputs, addresses=addresses, outputs={"bank-output": payload},
                                machine=NativeMemory((1, 8), 2, 2))
    if provider.provider is None:
        raise ValueError(provider.check.detail)

    # All input values are captured before either group's first borrow.
    # The initial indices are zero by the native benchmark contract.
    header, bias, index, node, addr, low, high = (8, 16, 24, 32, 40, 48, 56)
    parent, parity, addend = 64, 72, 80
    arms, result, watched = 88, 112, 120
    before, after, bank_addresses, physical_flags, selected_addresses = 128, 136, 160, 176, 184
    packet_regs = dict(zip(packets, range(192, 256, 8), strict=True))
    registers = {**packet_regs, table: bank_addresses, flags: physical_flags,
                 selected: selected_addresses, cover: index}
    state_regs = (256, 264)
    final_indices = (800, 808)
    values_ptr, index_ptr = (280, 281), (282, 283)
    load_const = {}

    def constant(value):
        if value not in load_const:
            load_const[value] = 288 + len(load_const)
        return load_const[value]

    zero = constant(0)
    one = constant(1)
    two = constant(2)
    vector_consts = {}

    def vector(value):
        if value not in vector_consts:
            vector_consts[value] = 512 + 8 * len(vector_consts)
            constant(value)
        return vector_consts[value]

    code = [{"load": [("vload", header, 0)]}]
    entry_code = [{"valu": [("vbroadcast", bias, header + 4)]}]
    entry_code += bundles("alu", [("+", ptr, header + field, constant(8 * g))
                                  for g in range(batch // 8)
                                  for ptr, field in ((values_ptr[g], 6), (index_ptr[g], 5))], 12)
    entry_code += bundles("load", [("vload", state_regs[g], values_ptr[g])
                                    for g in range(batch // 8)], 2)

    def emit(engine, *ops):
        code.append({engine: list(ops)})

    def hash_value(dst, src):
        for op1, c1, op2, op3, c3 in problem.HASH_STAGES:
            emit("valu", (op1, low, src, vector(c1)), (op3, high, src, vector(c3)))
            emit("valu", (op2, dst, low, high))
            src = dst

    def gather(ix):
        emit("valu", ("+", addr, ix, bias))
        code.extend(bundles("load", [("load_offset", node, addr, lane) for lane in range(8)], 2))

    def step_index(value):
        emit("valu", ("&", parity, value, vector(1)))
        emit("valu", ("+", addend, parity, vector(1)))
        emit("valu", ("multiply_add", index, index, vector(2), addend))

    route_work = Counter()
    for group in range(batch // 8):
        live = state_regs[group]
        code.extend(bundles("alu", [("+", index + lane, zero, zero) for lane in range(8)], 12))
        for depth in range(6):
            gather(index)
            emit("valu", ("^", before, live, node))
            hash_value(live, before)
            if depth < 5:
                step_index(live)

        start = len(code)
        # VLOAD the child pair from each real depth-five parent. Lanes after
        # the first two may enter the input buffers, whose values are saved.
        emit("valu", ("multiply_add", parent, index, vector(2), vector(1)),
             ("&", parity, live, vector(1)))
        emit("valu", ("+", addr, parent, bias), ("+", index, parent, parity))
        code.extend(bundles("load", [("vload", dst, addr + lane)
                                    for lane, dst in enumerate(packet_regs.values())], 2))
        # The two overlapping address views are the same role layout as the
        # public descriptor, with fresh offsets for this shape.
        offsets = (2, 4, 6, 0, 7, 1, 3, 5, -1)
        table_ops = [("+", bank_addresses + i, header + 5, constant(1 + offset))
                     for i, offset in enumerate(offsets)]
        table_ops += [("+", bank_addresses + 9 + i, header + 6, constant(offset))
                      for i, offset in enumerate((sinks[3], sinks[0], sinks[1], sinks[2]))]
        code.extend(bundles("alu", table_ops, 12))
        emit("alu", *(("+" if lane % 2 else "^", physical_flags + physical_lane, parity + lane,
                       zero if lane % 2 else one) for lane, physical_lane in enumerate(SELECT_LANES)))
        emit("flow", ("vselect", selected_addresses, physical_flags, bank_addresses, bank_addresses + 5))
        lowered = lower_frozen(provider, registers, {"bank-output": result})
        if banked:
            code.extend(lowered)
        else:
            copies = [("+", arms + arm * 8 + lane, source + arm, zero)
                      for lane, source in enumerate(packet_regs.values()) for arm in range(2)]
            code.extend(bundles("alu", copies, 12))
            code.append({"flow": [("vselect", result, parity, arms + 8, arms)],
                         "store": lowered[-1]["store"]})
        emit("valu", ("^", after, live, result))
        emit("load", ("vload", watched, selected_addresses + SELECT_LANES[0]))
        for bundle in code[start:]:
            route_work.update({engine: len(ops) for engine, ops in bundle.items()})
        hash_value(live, after)

        emit("valu", ("+", index, watched, vector(0)))
        if height == 7:
            # The successor epoch's reload supplies the D7 recurrence.
            step_index(live)
            gather(index)
            emit("valu", ("^", before, live, node))
            hash_value(live, before)
        step_index(live)
        emit("valu", ("<", parity, index, vector(n)))
        emit("flow", ("vselect", final_indices[group], parity, index, vector(0)))

    for group in range(batch // 8):
        emit("store", ("vstore", values_ptr[group], state_regs[group]),
             ("vstore", index_ptr[group], final_indices[group]))

    scalar = bundles("load", [("const", dest, value) for value, dest in load_const.items()], 2)
    vec = bundles("valu", [("vbroadcast", dest, load_const[value])
                           for value, dest in vector_consts.items()], 6)
    code[1:1] = scalar + vec + entry_code
    kernel = dict(forest_height=height, batch_size=batch, rounds=height + 1, values_only=False, instrs=code)
    if any(len(ops) > problem.SLOT_LIMITS[engine] for bundle in code for engine, ops in bundle.items()):
        raise ValueError("instruction bundle exceeds issue capacity")
    return kernel, dict(route_work), provider.check.cases


def count_work(kernel):
    counts = Counter()
    for bundle in kernel["instrs"]:
        counts.update({engine: len(ops) for engine, ops in bundle.items()})
    return counts


def paired_plan(shape, variants):
    height, batch = shape
    frame_in = Port("root-input", f"h{height}:b{batch}:two-layout:zero-indices")
    frame_out = Port("final-memory", f"h{height}:b{batch}:values-indices-and-frame")
    providers = tuple(Provider(name, (frame_in,), (frame_out,), Work(**count_work(kernel)))
                      for name, kernel in variants)
    problem = Problem((frame_in,), (frame_out,), providers, ("scratch",))
    for provider in providers:
        validate_cover(problem, (provider.id,))
    return solve(problem)


def native_control(height, batch, overrides=None, output_json=None):
    """overrides: build_kernel_with_args options replacing the greedy default (e.g. a CP-SAT
    configuration); output_json: scheduler JSON path, whose total_cycles / lb_cycles are returned."""
    from kernel_build_args import build_kernel_with_args

    options = {"use_greedy": True, **(overrides or {})}
    instrs, _ = build_kernel_with_args(forest_height=height, batch_size=batch, rounds=height + 1,
                                      execution_contract="per-yield-wrapped", verbose=bool(overrides),
                                      output_json=output_json, **options)
    kernel = dict(forest_height=height, batch_size=batch, rounds=height + 1, values_only=False, instrs=instrs)
    if output_json:
        schedule = json.loads(Path(output_json).read_text())
        kernel.update(schedule_cycles=schedule.get("total_cycles"), lb_cycles=schedule.get("lb_cycles"),
                      lb_scope=schedule.get("lb_scope") if schedule.get("lb_scope_version") == 1 else None)
    return kernel


def report(kernel, name, out, **extra):
    height, batch = kernel["forest_height"], kernel["batch_size"]
    result = simulate_samples(kernel, seeds=(123, 9241, 2392, 1))
    print(json.dumps(dict(height=height, batch=batch, route=name, work=count_work(kernel),
                          **extra, **result)))
    if out:
        (out / f"h{height}-b{batch}-{name}.kernel.json").write_text(json.dumps(kernel) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--native", action="store_true", help="run only the normal native full-frame controls")
    args = parser.parse_args()
    if args.out:
        args.out.mkdir(exist_ok=True, parents=True)
    shapes = ((6, 8), (7, 16))
    for height, batch in shapes:
        # Keep native and Python CP-SAT libraries in separate processes.
        if args.native:
            report(native_control(height, batch), "native", args.out)
            continue
        variants = []
        for banked in (False, True):
            kernel, route_work, cases = build(height, batch, banked=banked)
            name = "bank" if banked else "scratch"
            variants.append((name, kernel))
            report(kernel, name, args.out, route_work=route_work, symbolic_cases=cases)
        cover = paired_plan((height, batch), variants)
        print(json.dumps(dict(height=height, batch=batch, pooled_cover=cover)))


if __name__ == "__main__":
    main()
