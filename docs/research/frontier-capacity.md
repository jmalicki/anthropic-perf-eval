# How much arithmetic can start or finish in six cycles?

**The 895-cycle graded witness has at most one cycle to gain from rescheduling its existing word computations.** Even allowing every arithmetic lane to move independently between cycles and pooling the two arithmetic engines, a six-cycle boundary calculation proves a floor of 894. The calculation fixes the nonarithmetic instructions and the value computations, and frees all issue times and scratch locations. For the public 880, the same relaxation gives 876. Neither number bounds a different choice of computations.

## Results

One arithmetic equivalent (eq) is eight scalar lane operations. The tables use 7.5 eq per cycle. The 897 witness has standalone pauses at bundles 0 and 896. Deleting them gives exactly the saved graded 895 stream. A contract retaining both *exclusive* bundles adds two cycles to the 894 floor. Merely requiring two yield events does not imply two exclusive bundles.

| Graded capture | Total eq | First 6 idle eq, proved / observed | Last 6 idle eq, proved / observed | Whole-program idle eq, observed | Proved floor |
|---|---:|---:|---:|---:|---:|
| Ours, 895 | 6,658.75 | 24.375 / 32.375 | 18 / 20.25 | 53.75 | 894 |
| Public, 880 | 6,541.25 | 7.875 / 10.875 | 14.5 / 20 | 58.75 | 876 |

Here “proved idle” means that even an overestimate of how much of the specified work could issue in the window leaves this much unused capacity. In the 895 witness, **52.625 of the observed 53.75 eq idle** occurs in these twelve cycles. The general cut certifies 42.375 eq without importing this measured packing loss.

| Horizon | Ours, signed deficit in eq | Public, signed deficit in eq |
|---:|---:|---:|
| 880 | 101.125 | −36.375 |
| 879 | 108.625 | −28.875 |
| 860 | 251.125 | 113.625 |

A positive deficit is the excess in the inequality below. A negative entry leaves room in this relaxation only. For 860 the public total-work deficit is 91.25 eq. The prior two-sided path-height interval gives 105.25 eq on its stated graph. The new 113.625 figure includes 22.375 eq of certified fill and drain loss on scratch RAW alone, even after splitting vector instructions into lanes. Keeping all arithmetic instructions atomic gives 113.875 eq. These comparisons do not charge both kinds of loss.

## Which dependencies matter?

Dropping one engine limit at a time changes the lane-relaxed certificate as follows. Each entry is a remaining lower bound in eq. Differences need not add, and freeing physical slots on a particular run need not save the difference.

| Quota removed | Ours head / tail | Public head / tail |
|---|---:|---:|
| None | 24.375 / 18 | 7.875 / 14.5 |
| LOAD | 7.5 / 18 | 6.5 / 14.5 |
| FLOW | 17.5 / 18 | 6.5 / 14.5 |
| STORE | 24.375 / 7.5 | 7.875 / 7.5 |

* **Entry.** Our first active bundle can issue only constants or address immediates. Its scratch-value roots are 49 constant loads and 14 flow immediates. In the capture, the first bundle computes addresses 4 and 6, the next reads those header fields, and dependent copies precede the first tree and value vector loads. The public first bundle can issue a vector header read from initial scratch zero *and* a vector equality on zeros. Its scratch-only graph contains eleven further zero-address vector-load roots, several of which read rewritten memory later. The analysis drops memory edges for safety and does not treat all twelve as original header reads. An IR alternative that coalesces known in-bounds header fields into one vector read, or changes how an initial constant is derived, can change this head bound. The widening needs checking on both supported layouts, including every discarded lane. The ablation supplies a cost signal, not a cycle prediction.
* **Exit.** With scratch RAW only, all arithmetic results in both streams have downstream consumers. The terminal instructions are stores (plus the two disconnected pauses in the 897 file). The last cycle can thus contain no useful arithmetic from the specified work. The two-store issue limit and the chains feeding stores account for a further 10.5 eq in our six-cycle certificate and 7 eq in the public one, relative to the same relaxation with unrestricted stores. The last six actual bundles have 9 versus 7 vector output stores. Output representation, lane packing, final computation/consumer fusion, and memory-based permutation can change this graph. Moving the same stores to different observed cycles is already covered.
* **Middle.** At 879 our original DAG exceeds the bound by 108.625 eq. An alternative changing only interior work and preserving the boundary maxima must eliminate at least that much work. If it also changes entry or exit, the sum of work eliminated and added boundary capacity for the surviving/new work is what pays this deficit. At 879 the public kernel still fits the necessary condition with 28.875 eq spare. This analysis leaves its attainability open.

## Stage 1 row and certificate

For a target horizon satisfying `T >= h + q`, let `W` be required work on one resource (possibly pooled). Let `Uhead(h)` and `Utail(q)` upper-bound how much of **that same work** can issue in each disjoint boundary. A necessary condition is

```
W - Uhead(h) - Utail(q) <= capacity * (T - h - q)
```

In each boundary, `y[i,t]` in [0,1] means the fraction of instruction or lane i issued by t. Enforce monotonicity, `y[child,t] <= y[parent,t-1]`, and per-tick resource capacities on increments. Reverse the value edges for the tail. Omit nodes which cannot reach the boundary by path length or cannot contribute to the objective or its prerequisites. Maximizing chosen work is an upper bound because every actual issue pattern supplies a feasible binary point. For rows `Ax <= b` and objective `c`, any nonnegative multiplier `z` gives `c*x <= b*z + sum_i max(0, c_i - (Aᵀz)_i)`. The script scales and rounds LP duals, then evaluates this expression in integers and floors it in integral lane units. A floating-point objective is never used as a proof.

For an already-chosen alternative graph the row can propagate a lower bound directly. At a partial choice node, one safe approach is to charge only a mandatory subgraph which embeds into every completion with the proven resources and no shorter latencies. Extra independently added work cannot invalidate its floor. For a stronger choice-dependent row, couple alternative-presence literals to window-issue fractions and include every legal way of realizing the charged work, including shared setup and all admitted zero-latency/alias forms. Then either compute boundary upper bounds over the whole allowed family, or condition each row on its graph alternatives. An operation that is absent from some completion cannot be charged in unconditional `W`. Dropping optional entrants from a window while charging different or optional work in `W` can underestimate its maximum. A scalar idle constant carried unchanged across a rewrite is unsafe. The static rows do not require observed sites, a particular window length, or a fixed cutoff in the planner.

**Independent check.** A ten-node DAG in the test enumerates every legal prefix and suffix of one to three cycles. In two cycles its two load slots can enable exactly one vector result and one scalar result (9 lane units). The LP can fractionally enable more, demonstrating why its upper bound cannot serve as a schedule or prove sufficiency. Both directions respect the exact optima in all six cases.

## Reproduction

The public capture SHA-256 is `46d72f8887ff51d9f84202cce88468cfdf690006aa5e690bb8b7ee5be2df2fa7`. Its builder is Sakauma commit `cb2e0554`. The 897 capture is stored in this repository. Our comparisons used graded digest `44c955eca6bc894580834b9df1a7bedc2d1615772e908f86e0a3bb052f6ffb23`. [Public capture provenance](../REFERENCE_880_KERNEL.md) · [897 capture and proof](897-witness/README.md)

With `PUBLIC_KERNEL` pointing to the public JSON capture, run from the checkout in the project environment:

```sh
work=$(mktemp -d)
gzip -dc docs/research/897-witness/kernel.json.gz > "$work/ours.json"
python -m scripts.kernel_lift "ours=$work/ours.json" "public=$PUBLIC_KERNEL" --save-graph-dir "$work" --table
for graph in "$work"/*.graph.json; do
  python -m scripts.research.frontier_capacity "$graph" --width 6 --pooled --lanes
  for engine in load flow store; do
    python -m scripts.research.frontier_capacity "$graph" --width 6 --pooled --lanes --relax "$engine"
  done
done
python -m pytest -q tests/test_frontier_capacity.py
```

The script prints arithmetic in integer eighths of an eq. Dropping `--lanes` retains whole vector atoms, and dropping both `--pooled` and `--lanes` also fixes arithmetic engine binding. No reduction in kernel cycles was built or measured here.
