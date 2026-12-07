"""Check that the LOAD fork certificate counts only distinct mandatory jobs."""

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "docs/research/native-proof-strength"))
sys.path.insert(0, str(ROOT / "packages/cpsat_lab"))
sys.path.insert(0, str(ROOT))

from ortools.sat import cp_model_pb2
from fork_join import CAPACITY, source_forks


def model_with_parallel_paths():
    proto = cp_model_pb2.CpModelProto()
    p = 0
    loads = [1, 2, 3, 4]
    middle = [5, 6, 7, 8]
    q = 9
    for i in range(11):
        proto.variables.add(name=f"x{i}", domain=[0, 1 if i == 10 else 50])
    for engine, capacity in CAPACITY.items():
        resource = proto.constraints.add(name=engine).cumulative
        resource.capacity.offset = capacity
        if engine != "cumul_load":
            continue
        for clock in loads:
            index = len(proto.constraints)
            interval = proto.constraints.add(name=f"load_{clock}").interval
            interval.start.vars.append(clock)
            interval.start.coeffs.append(1)
            interval.end.CopyFrom(interval.start)
            interval.end.offset = 1
            interval.size.offset = 1
            resource.intervals.append(index)
            resource.demands.add(offset=1)
    for a, b in [(p, x) for x in loads] + list(zip(loads, middle, strict=True)) + [(x, q) for x in middle] + [(1, 6)]:
        rule = proto.constraints.add(name=f"prec_raw_{b}_{a}").linear
        rule.vars.extend([b, a])
        rule.coeffs.extend([1, -1])
        rule.domain.extend([1, (1 << 63) - 1])
    return proto, p, q


class ForkJoin(unittest.TestCase):
    def test_counts_loads_once_and_omits_conditional_arms(self):
        proto, p, q = model_with_parallel_paths()
        self.assertEqual(source_forks(proto), {(p, q): [1, 2, 3, 4]})
        next(r for r in proto.constraints if r.name == "load_4").enforcement_literal.append(10)
        self.assertEqual(source_forks(proto), {(p, q): [1, 2, 3]})
        next(r for r in proto.constraints if r.name == "prec_raw_9_7").enforcement_literal.append(10)
        self.assertEqual(source_forks(proto), {})


if __name__ == "__main__":
    unittest.main()
