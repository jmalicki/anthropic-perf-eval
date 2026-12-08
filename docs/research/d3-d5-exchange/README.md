# Move the native D3 and D5 tables out of Tree

The five-field native D5 row and the three-field D3 row admit one shared displacement. Applying `+2032` to their addresses moves the D5 staging writes from Tree+[15,407) to Indices+[0,392). It moves D3 from Tree+255 to Indices+240 at its first row. The last D3 VSTORE ends at Indices+288. The last D3 gather starts at Indices+285 and reads three demanded words through 287. Its five unused lanes overlap the next D5 pack without consuming its contents. Across the 29 stores the two tables write 232 distinct words. Indices+[56,120) remains available for other purposes.

Two private FLOW immediates from the actual Tree header produce Tree+235 and Tree+240. Adding 2032 to each immediate leaves the two original broadcasts in place. The 64 D3/D14 pointer-select arms consume them, and 32 of the resulting D3 pointers also feed the D5 address FMAs. This shifts 768 gather addresses without issuing another arithmetic instruction. Using absolute literals for the two addresses would lose their dependence on the header layout.

## Native producer-through-gather program

The cut starts on unchanged local or frozen memory images and executes the reaching scalar, vector, load, store and flow instructions for all 256 first-pass D3 gathers and all 256 D5 gathers. All operands are machine-produced. The shifted program writes only its 29 table packs, entirely inside Indices/Values. The original control also restores the 29 Tree packs. The packed D7 pointers in the D5 output carry the ordinary common-stage values for the supplied input. The cut ends at these outputs, before executing D7.

| Physical cut | Nonempty bundles | ALU | VALU | LOAD | STORE | FLOW |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Original tables | 765 | 2,628 | 1,716 | 606 | 58 | 299 |
| Both tables relocated | 762 | 2,605 | 1,716 | 583 | 29 | 313 |

The original issue order is retained and empty bundles are omitted. No scheduling search was performed. The exact lane-level closure includes roots for all five D5 fields and for restoring every overwritten protected word. Abstract execution checks the in-bounds native memory image and the precise masked tree origins or constants for all three D3 words and all five D5 words at every possible gather address. That gives 10,240 checked rows per ABI. The two unchanged Machines also execute the cut at four seeds each and preserve the full header, Tree and extra region.

## Full-program component with D7 isolated

The full comparison uses the sparse-splat balanced source from #779. To test the rest of the program while D7’s final placement is under study, this diagnostic physically parks D7 at an appended test bank starting at word 8192. Its D7 arithmetic and memory operations are still issued. This added backing makes both compared full programs experimental harnesses. The native-memory cut above excludes those D7 memory accesses before emission.

| Full harness | Serialized cycles | ALU | VALU | Arithmetic lanes | LOAD | STORE | FLOW |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Original D3/D5 tables | 902 | 10,512 | 5,185 | 51,992 | 1,720 | 621 | 860 |
| Shifted, immediate address construction | 916 | 10,512 | 5,185 | 51,992 | 1,720 | 592 | 874 |
| Shifted, shared scalar displacement | 917 | 10,527 | 5,185 | 52,007 | 1,720 | 592 | 860 |

The 29 destination addresses are all distinct members of the old 64-address D7 staging family. In #767, 23 of the 29 can directly use that original D7 address definition at the writer’s date. Filtering out all 64 staging producers still leaves 15 writers with a suitable scratch address on both ABIs. After actual D7 retargeting these same 15 can reuse existing definitions. The other 14 are paid explicitly. The scalar version subtracts two existing scratch words whose difference is 2032 on both ABIs, keeps the result through the last dependent store and adds it to each old typed store address. The 29 old protected restore VSTOREs retire. Other full-program users still demand the earlier raw values, so the cut’s 23 LOAD and 23 ALU savings do not transfer to this harness.

In the complete continuation, abstract execution verifies all 4,096 D3/D14 and 8,192 D5 row cases per ABI and proves the original protected prefix intact. Eight Machine replays check final Values and preservation outside Indices/Values on the original memory. D7's isolated backing is outside that original image. A legal full-program result still requires a protected D7 placement and its snapshot/restore operations. This study keeps the five-field D5 format throughout.

## Reproduction

Use the repository Python dependencies. The cut command can optionally write the shifted native-memory tape to a new path.

```sh
d=docs/research/d3-d5-exchange
PYTHONPATH=. python "$d/inspect_scope.py"
PYTHONPATH=. python "$d/cut.py" --write-moved /tmp/d3-d5-native-cut.json
PYTHONPATH=. python "$d/migrate.py"
PYTHONPATH=. python "$d/migrate.py" --flow
```

The [cut receipt](cut.json) and [full harness receipt](complete.json) include program digests. The [source map](sources.json) gives the reaching scratch version and staging VSTORE for each D5 field in every row, plus the original D7-address provenance at every relocated store.
