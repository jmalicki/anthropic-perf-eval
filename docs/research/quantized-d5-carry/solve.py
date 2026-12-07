"""Find a five-word D5 packet layout with a two-operation address conversion."""

import argparse
import itertools
import json
import math

from ortools.sat.python import cp_model

PAIRS = tuple(itertools.product((0, 1), repeat=2))
CAPACITY = 512
BIAS = 2048
FIXED_BANKS = (56, 64, 72)
WORD_MASK = (1 << 32) - 1
MULTIPLIER = (-16 * pow(5, -1, 1 << 32)) & WORD_MASK


def starts(origin, pitch, steps):
    d3 = tuple(origin + pitch * j for j in range(8))
    d5 = tuple(d3[j] + steps[high] * (low - 2) for j in range(8) for high, low in PAIRS)
    return d3, d5


def modular_starts(origin, low_bias):
    d3 = tuple(origin + 20 * j for j in range(8))
    d5 = tuple(d3[j] + 5 * (2 * high + low - low_bias) for j in range(8) for high, low in PAIRS)
    return d3, d5


def payload_words(d3, d5):
    return set(
        word
        for base, width in itertools.chain(((d, 3) for d in d3), ((d, 5) for d in d5))
        for word in range(base, base + width)
    )


def block_cover(words, *, capacity=CAPACITY):
    """Minimum unrestricted eight-word store cover for the live positions."""
    words = set(words)
    blocks = []
    while words:
        base = min(min(words), capacity - 8)
        blocks.append(base)
        words.difference_update(range(base, base + 8))
    return blocks


def stock_layout():
    d3 = [220 + 5 * b0 + (-20 - 10 * b1) * (b2 - 2) for b0, b1, b2 in itertools.product((0, 1), repeat=3)]
    d5 = [base + (-50 + 170 * b3) * (b4 - 2) for base in d3 for b3, b4 in PAIRS]
    assert len(payload_words(d3, d5)) == 184
    return {
        "d3": d3,
        "d5": d5,
        "setup_blocks": block_cover(payload_words(d3, d5)),
    }


def storage_cost(d3, d5):
    live = payload_words(d3, d5)
    blocks = block_cover(live)
    written_values = {word for base in blocks for word in range(base, base + 8) if word >= 256}
    d14_output_blocks = {word // 8 for base in d3 for word in range(base, base + 8) if word >= 256}
    return {
        "unaligned_setup_blocks": len(blocks),
        "aligned_setup_blocks": len({word // 8 for word in live}),
        "values_words_written": len(written_values),
        "initial_values_load_blocks": len({word // 8 for word in written_values}),
        "d14_values_output_blocks": len(d14_output_blocks),
        "d5_read_windows_touching_values": sum(base + 8 > 256 for base in d5),
    }


def enumerate_linear():
    """Independently exhaust all pitches and leading D5 starts in the fixed-mask family."""
    cases = []
    for pitch, p00, p01, p10 in itertools.product(range(62, 67), range(9), range(10, 25), range(26, 41)):
        origin = 2 * p01 - p00
        p11, remainder = divmod(origin + p10, 2)
        if remainder or not 42 <= p11 <= 56:
            continue
        steps = origin - p01, origin - p11
        d3, d5 = starts(origin, pitch, steps)
        if any(not 0 <= row <= CAPACITY - 8 for row in (*d3, *d5)):
            continue
        if any(not 16 * rank - 6 <= row <= 16 * rank + 8 for rank, row in enumerate(d5)):
            continue
        live = payload_words(d3, d5)
        if len(live) != 184:
            continue
        setup = block_cover(live)
        occupied = {word for base in setup for word in range(base, base + 8)}
        banks = []
        for base in range(0, 249, 8):
            block = set(range(base, base + 8))
            if block.isdisjoint(occupied):
                banks.append(base)
                occupied.update(block)
                if len(banks) == 3:
                    break
        if len(banks) != 3:
            raise ValueError("placement has no three aligned banks outside setup stores")
        verify(d3, d5, banks, capacity=CAPACITY)
        cases.append(
            {
                "origin": origin,
                "pitch": pitch,
                "steps": steps,
                "banks": banks,
                "extent": max(*d3, *d5) + 8,
                "setup_blocks": len(setup),
            }
        )
    return sorted(cases, key=lambda row: (row["setup_blocks"], row["extent"], row["origin"], row["steps"]))


def verify(d3, d5, banks, *, capacity):
    live = payload_words(d3, d5)
    bank_words = set(word for base in banks for word in range(base, base + 8))
    assert len(live) == 184 and len(bank_words) == 8 * len(banks) and not live & bank_words
    assert all(0 <= v <= capacity - 8 for v in (*d3, *d5, *banks))
    for header in (7, 8):
        for rank, address in enumerate(d5):
            pointer = header + 2047 + address
            assert (pointer & -16) == BIAS + 16 * rank
            assert header - 1 + 2552 - (pointer & -16) == header - 1 + 504 - 16 * rank


def proof(witness):
    import z3

    width = 32
    header = z3.BitVec("header", width)
    early_bits = [z3.Bool(f"b{i}") for i in range(5)]
    b = [z3.If(bit, z3.BitVecVal(1, width), z3.BitVecVal(0, width)) for bit in early_bits]
    j = 4 * b[0] + 2 * b[1] + b[2]
    p3 = header + 2047 + witness["origin"] + witness["pitch"] * j
    if "low_bias" in witness:
        p5 = p3 + 5 * (2 * b[3] + b[4] - witness["low_bias"])
        first = header + 2047 + witness["origin"] - 5 * witness["low_bias"]
        actual = MULTIPLIER * p5 + (header - 1 + 504 - MULTIPLIER * first)
    else:
        step = z3.If(early_bits[3], z3.BitVecVal(witness["steps"][1], width), z3.BitVecVal(witness["steps"][0], width))
        p5 = p3 + step * (b[4] - 2)
        actual = header - 1 + 2552 - (p5 & -16)
    expected = header - 1 + 504 - sum((256 >> i) * bit for i, bit in enumerate(b))
    checker = z3.Solver()
    checker.set(random_seed=0, rlimit=100_000)
    checker.add(z3.Or(header == 7, header == 8), actual != expected)
    status = checker.check()
    assert status == z3.unsat, status
    return {
        "counterexample": str(status),
        "rlimit": 100_000,
        "resource_count": checker.statistics().get_key_value("rlimit count"),
    }


def certificate(*, bank_mode, family, dtime, budget=CAPACITY):
    model = cp_model.CpModel()
    origin = model.new_int_var(0, budget - 8, "origin")
    step = [model.new_int_var(-budget, budget, f"d5_{i}") for i in range(2)]
    if family == "linear":
        # At most fourteen words of two-ABI residue shift across seven D3 increments.
        pitch = model.new_int_var(62, 66, "pitch")
        d3 = [origin + pitch * j for j in range(8)]
    else:
        pitch = None
        outer = model.new_int_var(-budget, budget, "d3_outer")
        inner = [model.new_int_var(-budget, budget, f"d3_{i}") for i in range(2)]
        d3 = [origin + outer * b0 + inner[b1] * (b2 - 2) for b0, b1, b2 in itertools.product((0, 1), repeat=3)]
    d5 = [d3[j] + step[hi] * (lo - 2) for j in range(8) for hi, lo in PAIRS]
    packed = []
    intervals = []
    extent = model.new_int_var(8, budget, "extent")
    for role, rows, width in (("d3", d3, 3), ("d5", d5, 5)):
        physical_starts = []
        for i, expression in enumerate(rows):
            row = model.new_int_var(0, budget - 8, f"{role}_start_{i}")
            model.add(row == expression)
            model.add(extent >= row + 8)
            intervals.append(model.new_fixed_size_interval_var(row, width, f"{role}_{i}"))
            physical_starts.append(row)
        packed.append(physical_starts)
    d3, d5 = packed
    for i, row in enumerate(d5):
        # An absolute address is Indices+offset = 2048+(6 or 7)+offset.
        model.add(row >= 16 * i - 6)
        model.add(row <= 16 * i + 8)
    if bank_mode == "fixed":
        banks = FIXED_BANKS
    elif bank_mode == "relocated":
        banks = [model.new_int_var(0, 248, f"bank_{i}") for i in range(3)]
        model.add(banks[0] + 8 <= banks[1])
        model.add(banks[1] + 8 <= banks[2])
    else:
        banks = []
    for i, bank in enumerate(banks):
        intervals.append(model.new_fixed_size_interval_var(bank, 8, f"bank_slot_{i}"))
        model.add(extent >= bank + 8)
    model.add_no_overlap(intervals)
    model.minimize(extent)

    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = dtime
    status = solver.solve(model)
    result = {
        "bank_mode": bank_mode,
        "d3_family": family,
        "capacity": budget,
        "status": solver.status_name(status),
        "budget": dtime,
        "deterministic_time": solver.response_proto.deterministic_time,
    }
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        assert pitch is not None, "signed D3 control unexpectedly satisfied the mask constraints"
        rows3 = [solver.value(row) for row in d3]
        rows5 = [solver.value(row) for row in d5]
        chosen = [solver.value(bank) for bank in banks]
        verify(rows3, rows5, chosen, capacity=budget)
        witness = {
            "origin": solver.value(origin),
            "pitch": solver.value(pitch),
            "steps": [solver.value(x) for x in step],
            "banks": chosen,
            "extent": solver.value(extent),
            "extent_bound": solver.best_objective_bound,
            "setup_blocks": block_cover(payload_words(rows3, rows5), capacity=budget),
        }
        found3, found5 = starts(witness["origin"], witness["pitch"], witness["steps"])
        assert tuple(rows3) == found3 and tuple(rows5) == found5
        result["witness"] = witness
        result["z3"] = proof(witness)
    return result


def modular_certificate(*, dtime):
    """Minimize the static extent for paid R5 digit formation with fixed banks."""
    model = cp_model.CpModel()
    origin = model.new_int_var(0, CAPACITY - 8, "d3_origin")
    first = model.new_int_var(0, CAPACITY - 160, "d5_origin")
    low_bias = model.new_int_var(-100, 100, "r5_low_bias")
    model.add(first == origin - 5 * low_bias)
    extent = model.new_int_var(8, CAPACITY, "extent")
    d3 = [origin + 20 * j for j in range(8)]
    model.add(extent >= d3[-1] + 8)
    model.add(extent >= first + 31 * 5 + 8)
    occupied = [model.new_fixed_size_interval_var(row, 3, f"d3_{j}") for j, row in enumerate(d3)]
    occupied.append(model.new_fixed_size_interval_var(first, 160, "d5_payloads"))
    occupied.extend(model.new_fixed_size_interval_var(base, 8, f"bank_{i}") for i, base in enumerate(FIXED_BANKS))
    model.add_no_overlap(occupied)
    model.minimize(extent)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = dtime
    status = solver.solve(model)
    result = {
        "status": solver.status_name(status),
        "budget": dtime,
        "deterministic_time": solver.response_proto.deterministic_time,
    }
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        witness = {
            "origin": solver.value(origin),
            "pitch": 20,
            "low_bias": solver.value(low_bias),
            "banks": FIXED_BANKS,
            "extent": solver.value(extent),
            "extent_bound": solver.best_objective_bound,
        }
        rows3, rows5 = modular_starts(witness["origin"], witness["low_bias"])
        live = payload_words(rows3, rows5)
        assert len(live) == 184 and all(0 <= row <= CAPACITY - 8 for row in (*rows3, *rows5))
        assert all(word not in live for base in FIXED_BANKS for word in range(base, base + 8))
        witness["setup_blocks"] = block_cover(live)
        witness["multiplier"] = MULTIPLIER
        result["witness"] = witness
        result["z3"] = proof(witness)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dtime", type=float, default=1.0)
    args = parser.parse_args()
    if not math.isfinite(args.dtime) or not args.dtime > 0:
        parser.error("--dtime must be positive")
    tests = [
        dict(bank_mode="relocated", family="linear"),
        dict(bank_mode="fixed", family="linear"),
        dict(bank_mode="relocated", family="signed"),
        dict(bank_mode="relocated", family="linear", budget=256),
    ]
    controls = [certificate(dtime=args.dtime, **test) for test in tests]
    modular = modular_certificate(dtime=args.dtime)
    enumeration = enumerate_linear()
    stock = stock_layout()
    masked = enumeration[0]
    modular_witness = modular.get("witness")
    prices = {
        "stock": storage_cost(stock["d3"], stock["d5"]),
        "masked": storage_cost(*starts(masked["origin"], masked["pitch"], masked["steps"])),
    }
    if modular_witness:
        prices["modular"] = storage_cost(*modular_starts(modular_witness["origin"], modular_witness["low_bias"]))
    print(
        json.dumps(
            {
                "controls": controls,
                "modular": modular,
                "stock": stock,
                "linear_enumeration": enumeration,
                "storage_cost": prices,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
