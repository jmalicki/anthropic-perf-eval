# Boolean separator projection

A group of Boolean variables can sometimes be eliminated by expressing all of its effects on a small set of retained Booleans. Nominate the group as `hidden` and the retained variables as `boundary`. The audit finds constraints that touch the hidden group. If each such constraint has a supported form and references only hidden or boundary variables, Z3 can compute the exact joint support of that component on the boundary.

From the package directory, install the optional proof backend with `python -m pip install '.[separator]'`. The audit uses the base installation.

```python
from ortools.sat.python import cp_model

from cpsat_lab import audit_boolean_separator, project_boolean_separator

model = cp_model.CpModel()
a, b, hidden = [model.new_bool_var(name) for name in ("a", "b", "hidden")]
model.add_bool_or(~a, hidden)
model.add_bool_or(~hidden, b)

scope = {"hidden": [hidden.index], "boundary": [a.index, b.index]}
audit = audit_boolean_separator(model, **scope)
assert audit.can_project
assert [row.index for row in audit.rows] == [0, 1]

projection = project_boolean_separator(model, **scope)
assert projection.complete
assert set(projection.extensions) == {(0, 0), (0, 1), (1, 1)}
assert projection.infeasible_masks == ((1, 0),)
```

The two clauses imply `a <= b` on the boundary. Each admitted pair has a hidden assignment that can be used to reconstruct a full solution once the retained model satisfies its own constraints.

## Audit

Both functions accept a live `CpModel`, a protobuf `CpModelProto`, serialized protobuf bytes, or a binary protobuf file path. The source digest identifies the snapshot being audited. Pass original, nonnegative proto variable indices. Hidden indices are sorted in the result. Boundary indices keep caller order, including for every reported mask. Both groups accept Boolean domains and Boolean variables fixed to zero or one. The hidden group must be nonempty and the boundary may be empty.

Each reported constraint includes its original index and kind, the variable indices it references, its signed enforcement literals, any signed Boolean body literals, and its references outside the nominated groups. Literal `-i - 1` is the negation of variable `i`. The scanner follows constraint indices in scheduling rows to the variables of their referenced intervals.

The proof backend supports linear rows with positive variable indices, signed integer coefficients, and unions of integer intervals. It also supports Boolean OR, AND, XOR, at-most-one, and exactly-one. The enforcement literals of each validated row are a conjunction. Unsupported kinds can appear in the outer model. Any unsupported constraint touching the hidden group, outside reference on a touching row, model assumption on a hidden variable, or objective reference to a hidden variable blocks projection.

## Classifying masks

The default boundary limit is twelve variables, yielding at most 4,096 masks. Override it with `max_boundary_size`. Z3 checks each mask with a single-threaded SAT tactic and fixed seed. An optional `resource_limit` caps Z3 resource units per mask. Unresolved masks appear in `unresolved_masks` and make `complete` false. Treat each `infeasible_masks` entry as a Z3 unsatisfiability result. Each `extensions` entry gives one hidden assignment, independently replayed with integer arithmetic against the component's original rows and Boolean domains.

The exact support of the component is the set of `extensions` keys when `complete` is true. The retained model may further restrict those masks through its own constraints, assumptions, or objective domain. The diagnostic leaves all model rows and variables in place. A caller rewriting the proto must maintain indices in the retained rows and model metadata.
