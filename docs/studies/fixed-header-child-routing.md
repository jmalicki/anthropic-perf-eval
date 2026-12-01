# Child-first routing in specialized header arms

Both native arms retain the 32 grandchild banks and 64 packet address reuse choices of the matched fixed-header experiment. The compiler rebinds the 32 packet address choices after changing the shallow and deep record fields. Each packed control measures 895 cycles and 1,501 peak live scratch words on its own ABI. Each child-first control measures 896 cycles and 1,461 peak live words. Both controls use 782 FLOW slots. These measurements exclude dispatch between incompatible header arms.

The typed refiner found six individual half-select windows in each child-first arm. It fits the parent reads to actual bundles, reuses a scratch allocation for disjoint windows and maximizes the number of covered groups under a specified budget of extra bundles. Each combined tape has a complete symbolic memory-equivalence proof against its respective child-first arm and passes the graded output/frame check on four seeds of that ABI.

| Extra bundles permitted from child-first | Selected round/group pairs | Actual cycles on each ABI | Scalar ALU | FLOW |
| ---: | --- | ---: | ---: | ---: |
| 0 | none | 896 | 10,621 | 782 |
| 2 | 15/7 | 898 | 10,613 | 783 |
| 4 | 15/0, 15/7 | 900 | 10,605 | 784 |

The ordinary packed provider remains the best of these choices. The whole-body FLOW headroom survives the geometry change, but the six concrete windows still need two extra readout bundles apiece at fixed surrounding operations. The maximum-group statement applies only to this finite set of materialized nonoverlapping physical patches. The experiment leaves broader retiming and different scratch allocations open.

Build the Rust extension from this stack, which includes the research header option and the checked fixed-header bank proof. Run native construction and the Python CP-SAT refiner as separate processes.

```sh
python -m scripts.research.fixed_header_child_routing build "$OUT"
python -m scripts.research.fixed_header_child_routing refine "$OUT" --budgets 0 2 4
```
