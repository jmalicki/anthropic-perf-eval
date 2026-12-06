# Linking tight STORE credit to the start of the native 883 model

The [exact original export](native-control.pb.gz) has a verified 883-cycle
assignment and a certified 882-cycle lower bound. The [13-row certified
comparator](composite-decision.md) leaves 882 open. This experiment transfers
the checked [startup gate proof](../native-k5-startup/load-clocks.md) to
original clock variables in that full comparator.

At horizon 882, write `K` for the number of selected optional FMA and
shared-subtract vector issues. Write `s0` and `s1` for the counts of eligible
STORE owners at ticks 880 and 881. The [weighted prefix and drain
capacities](middle-vacancies.md) require `s0 + 3*s1 - K >= 3`. At equality,
the first three ticks must issue at least 71 counted arithmetic lanes.
Every middle tick must issue six counted vectors because total available
slack is only three arithmetic lanes. The startup audit combines those two
requirements with original guarded precedence paths into the following
clock constraints.

| Source clock | Date implied when terminal credit is tight |
| --- | ---: |
| c1 | 0 |
| c24 | 1 |
| c875 | 2 |
| c22 | At most 1 |
| c23 | At most 2 |
| c2 | At least 2 |
| c3 | At least 3 |

The proof recomputes the terminal credit staircase from the original
serialized proto and replays the finite enumeration of startup gates. The
model builder compares all six tight count triples between the two audits.
It adds the same exactly defined horizon, STORE date and tight-credit
indicators to both arms. Only the seven guarded clock constraints differ.
Every original row, variable domain, objective and hint is retained.
The complete original 883 assignment extends to and independently validates
both models. The model digest before the comparison query is
`884bf235827b2a951499aaacfdc25e91bd2de77d457032b3bfc2abd0286cd34c` in
the comparator and
`c099c369d019eb61316ba580d47e84d52b8ab26ebf4919411df602341eb6d977` with
the clock link.

## Reproduction

Use OR-Tools 9.15.6755 from the project environment. The first command
replays the mathematical construction and complete hint without solver
search. The second compares the original-objective optimizers and measures
the tight-credit query and an early LOAD escape query on the same native
constraints. The arms use one worker, seed 0 and the same deterministic
limit per query.

```sh
study=docs/research/native-proof-strength
export PYTHONPATH=packages/cpsat_lab:.
python "$study/terminal_launch_link.py" --check
python -m scripts.build_slot run --slot S --who exact883-launch-link --minutes 8 \
  --purpose 'Compare terminal credit and the native startup' -- \
  python "$study/terminal_launch_link.py" --query root --query escape --query unrestricted --budget 2
```
