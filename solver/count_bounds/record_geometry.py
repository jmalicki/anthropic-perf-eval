"""Offline packing proof for a record shared by two vector-load consumers.

The legacy consumer reads all parent words and every descendant's node in one
fixed window. The descendant consumer reads its node and payload in one
window whose start is affine in the path bits. Independently valued fields
occupy distinct words. The model ignores scheduling and operand liveness.
"""

from dataclasses import dataclass
from itertools import product


@dataclass(frozen=True)
class Geometry:
    width: int
    path_bits: int
    parent_words: int
    descendant_words: int
    row_limit: int

    def check(self):
        fields = (self.width, self.path_bits, self.parent_words, self.descendant_words, self.row_limit)
        if any(type(value) is not int or value < 1 for value in fields):
            raise ValueError("geometry fields must be positive integers")
        if self.path_bits > 5 or self.row_limit > 1024:
            raise ValueError("packing geometry exceeds the offline model's size limits")


def verify(geometry, witness, *, fixed_lanes):
    """Check field uniqueness, full footprints, and the affine coordinate."""
    size = witness["row_words"]
    origin = witness["legacy_start"]
    starts = witness["starts"]
    stride = witness["digit_stride"]
    parent = witness["parent_fields"]
    records = witness["descendant_fields"]
    digits = tuple(product((0, 1), repeat=geometry.path_bits))
    if (not geometry.width <= size <= geometry.row_limit
            or len(records) != len(starts) or len(records) != len(digits)
            or len(stride) != geometry.path_bits or len(parent) != geometry.parent_words
            or any(len(fields) != geometry.descendant_words for fields in records)):
        raise ValueError("invalid witness dimensions")
    if any(start < 0 or start + geometry.width > size for start in (origin, *starts)):
        raise ValueError("a full lookup escapes the row")
    fields = (*parent, *(field for record in records for field in record))
    if len(set(fields)) != len(fields):
        raise ValueError("independently valued fields overlap")
    if any(not origin <= field < origin + geometry.width
           for field in (*parent, *(record[0] for record in records))):
        raise ValueError("legacy lookup misses a field")
    for bits, start, record in zip(digits, starts, records):
        if start != starts[0] + sum(bit * coeff for bit, coeff in zip(bits, stride)):
            raise ValueError("descendant lookup is not affine in its path bits")
        if any(not start <= field < start + geometry.width for field in record):
            raise ValueError("descendant lookup misses a field")
    lanes = {tuple(field - start for field in record) for start, record in zip(starts, records)}
    if fixed_lanes and len(lanes) != 1:
        raise ValueError("lookup lanes depend on the path")
    return len({lane for row in lanes for lane in row})


def solve(geometry, *, fixed_lanes, objective="row_words", deterministic_time=5.0):
    """Minimize row words, descendant lanes, or the sum of lane counts per role.

    Positive, sorted affine coefficients are without loss of generality for
    the unlabeled geometry: complement and permute binary digit axes. Zero or
    duplicate coefficients remain in the model when varying lanes can support
    multiple descendant records in the same window.
    """
    from ortools.sat.python import cp_model

    geometry.check()
    if objective not in ("row_words", "distinct_lanes", "role_lanes"):
        raise ValueError("unknown geometry objective")
    if geometry.width > geometry.row_limit:
        return {"status": "INFEASIBLE", "bound": None, "witness": None}

    model = cp_model.CpModel()
    width, limit = geometry.width, geometry.row_limit
    cardinality = geometry.parent_words + (1 << geometry.path_bits) * geometry.descendant_words
    if cardinality > limit:
        return {"status": "INFEASIBLE", "bound": None, "witness": None}
    size = model.new_int_var(max(width, cardinality), limit, "row_words")
    legacy_start = model.new_int_var(0, limit - width, "legacy_start")
    first = model.new_int_var(0, limit - width, "first_descendant")
    model.add(legacy_start + width <= size)
    coeffs = [model.new_int_var(0, limit - width, f"coef_{i}") for i in range(geometry.path_bits)]
    for a, b in zip(coeffs, coeffs[1:]):
        model.add(a <= b)
    parents = [model.new_int_var(0, limit - 1, f"parent_{i}") for i in range(geometry.parent_words)]
    for a, b in zip(parents, parents[1:]):
        model.add(a < b)
    starts, records, lanes = [], [], []
    for number, bits in enumerate(product((0, 1), repeat=geometry.path_bits)):
        start = model.new_int_var(0, limit - width, f"start_{number}")
        model.add(start == first + sum(coef for bit, coef in zip(bits, coeffs) if bit))
        model.add(start + width <= size)
        record = [model.new_int_var(0, limit - 1, f"field_{number}_{i}")
                  for i in range(geometry.descendant_words)]
        offsets = [model.new_int_var(0, width - 1, f"lane_{number}_{i}")
                   for i in range(geometry.descendant_words)]
        for i, (field, lane) in enumerate(zip(record, offsets)):
            model.add(field == start + lane)
            if fixed_lanes and lanes:
                model.add(lane == lanes[0][i])
        starts.append(start)
        records.append(record)
        lanes.append(offsets)

    for field in (*parents, *(row[0] for row in records)):
        model.add(field >= legacy_start)
        model.add(field < legacy_start + width)
    model.add_all_different([*parents, *(field for record in records for field in record)])
    if objective == "row_words":
        target = size
    else:
        groups = (tuple(lane for row in lanes for lane in row),) if objective == "distinct_lanes" else tuple(zip(*lanes))
        used = []
        for group, references in enumerate(groups):
            active = [model.new_bool_var(f"used_{group}_{lane}") for lane in range(width)]
            for lane in references:
                model.add_element(lane, active, 1)
            used.extend(active)
        target = sum(used)
    model.minimize(target)

    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_deterministic_time = deterministic_time
    result = solver.solve(model)
    report = {"status": solver.status_name(result), "bound": None, "witness": None}
    if result in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        witness = {
            "row_words": solver.value(size),
            "legacy_start": solver.value(legacy_start),
            "starts": tuple(solver.value(start) for start in starts),
            "digit_stride": tuple(solver.value(coeff) for coeff in coeffs),
            "parent_fields": tuple(solver.value(field) for field in parents),
            "descendant_fields": tuple(tuple(solver.value(field) for field in record) for record in records),
        }
        witness["distinct_lanes"] = verify(geometry, witness, fixed_lanes=fixed_lanes)
        witness["role_lanes"] = sum(len({field - start for start, field in zip(witness["starts"], fields)})
                                    for fields in zip(*witness["descendant_fields"]))
        report.update(bound=round(solver.best_objective_bound), witness=witness)
    return report


def native_recipe(geometry, witness, *, depth, offset, batch_size, users=None):
    """Convert a verified four-level binary-tree packing to a native recipe."""
    verify(geometry, witness, fixed_lanes=False)
    if (geometry.width, geometry.path_bits, geometry.parent_words, geometry.descendant_words) != (8, 2, 3, 3):
        raise ValueError("native shared record expects a four-level binary tree")
    native_keys = ("row_words", "legacy_start", "starts", "digit_stride",
                   "parent_fields", "descendant_fields")
    size = witness["row_words"]
    end = offset + (size << depth)
    if not 0 <= offset or end > 2 * batch_size:
        raise ValueError("shared record cannot fit the input lease")
    record = {
        "depth": depth,
        "offset": offset,
        "fields": witness["parent_fields"],
        "lease_values": end > batch_size,
        "shared": {key: witness[key] for key in native_keys},
    }
    if users is not None:
        record["shared_users"] = list(users)
    return {"packet_records": [record]}
