# Bulk vector-constant supply on the tagged 886-cycle kernel

The tagged program has 38 VBROADCASTs. Rebinding uses against equal scratch values on both headers and retargeting exclusive literal producers removes three of them without adding instructions. It saves 24 arithmetic lanes. The tagged program remains at 886 cycles, and independent symbolic comparison proves equality of the ordered memory effects under each header. The same transformation on the ordinary 883 tape finds no offers among 30 broadcasts.

| Tape | Arithmetic lanes before | After | ALU | VALU before → after | LOAD | STORE | FLOW |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Tagged 886 | 52,442 | 52,418 | 10,514 | 5,241 → 5,238 | 1,684 | 118 | 857 |
| Ordinary 883 | 52,655 | 52,655 | 10,471 | 5,273 → 5,273 | 1,655 | 95 | 861 |

The scanner checks every actual scalar and vector operand of every candidate. At tick 76 it forwards all 24 consumers of a uniform one vector to other proven full-width sources. Two other broadcasts each have a single scalar lane-7 reader. They can write the original scalar literal directly into that lane because the intervening destination scratch lifetime is free. Candidate detection uses dataflow and before/after physical proof. It contains no timing or address exceptions for these sites. The [receipt](receipt.json) records operand counts, source digests and verified headers.

Full simulation on frozen7 and local8 for seeds 123 and 9241 compares the entire final memory of the candidate and source against one another and checks final Values against the scalar traversal. On the tagged tape, both source and candidate change 511 words in the initial header/Tree prefix on every tested input. The tagged result preserves its source's graded behavior. On the ordinary tape, that prefix remains intact on all four inputs. The source ordered SHA-256 is `940c4e25bd1067d309db05dbae9609d7e787277df8cbec1542c85863c75fe3b6` and the transformed SHA-256 is `5e3dbb750c38b89d9b1bfba7a5585926f7abb70c3097a616b91e8cc3e1547d7b`.

## Fixed-calendar supplier envelope

A dual-ABI tag is either an exact word constant on each header or a version of an initial memory word XOR a fixed mask. The 30 constant pairs and eight initial-Tree-word pairs are all distinct. For each site, at least one original instruction simultaneously reads all its demanded lanes. The latest first such reader is at tick 240. For each target, the scanner gives the packer every independently tagged scratch location that ever held the desired value through that reader. Its own broadcast destination is excluded while pricing potential preexisting supply. Maximizing the number of matching positions in any contiguous width-eight window, with no price for aligning its live range, gives one position for 37 sites and eight for the one vector. The date when a value exists and the lifetime of other live words can only reduce this direct reuse.

The demands are 36 whole vectors and two scalar lanes, or 290 words. The scanner recognizes at most 45 matching positions. Replacing the 304 broadcast lanes with scalar word repairs would therefore spend at least 245 arithmetic lanes and save at most **59**. There is one unused LOAD issue and seven unused FLOW issues before the last demand. Grant each of these slots eight arbitrary new words for free, including free addresses, memory contents, scratch space and replay, and the maximum rises to **123 lanes**. Even this relaxation falls 15 short of 138. If only three additional FLOW issues are permitted globally, the corresponding upper bound is 91 lanes.

These bounds are for direct packing using the original scalar suppliers, the existing source calendar, recognized word tags, and the original consumer values. They do not constrain changing a hash representation, existing operation placements, or memory fields. Moving every constant into freely supplied new memory data could in principle retire a separate 17 scalar ALUs, 19 literal LOADs and two scalar FLOWs in the source graph. Those producers remain charged in the main envelope. A proposed supplier that retires them must price its own memory data and address construction.

## Explicit memory staging

Tick 111 has the only vacant LOAD through the demands at tick 240. Nine targets have a first use after 111. They include three originally broadcast later than the load and so get an optimistic retiming allowance. For that reload the screen considers all scratch-resident address pairs whose full eight words lie in Indices on both ABIs, allowing a different absolute address on each. To stage a lane, some earlier STORE slot must have both an independently present scalar payload and that lane's pointer. Even before memory interference, restoration and simultaneous STORE competition, at most two of eight destination addresses are available for each of the first seven candidates, one for the eighth and zero for the last. The source-preserving full window needs at least six further pointer values in the best case. [Prior whole-kernel staging costs](../broadcast-constant-setup.md)

## Actual 861 comparison

All six donor broadcasts issue by tick 2. Across both simulated header prefixes, no eight-word scratch window has more than one independently tagged copy of their respective inputs through issue. Only the original frozen7 execution is used to characterize the donor's hash computation. On both seeds 123 and 9241, the two affine arms issue 512 multiply-adds each using alternating factor vectors with opposite phases, paired with correspondingly alternating bias vectors. The two other common FMA coefficient pairs are uniform, with 512 issues each. Both frozen runs match the full reference Values. These coefficients implement the existing lane-swapped hash-arm representation. The previous native experiment priced its two nine-word windows and achieved 17 lanes on its 883 input. [Native affine-window study](../native-affine-windows.md)

## Reproduce

Run from the project root with the tagged ordered bundle list, the ordinary compiler kernel export, and the frozen donor capture. The verifier checks all three digests before building the receipt.

```sh
PYTHONPATH=. uv run python docs/research/bulk-splat-supply/verify.py \
  "$TAGGED_886" "$ORDINARY_883" artifacts/public-kernels/861.kernel.json > receipt.json
```
