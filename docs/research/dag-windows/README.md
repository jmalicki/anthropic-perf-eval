# Verifiable resource bounds for finite scheduling DAGs

Supply a machine profile, a mandatory dependency graph and an optional schedule. The tool returns an exact-checkable lower bound on issue cycles and validates the supplied schedule as an upper bound **for that graph**. It also reports the excess work for a queried horizon in the chosen resource's units. A separate verifier runs with the Python 3.10+ standard library; generating certificates uses the project's OR-Tools dependency.

## Try the reduction kernel

Four DMA reads feed two partial sums, a final sum and an output write. The machine issues two reads, two floating-point operations and one write per cycle. To check the included certificate on a system without OR-Tools, run from the project root:

```sh
example=docs/research/dag-windows
python -S -m solver.dag_windows verify "$example/reduction.json" "$example/reduction-certificate.json"
python -S -m solver.dag_windows verify "$example/reduction.json" "$example/reduction-certificate.json" --at 5
```

The first query rejects four cycles. Total floating-point work alone gives a floor of two cycles and the longest dependence chain gives four. At most one sum can issue in the first two cycles and at most one in the last two. With four cycles there is no middle tick for the third sum. The certified floor, the validated schedule length, and an independent exhaustive enumeration in the tests all equal **five cycles**. The second query uses the same certificate and reports `FEASIBLE` at five.

To generate a certificate in the project environment:

```sh
proof=$(mktemp)
python -m solver.dag_windows prove "$example/reduction.json" --resource fp --head 2 --tail 2 \
  --horizon 4 --witness "$example/reduction-witness.json" --out "$proof"
```

## Supply another kernel

The [eight-node example](reduction.json) gives the complete input format. Each top-level field is required. Resource and node names are arbitrary nonempty strings.

| Field | Meaning |
|---|---|
| `schema` | `mandatory-unit-dag/1` |
| `scope` | Caller description of the issue model and the family in which each charged node and edge is mandatory |
| `capacities` | Positive integer units of each renewable resource available in every tick |
| `nodes` | Node id to a map of nonnegative integer demands. All listed resources are consumed simultaneously for one issue tick. An empty demand is a timing event. |
| `edges` | Triples `[producer,consumer,lag]` imposing `start(consumer) >= start(producer) + lag`. A nonnegative integer lag may allow same-tick forwarding. The graph must be acyclic. |

A witness is a JSON object containing one nonnegative integer start tick per node. The verifier checks all lags and capacities. The makespan is one plus the last issue tick, or zero for an empty graph. Represent any required completion latency with an explicit terminal event. A source graph may be an optimistic relaxation of a physical machine. In that case an abstract witness proves an upper bound only in the relaxation. To claim a feasible schedule on the physical machine, validate or replay the realization there too.

In Python, `Graph(data)` from `solver.dag_windows.model` checks the input. `prove(graph, resource, horizon, head, tail, witness=None)` from `solver.dag_windows.prove` returns a JSON-compatible certificate. `verify(graph, cert, horizon=None)` from `solver.dag_windows.verify` recomputes the result with integers and optionally answers another horizon. Inputs which add unknown graph fields such as alternatives, or mix a certificate and a different graph digest, are rejected.

## What the result establishes

For charged work W, per-tick capacity C and disjoint windows of lengths h and q, the necessary row is `W - Uhead - Utail <= C*(T-h-q)`. The reported `excess_work_at_horizon` is the left side minus the right side. Positive values refute the queried horizon. At a horizon below h+q the tool reports `windows_disjoint=false`, suppresses the combined row, and checks only total charged work and the optional witness. `UNKNOWN` means the lower bound allows the horizon and there is no validated schedule within it. A feasible graph with missing precedence edges can strengthen only those claims its caller can justify for the original problem.

The prover uses the fractional prefix/suffix program from the [kernel frontier study](../frontier-capacity.md). A price is a nonnegative integer numerator over the certificate's common integer scale. Each nonzero price names its capacity, cumulative monotonicity, or precedence row. The verifier reconstructs contributions directly from capacities, lags and names, including every residual box-variable coefficient. It checks the graph digest, claimed numbers and witness independently of the LP solver. A loose or zero price vector yields a valid, possibly weak bound. Window sizes and query horizons come entirely from the caller.

**Scope boundary.** A branch with alternative representations needs either a common mandatory core or a sound relaxation over all its alternatives. Marking one selected representation's work as mandatory across the branch can falsely prune a legal schedule. The graph format describes the fixed core and its resource obligations. It has no implicit loop shape, vector width, pause rule or compiler-specific opcodes.

## Existing tree-hash kernel as a client

The existing kernel adapter still accepts lifted graphs. It can export standard DAG and witness files. For the graded 895 capture used in the [frontier study](../frontier-capacity.md), the following checks the 860 target and reuses the same dual to evaluate 840:

```sh
work=$(mktemp -d)
python -m scripts.kernel_lift "graded=$GRADED_KERNEL" --table --save-graph-dir "$work"
python -m scripts.research.frontier_capacity "$work/graded.graph.json" --pooled --lanes \
  --export-dag "$work/dag.json" --export-witness "$work/starts.json"
python -m solver.dag_windows prove "$work/dag.json" --resource arith --head 6 --tail 6 \
  --horizon 860 --witness "$work/starts.json" --out "$work/proof.json"
python -S -m solver.dag_windows verify "$work/dag.json" "$work/proof.json" --at 840
```

With 53,270 arithmetic lane units and a capacity of 60 per cycle, the independent verifier gives entry/exit upper bounds of 165 and 216 lane units. The global floor is **894** and the validated capture issues in **895**. The 860 and 840 horizons exceed available capacity by 2,009 and 3,209 lane units (251.125 and 401.125 vector equivalents), respectively. These observations apply to the exported per-word computation with pooled arithmetic, mandatory nonarithmetic instructions and scratch RAW edges. The public 880 capture remains a separately inspected comparator. A different algorithm can change the mandatory work or its boundary capacities.
