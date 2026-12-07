"""Factor repeated conditional lane precedences in an exported native CP-SAT model."""

from __future__ import annotations

import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

_INT64_MAX = (1 << 63) - 1
_ROW_KINDS = {"linear", "interval", "lin_max", "bool_or", "bool_and", "cumulative", "no_overlap", "no_overlap_2d"}


def _precedence_groups(model):
    pairs = defaultdict(dict)
    for i, row in enumerate(model.constraints):
        if row.name.startswith("shift_alu_prec_") and row.name.endswith(("_on", "_off")):
            key, polarity = row.name.rsplit("_", 1)
            if polarity in pairs[key]:
                raise ValueError(f"duplicate lane precedence arm {row.name}")
            pairs[key][polarity] = i

    groups = defaultdict(list)
    for key, pair in pairs.items():
        if pair.keys() != {"on", "off"}:
            raise ValueError(f"missing lane precedence arm {key}")
        on, off = (model.constraints[pair[k]] for k in ("on", "off"))
        for row in (on, off):
            if (
                not row.HasField("linear")
                or len(row.enforcement_literal) != 1
                or list(row.linear.coeffs) != [1, -1]
                or len(row.linear.vars) != 2
                or list(row.linear.domain) != [1, _INT64_MAX]
            ):
                raise ValueError(f"unsupported lane precedence arm {row.name}")
        selector = on.enforcement_literal[0]
        destination, lane = on.linear.vars
        other_destination, issue = off.linear.vars
        if (
            not 0 <= selector < len(model.variables)
            or not all(0 <= i < len(model.variables) for i in (destination, lane, issue))
            or off.enforcement_literal[0] != -1 - selector
            or destination != other_destination
            or list(model.variables[selector].domain) not in ([0, 1], [0, 0], [1, 1])
        ):
            raise ValueError(f"unmatched lane precedence arms {key}")
        groups[selector, lane, issue].append((pair["on"], pair["off"]))
    return groups


def _compact_rows(model, removed):
    """Keep row order and preserve interval references by remapping their indices."""
    retained = {i: j for j, i in enumerate(i for i in range(len(model.constraints)) if i not in removed)}
    compacted = cp_model_pb2.CpModelProto()
    for i in retained:
        row = compacted.constraints.add()
        row.CopyFrom(model.constraints[i])
        kind = row.WhichOneof("constraint")
        if kind in {"cumulative", "no_overlap"}:
            references = (getattr(row, kind).intervals,)
        elif kind == "no_overlap_2d":
            references = (row.no_overlap_2d.x_intervals, row.no_overlap_2d.y_intervals)
        else:
            continue
        for ids in references:
            ids[:] = [retained[j] for j in ids]
    del model.constraints[:]
    model.constraints.extend(compacted.constraints)


def share_lane_ready_times(model, minimum_readers=3):
    """Rewrite groups in place, preserving the projection to all original variables.

    For a selector s and producer times a and b, each consumer originally had
    x >= a + 1 under s and x >= b + 1 under ¬s. The unique extension sets
    ready = a under s and ready = b under ¬s, then all consumers obey x >= ready + 1.
    """
    if minimum_readers < 3:
        raise ValueError("at least three readers are required to save rows")
    unknown = {row.WhichOneof("constraint") for row in model.constraints} - _ROW_KINDS
    if unknown or model.HasField("symmetry"):
        raise ValueError(f"unsupported constraint types or presupplied symmetry: {unknown}")
    groups = _precedence_groups(model)
    hint = dict(zip(model.solution_hint.vars, model.solution_hint.values, strict=True))

    def hinted(i):
        domain = model.variables[i].domain
        return hint.get(i, domain[0] if len(domain) == 2 and domain[0] == domain[-1] else None)

    removed = set()
    additions = 0
    for (selector, lane, issue), readers in groups.items():
        if len(readers) < minimum_readers:
            continue
        ready = len(model.variables)
        lane_domain, issue_domain = (model.variables[i].domain for i in (lane, issue))
        model.variables.add(
            name=f"ready_{model.variables[lane].name}",
            domain=[min(lane_domain[0], issue_domain[0]), max(lane_domain[-1], issue_domain[-1])],
        )
        if (active := hinted(selector)) is not None and (chosen := hinted(lane if active else issue)) is not None:
            model.solution_hint.vars.append(ready)
            model.solution_hint.values.append(chosen)
        for literal, producer in ((selector, lane), (-1 - selector, issue)):
            row = model.constraints.add(name=f"ready_{ready}_select", enforcement_literal=[literal])
            row.linear.vars.extend((ready, producer))
            row.linear.coeffs.extend((1, -1))
            row.linear.domain.extend((0, 0))
        for on, off in readers:
            row = model.constraints[on]
            del row.enforcement_literal[:]
            row.linear.vars[1] = ready
            removed.add(off)
        additions += 1
    if removed:
        _compact_rows(model, removed)
    return {"ready_variables": additions, "reader_pairs": len(removed), "rows_saved": len(removed) - 2 * additions}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--minimum-readers", type=int, default=3)
    args = parser.parse_args()
    original = args.model.read_bytes()
    model = cp_model_pb2.CpModelProto.FromString(original)
    stats = share_lane_ready_times(model, args.minimum_readers)
    result = model.SerializeToString()
    with args.out.open("xb") as out:
        out.write(result)
    print(
        json.dumps(
            stats
            | {
                "input_sha256": hashlib.sha256(original).hexdigest(),
                "output_sha256": hashlib.sha256(result).hexdigest(),
                "output_variables": len(model.variables),
                "output_constraints": len(model.constraints),
            }
        )
    )


if __name__ == "__main__":
    main()
