"""Search affine D7 placements using register values actually produced on a valid input."""

import argparse
from collections import Counter
import gzip
from hashlib import sha256
import json
from math import gcd
from pathlib import Path

from scripts.inspect_schedule import slot_effects
from upstream.tests import frozen_problem as abi

ROOT = Path(__file__).resolve().parents[3]
MODULUS = 1 << 32
ROWS = 128
POINTER_WIDTH = 8
NATIVE = ROOT / "docs/research/dual16-anchor-supply/pooled-889.json.gz"
DIGESTS = {
    "native889": "ff4f57c1c88cbadee419d838be1406b5d1322ed1a4e75625c4da38294c7971ae",
    "balanced902": "8183554bb62f27513865c6294f1584c3e8f83b55f7d73afaaadd83f498f7c279",
}


def read_tape(path, digest):
    raw = path.read_bytes()
    parsed = json.loads(gzip.decompress(raw) if raw.startswith(b"\x1f\x8b") else raw)
    code = parsed["instrs"] if isinstance(parsed, dict) else parsed
    if sha256(json.dumps(code, separators=(",", ":")).encode()).hexdigest() != digest:
        raise ValueError(f"unexpected instruction stream at {path}")
    return code


def observe(code):
    memory = abi.build_mem_image(abi.Tree(10, [0] * 2047), abi.Input([0] * 256, [0] * 256, 16))
    expected = list(abi.reference_kernel2(memory[:]))[-1]
    seen = set(memory) | {0}
    arithmetic = Counter()

    class Trace(abi.Machine):
        def step(self, bundle, core):
            super().step(bundle, core)
            for engine, slots in bundle.items():
                for slot in slots:
                    writes, _ = slot_effects(engine, slot)
                    for start, width in writes:
                        seen.update(core.scratch[start : start + width])
                arithmetic[engine] += len(slots)

    machine = Trace(memory[:], code, abi.DebugInfo({}), n_cores=1)
    machine.enable_pause = machine.enable_debug = False
    machine.run()
    if machine.mem[memory[6] :] != expected[memory[6] :] or machine.mem[: memory[5]] != memory[: memory[5]]:
        raise ValueError("frozen Values or protected memory changed")
    return memory, seen, machine.cycle, dict(sorted(arithmetic.items()))


def frontier(have, lo, hi):
    best = None
    placements = 0
    for stride in range(3, (hi - lo) // (ROWS - 1) + 1):
        if 4 % gcd(stride, MODULUS):
            continue
        last_base = hi - (ROWS - 1) * stride
        placements += last_base - lo + 1
        for base in range(lo, last_base + 1):
            fields = range(base, base + ROWS * stride, stride)
            candidate = (len(have.intersection(fields)), -stride, -base)
            if best is None or candidate > best:
                best = candidate
    if best is None:
        raise ValueError("no admissible progression")
    n, stride, base = best[0], -best[1], -best[2]
    return {"placements": placements, "available": n, "missing": ROWS - n, "stride": stride, "lowest_pointer": base}


def report(code):
    memory, seen, cycles, issues = observe(code)
    first_writable = memory[5]
    last_pointer = len(memory) - POINTER_WIDTH
    # Only a single valid ABI/input is needed to bound unconditional direct reuse.
    cases = {
        "whole_address_space": 0,
        "payload_stays_in_Indices_or_Values": first_writable - 5,
    }
    return {
        "digest": sha256(json.dumps(code, separators=(",", ":")).encode()).hexdigest(),
        "cycles": cycles,
        "issues": issues,
        "included_initial_values": sorted(set(memory) | {0}),
        "addressable_words": len(memory),
        "cases": {key: frontier(seen, lo, last_pointer) for key, lo in cases.items()},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--balanced", type=Path, help="optional verified balanced output from PR 779")
    args = parser.parse_args()
    tapes = {"native889": NATIVE}
    if args.balanced:
        tapes["balanced902"] = args.balanced
    print(json.dumps({k: report(read_tape(path, DIGESTS[k])) for k, path in tapes.items()}, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
