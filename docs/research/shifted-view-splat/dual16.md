# Shifted splats after staging-bank relocation on dual16

Relocating the temporary staging bank frees the FLOW slots at ticks 88 and 91 on the dual16 tape. Two shifted-view splats fill those slots and retire the vector broadcasts at ticks 87 and 89 and the two scalar literal LOADs feeding them. The composed tape stays at **887 cycles** and saves **8 pooled arithmetic lanes and 2 LOAD issues** against the original. [Archive and baseline](../interleaved-pooled-retiming/README.md) · [Staging-bank relocation](https://github.com/jmalicki/anthropic-perf-eval/blob/2ece82b3068754378cb28c11cd2924ee61fbc62d/scripts/research/rename_staging_bank.py)

| Tape | Cycles | ALU | VALU | LOAD | FLOW | STORE |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Original dual16 | 887 | 10,496 | 5,203 | 1,715 | 860 | 541 |
| Relocated bank | 887 | 10,496 | 5,203 | 1,715 | 858 | 541 |
| Relocated bank and shifted splats | 887 | 10,504 | 5,201 | 1,713 | 860 | 541 |

The two carrier seeds are `−4 = 16 + (−20)` and `−8 = 1 − 9`, computed at tick 8 from existing scratch values. Six ALU copies at tick 9 fill the alternating carrier. Its ten-word span at scratch 1231–1240 covers the two overlapping arm views and their padding. Four already-paid hash literals move their destinations to the even lanes of scratch 1215–1222 and their original scalar readers follow them. The odd mask lanes retain initial zero. The verifier checks both full scratch spans against original writes through tick 91 and reads of initial scratch, checks the copy's zero operand at tick 9, and reconstructs the resulting physical issue and scratch effects.

Symbolic replay compares the final memory and written-address set against both controls under each header. Full machine replays preserve reference Values, the protected frame and identical final memory across all three tapes on seeds 123, 9241, 42 and 1729 under each header. The composed tape passes the strict frozen grader. This tests the composition with the rest of the calendar fixed. [Digests and replay receipt](dual16-receipt.json)

## Reproduce

Generate the relocated tape with the pinned helper from [#766](https://github.com/jmalicki/anthropic-perf-eval/pull/766). Then invoke the verifier from the checkout containing this study.

```sh
source=docs/research/interleaved-pooled-retiming/dual16-887.json.gz
bank=$(mktemp -d)
git fetch origin 2ece82b3068754378cb28c11cd2924ee61fbc62d
git worktree add --detach "$bank/helper" 2ece82b3068754378cb28c11cd2924ee61fbc62d
RELOCATED="$bank/relocated.json"
COMPOSED="$bank/composed.json"
(
  cd "$bank/helper"
  uv run --locked python -m scripts.research.rename_staging_bank "$source" --output "$RELOCATED"
)
study=docs/research/shifted-view-splat
uv run --locked python "$study/dual16.py" "$source" "$RELOCATED" --out "$COMPOSED" > dual16-receipt.json
diff -u "$study/dual16-receipt.json" dual16-receipt.json
sh scripts/check_upstream.sh --strict --kernel "$COMPOSED"
```
