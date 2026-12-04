# Finding combinations of linear constraints that expose a bound

On the three-round compiler export, the root solver leaves makespan 52 possible after receiving five source-proved inequalities. Adding their sum raises the root bound to 54, the verified optimum. This study asks whether we can find that sum without specifying which rows cancel or what weights to use. [Native proof and root comparison](../cpsat-lab-three-round-core/README.md)

| Candidate rows on the three-round export | Finite input sides | Row pairs examined | Strongest makespan lower bound found |
| --- | ---: | ---: | ---: |
| Original completion, precedence, select and makespan families | 1,447 | 1,230 | 52 |
| Same families with the five implied inequalities | 1,452 | 2,000 (limit) | 53 |
| Same, larger discovery budget | 1,452 | 10,000 (limit) | 54 |
| Only the five implied inequalities | 5 | 4 | 54 |

The successful searches recover the exact sum `5 M >= 266` and round up. All five weights are one. The strongest bound encountered in a search can depend on elimination order and budget. These pair counts measure exact arithmetic operations in the discovery script. The earlier root and optimization measurements used CP-SAT deterministic time. [Original](reduced-family-original.json) · [2,000-pair search](reduced-family-five.json) · [10,000-pair search](reduced-family-10000.json) · [Five-row search](reduced-flow.json)

On the full native 883-incumbent model, selecting the service row under its original makespan-at-most-882 guard gives a lower bound of 691 compulsory arithmetic lanes in the first 14 ticks. Selecting the width-three upper bound and the original middle-work inequality eliminates the startup variable and proves the endpoint store credit must be at least 21. That credit is the upper allowance earned by the store placements. Neither result decides feasibility at 882. [Startup certificate](native-startup.json) · [End-of-schedule certificate](native-drain.json) · [Full source derivation](https://github.com/jmalicki/anthropic-perf-eval/pull/540)

## How the search works

The [script](discover.py) reads a CP-SAT proto and selects a small family of linear constraints by name. For each finite row side, it takes the appropriate endpoint of the row's domain and orients the inequality as a lower bound. A row with enforcement literals is eligible only if those literals are explicitly supplied. The report retains the precise guards used by its certificate. Original variable domains supply unconditional extrema, including when their interior contains holes.

For a nuisance variable with both coefficient signs, the search pairs rows of opposite signs and multiplies by positive integer weights to cancel it. The next variable minimizes the number of such pairs. Each intermediate inequality carries a record of its weights on the original row sides. When the target's coefficient is positive, maximizing the other terms over their variable bounds gives an integer lower bound on the target. The script reconstructs the winning inequality from the input proto before reporting the bound. The algorithm uses Fourier–Motzkin elimination on the selected row sides. The pair limit bounds the computation and leaves every original schedule available. [Michel Goemans, Linear Programming and Polyhedral Combinatorics, §2](https://math.mit.edu/~goemans/18433S11/polyhedral.pdf)

The library's `add_linear_aggregation` accepts the discovered sides and can append their checked, GCD-rounded sum to a private copy of the model. If the receipt has residual variables, the scalar bound above also uses their declared domain endpoints. Compare the augmented model using the same semantic projections and deterministic search budget as the baseline. [CP-SAT Lab aggregation API](https://github.com/jmalicki/anthropic-perf-eval/pull/542)

## Reproduce

From the repository root, create the five-row input in a fresh scratch directory.

```sh
scratch=$(mktemp -d)
PYTHONPATH=docs/research/cpsat-lab-three-round-core python - "$scratch/five.pb" <<'PY'
import gzip, sys
from pathlib import Path
from certificate import STUDY
from relative_flow import augment
raw = gzip.decompress((STUDY / "native-model.pb.gz").read_bytes())
Path(sys.argv[1]).write_bytes(augment(raw).SerializeToString(deterministic=True))
PY
study=docs/research/linear-bound-discovery
python "$study/discover.py" "$scratch/five.pb" --target makespan \
   --rows 'select_.*|makespan_.*|prec_.*|completion_.*' --max-pairs 10000
python -m pytest -q tests/test_linear_bound_discovery.py
```

For the native receipts, export the width-14 model using the full source study's `prefix_service.py --write-model` option. Supply the guard `--guard makespan_le_882` and the target and row pattern recorded in the receipt.
