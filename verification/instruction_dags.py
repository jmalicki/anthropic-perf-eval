"""Enumerate live straight-line DAGs and search their independent word literals."""

from dataclasses import dataclass, field
from itertools import product

import z3

from verification.instruction_ledger import Ledger, Program


def live_programs(ledger: Ledger, length: int, *, commutative_first_pair=()):
    """Yield every live shape up to the declared operand symmetries.

    Literal positions are independent. A constant-only subgraph can be replaced
    by a free prepared word under the ledger's constant policy. A dead step can
    be removed because every operation has positive cost.
    """
    if length < 0:
        raise ValueError("length must be nonnegative")
    commutative = frozenset(commutative_first_pair)
    if any(name not in ledger.ops or ledger.ops[name].arity < 2 for name in commutative):
        raise ValueError("commutative first pairs require declared operations with at least two operands")
    if not length:
        yield from (Program((), output) for output in (*ledger.inputs, "$0"))
        return

    rows = []
    for step in range(length):
        earlier = (*ledger.inputs, *(f"@{i}" for i in range(step)))
        literal = len(earlier)
        rows.append(
            [
                (name, *args)
                for name, op in ledger.ops.items()
                for args in product(range(literal + 1), repeat=op.arity)
                if any(arg != literal for arg in args) and (name not in commutative or args[0] <= args[1])
            ]
        )
    for shape in product(*rows):
        input_count = len(ledger.inputs)
        # In an acyclic graph, every nonoutput node having a consumer
        # guarantees that all paths can reach the final node.
        used = {
            arg - input_count
            for i, (_, *args) in enumerate(shape)
            for arg in args
            if input_count <= arg < input_count + i
        }
        if len(used) != length - 1:
            continue
        steps = []
        for i, (name, *args) in enumerate(shape):
            operands = []
            for j, arg in enumerate(args):
                if arg < input_count:
                    operands.append(ledger.inputs[arg])
                elif arg < input_count + i:
                    operands.append(f"@{arg - input_count}")
                else:
                    operands.append(f"${i}_{j}")
            steps.append((name, *operands))
        yield Program(tuple(steps), f"@{length - 1}")


@dataclass(frozen=True)
class DagResult:
    status: str
    reason: str
    samples: tuple
    queries: int
    constants: dict = field(default_factory=dict)


def search_constants(
    ledger: Ledger,
    program: Program,
    *,
    bits: int,
    rlimit: int,
    iterations: int,
    samples=None,
    decode=None,
):
    """Alternate literal fitting with a universal mismatch query.

    A query at reduced width requires compatible low-bit projections of all
    operations, the target and the optional decoder. It excludes a full-word
    implementation only with that precondition. Decode receives the output
    and a function for declaring free word parameters shared across samples.
    """
    if not 1 <= bits <= ledger.width or rlimit <= 0 or iterations <= 0:
        raise ValueError("require a positive budget and a width in the declared word")
    mask = (1 << bits) - 1
    sample_rows = dict.fromkeys(
        tuple(value & mask for value in row) for row in (ledger.samples if samples is None else samples)
    )
    if not sample_rows or any(len(row) != len(ledger.inputs) for row in sample_rows):
        raise ValueError("need at least one correctly sized sample")

    def solver():
        result = z3.SolverFor("QF_BV")
        result.set(rlimit=rlimit, random_seed=1)
        return result

    def relation(inputs, constants):
        result = program.run(ledger.ops, inputs, bits, constants)
        if decode is not None:

            def parameter(name):
                if name not in constants:
                    constants[name] = z3.FreshConst(z3.BitVecSort(bits), prefix=name)
                return constants[name]

            result, valid = decode(result, parameter)
            return z3.And(valid, result == ledger.target(**inputs))
        return result == ledger.target(**inputs)

    fit = solver()
    constants = {}

    def add(row):
        inputs = {name: z3.BitVecVal(value, bits) for name, value in zip(ledger.inputs, row, strict=True)}
        fit.add(relation(inputs, constants))

    for row in sample_rows:
        add(row)
    values = {}
    queries = 0
    for _ in range(iterations):
        status = fit.check()
        queries += 1
        if status == z3.unsat:
            return DagResult("excluded", "no literals fit these legal samples", tuple(sample_rows), queries)
        if status == z3.unknown:
            return DagResult("open", "sample fit: " + fit.reason_unknown(), tuple(sample_rows), queries)
        model = fit.model()
        values = {name: model.eval(value, model_completion=True).as_long() for name, value in constants.items()}

        inputs = {name: z3.BitVec(f"dag_input_{i}", bits) for i, name in enumerate(ledger.inputs)}
        fixed = {name: z3.BitVecVal(value, bits) for name, value in values.items()}
        verify = solver()
        verify.add(z3.Not(relation(inputs, fixed)))
        status = verify.check()
        queries += 1
        if status == z3.unsat:
            result = "proved" if bits == ledger.width else "projected"
            return DagResult(result, "mismatch UNSAT over the query width", tuple(sample_rows), queries, values)
        if status == z3.unknown:
            return DagResult("open", "mismatch check: " + verify.reason_unknown(), tuple(sample_rows), queries, values)

        counterexample = verify.model()
        row = tuple(counterexample.eval(expr, model_completion=True).as_long() for expr in inputs.values())
        sample_rows[row] = None
        add(row)
    return DagResult("open", "counterexample iteration limit", tuple(sample_rows), queries, values)
