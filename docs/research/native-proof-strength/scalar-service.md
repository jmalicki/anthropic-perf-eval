# Scalar capacity narrows the 701-lane shift count

At makespan at most 882, let `S` be the original number of shifted vector operations, `P` the compulsory arithmetic lanes in ticks 0–13, and `V` the compulsory VALU issues in those ticks. The original ALU cumulatives contain exactly 3,239 mandatory core scalar issues and eight core scalar issues for every shift. The native shift-count equality gives total compulsory ALU work `3239 + 8S`.

The source-bound H=882 closure checks that **every compulsory arithmetic issue** is in ticks 0–880. Thus the three-tick drain has no compulsory arithmetic at tick 881 and contains at most 24 scalar issues. The middle has 865 ticks, each with 12 ALU slots. Since the scalar prefix has `P - 8V` issues, every original schedule at makespan ≤882 satisfies

```text
3239 + 8S <= (P - 8V) + 865*12 + 24
8(S + V) <= P + 7165.
```

This is a necessary condition; it leaves every original mode choice free. It is guarded by the existing `makespan <= 882` Boolean and introduces no variables. It adds a single row after the exact vector-service model from [#545](https://github.com/jmalicki/anthropic-perf-eval/pull/545); it does not modify that model or its artifact. The 883 hint has `S=904`, 10,471 core scalar issues, prefix `P=638` and `V=69`; its original objective and hint are unchanged.

At `P <= 701` and `V = 72`, the existing vector-service inequality gives `S >= 907` even with maximum drain credit and no optional vector charge; the scalar row gives `S <= 911`. Thus **907–911** is a necessary interval, not a claim that any value in it is feasible. If the drain actually contains all eight possible VALU issues, the separately proved 64-lane drain ceiling leaves zero scalar drain slots, tightening the same conditional upper bound to 908. [Vector service](vector-service.md) · [Source drain argument](README.md)

The separate all-mode four-tick startup proof finds `V[0,4) <= 14`; ten more ticks have at most six VALU issues each, so `V <= 74` across fourteen ticks. Combined with `S + V >= 979`, this requires `S >= 905` at H≤882, at least one more net shift than the 904-shift incumbent, independent of startup reorderings. Its proof and emitted model are separate from this postpass. [Four-tick proof and independent clipped check](https://github.com/jmalicki/anthropic-perf-eval/pull/551)

## Source and root checks

The [postpass](scalar_service.py) checks the original SHA-256, original cumulative structure, the 3,239 mandatory ALUs and 3,816 eight-lane positive-guard groups, their exact equality with `total_shifted_ops`, the capped pre-final issue domains and ALU capacity. It independently matches both inherited prefix counter equations to original core issue events. It binds the supplied vector model to #545's exact digest and checks its existing H=882 guard. The resulting source-hint identities reproduce `3239 + 8*904 = 10471` total core ALU issues and `638 = 86 + 8*69` prefix lanes. A symbolic arithmetic test proves the new row follows from the stated scalar workload and capacities; a source mutation test rejects a changed ALU capacity.

CP-SAT Lab root probes at `M <= 882`, `P <= 701` and `V = 72` used OR-Tools 9.15.6755, one worker, seed zero and a two-unit deterministic budget. The probes clear objectives and hints while preserving feasible assignments. Both returned `UNKNOWN` after root propagation, with no branches and without reaching the budget. The #545 baseline reported `S` in `[907,918]`; adding the scalar row reported `[907,911]`. These are reported marginal domains, not complete feasible sets or a proof of an 882 schedule. [Construction and root receipt](scalar-prefix-service-receipt.json)

| Root model | Reported shift domain | Consumed deterministic units |
| --- | --- | ---: |
| #545 vector service | 907–918 | 0.576424 |
| Plus scalar row | 907–911 | 0.576424 |

## Reproduction

From the repository root with OR-Tools 9.15.6755, first reproduce the existing width-14 service protobuf using the command in [the weighted startup study](README.md). Then pass it to this separate postpass; `--input-service` reconstructs the byte-identical #545 model in memory, leaving its artifact untouched. Both the original proto and inherited service model are digest checked.

```sh
study=docs/research/native-proof-strength
scratch=$(mktemp -d)
# Set service to the existing width-14 service.pb from the linked study.
python -m scripts.build_slot run --slot S --who native-scalar-root \
  --purpose 'root project scalar and vector shift bounds' --minutes 4 -- \
  env PYTHONPATH=packages/cpsat_lab:. python "$study/scalar_service.py" \
  "$study/native-control.pb.gz" "$service" --input-service --diagnose --budget 2 \
  --write-model "$scratch/scalar.pb"
python -m pytest tests/test_native_scalar_prefix.py -q
```

The root measurement above consumed 0.576424 deterministic units per arm; no wall-clock timing is used for the comparison. The independent checks do not establish full feasibility at 882.
