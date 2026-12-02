"""Proof ledger for single-output, straight-line word instruction selection.

Results are recomputed in memory. JSON reports are evidence for inspection, not trusted
input. The independent coverage generator handles zero- and one-instruction programs.
"""

from dataclasses import asdict, dataclass, field, replace
from itertools import product
from types import MappingProxyType
from typing import Callable

import z3


def _word(value, width):
    if isinstance(value, int):
        return z3.BitVecVal(value, width)
    if not z3.is_bv(value) or value.size() != width:
        raise ValueError("operator and target results must have the declared word width")
    return value


@dataclass(frozen=True)
class Operation:
    arity: int
    semantics: str
    evaluate: Callable
    cost: int = 1

    def __post_init__(self):
        if self.arity < 1 or not isinstance(self.cost, int) or self.cost < 1:
            raise ValueError("operations require positive arity and positive integer cost")


@dataclass(frozen=True)
class Program:
    steps: tuple
    output: str | int

    def run(self, ops, inputs, width, params):
        values = dict(inputs)

        def read(arg):
            if isinstance(arg, int):
                return z3.BitVecVal(arg, width)
            if arg.startswith("$"):
                if arg not in params:
                    params[arg] = z3.FreshConst(z3.BitVecSort(width), prefix="parameter")
                return params[arg]
            return values[arg]

        for i, (name, *args) in enumerate(self.steps):
            op = ops[name]
            if len(args) != op.arity:
                raise ValueError(f"wrong arity for {name}")
            values[f"@{i}"] = _word(op.evaluate(*(read(arg) for arg in args)), width)
        return read(self.output)


@dataclass(frozen=True)
class Result:
    status: str
    explanation: str
    constants: dict = field(default_factory=dict)
    counterexample: dict = field(default_factory=dict)
    sample_core: tuple = ()
    timeout_ms: int | None = None
    resource_limit: int | None = None


@dataclass(frozen=True)
class Ledger:
    name: str
    width: int
    inputs: tuple[str, ...]
    specification: str
    consumer: str
    target: Callable
    ops: dict[str, Operation]
    samples: tuple
    _results: dict[Program, Result] = field(init=False, default_factory=dict)

    @property
    def results(self):
        return MappingProxyType(self._results)

    def __post_init__(self):
        object.__setattr__(self, "ops", MappingProxyType(dict(self.ops)))
        if self.width < 1 or not self.ops or not self.inputs:
            raise ValueError("positive word width, instruction set and inputs required")
        if len(set(self.inputs)) != len(self.inputs) or any(n.startswith(("$", "@")) for n in self.inputs):
            raise ValueError("input names must be distinct and cannot begin with $ or @")
        if not self.samples:
            raise ValueError("at least one sample required")
        if any(len(row) != len(self.inputs) for row in self.samples):
            raise ValueError("sample arity differs from input contract")

    def cost(self, program):
        return sum(self.ops[step[0]].cost for step in program.steps)

    def cheap_programs(self, budget):
        """Every zero- or one-slot form below budget, including two-literal FMAs.

        Starting values are the declared inputs and arbitrary prepared word literals.
        Each literal position has its own parameter; equal parameter values are allowed.
        """
        if budget <= 0:
            return
        for output in (*self.inputs, "$0"):
            yield Program((), output)
        for name, op in self.ops.items():
            if op.cost >= budget:
                continue
            for args in product((*self.inputs, None), repeat=op.arity):
                operands = tuple(f"${i}" if arg is None else arg for i, arg in enumerate(args))
                yield Program(((name, *operands),), "@0")

    def check(self, program, *, low_bits=None, timeout_ms=5000, resource_limit=None):
        """UNSAT samples exclude all constants. SAT samples only propose constants."""
        bits = self.width if low_bits is None else low_bits
        if not 1 <= bits <= self.width:
            raise ValueError("projection width outside the full word")

        previous = self._results.get(program)
        if previous and previous.status in {"SAT", "UNSAT"}:
            return previous

        def solver():
            s = z3.SolverFor("QF_BV")
            s.set(timeout=timeout_ms)
            if resource_limit is not None:
                s.set(rlimit=resource_limit)
            return s

        def projection(x):
            return z3.Extract(bits - 1, 0, x) if bits < self.width else x

        fit = solver()
        params = {}
        sample_labels = {}
        for i, row in enumerate(self.samples):
            xs = {k: z3.BitVecVal(v, self.width) for k, v in zip(self.inputs, row)}
            expr = program.run(self.ops, xs, self.width, params)
            label = z3.FreshBool("sample")
            fit.assert_and_track(projection(expr) == projection(_word(self.target(**xs), self.width)), label)
            sample_labels[label] = i
        status = fit.check()
        if status == z3.unsat:
            core = tuple(sorted(sample_labels[label] for label in fit.unsat_core()))
            result = Result(
                "UNSAT",
                f"all parameter assignments excluded on the low {bits} bits of declared samples",
                sample_core=core,
            )
        elif status == z3.unknown:
            result = Result("UNKNOWN", "sample query: " + fit.reason_unknown())
        else:
            constants = {k: fit.model().eval(v, model_completion=True).as_long() for k, v in params.items()}
            xs = {k: z3.FreshConst(z3.BitVecSort(self.width), prefix=k) for k in self.inputs}
            fixed = {k: z3.BitVecVal(v, self.width) for k, v in constants.items()}
            expr = program.run(self.ops, xs, self.width, fixed)
            if set(fixed) != set(constants):
                raise ValueError("template parameters need at least one sample")
            verify = solver()
            verify.add(expr != _word(self.target(**xs), self.width))
            status = verify.check()
            if status == z3.unsat:
                result = Result("SAT", "full-width mismatch UNSAT for every legal input", constants)
            elif status == z3.unknown:
                result = Result("UNKNOWN", "full-width verification: " + verify.reason_unknown(), constants)
            else:
                cex = {k: verify.model().eval(v, model_completion=True).as_long() for k, v in xs.items()}
                if params:
                    result = Result("UNKNOWN", "sample fit refuted; remaining assignments unsearched", constants, cex)
                else:
                    result = Result("UNSAT", "fixed program refuted by full-width counterexample", counterexample=cex)
        result = replace(result, timeout_ms=timeout_ms, resource_limit=resource_limit)
        self._results[program] = result
        return result

    def register(self, program):
        self._results.setdefault(program, Result("UNVISITED", "no query run"))

    def report(self):
        witnesses = [self.cost(p) for p, r in self.results.items() if r.status == "SAT"]
        upper = min(witnesses, default=None)
        cheapest_op = min(op.cost for op in self.ops.values())
        required = list(self.cheap_programs(upper)) if upper is not None else []
        rows = dict(self.results)
        for program in required:
            rows.setdefault(program, Result("UNVISITED", "missing required lower-cost shape"))
        max_cheaper_length = (upper - 1) // cheapest_op if upper is not None else None
        covered = upper is not None and max_cheaper_length < 2 and all(rows[p].status == "UNSAT" for p in required)
        return {
            "task": self.name,
            "solver": f"Z3 {z3.get_version_string()}",
            "word_bits": self.width,
            "arithmetic": "unsigned modular word results",
            "inputs": self.inputs,
            "domain": "all independent words",
            "output": self.specification,
            "consumer": self.consumer,
            "cost_unit": "sum of declared instruction costs",
            "constant_policy": "arbitrary prepared words are free; no setup or memory effects",
            "grammar": "single live output, straight-line DAG, operands may reuse inputs, literals, and earlier results",
            "operations": {
                k: {"arity": v.arity, "cost": v.cost, "semantics": v.semantics} for k, v in self.ops.items()
            },
            "coverage_generator": "all zero- and one-instruction forms; larger DAGs only when individually listed",
            "unexpanded_cheaper_lengths": [2, max_cheaper_length] if upper and max_cheaper_length >= 2 else None,
            "sample_inputs": self.samples,
            "verified_upper": upper,
            "certified_minimum": upper if covered else None,
            "rows": [
                {"steps": p.steps, "output": p.output, "cost": self.cost(p), **asdict(r)} for p, r in rows.items()
            ],
        }
