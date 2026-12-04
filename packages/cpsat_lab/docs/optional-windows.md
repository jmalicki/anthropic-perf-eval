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

If V−U ≤ 2, at most one issue tick lies between the endpoints. The sum of the selected groups' interval counts must then fit in the resource capacity. If two groups exceed capacity together, selecting both proves V−U ≥ 3. The row indices in each `LanePath` identify the source interval and the ordered release and deadline paths. All indices refer to the exact model supplied by the caller. This is an application of cumulative scheduling's window-energy test. [Baptiste, Le Pape and Nuijten (1999)](https://doi.org/10.1023/A:1018995000688)

## What the scan covers

The cumulative must have a positive constant capacity and be unconditional. The scanner selects intervals with unit size, constant demand one, a single presence literal and a start expression equal to a single variable. Each group contains all supported members of the cumulative with that signed literal. Larger groups that already exceed capacity alone are skipped. The collected paths each start with one strictly positive lag followed by zero or more zero-lag differences. Missing paths or unsupported members can hide valid deductions. A literal and its complement are mutually exclusive and never form a pair. Group membership counts each source interval at most once. [OR-Tools cumulative and interval definitions](https://github.com/google/or-tools/blob/v9.15/ortools/sat/cp_model.proto)

## Measuring a formulation change

Start with a window whose short span is relevant to the objective. Compare original and strengthened models under the joint selection and the maximum two-tick span. Include a positive control that allows a three-tick span and keeps both choices available. Then compare the untouched optimization objective at equal deterministic budgets and with equivalent incumbent hints. The number of discovered implications measures how often the pattern occurs. Individual implications can follow from existing paths or belong to branches the optimizer never needs. [Paired proof effort](proof.md)
