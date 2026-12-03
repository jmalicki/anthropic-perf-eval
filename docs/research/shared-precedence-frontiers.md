# Sharing precedence constraints in the native CP-SAT model

A group of native stores can have precisely the same downstream memory readers. For example, on the 16-round reserve graph, 47 source clocks each have the same 130 unconditional lower-bound edges. These include 6,016 memory read-after-write edges and the makespan and maximum-cycle inequalities. A single clock for the latest source can carry the dependence to all of these readers.

The experimental pass groups source variables by their exact set of (target, minimum lag) pairs. It recognizes two-variable, one-sided, unconditional difference constraints in either orientation. All other constraints retain their force. For a group of sources `S`, it replaces each edge `t >= s + lag[t]` by one of the following formulations.

* Each source constrains `ready >= s`, and each target constrains `t >= ready + lag[t]`.
* A maximum equality defines `ready = max(S)`, followed by the same target constraints.

Every original assignment extends by setting `ready` to the latest source. In the opposite direction, every new assignment satisfies every original edge by transitivity, even when the first formulation assigns a later ready time. The helper's domain contains the maximum of every assignment to the source domains, including domains with holes. Source and target clocks, mode choices and the objective retain their original meanings. A complete source hint supplies the extension. The compactor preserves the indices used by cumulative and no-overlap constraints.

## Size and feasibility

The comparison uses the six native exports in the [paired warm-start study](https://github.com/jmalicki/anthropic-perf-eval/pull/475). The default threshold selects a group if replacing its rectangular set of edges saves at least 128 linear rows in the first formulation. Both formulations choose the same groups. The full original-model assignment checker accepted every native starting schedule extended to each formulation, including its memory, physical capacity and scratch constraints.

| Native graph | Starting schedules in cycles | Extra clocks | Original constraints | Constraints after linear factoring | Constraints after maximum factoring |
| --- | --- | ---: | ---: | ---: | ---: |
| R9 linear | 530, 779 | 5 | 200,371 | 192,316 | 192,256 |
| R9 two-hop | 504, 617 | 4 | 223,290 | 199,871 | 199,808 |
| R16 reserve | 883, 901 | 5 | 345,125 | 336,366 | 336,306 |

At R16 the five groups have source/target counts of 47/130, 11/130, 3/258 and two groups of 2/514. Only constraints already present in the source count toward these sets.

## Reproduction

The CLI accepts an original protobuf or its gzip representation. It validates the rewritten model before creating a fresh output file. For example, an extra clock can exceed CP-SAT's int64 limit on the sum of variable domains. To get the linear form, omit `--exact`.

```sh
uv run python -m scripts.research.shared_precedence_frontiers \
  r16-reserve-synchronous-cpsat.pb.gz --exact --out r16-ready-max.pb.gz
```
