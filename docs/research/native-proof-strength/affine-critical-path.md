# A native ALU mode chain with an internal FLOW capacity bound

At makespan 882, if the original VALU clock `c11002` issues at 861, none of the three pairs below can select both scalar implementations. At that date at least 902 shifts must occur outside the six named mode bits, plus one additional shift for each optional vector. These restrictions follow from original ALU and FLOW capacities, raw dependence paths, and the certified vector-service inequality. [Source lane certificate](affine-critical-path-certificate.json) · [Checked arithmetic and path receipt](affine-critical-path-receipt.json)

| Window start | Window end | Two original scalar-mode bits |
| --- | --- | --- |
| c11002 | completion_c11098 | shift_11096, shift_11097 |
| c11674 | completion_c11770 | shift_11768, shift_11769 |
| c11898 | completion_c11994 | shift_11930, shift_11993 |

Each window has a raw lag of two. If both of its eight-lane ALU bundles are selected, its sixteen unit issues need two distinct ticks and the window lag is at least three. The remaining raw connectors after the second window have lags three and two, respectively.

The first connector has raw lag nine. The original clocks c11633 and c11638 both issue mandatory unit FLOW operations. Each is at least seven ticks after completion_c11098 and at least two ticks before c11674. FLOW capacity one makes their issue ticks distinct, raising the first connector to ten. The FLOW capacity increment adds to the three mode increments on the same path.

Let `D` count pairs in which both scalar modes are selected, and let `S_out` be `total_shifted_ops` minus the six named bits. Let `K` count the optional vectors in the [global service certificate](global-service.md). Summing the chain gives `makespan − c11002 ≥ 21 + D`. The original vector-service inequality gives `6 makespan + total_shifted_ops − K ≥ 6197`. Each pair contributes at most one shift plus its double-selection bit. Combining the inequalities eliminates the six local modes and gives the all-horizon row

```text
7 makespan − c11002 + S_out − K ≥ 6215
```

| c11002 at makespan 882 | Maximum double selections | Minimum S_out − K |
| ---: | ---: | ---: |
| 858 | 3 | 899 |
| 859 | 2 | 900 |
| 860 | 1 | 901 |
| 861 | 0 | 902 |

With c11002 at 861, one double and `S_out − K = 903` meet the aggregate service inequality and the two separate timing checks. The raw chain with one double has lag 21, and the endpoint-only FLOW inequality also has lag 21. The combined connector and chain require lag 22, excluding that point in the projected constraints. The independent finite check enumerates all 64 local mode patterns. The result leaves unrestricted 882-cycle feasibility open.

## Reproduce

From the repository root in the project OR-Tools environment:

```sh
study=docs/research/native-proof-strength
PYTHONPATH=packages/cpsat_lab:. python "$study/affine_critical_path.py" \
  | diff - "$study/affine-critical-path-receipt.json"
```

The checker validates the original lane and dependency rows and reconstructs the pinned service baseline. Pass `--export` with an unused path to write the uncapped original objective with nine proved rows and zero added variables.
