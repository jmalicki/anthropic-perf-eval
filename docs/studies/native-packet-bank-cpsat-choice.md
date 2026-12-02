# CP-SAT choice for native packet banks

`--packet-grandchild-cpsat-choice` chooses one checked reload allocation and
its shared children before native lowering. The existing reload cap limits the
allocation catalogue. Explicit grandchild coverage still applies. Leave
the measured `packet_child_shared_bank_sites` in the seed to supply the child
resource budget.

The native allocator constructs a palette for each considered cap. Each palette
must cover the same grandchild sites as the ordinary allocation. The compiler
admits a child choice only if the matcher finds its packet arms, both assigned
windows have an available base when the child issues, and both have a checked
lease with an exact covering restore. A child literal requires its palette.

The fixed native SSA for each palette supplies baseline issue counts, including
shared reload and discard address setup. A child replaces the matched scalar
XOR arms with one vector XOR, shares a routing selector, and adds sixteen stores
and a reload. The CP-SAT rows price that change jointly against scalar ALU, combined
arithmetic, LOAD, STORE and FLOW capacity. The objective minimizes projected
issue pressure and then arithmetic work. The one-worker solve uses a deterministic
budget of 1.0 and only applies an optimal result within that model.

The number of supplied child sites bounds the added reloads and stores. The
model also limits overlapping routing vectors in source order to the peak of
the seed; each optional interval runs from its child selector to the parent
bank route. Among otherwise equal resource choices, the solver retains seed
sites where possible.

This model compares allocations from the existing allocator and projects issue
work at the transform boundary. Native dependency construction, memory ordering,
scratch allocation and the instruction scheduler still determine the final
schedule.

The emitted graph or schedule records `packet_bank_selection`, including the
applied cap and child coordinates. To replay a choice, disable the selector and
supply its `reload_cap` and `child_sites` through the existing fixed options.

## Full-shape result

Using the 889 graded seed at stagger 10, the model considered four palettes
covering the same 32 grandchild sites. The seed supplied a two-child memory
budget and 16 words of source-order routing overlap. The solve reported
`OPTIMAL` in 0.009480 deterministic time and chose one reload window and child
sites `[6, 1]` and `[6, 2]`.

The emitted kernel ran in 889 cycles with 1,429 peak scratch words, matching the
previously measured one-bank witness. It passed symbolic dataflow replay, both
simulator layouts, and the strict upstream tests and frame check. Rebuilding
with the reported cap and child sites on the fixed path reproduced its
instruction tape byte-for-byte. The projected issue score was 901.

The initial model used aggregate issue rows alone. Its optimum selected 32
children on one bank and the compiler could not allocate scratch for the resulting
schedule. The seed envelope constrains the model's additional work and source-order
overlap. The selected graph still goes through the normal memory, scratch, and
scheduling checks.
