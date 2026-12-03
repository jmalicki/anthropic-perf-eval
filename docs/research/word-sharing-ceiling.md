# How much can arithmetic sharing save on the 881-cycle kernel?

The pinned 881-cycle tape needs at least **52,183 arithmetic lanes** if the compiler can share, move, or discard existing word computations while preserving the memory events. The machine issues at most 12 scalar ALUs and six eight-lane VALUs per cycle. At 861 cycles it has 51,660 lanes. Even with free literals, free movement between lanes, and unlimited scratch, **at least 523 more lanes must come from a change outside this family**. The 870-cycle floor leaves room for useful sharing on the way to 861.

| Full-size tape | Original arithmetic lanes | Necessary lanes | Maximum removable | Arithmetic cycle floor |
| --- | ---: | ---: | ---: | ---: |
| [Pinned 881](881-constant-issue/README.md), `b7a87c94` | 52,633 | 52,183 | 450 | 870 |
| [Packed startup 881](https://github.com/jmalicki/anthropic-perf-eval/pull/469), `dbb19d41` | 52,630 | 52,175 | 455 | 870 |
| [Public 864](public-kernels/README.md), `3f4cc919` | 51,665 | 51,450 | 215 | 858 |
| [Public 880](public-kernels/README.md), `40df1378` | 52,330 | 52,056 | 274 | 868 |

Each row uses the observed instruction stream for height 10, batch 256 and 16 rounds. An ALU output costs one lane and a VALU output costs eight, including broadcasts. The cycle floor divides necessary lanes by 60 and rounds up. It omits port conflicts, dependencies, register pressure and the cost of assembling a vector. The public 864 starts with **968 fewer** arithmetic lanes than the pinned 881. Its result gives us a reason to look for cheaper address expressions and different payload representations.

## Why a finite set of inputs proves a lower bound

1. Run the straight-line program on the frozen machine. Record every scratch word produced after each bundle. Two words that differ on even one valid input cannot replace one another on every input. Words that agree on every sample go into one class, even if a future sample could distinguish them. This grants the optimizer additional choices.
2. Require the original address of every load and store and every stored data word. Let a consumer obtain a required word from **any** original producer with the same observed class, anywhere on the tape. Each retained producer uses its original operation and its original operand classes. Give every word constant across the samples a free literal. Give every load or FLOW result zero arithmetic cost. Ignore memory precedence and all scratch lifetimes.
3. For each required class, consider the first operation that could supply it. An operation that already needs that same class cannot supply it first. Every operand class common to the remaining candidate producers is necessary. Follow these requirements to a fixed point. Charge one arithmetic lane for each required class whose possible first producers all use arithmetic. One physical arithmetic lane supplies at most one such class.

These rules count dead-code elimination behind replaced producers. They allow vector lanes to use different producers at different points in the computation. A word's equality on sampled inputs only grants an option in this relaxation. A compiler using that option to rewrite code still needs a proof of equivalence.

The scope includes unrestricted retiming and scratch renaming of this expression graph. A new opcode or algebraic expression, different memory events, an input-dependent instruction stream, or a different memory layout can change the bound. Running just the frozen seven-word layout suffices for the lower bound on an implementation required to support that layout. The public 861 uses indirect jumps and is outside this straight-line analysis.

## Reproduction

Run from the repository root with the project Python environment.

```sh
python -m scripts.research.word_sharing_ceiling docs/research/881-constant-issue/kernel.json.gz --samples 64
python -m scripts.public_kernel_archive fetch 864
python -m scripts.research.word_sharing_ceiling artifacts/public-kernels/864.kernel.json --samples 64
```

The default uses seeds 0 through 63. The CLI prints the ordered compact instruction-list SHA-256 and intermediate lower bounds. On the pinned 881, 8 inputs distinguish enough values to require 48,840 lanes, 16 require 52,095, and 32 and 64 both require 52,183. Every checkpoint is independently valid. Extra inputs can strengthen the bound.
