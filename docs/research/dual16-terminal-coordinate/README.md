# Guarded terminal coordinates on the dual16 tape

The actual [887-cycle dual16 tape](../interleaved-pooled-retiming/README.md) admits a charged terminal-coordinate rewrite. Both guarded paths replay in **894 cycles**, seven more than the matched ordinary dual16 control under the same ordinal retiming policy. The guarded tape spends seven fewer pooled arithmetic lanes and 31 or 30 fewer FLOW issues, depending on the ABI.

| Physical program | Cycles | ALU | VALU | LOAD | STORE | FLOW | Arithmetic lanes |
|---|---:|---:|---:|---:|---:|---:|---:|
| Matched unmodified dual16 | 887 | 10,496 | 5,203 | 1,715 | 541 | 860 | 52,120 |
| Specialized body, either ABI | 894 | 10,568 | 5,193 | 1,715 | 541 | 828 | 52,112 |
| Guarded ABI7 path | 894 | 10,569 | 5,193 | 1,715 | 541 | 829 | 52,113 |
| Guarded ABI8 path | 894 | 10,569 | 5,193 | 1,715 | 541 | 830 | 52,113 |

The R9 carry is the live R7 pointer plus one of four palette leaves, with biases from −1539 through −1536. Raising all four exclusive literal definitions by one shifts the R9 start by one word, so the R9 payload moves from lane 7 to lane 6. The original R7 pointer and both palette predicates remain in the graph.

Let `B` be the tree base, `P` the old R9 carry, and `b` the low bit of the lazy R9 hash. The original R10 gathers the word at `2*P + (9-B) - b + 7`. The rewritten carry is `P+1` and the existing true-state XOR supplies `1-b` as the new parity. The same demanded word is at lane `13-B` of the VLOAD at `2*(P+1) + (1-b)`. That lane is 6 on ABI7 and 5 on ABI8. The multiplier, both original bias arms, the parity mask, and the restoration mask's low bit are checked for every lane. The original R9 and R10 loads each demand only one lane. All newly read padding is in bounds and has no demanded scratch use.

The transform retires 32 FLOW selects and one VALU bias operation. Other bias setup has live users. The rewritten parity needs some independently colored scalar definitions together as vector inputs. The allocator reconstructs their lane offsets from symbolic reaching versions, and the resulting tape checks 144,516 scratch reads per body. Actual transformed memory footprints are lifted again for both ABIs before the matched retiming. Their compact checked frontier has 44,918 edges, up from 44,662. Each specialized body peaks at 1,349 live scratch words.

The two bodies share 160 executed prefix bundles before dispatch. The runtime AND uses a free ALU slot and a scratch word unused by either body. The conditional jump uses a free FLOW slot in the common prefix. The ABI8 rejoin uses a free FLOW slot alongside the final STOREs. The static image has 1,628 bundles. Nine seeds per ABI check the complete Values and protected frame, and count the actual guard and rejoin issues. The equivalence argument uses the checked local word identities and exact reaching uses. A direct comparison of cross-source symbolic expression IDs matches the 512 non-Values words among 768 written words. Changed Values expressions require the local algebraic argument.

## Reproduce

Use the same project environment as the pooled study. Set `ALIAS_CHECKOUT` to the [compact-frontier revision](https://github.com/jmalicki/anthropic-perf-eval/tree/6e3c32eb62e0bec1e9844421458bdad205d4aceb), and `GUARD_CHECKOUT` to a full checkout of the [guarded-coordinate revision](https://github.com/jmalicki/anthropic-perf-eval/tree/045ed12016a7f76922833c80d90fb59e750f0045). The latter supplies its original allocator helper and the landed scratch and word-demand modules. Run with assertions enabled and a fresh output path.

```sh
export GUARD_CHECKOUT
export PYTHONPATH=".:docs/research/interleaved-pooled-retiming:docs/research/scatter-alias-retiming:$ALIAS_CHECKOUT/docs/research/ssa-gather-fields"
python docs/research/dual16-terminal-coordinate/rewrite.py \
  docs/research/interleaved-pooled-retiming/dual16-887.json.gz "$OUT"
```

[Guarded tape](guarded-894.json.gz) · [Placement and full replay receipt](receipt.json)
