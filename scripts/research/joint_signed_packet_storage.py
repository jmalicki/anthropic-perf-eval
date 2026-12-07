"""Bound the storage for signed D5 and a direct physical-address carry to D7."""

import argparse
import json
import math


def certificate(*, limit, stride, orientation, dtime, minimize):
    from ortools.sat.python import cp_model

    if not 24 <= limit < 1 << 20 or stride not in (3, 4) or orientation not in (-1, 1):
        raise ValueError("expected a bounded word limit, stride 3 or 4, and signed orientation")
    if not math.isfinite(dtime) or dtime <= 0:
        raise ValueError("expected a positive deterministic budget")
    model = cp_model.CpModel()
    ancestor = model.new_int_var(0, limit - 24, "d3")
    steps = [model.new_int_var(-limit, limit, f"step{bit}") for bit in range(2)]
    model.add(steps[0] > steps[1])  # Swapping the two high-bit arms preserves storage geometry.
    origin = model.new_int_var(-8 * limit, 9 * limit, "r7_bias")
    extent = model.new_int_var(0, limit, "end")
    payloads = [model.new_fixed_size_interval_var(ancestor, 24, "d3_payload")]
    model.add(extent >= ancestor + 24)
    d5_bands = []
    d7_bands = []
    for high in range(2):
        for low in range(2):
            d5 = model.new_int_var(0, limit - 24, f"d5_{high}_{low}")
            model.add(d5 == ancestor + steps[high] * (low - 2))
            d5_bands.append(d5)
            payloads.append(model.new_fixed_size_interval_var(d5, 24, f"d5_payload_{high}_{low}"))
            model.add(extent >= d5 + 24)
            d7 = model.new_int_var(0, limit - 3, f"d7_band_{high}_{low}")
            d7_bands.append(d7)
            # Strip the common bias from the modular rebase. Two represented
            # band starts differ by 4*stride/3 times the D5 difference. These
            # differences are small, so multiplication by 3 cannot wrap.
            model.add(3 * (d7 - origin) == orientation * 4 * stride * (d5 - ancestor))
            for item in range(32):
                row = model.new_int_var(0, limit - 3, f"d7_{high}_{low}_{item}")
                model.add(row == d7 + orientation * stride * item)
                payloads.append(model.new_fixed_size_interval_var(row, 3, f"d7_payload_{high}_{low}_{item}"))
                model.add(extent >= row + 3)
    model.add_no_overlap(payloads)
    model.add(extent >= 24 + 96 + 384)
    if minimize:
        model.minimize(extent)

    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.cp_model_presolve = True
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = dtime
    status = solver.solve(model)
    witness = None
    if status in (cp_model.FEASIBLE, cp_model.OPTIMAL):
        witness = {
            "d3": solver.value(ancestor),
            "steps": [solver.value(step) for step in steps],
            "d5": [solver.value(band) for band in d5_bands],
            "d7": [solver.value(band) for band in d7_bands],
            "words": solver.value(extent),
        }
        verify_layout(witness, stride, orientation)
    return {
        "stride": stride,
        "orientation": orientation,
        "limit": limit,
        "requested_dtime": dtime,
        "consumed_dtime": solver.response_proto.deterministic_time,
        "status": solver.status_name(status),
        "branches": solver.num_branches,
        "bound": solver.best_objective_bound if minimize else None,
        "witness": witness,
    }


def verify_layout(witness, stride, orientation):
    d3 = witness["d3"]
    d5 = witness["d5"]
    d7 = witness["d7"]
    if d5 != [d3 + step * (low - 2) for step in witness["steps"] for low in range(2)]:
        raise ValueError("D5 signed lookup differs from the recorded bands")
    biases = {3 * dest - orientation * 4 * stride * source for source, dest in zip(d5, d7, strict=True)}
    if len(biases) != 1:
        raise ValueError("R7 requires more than one affine rebase")
    used = list(range(d3, d3 + 24))
    used.extend(word for start in d5 for word in range(start, start + 24))
    used.extend(start + orientation * stride * row + field for start in d7 for row in range(32) for field in range(3))
    if len(used) != 504 or len(set(used)) != 504 or min(used) < 0 or max(used) >= witness["words"]:
        raise ValueError("the recorded layout loses or overlaps live words")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=512)
    parser.add_argument("--stride", type=int, choices=(3, 4), required=True)
    parser.add_argument("--orientation", type=int, choices=(-1, 1), default=1)
    parser.add_argument("--dtime", type=float, default=8)
    parser.add_argument("--minimize", action="store_true")
    print(json.dumps(certificate(**vars(parser.parse_args()))))


if __name__ == "__main__":
    main()
