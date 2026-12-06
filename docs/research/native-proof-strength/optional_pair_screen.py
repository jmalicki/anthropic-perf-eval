"""Screen optional ALU windows for unconditional source difference implications."""

from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from cpsat_lab import find_optional_windows, screen_optional_windows
from endpoint import read_model, require
from joint_flow import active, hint_values, replay

HERE = Path(__file__).parent
EXPORTS = (
    (
        HERE.parent / "cpsat-lab-lane-channel/sorted-3r-b16.pb.gz",
        "9abff32046208256baa6e3c4394142bc2e0e5746b2ee6a7ed84c0495b31457a5",
    ),
    (HERE / "native-control.pb.gz", "2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7"),
)
SAMPLES = {("c165", "completion_c169"), ("c11001", "completion_c11095")}


def screen(path, expected_sha):
    raw = read_model(path)
    digest = sha256(raw).hexdigest()
    require(digest == expected_sha, "unexpected source export")
    model = cp_model_pb2.CpModelProto.FromString(raw)
    values = hint_values(model)
    require(not replay(model, values)["violations"], "source hint failed full replay")
    (resource,) = [i for i, row in enumerate(model.constraints) if row.name == "cumul_alu"]
    windows = find_optional_windows(raw, cumulative=resource)
    result = screen_optional_windows(raw, windows=windows, potential=values)
    lag_two = screen_optional_windows(raw, windows=result.survives, potential=values, minimum_lag=2)
    lag_one = screen_optional_windows(raw, windows=lag_two.survives, potential=values, minimum_lag=1)
    categories = ("path_and_domain", "path_only", "domain_only", "survives")
    literal_pairs = defaultdict(set)
    counts, survivors, named = {}, [], []
    spans = {label: [0, 0, 0] for label in ("2", "3", "4+")}
    for category in categories:
        group = getattr(result, category)
        counts[category] = {"windows": len(group), "pair_rows": 0}
        for window in group:
            before, after = window.before, window.after
            pairs = [tuple(sorted(pair.literals)) for pair in window.pairs()]
            counts[category]["pair_rows"] += len(pairs)
            literal_pairs[category].update(pairs)
            if category == "survives":
                survivors.extend((before, after, *pair) for pair in pairs)
                span = values[after] - values[before]
                require(span >= 2, "source hint has unexpected span for a surviving window")
                for pair in pairs:
                    selected = sum(active([lit], values) for lit in pair)
                    spans[str(span) if span < 4 else "4+"][selected] += 1
            key = (model.variables[before].name, model.variables[after].name)
            if key in SAMPLES:
                named.append({"before": key[0], "after": key[1], "bucket": category, "pair_rows": len(pairs)})
        counts[category]["distinct_literal_pairs"] = len(literal_pairs[category])
    implied_literals = set().union(*(literal_pairs[key] for key in categories if key != "survives"))
    surviving_literals = literal_pairs["survives"]
    report = {
        "file": f"{path.parent.name}/{path.name}",
        "source_sha256": digest,
        "source_arcs": result.source_arcs,
        "source_negative_arcs": result.source_negative_arcs,
        "before_clocks": len({window.before for window in windows}),
        "categories": counts,
        "surviving_windows_proved_lag_one": len(result.survives) - len(lag_one.survives),
        "surviving_windows_proved_lag_two_by_path": len(lag_two.path_and_domain) + len(lag_two.path_only),
        "total_distinct_literal_pairs": len(implied_literals | surviving_literals),
        "surviving_literal_pairs_with_another_screened_window": len(implied_literals & surviving_literals),
        "screened_pair_keys_sha256": sha256(json.dumps(survivors, separators=(",", ":")).encode()).hexdigest(),
        "named_examples": named,
        "hint_span_by_selected_literal_count_0_1_2": spans,
        "hint_binding_pairs": spans["2"][1] + spans["3"][2],
    }
    return report, survivors


if __name__ == "__main__":
    for filename, digest in EXPORTS:
        report, _ = screen(filename, digest)
        print(json.dumps(report), flush=True)
