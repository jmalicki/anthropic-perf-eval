# Fragment memory contract

`solver.count_bounds.fragment_memory.FragmentMemory` describes a fragment's
word-addressed inputs and outputs. It reuses the count-bound route checker's
`Layout`, `Base`, and `Case`. A layout supplies the image size, named bases,
and half-open ownership and discard ranges.

- `reads` names regions whose entry contents the reference may consume.
  `EntryWord` bases can read a pointer from entry scratch or memory. A memory
  pointer word is itself an entry dependency. `Case` selects an address from
  the caller's finite entry assignment.
- `readable` grants additional physical read addresses, for example unused
  lanes of a wide packet load. These words are excluded from the named
  values returned by `frame.read(entry)`.
- `writes` names regions whose exit values the reference must supply. Reads
  and writes can overlap because the reference reads the entry image. Two
  output declarations can overlap if their values agree at each shared word.
- `borrowed` permits stores during the fragment and requires the entry values
  back at exit. Declare borrowed entry values separately if the fragment
  reads them before its first store to those words. `disposable` permits stores and leaves the exit values free.
  Layout discard regions are also disposable. An exact output constrains any
  overlapping disposable word. Borrowed words must be separate from exact
  outputs and disposable words.
- Every writable word must be owned by the layout. All non-output,
  non-disposable words retain their entry values at exit.

Resolve the contract once per execution using the original memory image,
entry scratch and any selected finite axes. Resolved addresses use word
indices and remain fixed, including if execution overwrites the memory word
that supplied a pointer. Each region's entire span must fit the image.

An oracle reads named inputs with `frame.read(entry)` and computes a named
payload for each output. `frame.expected(entry, payloads)` yields a
deterministic reference image by copying entry memory and applying those
outputs. It leaves disposable memory at its entry value as one permissible
choice. Use `frame.check(entry, actual, payloads)` to compare an implementation
while permitting any value in disposable memory.

For physical access verification, supply a traced store footprint to
`check(..., store_addresses=...)`, or pass per-bundle loaded and stored word
addresses to `frame.check_accesses(bundles)`. The latter accepts a load of
declared entry memory, legal overread padding, or a word the fragment stored in a previous bundle.
A coissued store does not satisfy a load of that word. Use the full vector
width in a trace even when the oracle consumes fewer lanes. The footprint
check grants read permission only. To test independence from padding, vary
words that are padding for that resolved entry and verify the same outputs.
If overlapping packet windows make a padding word another packet's semantic
input, hold that word fixed. Exit comparison
alone cannot detect a transient store to a protected word followed by
restoration.

The resolved frame describes one concrete entry. Resolve again for other
entry pointers, case assignments or layouts. Cache a resolved frame only
when those address dependencies are known to agree. These checks establish
conformance for the supplied entries and observed accesses. They do not
prove aliases absent or padding independence over untested states, or specify the operations that
compute output payloads.

The regression for the public 861 D5-to-D6 fragment binds the actual
following-owner address from the existing route descriptor and checks both
possible eight-word locations against the direct-cover oracle in both
layouts. The direct-cover frame preserves memory outside that output. The
donor also issues earlier route stores, whose exit effects require a
different frame.
