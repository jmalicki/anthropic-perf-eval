# Design and report contract

The unit of measurement is a **paired feasibility probe**. It names a baseline, a candidate, a common set of variable families, partial assignments, and a solver stopping stage. Users bring the semantic correspondence and any proof that their formulations admit the same projected assignments. Auxiliary variables may differ in name, number, and representation.

## Public surface

| Entry point | Contract |
| --- | --- |
| `compare_models(baseline, candidate, *, project, fix=None, upper=None, stage="presolve", deterministic_budget=8, retain_domains=False)` | Returns a `Comparison` carrying a JSON-compatible report. Accepts independent input types for each arm. |
| `find_optional_windows(source, *, cumulative)` | Returns clock-relative capacity windows with signed groups, source row paths and the input digest. |
| `screen_optional_windows(source, *, windows, potential, minimum_lag=3)` | Classifies endpoint pairs by the consequences of source difference paths and variable domains. |
| `compare_domains(before, after)` | Compares two nonempty mappings with identical variable names and inclusive integer interval endpoints. Use this when another tool supplies the domains. |
| `Comparison.domains`, `Comparison.write_details(path)` | Opt-in details include every selected variable's original and reported intervals. The writer creates a fresh JSON file and compresses a path ending in `.gz`. |
| `cpsat-lab` or `python -m cpsat_lab` | Reads two binary `CpModelProto` files, prints the summary as JSON and optionally writes details. |

### Preparing each arm

1. Snapshot the input. Paths and bytes preserve the input wire bytes. In-memory objects are serialized using the version's protobuf representation. SHA-256 identifies the bytes entering the measurement. Alternative serializations of an equivalent model may have different hashes.
2. Select variable names by full-match regular expression. Each family must match at least one variable in each arm and select exactly the same names. Required names must be unambiguous. Matching is independent of protobuf order. Overlapping patterns are allowed and their counts overlap. When a generator renames decisions, use the [semantic alignment adapter](alignment.md) to supply their correspondence.
3. Remove an ordinary integer objective and its search hint on a private copy. Add named equalities and inclusive upper bounds as linear constraints. Reject a restricted objective domain or floating-point objective because the conversion would require an explicit choice by the caller. Supply an explicit feasibility model in those cases. Validate the transformed model before running it.
4. Use one worker and seed zero. Keep all feasible solutions in presolve, request tightened domains, disable symmetry detection and automatic probing, and set the deterministic budget per arm. Request the designated early stop. These settings are part of the experiment and the report. The public API controls the stage and budget. A production solver configuration can yield different deductions. [Parameter definitions for OR-Tools 9.15](https://github.com/google/or-tools/blob/v9.15/ortools/sat/sat_parameters.proto)
5. Align returned variables with the input, check domain containment, and compare inclusive intervals, including holes. Full details can grow with the exported models. The default summary retains at most five changed examples per family, ordered by size of symmetric difference and then by name.

### Reading schema version 1

| Field | Interpretation |
| --- | --- |
| `stage`, `projections`, `fixes`, `upper`, `deterministic_budget_per_arm` | Shared conditions, with separate equality and inclusive-upper-bound maps. |
| `baseline`, `candidate` | Input digest, OR-Tools version, explicit parameters, status, consumed deterministic time, branch count, integer propagations, and LP iterations. `budget_reached` compares reported consumption with the requested cap. |
| `within_arm[family]` | Difference between the original export and the domains reported under the probe. This includes pruning due to the explicit probe itself. |
| `between_arms[family]` | Difference between baseline and candidate *reported* domains under the same probe. Present when both arms returned aligned domains. |
| `relations`, `removed_values`, `added_values` | Counts of set relations per variable and exact counts of marginal values lost and gained. `mixed` means both sets have unique values. Zero-count relations may be omitted. |
| `baseline_values`, `candidate_values`, `newly_fixed`, `released` | Sum of domain cardinalities on each side and counts of transitions into or out of a singleton. Summed cardinalities count variable/value pairs. Feasible assignments depend on joint compatibility. |

An intentional early stop commonly returns `UNKNOWN` and may still supply domains. `INFEASIBLE` is decisive for the model under its probe. A missing domain response or an infeasible arm leaves the corresponding comparison absent. Consumers must inspect each arm's status before interpreting absent data. For a wall-clock interruption, record the run as incomplete with the consumed deterministic time if available. The consumption counter and status alone cannot establish that the requested stopping stage completed. Compare observations at several deterministic budgets when conclusions depend on an early stop.

## Extraction boundary and future work

The Python package owns the interval algebra, the adapter to the public OR-Tools API, and the JSON and CLI contracts. Its imports are relative or external dependencies declared in its own build configuration. Domain examples, protocol documentation, and tests travel with the source distribution. Domain-specific naming, instance selection, certificate verification, benchmark orchestration, and interpretation of family counts belong to each consuming project.

The [suite](suites.md) and [alignment](alignment.md) tools call the same paired profiler. A suite snapshots each input once so every probe in the suite measures the same bytes. The [value probe](witness.md) shares the profiler's feasibility transformation and searches for a completion under the named equalities and bounds. The [proof effort comparison](proof.md) solves each original optimization or decision problem. Preserve its incumbent and bound independently when reporting a gap. Per-constraint explanations require a separate source of evidence.

For an independent release, select a distribution name and license, run the package suite against each supported OR-Tools version, and validate installation from the built artifacts. Additive fields can retain the report schema version. Changes to existing field meanings or interval encoding require a new version.
