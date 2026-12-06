"""Independent sensor offsets and a saturated scalar arithmetic prefix."""

import json

import problem as isa
from prefix_bias_ports import repack


def capture(tape, memory):
    machine = isa.Machine(memory, tape, isa.DebugInfo(scratch_map={}), n_cores=1)
    machine.run()
    return machine.cores[0].scratch, machine.cycle


def cases():
    start = {"load": [["vload", 32, 0], ["const", 1, 3]]}
    offsets = [["add_imm", 64 + k, 32 + k, 3] for k in range(3)]
    yield "sensor_offsets", [start, *[{"flow": [slot]} for slot in offsets]]
    arithmetic = [["+" if k < 8 else "^", 80 + k, 32 + k % 8, 1] for k in range(12)]
    yield "saturated_scalar_port", [start, {"alu": arithmetic, "flow": [offsets[0]]}]


def main():
    results = {}
    memory = [0, 1, 0xFFFFFFFF, 42, 8, 0x80000000, 20, 0xFFFFFFFE]
    for name, source in cases():
        arms = []
        expected, _ = capture(source, memory)
        for arm in ("original", "forced", "open"):
            receipt, selected = repack(source, len(source), arm, 2)
            if selected is None or receipt["status"] != "OPTIMAL":
                raise ValueError(f"{name} {arm} did not close")
            actual, cycles = capture(selected, memory)
            if actual != expected or cycles != receipt["prefix"]:
                raise ValueError("physical reduced replay failed")
            receipt["replay_cycles"] = cycles
            arms.append(receipt)
        results[name] = arms
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
