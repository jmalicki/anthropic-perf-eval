# What `--validate` needs from scheduler_rs for a branching kernel

Today `scheduler_rs` emits straight-line kernels only: `types.rs` has `Jump` and `CondJump`,
but there is no indirect-jump emission. `--validate` runs `verification/kernel_dataflow.py`.
When the emitter learns dispatch (W10), `--validate` should run
`verification/cfg_dataflow.py` instead whenever the kernel contains a jump. This note lists
what the emitter must hand over for that run to be a proof, rather than an exploration that
merely terminates.

## 1. The kernel

The bundles as today, with every control transfer resolved to absolute PCs:
- `jump a`, `cond_jump c a` and `jump_indirect r`. The targets of `jump_indirect` are scratch
  values that the program itself computes.
- Empty bundles are padding. They are not executed when jumped over, and execution that
  lands in one slides to the next bundle. Relocation must keep that layout.

## 2. Declared case tables

For every `jump_indirect` site, give the list of case-entry PCs:

```json
"dispatch": [{"jump_pc": 412, "cases": [430, 432, 434, ...]}]
```

These become `verify(..., tables={412: [430, ...]})`.
- The checker enumerates the target values itself: it splits them over finite-valued leaves
  in Python, or enumerates them with Z3 until UNSAT.
- It refutes any feasible target outside the table, with the jump's cycle and an input
  that reaches it.
- The table therefore states the emitter's intent ("these are the cases"), so that a wrong
  key formula, a relocation slip or a missing case is reported as such and not only as a
  later wrong value.
- A case's PC is a key only for diagnostics. Optionally also give the key → PC map, so a
  finding can say "key 37".

## 3. Region entry and exit markers

For every dispatch region, give the entry PC (the bundle that holds the first jump) and the
exit PC or PCs: the rejoin, or the next stage's table for chained stages, as in the 861.

```json
"regions": [{"entry": 412, "exits": [2460], "groups": [23]}]
```

They serve three purposes:
- **Scheduling order.** Use `order="time"` when a region's stages rejoin at PCs that are not
  in stage order, which is the 861's interleaved layout. Use `order="pc"` for forward-only
  layouts.
- **Region-local proofs.** `CfgMachine.run(code, start=..., exits=...)` proves one region
  against its straight-line select form from the exact entry state. That is how
  `scripts/research/cfg_861_stage.py` proves the 861's stage 1. A failing whole-kernel
  proof can then be narrowed to the region.
- **Cost attribution.** The executed bundles and issues between entry and exit are reported
  per region.

## 4. The specification

- The SSA program in `--output-json` keeps the select form: dispatch is a lowering choice,
  as SelectChoice is today. `spec_from_ssa` builds the expected final memory from it, and
  every path must write exactly that memory.
- **Key-word domains.** Give every SSA word that feeds a dispatch key and that the emitter
  knows to be Boolean (a branch bit, `x & 1`) as `domains={addr: (0, 1)}`. The
  `cfg_dataflow` value-set domain often derives this unaided, as for the 861's key bits.
  When the bits arrive as live-ins of a region proof, it cannot: an undeclared Boolean input
  makes target enumeration fall back to Z3 and multiply-heavy equalities stall. The
  multiply-add select form in `dispatch_rungs` stalled for this reason.
- **Both header layouts.** `kernel_dataflow.check` replays the 7- and 8-word headers for
  whole kernels. `cfg_dataflow.verify` takes one `header` per run, so `--validate` must call
  it once per layout.

## 5. The per-path cycle report

`report_json` (and `--json` on the module's command line) produces what `--validate` should
print and record:

The public 861 tape, run with no specification (so its status is `EXPLORED`), gives:

```json
{"status": "EXPLORED",
 "cycles": {"worst": 861, "best": 861, "values": [861], "exact": "over every feasible path"},
 "issues_per_path": [{"alu": 10307, "valu": 5149, "load": 1684, "store": 1434, "flow": 849}],
 "sites": [{"pc": 772, "cycle": [772], "targets": 64, "first": 19342, "last": 59350,
            "table": null, "into_padding": 0}, "... 960 more"],
 "assumed_distinct_address_pairs": 3860224}
```

Every path executes the same issue vector, and it equals the sampled calendar in
[public-reference-calendars.md](public-reference-calendars.md). For a kernel with a
specification and declared tables, `status` would be `PROVED` and `table` the table's size.

- **The headline is `cycles.worst`.** It is a maximum proved over every feasible path,
  including paths whose branches are correlated: in `paths.correlated_example` the worst
  case is 7, where independent stage maxima give 10. It is not a sampled run.
- The scheduler should report its own expected worst case and per-site cycles, so that
  `--validate` can compare the two and fail on a mismatch.
- `assumed_distinct_address_pairs` must be 0 before a number is claimed. When it is not, the
  assumption line names an example pair. Memory is modelled exactly for every address with
  a finite value set; only unbounded addresses fall back on Assumption D.

## Not covered yet

- **Loops.** There is no widening or invariant, and a loop with a data-dependent trip count
  gives UNKNOWN. Dispatch regions are acyclic, so this does not block W10.
- **Scratch reuse across cases.** The machine allows any reuse, and the checker replays it
  exactly. The allocator must still prove, per path, that a word is not read after another
  case overwrites it; the checker reports that as a wrong value, not an allocator error.
- **The straight-line prefix.** Its hash words are still compared with the SSA program by
  replay, not by a reference-semantics proof. That is `kernel_dataflow`'s job and is
  unchanged.
