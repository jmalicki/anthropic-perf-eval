"""Verify the H123 cross-resource deadline clause and build its VALU ablation."""

from argparse import ArgumentParser
import gzip
from hashlib import sha256
import json
from pathlib import Path
from runpy import run_path

from ortools.sat import cp_model_pb2 as pb


RESEARCH = Path(__file__).resolve().parents[1]
SOURCE_SHA = "1aa1e9182d565dd1fcab712c06bdfb73f177169c1d4c13b29c92fd68923f315c"
DONOR_SHA = "d8532baf56f42fc58f2cc0b8a77a955cc071427411053e495132b9f1c5791a86"
HORIZON = 123
EARLY_VALU = (3, 43)
DEADLINES = {592: 37, 609: 41, 626: 45, 643: 49, 660: 53, 677: 57, 694: 60, 711: 63}


def certificate():
    prior = RESEARCH / "late-bit-load-precedence"
    checker = run_path(str(prior / "check.py"))
    raw = gzip.decompress((RESEARCH / "late-bit-affine-join/open.pb.gz").read_bytes())
    if sha256(raw).hexdigest() != SOURCE_SHA:
        raise ValueError("unexpected open source")
    model = pb.CpModelProto.FromString(raw)
    (goal,) = model.objective.vars
    objective = model.objective
    if (
        model.variables[goal].name != "makespan"
        or list(objective.coeffs) != [1]
        or objective.offset != 0
        or objective.scaling_factor != 1
        or objective.domain
    ):
        raise ValueError("expected makespan objective")
    loads, _ = checker["jobs"](model, "cumul_load")
    valu, capacity = checker["jobs"](model, "cumul_valu")
    if any(i not in loads or model.variables[i].name != f"c{i}" for i in DEADLINES) or capacity != 6:
        raise ValueError("unexpected load clock or VALU issue capacity")
    zero = len(model.variables)
    arcs = checker["differences"](model)[()] + [(goal, zero, -HORIZON)]
    backward = [(v, u, lag) for u, v, lag in arcs]
    close = checker["close"]
    released = close(zero + 1, arcs, zero)
    latest = close(zero + 1, backward, zero)
    first, last = EARLY_VALU
    eligible = {i for i in valu if released[i] >= first}
    already_due = {i for i in eligible if -latest[i] <= last}
    contributions = {}
    for clock, deadline in DEADLINES.items():
        predecessors = close(zero + 1, backward, clock)
        contributions[clock] = {
            i for i in eligible - already_due if i in predecessors and deadline - predecessors[i] <= last
        }
    charged = already_due.union(*contributions.values())
    slots = capacity * (last - first + 1)
    if len(charged) <= slots:
        raise ValueError("the deadline clause has no overload witness")
    if any(len(already_due.union(*(jobs for i, jobs in contributions.items() if i != c))) > slots for c in DEADLINES):
        raise ValueError("a deadline is redundant in this witness")
    return {
        "source_sha256": SOURCE_SHA,
        "makespan_max": HORIZON,
        "engine": "cumul_valu",
        "window": list(EARLY_VALU),
        "capacity": capacity,
        "slots": slots,
        "unconditional_interval_ids": sorted(valu[i] for i in already_due),
        "deadline_contributions": {
            f"c{clock}": {"latest_tick": DEADLINES[clock], "interval_ids": sorted(valu[i] for i in contribution)}
            for clock, contribution in contributions.items()
        },
        "charged_intervals": sorted(valu[i] for i in charged),
        "charged_count": len(charged),
    }


def valu_ablation(donor):
    study = RESEARCH / "late-bit-flow-mode-price"
    previous = run_path(str(study / "check.py"))
    source, anchors, load_receipt, load_checker = previous["proof_inputs"]()
    pricing = previous["pressure_calendar"](source, anchors, load_receipt, load_checker)
    control = previous["terminal_projection"](source, anchors, load_receipt, pricing, donor)

    # Reinsert only the native VALU cumulative at its position among the
    # original rows, then remap interval references in all three cumulatives.
    resources = {"cumul_load", "cumul_flow"}
    kept = {}
    for index, row in enumerate(source.constraints):
        if row.HasField("no_overlap") or (row.HasField("cumulative") and row.name not in resources):
            continue
        kept[index] = len(kept)
    (valu,) = (i for i, row in enumerate(source.constraints) if row.name == "cumul_valu")
    before = sum(i < valu for i in kept)
    cumulative = pb.ConstraintProto()
    cumulative.CopyFrom(source.constraints[valu])
    for i, member in enumerate(cumulative.cumulative.intervals):
        cumulative.cumulative.intervals[i] = kept[member] + (kept[member] >= before)
    for row in control.constraints:
        if row.HasField("cumulative"):
            for i, member in enumerate(row.cumulative.intervals):
                if member >= before:
                    row.cumulative.intervals[i] = member + 1
    control.constraints.insert(before, cumulative)
    return control.SerializeToString(deterministic=True)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--hint-archive", type=Path)
    parser.add_argument("--export-valu-ablation", type=Path)
    args = parser.parse_args()
    if bool(args.hint_archive) != bool(args.export_valu_ablation):
        parser.error("--hint-archive and --export-valu-ablation are required together")
    receipt = certificate()
    if args.hint_archive:
        archive = args.hint_archive.read_bytes()
        if sha256(archive).hexdigest() != DONOR_SHA:
            raise ValueError("unexpected native calendar archive")
        data = valu_ablation(json.loads(gzip.decompress(archive))["original"])
        with args.export_valu_ablation.open("xb") as output:
            output.write(data)
        receipt["valu_ablation_sha256"] = sha256(data).hexdigest()
    print(json.dumps(receipt))


if __name__ == "__main__":
    main()
