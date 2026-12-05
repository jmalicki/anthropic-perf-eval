"""Audit and project a detached Boolean component of a CP-SAT model."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from itertools import product
from operator import eq

from ._model import load_model, snapshot

_BOOLEAN_ROWS = {"bool_or", "bool_and", "at_most_one", "exactly_one", "bool_xor"}
_DIRECT_REFS = {"vars", "literals", "f_direct", "f_inverse", "active_literals"}
_INTERVAL_REFS = {"intervals", "x_intervals", "y_intervals"}


@dataclass(frozen=True)
class BooleanSeparatorRow:
    """References of one original constraint that touches the hidden family."""

    index: int
    kind: str
    variables: tuple[int, ...]
    enforcement_literals: tuple[int, ...]
    body_literals: tuple[int, ...]
    outside: tuple[int, ...]
    supported: bool


@dataclass(frozen=True)
class BooleanSeparatorAudit:
    """Conditions that must hold before projecting a hidden family."""

    source_sha256: str
    hidden: tuple[int, ...]
    boundary: tuple[int, ...]
    rows: tuple[BooleanSeparatorRow, ...]
    hidden_assumptions: tuple[int, ...]
    hidden_objective_variables: tuple[int, ...]

    @property
    def can_project(self) -> bool:
        return not (
            self.hidden_assumptions
            or self.hidden_objective_variables
            or any(row.outside or not row.supported for row in self.rows)
        )


@dataclass(frozen=True)
class BooleanSeparatorProjection:
    """One checked extension per supported mask, plus infeasible and unresolved masks."""

    audit: BooleanSeparatorAudit
    extensions: dict[tuple[int, ...], tuple[int, ...]]
    infeasible_masks: tuple[tuple[int, ...], ...]
    unresolved_masks: tuple[tuple[int, ...], ...]

    @property
    def complete(self) -> bool:
        return not self.unresolved_masks


def _variable(ref: int) -> int:
    return ref if ref >= 0 else ~ref


def _body_variables(body, interval_variables):
    """Read reference fields of the pinned CpModelProto constraint schema."""
    if body.DESCRIPTOR.name == "ElementConstraintProto" and body.vars:
        # Legacy element references are scalar proto3 fields with default index zero.
        yield _variable(body.index)
        yield _variable(body.target)
    for field, value in body.ListFields():
        if field.name in _DIRECT_REFS:
            yield from map(_variable, value)
        elif field.name in _INTERVAL_REFS:
            for index in value:
                yield from interval_variables[index]
        elif field.message_type:
            children = value if field.is_repeated else (value,)
            for child in children:
                yield from _body_variables(child, interval_variables)


def _scan(source, hidden, boundary):
    from ortools.sat import cp_model_pb2

    data = snapshot(source)
    proto = cp_model_pb2.CpModelProto.FromString(data)
    parsed = proto.SerializeToString(deterministic=True)
    proto.DiscardUnknownFields()
    if parsed != proto.SerializeToString(deterministic=True):
        raise ValueError("unsupported fields in the CP-SAT model")
    load_model(proto)

    hidden, boundary = tuple(hidden), tuple(boundary)
    for index in (*hidden, *boundary):
        if type(index) is not int or not 0 <= index < len(proto.variables):
            raise ValueError(f"invalid separator variable index {index!r}")
        if tuple(proto.variables[index].domain) not in ((0, 1), (0, 0), (1, 1)):
            raise ValueError(f"separator variable {index} must have a Boolean or fixed Boolean domain")
    if not hidden:
        raise ValueError("expected at least one hidden separator variable")
    scope = set(hidden) | set(boundary)
    if len(scope) != len(hidden) + len(boundary):
        raise ValueError("hidden and boundary variables must be disjoint and unique")
    hidden = tuple(sorted(hidden))
    hidden_set = set(hidden)

    interval_variables = {
        index: {*map(_variable, row.enforcement_literal), *_body_variables(row.interval, {})}
        for index, row in enumerate(proto.constraints)
        if row.HasField("interval")
    }
    rows = []
    for index, row in enumerate(proto.constraints):
        kind = row.WhichOneof("constraint") or "unset"
        body = getattr(row, kind, None)
        guards = tuple(row.enforcement_literal)
        variables = set(map(_variable, guards))
        if body is not None:
            variables.update(_body_variables(body, interval_variables))
        if variables & hidden_set:
            literals = tuple(body.literals) if body is not None and kind in _BOOLEAN_ROWS else ()
            linear_row = kind == "linear" and all(ref >= 0 for ref in row.linear.vars)
            rows.append(
                BooleanSeparatorRow(
                    index,
                    kind,
                    tuple(sorted(variables)),
                    guards,
                    literals,
                    tuple(sorted(variables - scope)),
                    kind in _BOOLEAN_ROWS or linear_row,
                )
            )
    objective_refs = (*proto.objective.vars, *proto.floating_point_objective.vars)
    audit = BooleanSeparatorAudit(
        sha256(data).hexdigest(),
        hidden,
        boundary,
        tuple(rows),
        tuple(ref for ref in proto.assumptions if _variable(ref) in hidden_set),
        tuple(sorted(set(map(_variable, objective_refs)) & hidden_set)),
    )
    return proto, audit


def audit_boolean_separator(source, *, hidden, boundary) -> BooleanSeparatorAudit:
    """Find all constraints referencing the nominated hidden Boolean variables."""
    return _scan(source, hidden, boundary)[1]


def _linear(z3, row, bits, ctx):
    terms = [
        (bits[index] if weight > 0 else z3.Not(bits[index]), abs(weight))
        for index, weight in zip(row.vars, row.coeffs, strict=True)
        if weight
    ]
    offset = sum(weight for weight in row.coeffs if weight < 0)
    maximum = sum(weight for _, weight in terms)
    # Z3's pseudo-Boolean API takes signed 32-bit weights and bounds.
    if maximum < 2**31:
        expression = terms
        equal, lower, upper = z3.PbEq, z3.PbGe, z3.PbLe
    else:
        width = maximum.bit_length()
        zero = z3.BitVecVal(0, width, ctx)
        expression = sum(z3.If(bit, z3.BitVecVal(weight, width, ctx), zero) for bit, weight in terms)
        equal, lower, upper = eq, z3.UGE, z3.ULE
    intervals = []
    for raw_lo, raw_hi in zip(row.domain[::2], row.domain[1::2], strict=True):
        lo, hi = raw_lo - offset, raw_hi - offset
        if hi < 0 or lo > maximum:
            continue
        if lo <= 0 and hi >= maximum:
            return z3.BoolVal(True, ctx)
        if lo == hi:
            intervals.append(equal(expression, lo))
            continue
        sides = []
        if lo > 0:
            sides.append(lower(expression, lo))
        if hi < maximum:
            sides.append(upper(expression, hi))
        intervals.append(z3.And(sides))
    return z3.Or(intervals) if intervals else z3.BoolVal(False, ctx)


def _row_formula(z3, row, info, bits, literal, ctx):
    if info.kind == "linear":
        body = _linear(z3, row.linear, bits, ctx)
    else:
        literals = [literal(ref) for ref in info.body_literals]
        if info.kind == "bool_or":
            body = z3.Or(literals) if literals else z3.BoolVal(False, ctx)
        elif info.kind == "bool_and":
            body = z3.And(literals) if literals else z3.BoolVal(True, ctx)
        elif info.kind == "bool_xor":
            body = z3.BoolVal(False, ctx)
            for atom in literals:
                body = z3.Xor(body, atom)
        elif info.kind == "at_most_one":
            body = z3.AtMost(*literals, 1) if literals else z3.BoolVal(True, ctx)
        else:
            body = z3.PbEq([(atom, 1) for atom in literals], 1) if literals else z3.BoolVal(False, ctx)
    if info.enforcement_literals:
        return z3.Implies(z3.And([literal(ref) for ref in info.enforcement_literals]), body)
    return body


def _replay(rows, values):
    def selected(ref):
        return values[ref] if ref >= 0 else 1 - values[~ref]

    for row, info in rows:
        if not all(map(selected, info.enforcement_literals)):
            continue
        if info.kind == "linear":
            terms = zip(row.linear.vars, row.linear.coeffs, strict=True)
            total = sum(weight * values[index] for index, weight in terms)
            valid = any(lo <= total <= hi for lo, hi in zip(row.linear.domain[::2], row.linear.domain[1::2]))
        else:
            count = sum(map(selected, info.body_literals))
            valid = {
                "bool_or": count > 0,
                "bool_and": count == len(info.body_literals),
                "bool_xor": count % 2 == 1,
                "at_most_one": count <= 1,
                "exactly_one": count == 1,
            }[info.kind]
        if not valid:
            raise RuntimeError(f"Z3 extension failed replay at source constraint {info.index}")


def project_boolean_separator(
    source, *, hidden, boundary, max_boundary_size: int = 12, resource_limit: int | None = None
) -> BooleanSeparatorProjection:
    """Classify each boundary mask under the detached component using Z3."""
    if type(max_boundary_size) is not int or max_boundary_size < 0:
        raise ValueError("max_boundary_size must be a nonnegative integer")
    if resource_limit is not None and (type(resource_limit) is not int or not 0 < resource_limit < 2**32):
        raise ValueError("resource_limit must be a positive unsigned 32-bit integer")

    proto, audit = _scan(source, hidden, boundary)
    if not audit.can_project:
        blocked = [row.index for row in audit.rows if row.outside or not row.supported]
        raise ValueError(
            f"Boolean separator cannot be projected: blocked rows {blocked}, "
            f"hidden assumptions {audit.hidden_assumptions}, "
            f"hidden objective variables {audit.hidden_objective_variables}"
        )
    if len(audit.boundary) > max_boundary_size:
        raise ValueError("Boolean separator exceeds max_boundary_size")

    try:
        import z3
    except ImportError as error:
        raise ImportError("install cpsat-lab[separator] to project a Boolean separator") from error

    ctx = z3.Context()
    bits = {index: z3.Bool(f"x{index}", ctx) for index in (*audit.hidden, *audit.boundary)}

    def literal(ref):
        return bits[ref] if ref >= 0 else z3.Not(bits[~ref])

    rows = [(proto.constraints[info.index], info) for info in audit.rows]
    clauses = [_row_formula(z3, row, info, bits, literal, ctx) for row, info in rows]
    for index, bit in bits.items():
        lo, hi = proto.variables[index].domain
        if lo == hi:
            clauses.append(bit == bool(lo))

    extensions, infeasible, unresolved = {}, [], []
    sat = z3.With(z3.Tactic("sat", ctx), threads=1, random_seed=0)
    # Lower wide sums before pb2bv processes the remaining pseudo-Boolean rows.
    tactic = z3.Then("simplify", "propagate-values", "solve-eqs", "bit-blast", "pb2bv", "bit-blast", sat, ctx=ctx)
    for mask in product((0, 1), repeat=len(audit.boundary)):
        solver = tactic.solver()
        if resource_limit is not None:
            solver.set(rlimit=resource_limit)
        solver.add(*clauses, *(bits[index] == bool(value) for index, value in zip(audit.boundary, mask, strict=True)))
        status = solver.check()
        if status == z3.unsat:
            infeasible.append(mask)
        elif status == z3.sat:
            solution = solver.model()
            values = {index: int(z3.is_true(solution.eval(bit, model_completion=True))) for index, bit in bits.items()}
            if tuple(values[index] for index in audit.boundary) != mask:
                raise RuntimeError("Z3 extension failed boundary replay")
            if any(
                not proto.variables[index].domain[0] <= value <= proto.variables[index].domain[-1]
                for index, value in values.items()
            ):
                raise RuntimeError("Z3 extension failed domain replay")
            _replay(rows, values)
            extensions[mask] = tuple(values[index] for index in audit.hidden)
        else:
            unresolved.append(mask)
    return BooleanSeparatorProjection(audit, extensions, tuple(infeasible), tuple(unresolved))
