"""Share repeated Boolean sums across the scheduler's static head/tail work constraints."""

import argparse
from collections import defaultdict
import json
from pathlib import Path

from ortools.sat import cp_model_pb2


def factor_static_work(model):
    """Rewrite linear rows in place, preserving original variable and constraint indices."""
    rows = []
    columns = defaultdict(list)
    for row in model.constraints:
        if not row.name.startswith("makespan_rows_") or row.WhichOneof("constraint") != "linear":
            continue
        row_index = len(rows)
        rows.append(row.linear)
        for var, coeff in zip(row.linear.vars, row.linear.coeffs, strict=True):
            if var >= 0 and list(model.variables[var].domain) == [0, 1]:
                columns[var].append((row_index, coeff))

    classes = defaultdict(list)
    for var, signature in columns.items():
        classes[tuple(signature)].append(var)
    hint = dict(zip(model.solution_hint.vars, model.solution_hint.values, strict=True))
    new_terms = defaultdict(list)
    replaced = set()
    saved = 0
    auxiliaries = 0
    for signature, members in classes.items():
        # k members in r rows cost k*r nonzeros. An aggregate costs k+1 in
        # its definition and one per use. Leave small groups untouched.
        saving = (len(members) - 1) * len(signature) - len(members) - 1
        if saving <= 0:
            continue
        auxiliaries += 1
        aux = len(model.variables)
        model.variables.add(name=f"static_work_sum_{aux}", domain=[0, len(members)])
        definition = model.constraints.add(name=f"static_work_definition_{aux}").linear
        definition.vars.extend([*members, aux])
        definition.coeffs.extend([1] * len(members) + [-1])
        definition.domain.extend([0, 0])
        if all(v in hint for v in members):
            model.solution_hint.vars.append(aux)
            model.solution_hint.values.append(sum(hint[v] for v in members))
        for i, coeff in signature:
            new_terms[i].append((aux, coeff))
        replaced.update(members)
        saved += saving
    for i, extra in new_terms.items():
        row = rows[i]
        terms = [(v, c) for v, c in zip(row.vars, row.coeffs, strict=True) if v not in replaced]
        terms.extend(extra)
        del row.vars[:]
        del row.coeffs[:]
        row.vars.extend(v for v, _ in terms)
        row.coeffs.extend(c for _, c in terms)
    return {
        "auxiliary_sums": auxiliaries,
        "factored_variables": len(replaced),
        "rewritten_rows": len(new_terms),
        "nonzeros_saved": saved,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    model = cp_model_pb2.CpModelProto.FromString(args.model.read_bytes())
    print(json.dumps(factor_static_work(model)))
    args.out.write_bytes(model.SerializeToString())


if __name__ == "__main__":
    main()
