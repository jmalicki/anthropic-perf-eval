from itertools import product
from pathlib import Path
import sys


def main():
    root = Path(__file__).resolve().parents[1]
    for folder in (root, root / "packages/cpsat_lab", root / "docs/research/native-proof-strength"):
        sys.path.insert(0, str(folder))
    from ortools.sat import cp_model_pb2

    from interior_fan import build
    from interior_transfer import service_ceiling
    from joint_flow import hint_values, replay
    from optimizer import MAX, linear, new_var
    from prefix import CAPACITY

    # A fifth LOAD with a false presence can coincide with active LOADs.
    model = cp_model_pb2.CpModelProto()
    m = new_var(model, "makespan", 0, 10, 5)
    model.objective.vars.append(m)
    model.objective.coeffs.append(1)
    model.objective.scaling_factor = 1
    q = new_var(model, "producer", 0, 10, 2)
    bit = new_var(model, "optional", 0, 1, 0)
    intervals = {engine: [] for engine in CAPACITY}
    for name, clock, guard, engine in [
        ("producer", q, None, "cumul_flow"),
        *[
            (f"load_{i}", new_var(model, f"load_{i}", 0, 10, t), bit if i == 4 else None, "cumul_load")
            for i, t in enumerate([3, 3, 4, 4, 3])
        ],
    ]:
        index = len(model.constraints)
        row = model.constraints.add(name=name)
        if guard is not None:
            row.enforcement_literal.append(guard)
        for expr, offset in ((row.interval.start, 0), (row.interval.end, 1)):
            expr.vars.append(clock)
            expr.coeffs.append(1)
            expr.offset = offset
        row.interval.size.offset = 1
        intervals[engine].append(index)
        if clock != q:
            linear(model, "consumer", [(clock, 1), (q, -1)], 1, MAX)
            linear(model, "deadline", [(m, 1), (clock, -1)], 1, MAX)
    for engine, indices in intervals.items():
        c = model.constraints.add(name=engine).cumulative
        c.capacity.offset = CAPACITY[engine]
        for i in indices:
            c.intervals.append(i)
            c.demands.add(offset=1)
    strengthened, report = build(model.SerializeToString())
    assert report["clock"] == "producer" and report["after_lag"] == 3 and report["successor_count"] == 4
    assert not replay(strengthened, hint_values(strengthened))["violations"]

    for releases in product((-1, 0, 2), repeat=3):
        for bound in range(4):
            best = max(
                sum(t < bound for t in dates)
                for dates in product(range(-1, 5), repeat=3)
                if all(t >= r for t, r in zip(dates, releases, strict=True)) and max(dates.count(t) for t in dates) <= 2
            )
            assert service_ceiling(range(3), releases, 2, bound) == best


if __name__ == "__main__":
    main()
