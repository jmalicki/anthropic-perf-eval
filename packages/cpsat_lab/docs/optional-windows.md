# Optional work between two clocks

An optimized schedule can choose when two instructions issue and which resource each uses. Fixing either issue date for a diagnostic can hide the inference of interest. This diagnostic searches for resource conflicts between two variable dates. Supply the original cumulative constraint index. Variable and constraint names are optional.

```python
from cpsat_lab import find_optional_windows

for w in find_optional_windows(model, cumulative=resource_index):
    for literal, lanes in w.groups:
        print(w.before, w.after, literal, len(lanes))
    for pair in w.pairs():
        print(pair.literals, "together require a span of at least three")
```

## What a result proves

Let the two endpoints be U and V. For each reported literal, each distinct interval listed under it uses one unit of the cumulative resource for one integer tick when the literal is true. The release path in the original model implies that the issue time is at least U+1. The deadline path implies that it is at most V−1. Each path uses unconditional constraints and constraints enforced by that same signed literal. The two endpoints may move jointly across their entire domains.

If V−U ≤ 2, at most one issue tick lies between the endpoints. The sum of the selected groups' interval counts must then fit in the resource capacity. If two groups exceed capacity together, selecting both proves V−U ≥ 3. The row indices in each `LanePath` identify the source interval and the ordered release and deadline paths. The original model bytes supply the SHA-256 stored in every window. The screen checks that identity before interpreting the indices. This is an application of cumulative scheduling's window-energy test. [Baptiste, Le Pape and Nuijten (1999)](https://doi.org/10.1023/A:1018995000688)

## What the scan covers

The cumulative must have a positive constant capacity and be unconditional. The scanner selects intervals with unit size, constant demand one, a single presence literal and a start expression equal to a single variable. The end expression must be exactly that variable plus one. Each group contains all supported members of the cumulative with that signed literal. Larger groups that already exceed capacity alone are skipped. The collected paths each start with one strictly positive lag followed by zero or more zero-lag differences. Missing paths or unsupported members can hide valid deductions. A literal and its complement are mutually exclusive and never form a pair. Group membership counts each source interval at most once. [OR-Tools cumulative and interval definitions](https://github.com/google/or-tools/blob/v9.15/ortools/sat/cp_model.proto)

## Checking what precedence already proves

A common release far upstream can produce many windows in which the endpoints already have to be three ticks apart. Use a feasible schedule or any integer potential satisfying the unguarded difference rows to screen those windows.

```python
from cpsat_lab import find_optional_windows, screen_optional_windows

windows = find_optional_windows(model, cumulative=resource_index)
screen = screen_optional_windows(model, windows=windows, potential=clock_values)
print(len(screen.path_only), len(screen.domain_only), len(screen.path_and_domain))
for window in screen.survives:
    print(window.before, window.after)
```

The potential supplies a coordinate per original variable. For an edge V ≥ U + d, its slack is potential[V] − potential[U] − d. The screen checks nonnegativity, then finds the shortest total slack between the endpoints. Subtracting that slack from the endpoint potential difference yields the strongest path lag in the supported graph, including paths with negative individual lags. An independent check subtracts the upper domain bound of U from the lower domain bound of V. A window that survives both tests may still follow from other source constraints.

If a two-group window survives the three-tick test, rerun the screen with `minimum_lag=1`. For windows with a proved one-tick baseline, the integer row V − U ≥ 1 + a + b is valid, where a and b denote the two literal truth values. With neither selected it follows from the baseline. With one selected, at least one issue needs a tick strictly between U and V. With both selected, excess demand requires two such ticks. This representation uses the existing variables and can enter CP-SAT's linear relaxation.

## Measuring a formulation change

Start with a window whose short span is relevant to the objective. Compare original and strengthened models under the joint selection and the maximum two-tick span. Include a positive control that allows a three-tick span and keeps both choices available. Then compare the untouched optimization objective at equal deterministic budgets and with equivalent incumbent hints. The number of discovered implications measures how often the pattern occurs. Individual implications can follow from existing paths or belong to branches the optimizer never needs. [Paired proof effort](proof.md)
