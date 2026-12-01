# Native terminal-payload and child-arm composition

This local experiment combines the portable scalar-terminal emitter from `de59eb47` with the arm-bank emitter from `fa84a8b2`. The integration stack is `26fa3e9e`. Both forms are optional. The supplied one-arm allocation is carried forward unchanged. The terminal choices are rediscovered from the newly rebuilt arm-only SSA.

| Native plan | Selected scalar sites | Graded cycles | Peak scratch words |
| --- | ---: | ---: | ---: |
| One arm, original terminal windows | 0 | 896 | 1460 |
| Same arm with scalar terminals | 10 | 897 | 1460 |

Both layouts pass reference simulation. The combined build passed all eight official strict tests, and symbolic kernel dataflow checked the emitted stores against the source SSA under both headers. The address materializer checked all 32 matches in both builds. The old arm-only result reproduced exactly in cycles and peak scratch.

The Stage 1 footprint objective predicted a saving of 2,858 payload word-cycles. The combined schedule had the same number of issued loads, stores and flow operations, with one additional scalar arithmetic slot and two vector slots for the shared bias. The measured peak stayed at 1460. The arm-only plan remains the incumbent under the original graded scoring.

## Reproduction

Use the graded portable address recipe in `scripts/verify_address_execution_contracts.py`. Keep the already verified arm choice `[15, 31, 1]` as a caller-supplied option. First capture the arm-only scheduler JSON with an empty `deep_pointer_scalar_payload` selection. Rebuild the 32 address forms against this graph as the existing recipe does.

```sh
python -m scripts.select_terminal_payloads arm-only.ssa.json arm-only.plan.json \
  --out mixed.plan.json
```

Build the selected plan with both native materializers and repeat the existing validation and strict grading. Re-derive the address materialization against the candidate graph. The expected compact kernel file digests are `4444378dd43be0fffb8c7fbcb4d072a08d918c796c751036f0f3e5a212e01560` for the arm-only control and `1bec5f74f9d4038e72de93d9c0b55b45aea07fd60d77afce24e0b63cb35bc298` for the combined build.
