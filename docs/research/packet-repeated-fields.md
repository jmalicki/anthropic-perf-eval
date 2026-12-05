# Repeated packet fields in an opt-in banked rewrite

The existing packet-grandchild transform recognizes two nested predicates and
four distinct private vector lane packs, each assembled from the corresponding
word of eight packet VLOADs. It previously required the four record offsets to
be distinct. A valid categorical output can instead have a table such as
`[A, B, C, C]` in `(root, first)` false/true case order. Its last-writer
implementation writes A unconditionally, B on the first predicate, and C on
the root predicate: three eight-lane writes and two vector address selections,
instead of four and three.

The opt-in forced transform now enumerates last-writer lists over the existing
first, root, and conjunction masks and checks every truth-table case. It uses
the same packet provenance, distinct private pack checks, physical bank and
sink lease proof, restored-frame machinery, and dependency materialization as
the existing transform. Four-distinct cases use the original plan unchanged.
Repeated-field cases require plain VSELECTs without sensitive metadata and a
plan keeping both predicates on the result path; a fault-preserving Surgery
check rejects loss of a faulting producer. SelectChoice and tables whose best
plan drops a predicate remain unmodified.

The unit tests enumerate all 256 four-entry equality tables and construct a
three-value SSA fixture by modifying a raw program's fourth private lane pack.
They check the forced four/three-field issue difference and whole-memory replay.
The planner function also passed an independently extracted local Rust test;
the complete native tests require hosted CI. This does not provide an open
choice in a single native CP model. AltGroup currently rejects SelectChoice
inside groups, and optional memory-effect templates need explicit conditional
memory ordering and materialization before an open arm is safe. The canonical
baseline remains available with the transform disabled; compare original and
forced compilation separately. No cycle improvement is claimed here.
