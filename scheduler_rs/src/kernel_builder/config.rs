//! Kernel configuration types.
//!
//! Defines the configuration parameters for kernel generation, split into:
//! - `ProblemSpec` — emission concern: what program to generate
//! - `CompilerConfig` — compilation concern: how to optimize/schedule
//! - `KernelConfig` — combined wrapper for backward compatibility

use crate::types::ConstEncodingFlags;

use super::packet_setup::{PacketTable, TerminalTwoHop};
pub use super::packet_setup::{PacketRecord, RecordLookup};

/// Hash stage definition: (op1, constant, op2, op3, shift)
/// Each stage computes: result = (val op1 constant) op2 (val op3 shift)
pub const HASH_STAGES: [(char, i64, char, char, i64); 6] = [
    ('+', 0x7ED55D16, '+', '<', 12), // << is '<' in our shorthand
    ('^', 0xC761C23C, '^', '>', 19), // >> is '>'
    ('+', 0x165667B1, '+', '<', 5),
    ('+', 0xD3A2646C, '^', '<', 9),
    ('+', 0xFD7046C5, '+', '<', 3),
    ('^', 0xB55A4F09, '^', '>', 16),
];

/// Stage 5 XOR constant used for optimization
pub const STAGE5_XOR_CONST: i64 = 0xB55A4F09;

pub use crate::architecture::anthropic_perf_eval::{SCRATCH_SIZE, VLEN};

/// Maximum tree depth for which we have tree-reduce emission (depth 4 = 16-way).
/// tree_reduce_max_depth is clamped to 0..=MAX_TREE_REDUCE_DEPTH.
pub const MAX_TREE_REDUCE_DEPTH: u32 = 4;

/// Rounds whose round XOR is pushed below the top select of a cached-level select tree:
/// `val ^ select(bit, hi, lo) = select(bit, val ^ hi, val ^ lo)` (`R18-select-xor-pushdown`).
/// The two XORs run in parallel with the branch bit's AND, so the chain from one round's
/// hash to the next is one cycle shorter; one more vector op per group and round. Only where
/// the top of the tree is a SelectChoice (`bits-flow`; `bits` from depth 2).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum SelectXorPushdown {
    /// Never (default).
    #[default]
    None,
    /// The first pass down the tree: rounds 0 to `forest_height`, up to and including the
    /// first wrap round (the start-up, on the chain to the first gather).
    FirstPass,
    /// Every cached-level select round.
    All,
}

/// Which consumers of the mirrored index `n' = 2n + bit` use the early form
/// `V - n' = madd(n, -2, V) - bit` (`R17-index-early-terms`): the multiply_add depends only on
/// the previous index, so after the newest branch bit only the subtraction remains on the
/// dependency chain (one cycle shorter). Mirrored index form only.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum IndexEarlyTerms {
    /// Never (default).
    #[default]
    None,
    /// The final index store `L_d - n'`: same op count (`n'` is then dead), one cycle off
    /// the tail.
    Final,
    /// The final index store, and the gather address `(forest_p + L_d) - n'` of a group's
    /// first gather after rounds without one: one more vector op per such gather (`n'` is
    /// still needed), one cycle off the chain to it.
    FirstGather,
}

/// How the kernel represents each lane's tree index between rounds.
///
/// The reference index `idx` at tree depth `d` lies in `[2^d - 1, 2^(d+1) - 2]`
/// (`R7-index-range-by-depth`). `Mirrored` tracks `n = L_d - idx` with
/// `L_d = 2^(d+1) - 2` (`level_last_index`): the node's position in its level counted from
/// the right. Proofs: `R9` to `R11` in `verification/rewrites.py`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum IndexForm {
    /// The reference index. Update per round: AND, SUB, multiply_add (3 vector ops).
    #[default]
    ZeroBased,
    /// `n = L_d - idx`. Update per round: AND, multiply_add (2 vector ops); only the AND
    /// at depth 0, where `n` is the branch bit itself, and nothing in the wrap round.
    /// The initial indices are taken to be 0 (as the root broadcast in round 0 already
    /// assumes), so they are not loaded; the final indices are stored as `L_d - n`.
    Mirrored,
}

impl IndexForm {
    /// Parse the CLI / binding spelling.
    ///
    /// # Arguments
    /// * `s` - `"zero-based"` or `"mirrored"`.
    ///
    /// # Returns
    /// The form, or an error message naming the valid spellings.
    pub fn from_str(s: &str) -> Result<Self, String> {
        match s {
            "zero-based" => Ok(IndexForm::ZeroBased),
            "mirrored" => Ok(IndexForm::Mirrored),
            other => Err(format!(
                "Invalid index_form '{}': must be 'zero-based' or 'mirrored'",
                other
            )),
        }
    }
}

/// How the node value is selected on the cached tree levels (depth 0 up to
/// `tree_reduce_max_depth`).
///
/// At depth `d` the node is `tree[L_d - n]` with `n = b_0 b_1 .. b_(d-1)` in binary, where
/// `b_r` is the branch bit of the round at depth `r` (`R9`, `R13`). `Bits`, `BitsFlow` and
/// `Mobius` select with those bits, from node constants that already carry the deferred
/// stage-5 constant, so there is no per-group compare, root broadcast or XOR with the
/// constant. Proofs: `R13`, `R14` in `verification/rewrites.py`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum CachedSelect {
    /// Compare or extract bits from the index, select, then XOR the deferred constant.
    #[default]
    Standard,
    /// Binary tree of `2^d - 1` two-way selects driven by the branch bits. The `2^(d-1)`
    /// leaf selects are multiply_adds with a precomputed delta; the selects above them are
    /// `SelectChoice`s (flow `vselect`, or SUB + multiply_add). Per group that is 0, 1, 3 and 7
    /// `SelectChoice`s at depths 1 to 4, against `Standard`'s 1, 3, 3 and 7: fewer choices that
    /// can go to the flow engine at depths 1 and 2, the same at depths 3 and 4.
    Bits,
    /// As `Bits`, but the leaf selects are `SelectChoice`s too (flow `vselect`, or one
    /// multiply_add): every select can go to the flow engine, which gives the lowest
    /// vector-op count but needs a scheduler that spreads the flow work.
    BitsFlow,
    /// `2^d - 1` multiply_adds evaluating the multilinear (Mobius) form of the node table
    /// in the branch bits. No flow ops and no choice for the scheduler.
    Mobius,
}

impl CachedSelect {
    /// Parse the CLI / binding spelling.
    ///
    /// # Arguments
    /// * `s` - `"standard"`, `"bits"`, `"bits-flow"` or `"mobius"`.
    ///
    /// # Returns
    /// The mode, or an error message naming the valid spellings.
    pub fn from_str(s: &str) -> Result<Self, String> {
        match s {
            "standard" => Ok(CachedSelect::Standard),
            "bits" => Ok(CachedSelect::Bits),
            "bits-flow" => Ok(CachedSelect::BitsFlow),
            "mobius" => Ok(CachedSelect::Mobius),
            other => Err(format!(
                "Invalid cached_select '{}': must be 'standard', 'bits', 'bits-flow' or 'mobius'",
                other
            )),
        }
    }
}

/// Where `CachedSelect::Bits` / `BitsFlow` / `Mobius` take the branch bits of earlier rounds from.
///
/// The newest bit (the round just before the select) always comes straight from the branch.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum SelectBitSource {
    /// Extract the older bits used at depths 3 and 4 from the index as it was before the
    /// last update (`n = b_0 .. b_(d-2)` in binary): `2 (d - 2)` vector ops per group at depth
    /// `d >= 3` (one more to mirror a zero-based index), so those bits are not kept live. Two
    /// bits still are: the newest bit, from the branch until the next cached select, and at
    /// depth 2 the depth-0 bit, which the select reads directly. With the mirrored index that
    /// bit is the index itself (no extra scratch); with the zero-based index it is a separate
    /// vector, live for one more round. Proof: `R15-bits-from-index`.
    #[default]
    Index,
    /// Keep every branch bit live until the select: no extraction ops, but 8 scratch words
    /// per group for each earlier round, which the schedulers may not be able to fit.
    Path,
}

impl SelectBitSource {
    /// Parse the CLI / binding spelling.
    ///
    /// # Arguments
    /// * `s` - `"index"` or `"path"`.
    ///
    /// # Returns
    /// The source, or an error message naming the valid spellings.
    pub fn from_str(s: &str) -> Result<Self, String> {
        match s {
            "index" => Ok(SelectBitSource::Index),
            "path" => Ok(SelectBitSource::Path),
            other => Err(format!(
                "Invalid select_bit_source '{}': must be 'index' or 'path'",
                other
            )),
        }
    }
}

/// How one group of 8 lanes fetches its tree node in one round (one level visit).
///
/// Without an emission plan every group of a round uses the same encoding, derived from
/// `tree_reduce_max_depth`, `cached_select` and `depth4_select_after_wrap_only`
/// (`ProblemSpec::access_encoding`). With `ProblemSpec::access_plan` it is chosen per round
/// and per group (plan format: `solver/emission_plan.py`; `docs/EMISSION_STRUCTURE_MODEL.md`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub enum AccessEncoding {
    /// Scalar gather: one vector address op, 8 scalar loads, XOR with the deferred stage-5
    /// constant (`emit_scattered_access`). Any depth from 1.
    Gather,
    /// The cached-level emission of `CachedSelect::Standard` (compares or index bits, select
    /// tree, XOR). Flag path only: an emission plan cannot name it.
    Standard,
    /// `CachedSelect::Bits` on this group (depth 0 to `MAX_TREE_REDUCE_DEPTH`).
    Bits,
    /// `CachedSelect::BitsFlow` on this group.
    BitsFlow,
    /// `CachedSelect::Mobius` on this group.
    Mobius,
}

impl AccessEncoding {
    /// Parse the plan spelling.
    ///
    /// # Arguments
    /// * `s` - `"gather"`, `"bits"`, `"bits-flow"` or `"mobius"`.
    ///
    /// # Returns
    /// The encoding, or an error naming the valid spellings. `Standard` has no spelling.
    pub fn from_str(s: &str) -> Result<Self, String> {
        match s {
            "gather" => Ok(AccessEncoding::Gather),
            "bits" => Ok(AccessEncoding::Bits),
            "bits-flow" => Ok(AccessEncoding::BitsFlow),
            "mobius" => Ok(AccessEncoding::Mobius),
            other => Err(format!(
                "Invalid access encoding '{}': must be 'gather', 'bits', 'bits-flow' or 'mobius'",
                other
            )),
        }
    }

    /// The `CachedSelect` mode of a bit-driven encoding, or `None` for `Gather` / `Standard`.
    pub fn cached_select(self) -> Option<CachedSelect> {
        match self {
            AccessEncoding::Bits => Some(CachedSelect::Bits),
            AccessEncoding::BitsFlow => Some(CachedSelect::BitsFlow),
            AccessEncoding::Mobius => Some(CachedSelect::Mobius),
            AccessEncoding::Gather | AccessEncoding::Standard => None,
        }
    }

    /// Check that this encoding can fetch a node at `tree_depth` in a plan.
    ///
    /// # Returns
    /// `Err` for `Standard` (not plannable), for `Gather` at depth 0 (every lane is at the
    /// root; the mirrored index does not even exist there) and for a bit-driven encoding
    /// below `MAX_TREE_REDUCE_DEPTH`.
    pub fn check_plannable(self, tree_depth: usize) -> Result<(), String> {
        match self {
            AccessEncoding::Standard => {
                Err("the standard cached-level encoding cannot be named in an emission plan".to_string())
            }
            AccessEncoding::Gather if tree_depth == 0 => {
                Err("gather is not available at depth 0 (every lane is at the root)".to_string())
            }
            AccessEncoding::Bits | AccessEncoding::BitsFlow | AccessEncoding::Mobius
                if tree_depth > MAX_TREE_REDUCE_DEPTH as usize =>
            {
                Err(format!(
                    "{:?} selects among cached nodes, which exist only down to depth {} (got depth {})",
                    self, MAX_TREE_REDUCE_DEPTH, tree_depth
                ))
            }
            _ => Ok(()),
        }
    }
}

/// Largest tree index at depth `depth`: `L_d = 2^(d+1) - 2`.
///
/// # Arguments
/// * `depth` - Tree depth (0 = root).
///
/// # Returns
/// `L_d`; `L_0 = 0` and `L_(d+1) = 2 L_d + 2` (`R11-mirrored-index-range`).
pub fn level_last_index(depth: usize) -> i64 {
    (1i64 << (depth + 1)) - 2
}

/// Carried pointer representation for a suffix of consecutive tree gathers.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum DeepPointerMode {
    #[default]
    Off,
    /// Put the node in lane 7 for either header, adjusting the recurrence addend.
    Window,
    /// Select the portable recurrence addend on the flow engine.
    WindowFlow,
    /// Layout-specialized reference recurrence. Lane 7 can overread indices[0].
    Window7,
    /// Layout-specialized reference recurrence. The node is lane 7.
    Window8,
    /// Carry the actual node address, with a runtime header-dependent addend.
    Scalar,
}

impl DeepPointerMode {
    pub(crate) fn from_options(name: &str, research_header: Option<usize>) -> Result<Self, String> {
        match (name, research_header) {
            ("off", None) => Ok(Self::Off),
            ("window", None) => Ok(Self::Window),
            ("window-flow", None) => Ok(Self::WindowFlow),
            ("window", Some(7)) => Ok(Self::Window7),
            ("window", Some(8)) => Ok(Self::Window8),
            ("scalar", None) => Ok(Self::Scalar),
            _ => Err(format!("invalid deep_pointer_mode {name} with research header {research_header:?}")),
        }
    }

    pub fn window_lane(self) -> Option<usize> {
        match self {
            Self::Window | Self::WindowFlow | Self::Window8 => Some(7),
            Self::Window7 => Some(6),
            Self::Off | Self::Scalar => None,
        }
    }
}

/// Emission concern: what program to generate.
///
/// Controls problem dimensions and emission behavior — which ops are
/// emitted, what constant-encoding alternatives are generated, etc.
#[derive(Debug, Clone)]
pub struct ProblemSpec {
    /// Height of the forest (tree depth - 1)
    pub forest_height: usize,
    /// Number of nodes in the tree
    pub n_nodes: usize,
    /// Batch size (number of items to process)
    pub batch_size: usize,
    /// Number of rounds to execute
    pub rounds: usize,
    /// Maximum tree depth (0..=N) for which tree-reduce selection is used.
    /// Default 3 (8-way at depth 3). Minimum allowed is 2. Cannot exceed MAX_TREE_REDUCE_DEPTH (4).
    pub tree_reduce_max_depth: u32,
    /// Enable debug operations
    pub enable_debug: bool,
    /// Enable trace IDs for semantic debugging (trace_input/trace_output)
    pub enable_trace_ids: bool,
    /// Enable lazy partition for sorted vload tree access (depths 4-8)
    pub enable_lazy_partition: bool,
    /// Partition frequency: partition every k rounds (default: 1)
    pub partition_frequency: usize,
    /// Enable tick-tock partition stores during rounds.
    pub enable_partition_stores: bool,
    /// Enable pseudo-const mode for flexible constant generation.
    pub enable_pseudo_consts: bool,
    // === Pseudo-const encoding flags ===
    /// Enable AddImm encoding via flow slot (add_imm dest, s0, value)
    pub enable_add_imm: bool,
    /// Enable Load encoding via load slot (const dest, value)
    pub enable_const_load: bool,
    /// Enable ALU-based derivation (Add, Sub, Mul, Shift)
    pub enable_const_alu: bool,
    /// Maximum derivation depth for ALU-based constant generation.
    pub max_alu_depth: Option<usize>,
    /// Emit hash stages 2 and 3 as two multiply_adds and an XOR (3 vector ops) instead of
    /// multiply_add, add, shift, XOR (4). Proved by `R8-hash-stage-merge` in
    /// `verification/rewrites.py`. Default false.
    pub merge_hash_stages: bool,
    /// Emit the per-yield `pause` as a FLOW op of the SSA program (execution contract
    /// `per-yield`): it precedes, through memory edges, every store that may write the compared
    /// values or indices, and the schedulers place it like any other op. Default false.
    pub emit_pause_op: bool,
    /// Representation of the tree index between rounds. Default `IndexForm::ZeroBased`.
    pub index_form: IndexForm,
    /// Do not emit index work whose result is known (`IndexForm::ZeroBased` only; the
    /// mirrored form has none): at depth 0 every index is 0, so the update is its offset
    /// (no multiply_add) and the initial indices are not loaded; the wrap round shares one
    /// vector of zeros instead of one broadcast per group. Output is unchanged. Proof:
    /// `R12-index-update-from-root`. Default false.
    pub prune_dead_index: bool,
    /// Observe only output values (benchmark default). Final index stores and computations
    /// feeding only those stores can be eliminated. Set false for full-output builds.
    pub values_only: bool,
    /// Which regions the kernel may leave overwritten (docs/EXECUTION_CONTRACT.md), as rules on
    /// this benchmark's regions (`memory_contract::benchmark`). Default frame-preserving. A store that can change a preserved region and is not a
    /// save/restore borrow is rejected before scheduling (`memory_contract::check_store_legality`).
    pub memory_contract: crate::kernel_builder::memory_contract::MemoryContract,
    /// Selection of the node value on the cached levels. Default `CachedSelect::Standard`.
    pub cached_select: CachedSelect,
    /// Source of the older branch bits for `CachedSelect::Bits` / `BitsFlow` / `Mobius`. Default
    /// `SelectBitSource::Index`. Ignored for `CachedSelect::Standard`.
    pub select_bit_source: SelectBitSource,
    /// With `tree_reduce_max_depth = 4`: select among the 16 cached level-4 nodes only on
    /// visits after the first wrap (round 15 of 16), and gather level 4 on the first pass
    /// (round 4). Selecting costs 15 selects per group and saves 8 loads per group; after
    /// the wrap the loads are what binds. Default false (select on every visit).
    pub depth4_select_after_wrap_only: bool,
    /// Emission plan: the access encoding of every group in every round, `[round][group]`.
    /// When set it replaces `tree_reduce_max_depth`, `cached_select` and
    /// `depth4_select_after_wrap_only` for the choice of tree access (`access_encoding`);
    /// check it with `check_access_plan`. Default `None`: the emission is unchanged.
    pub access_plan: Option<Vec<Vec<AccessEncoding>>>,
    /// Prefix of groups fetching the depth-5 band from shared subtree records.
    /// Zero uses the ordinary gather encoding throughout the band.
    pub packet_groups: usize,
    /// Number of heap levels stored per deep record.
    pub packet_levels: usize,
    /// Explicit record layouts selected by the emission plan.
    pub packet_records: Vec<PacketRecord>,
    /// Cap depth-7 reuse at min(packet_groups, cap). None uses all deep packet groups.
    pub packet_third_level_groups: Option<usize>,
    /// Align each deep record to one vector.
    pub align_packets: bool,
    /// Put the left and right child first in each legacy packed record.
    pub packet_child_first: bool,
    /// Selected (child round, vector group, parity) triples. Parity 2 selects both streams.
    pub packet_strided_selects: Vec<[usize; 3]>,
    /// Round-zero groups using the raw input and raw root.
    pub raw_root_groups: usize,
    /// Prefix of packet groups for each complete depth-3/4 visit.
    pub shallow_packet_groups: Vec<usize>,
    /// Groups taken out of the packet family (deep and shallow tables, third level, address
    /// reuse and deep-pointer carries) whatever the family counts and prefixes say. Lets a
    /// per-group choice (e.g. packet records) select any set of groups, not only a suffix.
    pub packet_family_exclude: Vec<usize>,
    /// Depth-3 packet users on the last visit that select three staged fields from scratch.
    pub shallow_scratch_groups: Vec<usize>,
    /// Number of the twelve leaf muxes per user lowered to shared-delta FMAs.
    pub shallow_scratch_fma_leaves: usize,
    /// Low path bits evaluated with a shared multilinear packet polynomial.
    pub shallow_scratch_polynomial_bits: usize,
    /// Evaluate leaves from the oldest path bit and finish with the latest bit.
    pub shallow_scratch_polynomial_early: bool,
    /// Research, off by default: emit affine-packet-address's two inner selects and the
    /// window-flow pointer addend as shared-delta SelectChoices (flow or one multiply_add)
    /// instead of VSELECTs. Changes emission; they return under the alternative-group design.
    pub select_choice_forms: bool,
    /// Prefix of groups reusing an earlier packet load address at each round.
    pub packet_address_reuse_prefix: Option<Vec<usize>>,
    /// Choose the wider flow-select bias at a three-bit tree-pointer entry.
    pub packet_address_flow_bias: bool,
    pub packet_address_full_bias_sites: Vec<(usize, usize)>,
    /// Gather rounds: XOR the deferred hash constant into the value instead of into the
    /// loaded node, `val ^ (node ^ K) = (val ^ K) ^ node` (`R16-gather-xor-reassociation`),
    /// so one XOR instead of two follows the load. Same op count. Default false.
    pub reassociate_gather_xor: bool,
    /// Cached-level leaf pairs (`bits-flow`): build `high` as a broadcast of its node value and
    /// emit the pair delta only for `bits` leaves (`--cached-pair-high broadcast`; 9 lanes and
    /// 2 ops fewer per pair when no `bits` group uses the level). Default false (`sum`): `high =
    /// base + delta`, the form the pinned kernels were built with.
    pub cached_pair_high_broadcast: bool,
    pub deep_pointer_mode: DeepPointerMode,
    /// Number of eligible groups to start carrying at each round. None selects all.
    pub deep_pointer_prefix: Option<Vec<usize>>,
    /// Portably load only the demanded node at selected carried terminal visits.
    /// Each pair is (round, group). Empty preserves the window representation.
    pub deep_pointer_scalar_payload: Vec<[usize; 2]>,
    /// Gather this heap level from a C5-adjusted copy in consumed value storage.
    /// None keeps the ordinary raw-tree or packet path.
    pub encoded_gather_depth: Option<usize>,
    /// Temporarily encode tree words themselves, then restore the complete band.
    pub encoded_gather_in_place: bool,
    /// See [`IndexEarlyTerms`]. Default `None`.
    pub index_early_terms: IndexEarlyTerms,
    /// See [`SelectXorPushdown`]. Default `None`.
    pub select_xor_pushdown: SelectXorPushdown,
}

impl Default for ProblemSpec {
    fn default() -> Self {
        ProblemSpec {
            forest_height: 10,
            n_nodes: 2047,
            batch_size: 256,
            rounds: 16,
            tree_reduce_max_depth: 3,
            enable_debug: false,
            enable_trace_ids: false,
            enable_lazy_partition: false,
            partition_frequency: 1,
            enable_partition_stores: false,
            enable_pseudo_consts: false,
            enable_add_imm: true,
            enable_const_load: true,
            enable_const_alu: true,
            max_alu_depth: None,
            merge_hash_stages: false,
            emit_pause_op: false,
            index_form: IndexForm::ZeroBased,
            prune_dead_index: false,
            values_only: true,
            memory_contract: crate::kernel_builder::memory_contract::benchmark::frame_preserving(),
            cached_select: CachedSelect::Standard,
            select_bit_source: SelectBitSource::Index,
            depth4_select_after_wrap_only: false,
            access_plan: None,
            packet_groups: 0,
            packet_levels: 2,
            packet_records: Vec::new(),
            packet_third_level_groups: None,
            align_packets: false,
            packet_child_first: false,
            packet_strided_selects: Vec::new(),
            raw_root_groups: 0,
            shallow_packet_groups: Vec::new(),
            packet_family_exclude: Vec::new(),
            shallow_scratch_groups: Vec::new(),
            shallow_scratch_fma_leaves: 0,
            shallow_scratch_polynomial_bits: 0,
            shallow_scratch_polynomial_early: true,
            select_choice_forms: false,
            packet_address_reuse_prefix: None,
            packet_address_flow_bias: false,
            packet_address_full_bias_sites: Vec::new(),
            reassociate_gather_xor: false,
            cached_pair_high_broadcast: false,
            deep_pointer_mode: DeepPointerMode::Off,
            deep_pointer_prefix: None,
            deep_pointer_scalar_payload: Vec::new(),
            encoded_gather_depth: None,
            encoded_gather_in_place: false,
            index_early_terms: IndexEarlyTerms::None,
            select_xor_pushdown: SelectXorPushdown::None,
        }
    }
}

fn ordinary_signed_product(record: &PacketRecord) -> bool {
    record.lookup == RecordLookup::Mirrored && record.anchor.is_none()
        && record.anchor_users.is_none() && record.anchor_banks.is_empty()
        && record.anchor_bank_count.is_none() && record.shared.is_none() && record.shared_users.is_none()
        && !record.lease_values && !record.lookbehind
        && record.tree_lease.is_none() && record.tree_resident.is_none() && !record.tree_resident_restore
        && !record.continue_pointer && !record.terminal_two_hop
        && !record.reverse_rows && !record.unit_carry
        && record.signed_revisit_tree_offset.is_none()
}

impl ProblemSpec {
    /// Number of groups (batch_size / VLEN)
    pub fn n_groups(&self) -> usize {
        self.batch_size / VLEN
    }

    /// Number of iterations (ceil(n_groups / 8) so that 1..7 groups still get one iter)
    pub fn n_iters(&self) -> usize {
        let n = self.n_groups();
        if n == 0 {
            0
        } else {
            (n + 7) / 8 // UNROLL = 8; ceiling division
        }
    }

    /// Tree height (forest_height + 1)
    pub fn tree_height(&self) -> usize {
        self.forest_height + 1
    }

    /// Get encoding flags for pseudo-consts
    pub fn encoding_flags(&self) -> ConstEncodingFlags {
        ConstEncodingFlags {
            enable_add_imm: self.enable_add_imm,
            enable_load: self.enable_const_load,
            enable_alu: self.enable_const_alu,
            max_alu_depth: self.max_alu_depth,
        }
    }

    /// True if tree-reduce selection should be used at the given tree depth.
    pub fn use_tree_reduce_at_depth(&self, depth: usize) -> bool {
        depth <= self.tree_reduce_max_depth.min(MAX_TREE_REDUCE_DEPTH) as usize
    }

    /// True if round `rnd`, which visits `tree_depth`, selects its nodes among cached
    /// values instead of gathering them.
    ///
    /// # Arguments
    /// * `rnd` - Round number (0-based).
    /// * `tree_depth` - Depth the indices are at in that round.
    ///
    /// # Returns
    /// `use_tree_reduce_at_depth(tree_depth)`, except that depth 4 is gathered before the
    /// first wrap when `depth4_select_after_wrap_only` is set.
    pub fn selects_cached_level(&self, rnd: usize, tree_depth: usize) -> bool {
        let first_pass = rnd < self.tree_height();
        self.use_tree_reduce_at_depth(tree_depth)
            && !(tree_depth == 4 && self.depth4_select_after_wrap_only && first_pass)
    }

    /// Tree depth visited in round `rnd`: rounds walk down the tree and wrap to the root
    /// after the deepest level.
    pub fn round_depth(&self, rnd: usize) -> usize {
        rnd % self.tree_height()
    }

    /// Whether group `g` takes part in the packet family (`packet_family_exclude`).
    pub(super) fn in_family(&self, g: usize) -> bool {
        !self.packet_family_exclude.contains(&g)
    }

    pub(super) fn shallow_packet_count(&self, rnd: usize, depth: usize) -> usize {
        if matches!(depth, 3 | 4) {
            self.shallow_packet_groups.get(rnd / self.tree_height()).copied().unwrap_or(0)
        } else {
            0
        }
    }

    fn packet_fields(&self) -> [usize; 3] {
        if self.packet_child_first { [2, 0, 1] } else { [0, 1, 2] }
    }

    pub(super) fn deep_packet_table(&self) -> PacketTable {
        PacketTable { depth: 5, levels: self.packet_levels, offset: 0, aligned: self.align_packets, reverse_rows: false, unit_carry: false,
            fields: self.packet_fields(), anchor: None, shared: None, region: crate::types::MemRegion::Indices, lookbehind: false, tree_lease: None, tree_resident_restore: false, pad_stride: None, sparse_pitch: None, bilinear: None, signed_product: None, terminal_two_hop: false, two_hop_stored_prefix: false }
    }

    pub(super) fn shallow_packet_table(&self) -> PacketTable {
        let offset = match (self.packet_groups > 0, self.packet_levels, self.align_packets) {
            (false, _, _) => 0,
            // Preserve the original placement for the default three-word table.
            (true, 2, false) => self.deep_packet_table().read_end().next_multiple_of(VLEN),
            // Only the trailing, unused vload lanes may read into the shallow table.
            (true, _, _) => self.deep_packet_table().stored_words(),
        };
        PacketTable { depth: 3, levels: 2, offset, aligned: false, reverse_rows: false, unit_carry: false, fields: self.packet_fields(), anchor: None, shared: None, region: crate::types::MemRegion::Indices, lookbehind: false, tree_lease: None, tree_resident_restore: false, pad_stride: None, sparse_pitch: None, bilinear: None, signed_product: None, terminal_two_hop: false, two_hop_stored_prefix: false }
    }

    /// The ordinary sibling and descendant layouts that fit the actual input lease.
    /// No group, visit, or address label is supplied by the caller.
    pub(crate) fn ordinary_packet_layouts(&self) -> Vec<Self> {
        use crate::kernel_builder::memory_contract::benchmark::INDICES;
        if !self.values_only
            || !self.memory_contract.may_write(INDICES)
            || self.forest_height >= 31
            || self.batch_size < VLEN
            || self.batch_size % VLEN != 0
        {
            return Vec::new();
        }
        let visits =
            if self.rounds >= 5 && self.forest_height >= 4 { 1 + (self.rounds - 5) / self.tree_height() } else { 0 };
        let mut result = Vec::new();
        for levels in [0, 2, 3] {
            for shallow in [false, true] {
                if (levels == 0 && !shallow) || (shallow && visits == 0) {
                    continue;
                }
                let mut candidate = Self {
                    packet_groups: if levels == 0 { 0 } else { self.n_groups() },
                    packet_levels: levels.max(2),
                    packet_child_first: true,
                    shallow_packet_groups: if shallow { vec![self.n_groups(); visits] } else { Vec::new() },
                    ..self.clone()
                };
                if candidate.check_access_plan().is_err() {
                    continue;
                }
                result.push(candidate.clone());
                if levels == 0 || self.n_nodes != (1usize << (self.forest_height + 1)) - 1 {
                    continue;
                }

                candidate.deep_pointer_mode = DeepPointerMode::WindowFlow;
                if candidate.check_critical_path_options().is_err()
                    || !candidate.deep_pointer_plan().0.iter().flatten().any(|&active| active)
                {
                    continue;
                }
                result.push(candidate.clone());

                let mut prefix = vec![0; self.rounds];
                for round in 1..self.rounds {
                    prefix[round] = self.n_groups();
                    candidate.packet_address_reuse_prefix = Some(prefix.clone());
                    if candidate.check_critical_path_options().is_err() {
                        prefix[round] = 0;
                    }
                }
                if prefix.iter().all(|&n| n == 0) {
                    continue;
                }
                candidate.packet_address_reuse_prefix = Some(prefix);
                candidate.packet_address_flow_bias = true;
                if candidate.check_critical_path_options().is_err() {
                    candidate.packet_address_flow_bias = false;
                }
                result.push(candidate);
            }
        }
        result
    }

    pub(super) fn packet_table(&self, record: &PacketRecord) -> PacketTable {
        let mut table = record.unlinked_table(self.batch_size);
        if let Some(placement) = table.bilinear.as_mut() {
            placement.source_reverse_rows = self.packet_records.iter().any(|source| {
                source.depth.checked_add(2) == Some(record.depth) && source.reverse_rows
            });
        }
        if table.signed_split().is_some() {
            table.region = crate::types::MemRegion::InputStorage { batch_size: self.batch_size };
        }
        table
    }

    pub(super) fn packet_record_at(&self, depth: usize) -> Option<PacketTable> {
        self.packet_records.iter().find(|r| r.depth == depth).map(|r| self.packet_table(r))
    }

    pub(super) fn packet_record_uses(&self, depth: usize, group: usize) -> bool {
        self.packet_records.iter().find(|record| record.depth == depth)
            .is_none_or(|record| record.uses_group(group))
    }

    pub(super) fn packet_record_uses_anchor(&self, depth: usize, group: usize) -> bool {
        self.packet_records.iter().find(|record| record.depth == depth)
            .is_some_and(|record| record.uses_anchor(group))
    }

    pub(super) fn packet_anchor_bank(&self, depth: usize, group: usize) -> Option<usize> {
        self.packet_records.iter().find(|record| record.depth == depth)?
            .anchor_banks.iter().find(|bank| bank.users.contains(&group)).map(|bank| bank.offset)
    }

    pub(super) fn packet_coupled_child(&self, depth: usize) -> bool {
        self.packet_records.iter().find(|record| record.depth == depth)
            .and_then(|record| record.anchor).is_some_and(|anchor| anchor.coupled_child)
    }

    pub(super) fn packet_coupled_child_offset(&self, depth: usize, group: usize) -> Option<usize> {
        let record = self.packet_records.iter().find(|record| record.depth == depth)?;
        record.anchor.filter(|anchor| anchor.coupled_child)?;
        let bank = record.anchor_banks.iter().find(|bank| bank.users.contains(&group))?;
        Some(bank.child_offset.unwrap_or(bank.offset))
    }

    pub(super) fn packet_demanded_views(&self, depth: usize, group: usize) -> bool {
        self.packet_records.iter().find(|record| record.depth == depth)
            .and_then(|record| record.anchor_banks.iter().find(|bank| bank.users.contains(&group)))
            .is_some_and(|bank| bank.demanded_views)
    }

    pub(super) fn packet_paired_anchor_bank(&self, depth: usize, group: usize) -> Option<usize> {
        let record = self.packet_records.iter().find(|record| record.depth == depth)?;
        record.anchor.filter(|anchor| anchor.per_descendant)?;
        record.anchor_banks.iter().find(|bank| bank.users.contains(&group)).map(|bank| bank.offset)
    }

    pub(super) fn shared_record_user(&self, depth: usize, group: usize) -> bool {
        self.packet_records.iter().find(|r| r.depth == depth)
            .and_then(|r| r.shared_users.as_ref())
            .is_none_or(|users| users.contains(&group))
    }

    pub(super) fn packet_group_reads(&self, table: PacketTable, depth: usize, group: usize) -> bool {
        // A family table (deep or shallow) is not filtered by the record users at its depth:
        // beside the family, records and the family serve disjoint groups.
        if !self.is_record_table(table) {
            return true;
        }
        self.packet_record_uses(table.depth, group)
            && (table.shared.is_none() || depth != table.depth + 3 || self.shared_record_user(table.depth, group))
    }

    /// Whether `table` is the packet record table at its depth (not a family table).
    fn is_record_table(&self, table: PacketTable) -> bool {
        self.packet_record_at(table.depth).is_some_and(|record| {
            record.offset == table.offset && record.region == table.region && record.stride() == table.stride()
        })
    }

    /// Match a producer and its consumers inside the same tree visit: a packet record table
    /// if one covers the round, otherwise the packet family (deep or shallow table).
    pub(super) fn packet_visit(&self, rnd: usize) -> Option<(PacketTable, usize, usize)> {
        self.record_visit(rnd).or_else(|| self.family_visit(rnd))
    }

    /// The visit group `g` reads in round `rnd`: the packet record table when one covers the
    /// round and `g` is one of its users, otherwise the packet family's table. Records and the
    /// family may then coexist, with disjoint user groups per depth (`check_packet_records`).
    pub(super) fn packet_visit_for(&self, rnd: usize, g: usize) -> Option<(PacketTable, usize, usize)> {
        let depth = self.round_depth(rnd);
        match self.record_visit(rnd) {
            Some(visit) if self.packet_group_reads(visit.0, depth, g) => Some(visit),
            _ => self.family_visit(rnd).filter(|_| self.in_family(g)),
        }
    }

    /// Table whose packed scalar fields back a terminal scratch readout.
    pub(super) fn shallow_scratch_table(&self, round: usize, group: usize) -> Option<PacketTable> {
        let (table, count, levels) = self.packet_visit_for(round, group)?;
        let record = self.is_record_table(table);
        (group < count
            && levels == 2
            && table.depth == 3
            && table.stride() == 3
            && table.region == crate::types::MemRegion::Indices
            && table.shared.is_none()
            && table.anchor.is_none()
            // The retained setup lanes use dense physical row indexing. Sparse
            // setup blocks carry padding lanes between rows.
            && !table.is_scattered()
            && table.sparse_pitch.is_none()
            && table.tree_lease.is_none()
            && !table.terminal_two_hop
            && !(record && self.family_active()))
            .then_some(table)
    }

    /// The packet record table covering round `rnd`, if any.
    pub(super) fn signed_revisit_table(&self) -> Option<PacketTable> {
        self.packet_records.iter().find_map(|record| record.signed_revisit_table(self.batch_size))
    }

    pub(super) fn record_visit(&self, rnd: usize) -> Option<(PacketTable, usize, usize)> {
        let depth = self.round_depth(rnd);
        for relative in 0..=3 {
            let Some(table) = depth.checked_sub(relative).and_then(|d| self.packet_record_at(d)) else {
                continue;
            };
            if table.shared.is_some() {
                if relative % 2 == 1 || rnd + 1 < self.rounds {
                    return Some((table, self.n_groups(), 4));
                }
            } else if relative == 1 || (relative == 0 && (rnd + 1 < self.rounds || table.terminal_two_hop)) {
                return Some((table, self.n_groups(), 2));
            }
        }
        None
    }

    /// The packet family's table (deep or shallow) covering round `rnd`, if any.
    pub(super) fn family_visit(&self, rnd: usize) -> Option<(PacketTable, usize, usize)> {
        let depth = self.round_depth(rnd);
        for (table, count) in [
            (self.shallow_packet_table(), self.shallow_packet_count(rnd, depth)),
            (self.deep_packet_table(), self.packet_groups),
        ] {
            if count == 0 || !(table.depth..table.depth + table.levels).contains(&depth) {
                continue;
            }
            let parent_round = rnd - (depth - table.depth);
            let levels = table.levels.min(self.rounds - parent_round);
            if levels >= 2 {
                return Some((table, count, levels));
            }
        }
        None
    }

    pub(super) fn packet_strided_parity(&self, round: usize, group: usize) -> Option<usize> {
        self.packet_strided_selects.iter().find_map(|&[r, g, parity]| {
            (r == round && g == group).then_some(parity)
        })
    }

    /// The table an address carry starts from or lands in: the packet family's when the
    /// family is active (records beside it never carry, `check_records_beside_family`),
    /// otherwise the packet record table covering the round.
    pub(super) fn carry_visit(&self, rnd: usize) -> Option<(PacketTable, usize, usize)> {
        if self.family_active() { self.family_visit(rnd) } else { self.packet_visit(rnd) }
    }

    /// Whether the emitted linear carry can replace its tail FMA with FLOW selects.
    pub(crate) fn packet_address_full_bias_eligible(&self, round: usize, group: usize) -> bool {
        round < self.rounds
            && group < self.n_groups()
            && self.in_family(group)
            && self.packet_address_reuse_prefix.as_ref()
                .and_then(|prefix| prefix.get(round))
                .is_some_and(|&count| group < count)
            && (self.packet_visit_for(round, group).is_some_and(|(table, count, _)| {
                self.round_depth(round) == table.depth
                    && group < count
                    && self.packet_group_reads(table, table.depth, group)
                    && !self.packet_record_uses_anchor(table.depth, group)
                    && table.bilinear.is_none()
                    && self.packet_address_reuse_source(round).is_some_and(|(_, source)| {
                        table.depth == source.depth + 2
                            || (table.depth == source.depth + 4
                                && (source.shared.is_some_and(|layout| layout.joint_digit_stride.is_some())
                                    || (source.shared.is_none() && self.packet_visit_for(round - 2, group)
                                        .is_some_and(|(middle, count, _)| group < count && middle.bilinear.is_some()))))
                    })
            }) || (self.carry_visit(round).is_none()
                && self.packet_address_reuse_source(round).is_some_and(|(_, source)| {
                    let depth = self.round_depth(round);
                    if depth == source.depth + 2 {
                        // A raw gather has stride one and uses the same four
                        // biases. Anchored and terminal records have their own carry.
                        self.raw_gather_site(round, group)
                            && !source.terminal_two_hop
                            && source.anchor.is_none_or(|anchor| !anchor.raw_tree)
                    } else {
                        depth == source.depth + 4
                            && source.shared.is_some_and(|layout| layout.joint_digit_stride.is_some())
                    }
                })))
    }

    /// Match a linear packet coordinate within a single tree traversal.
    pub(super) fn packet_address_reuse_source(&self, round: usize) -> Option<(usize, PacketTable)> {
        let prefix = *self.packet_address_reuse_prefix.as_ref()?.get(round)?;
        let depth = self.round_depth(round);
        if prefix == 0 {
            return None;
        }
        // The affine carry needs a linear row stride in each storage region. Ordinary
        // tree-resident rows use the runtime tree pointer as their origin; the record
        // lifetime, overlap, and Tree write permission are validated separately.
        let next = self.carry_visit(round);
        if next
            .is_some_and(|(table, count, _)| table.depth != depth || prefix > count
                || table.tree_lease.is_some_and(|lease| !lease.tree_first)
                || (table.is_tree_resident() && !table.is_linear_tree_carry())
                || table.bilinear.is_some())
        {
            return None;
        }
        (round - depth..round).rev().find_map(|prior| {
            let (old, eligible, levels) = self.carry_visit(prior)?;
            // Every carried group must have read that very table at the prior visit, or it
            // has no address to carry (a record user beside the family reads another table).
            let read_old = (0..prefix).filter(|&g| self.in_family(g)).all(|g| self.packet_visit_for(prior, g).is_some_and(|(t, _, _)| {
                t.depth == old.depth && t.offset == old.offset && t.region == old.region
                    && self.packet_group_reads(t, t.depth, g)
            }));
            // The joint four-level readout saves its digit at the intermediate
            // lookup. A per-group level cap or shared-user filter can suppress it.
            let joint_digit_available = old.shared.is_none_or(|layout| layout.joint_digit_stride.is_none())
                || (0..prefix).filter(|&g| self.in_family(g)).all(|g| {
                    self.packet_visit_for(prior + 2, g).is_some_and(|(t, count, used)| {
                        t.depth == old.depth && t.offset == old.offset && t.region == old.region
                            && g < count && self.packet_levels_for_group(used, g) > 2
                            && self.packet_group_reads(t, t.depth + 2, g)
                            && self.shared_record_user(t.depth, g)
                    })
                });
            // A signed descendant pointer is not a linear coordinate. Its
            // unchanged parent pointer can reach the next linear record.
            let through_bilinear = levels == 2 && prior + 4 == round && !self.family_active()
                && old.shared.is_none() && next.is_some_and(|(target, _, _)| {
                    (0..prefix).all(|g| self.packet_visit_for(round, g).is_some_and(|(table, count, _)| {
                        g < count && table.depth == target.depth && table.offset == target.offset && table.region == target.region
                            && self.packet_group_reads(table, table.depth, g)
                            && !self.packet_record_uses_anchor(table.depth, g)
                    }))
                })
                && (0..prefix).all(|g| self.packet_visit_for(prior + 2, g).is_some_and(|(table, count, _)| {
                    g < count && table.depth == old.depth + 2 && self.packet_group_reads(table, table.depth, g)
                        && table.bilinear.is_some_and(|layout| {
                            layout.source_offset == old.offset && layout.source_stride == old.stride()
                        })
                }));
            (self.round_depth(prior) == old.depth && (prior + levels == round || through_bilinear)
                && old.carry_scale_terms(next.map_or(1, |(table, _, _)| table.signed_stride()), round - prior).is_some()
                && prefix <= eligible && read_old && joint_digit_available
                && old.tree_lease.is_none_or(|lease| lease.tree_first)
                && (!old.is_tree_resident() || old.tree_resident_restore || old.is_linear_tree_carry())
                && old.bilinear.is_none())
                .then_some((prior, old))
        })
    }

    pub(super) fn packet_levels_for_group(&self, levels: usize, group: usize) -> usize {
        if self.packet_third_level_groups.is_some_and(|limit| group >= limit) {
            levels.min(2)
        } else {
            levels
        }
    }

    /// How group `g` fetches its node in round `rnd`, which visits `tree_depth`.
    ///
    /// # Returns
    /// The plan's entry when `access_plan` is set. Otherwise the flag-driven choice shared by
    /// every group: `Gather` unless `selects_cached_level`, then `Standard` or the bit-driven
    /// encoding of `cached_select`.
    pub fn access_encoding(&self, rnd: usize, tree_depth: usize, g: usize) -> AccessEncoding {
        if !self.packet_records.is_empty() && self.record_visit(rnd)
            .is_some_and(|(table, _, _)| self.packet_group_reads(table, tree_depth, g))
        {
            return AccessEncoding::Gather;
        }
        if g < self.shallow_packet_count(rnd, tree_depth) && self.in_family(g) {
            return AccessEncoding::Gather;
        }
        if let Some(plan) = &self.access_plan {
            return plan[rnd][g];
        }
        if !self.selects_cached_level(rnd, tree_depth) {
            return AccessEncoding::Gather;
        }
        match self.cached_select {
            CachedSelect::Standard => AccessEncoding::Standard,
            CachedSelect::Bits => AccessEncoding::Bits,
            CachedSelect::BitsFlow => AccessEncoding::BitsFlow,
            CachedSelect::Mobius => AccessEncoding::Mobius,
        }
    }

    /// True if some group in some round fetches tree level `tree_depth` with `encoding`.
    pub fn uses_access(&self, tree_depth: usize, encoding: AccessEncoding) -> bool {
        (0..self.rounds).any(|r| {
            self.round_depth(r) == tree_depth
                && (0..self.n_groups()).any(|g| self.access_encoding(r, tree_depth, g) == encoding)
        })
    }

    /// True if round `rnd` is in the first pass down the tree: rounds 0 to `forest_height`,
    /// i.e. up to and including the first wrap round. Relies on round 0 being at depth 0
    /// (`round_depth`), which `check_critical_path_options` asserts.
    pub fn is_first_pass_round(&self, rnd: usize) -> bool {
        rnd <= self.forest_height
    }

    /// True if `R18-select-xor-pushdown` applies to a group fetching its node with `mode` in
    /// round `rnd` at `tree_depth`: the option covers the round (`FirstPass`: first pass only)
    /// and the top of the group's select tree is a SelectChoice (`BitsFlow` from depth 1,
    /// `Bits` from depth 2). The emitter and `check_critical_path_options` both use this.
    pub fn select_xor_pushdown_applies(&self, rnd: Option<usize>, tree_depth: usize, mode: CachedSelect) -> bool {
        let round_ok = match self.select_xor_pushdown {
            SelectXorPushdown::None => false,
            SelectXorPushdown::FirstPass => rnd.map_or(false, |r| self.is_first_pass_round(r)),
            SelectXorPushdown::All => true,
        };
        round_ok
            && tree_depth >= 1
            && (mode == CachedSelect::BitsFlow || (mode == CachedSelect::Bits && tree_depth >= 2))
    }

    /// The record table whose address group `group` continues from in `round` (part B of the
    /// chain): a `continue_pointer` record two levels up, visited two rounds earlier by this
    /// group, with `round` a raw gather.
    pub(super) fn record_pointer_source(&self, round: usize, group: usize) -> Option<PacketTable> {
        let depth = self.round_depth(round).checked_sub(2)?;
        let record = self.packet_records.iter().find(|r| r.depth == depth && r.continue_pointer)?;
        let table = self.packet_table(record);
        (round >= 2 && self.round_depth(round - 2) == depth
            && self.packet_group_reads(table, depth, group)
            && self.raw_gather_site(round, group))
            .then_some(table)
    }

    /// Gather operands that come directly from a tree lookup instead of a packet.
    /// The same predicate drives representation validation and discovery.
    pub(crate) fn raw_gather_site(&self, round: usize, group: usize) -> bool {
        let depth = self.round_depth(round);
        self.access_encoding(round, depth, group) == AccessEncoding::Gather
            && !self.packet_visit_for(round, group).is_some_and(|(table, count, levels)| {
                group < count && depth < table.depth + self.packet_levels_for_group(levels, group)
                    && self.packet_group_reads(table, depth, group)
            })
    }

    /// Find gather suffixes that can discard their mirrored index on exit.
    ///
    /// Every selected group stays in the same representation until wrap or the
    /// end of a values-only build. Candidate starts can overlap; selection
    /// visits earlier starts first and skips groups already covered.
    pub fn deep_pointer_plan(&self) -> (Vec<Vec<bool>>, Vec<usize>, Vec<usize>) {
        let mut available = vec![0; self.rounds];
        let mut chosen = vec![0; self.rounds];
        if self.deep_pointer_mode == DeepPointerMode::Off {
            return (Vec::new(), available, chosen);
        }
        let mut active = vec![vec![false; self.n_groups()]; self.rounds];
        let first_depth = self.deep_pointer_mode.window_lane().map_or(1, |lane| {
            (lane + 1).next_power_of_two().ilog2() as usize
        });
        for start in 0..self.rounds {
            let depth = self.round_depth(start);
            let end = (start + self.tree_height() - depth).min(self.rounds);
            if depth < first_depth || end - start < 2 {
                continue;
            }
            let cap = self.deep_pointer_prefix.as_ref().map_or(self.n_groups(), |p| p[start]);
            for group in 0..self.n_groups() {
                // A group outside the packet family has no family address to carry from.
                let legal = (self.in_family(group) || self.record_pointer_source(start, group).is_some())
                    && (start..end).all(|round| self.raw_gather_site(round, group));
                if !legal {
                    continue;
                }
                available[start] += 1;
                if chosen[start] < cap && !active[start][group] {
                    for row in &mut active[start..end] {
                        row[group] = true;
                    }
                    chosen[start] += 1;
                }
            }
        }
        (active, available, chosen)
    }

    /// Reject critical-path rewrite options (docs/CRITICAL_PATH.md) that would be silent
    /// no-ops for this problem, so a direct Rust caller gets the same errors as the CLI.
    ///
    /// # Returns
    /// `Err` naming the option when `index_early_terms` is set without the mirrored index;
    /// when `select_xor_pushdown` is set but no group in any round it covers has a
    /// SelectChoice at the top of its select tree (e.g. `standard` or `mobius` cached select,
    /// or `bits` only at depth 1); when `reassociate_gather_xor` is set but no group ever
    /// gathers.
    pub fn check_critical_path_options(&self) -> Result<(), String> {
        // `is_first_pass_round` counts the first pass from round 0 at depth 0.
        assert_eq!(self.round_depth(0), 0, "round 0 must visit depth 0 (the root)");
        // Partition stores address the extra room through header word 7, which on the frozen
        // 7-word image is the first tree node, and that image has no extra room at all.
        let extra = crate::kernel_builder::memory_contract::benchmark::EXTRA_ROOM;
        if self.enable_partition_stores && !self.memory_contract.may_borrow(extra) {
            return Err(format!(
                "enable_partition_stores stores through extra_room_p (header word 7) into the \
                 extra room, which memory contract '{}' does not allow or which has no words on its layouts \
                 ({:?}); use a contract on layouts=local8",
                self.memory_contract.name, self.memory_contract.layouts
            ));
        }
        if self.encoded_gather_in_place && self.encoded_gather_depth.is_none() {
            return Err("encoded_gather_in_place requires encoded_gather_depth".into());
        }
        if let Some(depth) = self.encoded_gather_depth {
            let width = 1usize.checked_shl(depth.try_into().unwrap_or(u32::MAX)).unwrap_or(0);
            if depth == 0 || depth > self.forest_height || width < VLEN || (!self.encoded_gather_in_place && width > self.batch_size)
                || width.checked_mul(2).is_none_or(|end| end - 1 > self.n_nodes)
                || self.enable_partition_stores || self.enable_lazy_partition
            {
                return Err("encoded_gather_depth needs a complete vector-aligned nonroot level fitting ordinary value storage".into());
            }
            let active = (0..self.rounds).any(|r| self.round_depth(r) == depth
                && (0..self.n_groups()).any(|g| self.raw_gather_site(r, g)));
            if !active {
                return Err("encoded_gather_depth has no raw gather consumers".into());
            }
        }
        if let Some(prefix) = &self.deep_pointer_prefix {
            if self.deep_pointer_mode == DeepPointerMode::Off
                || prefix.len() != self.rounds
                || prefix.iter().any(|&count| count > self.n_groups())
            {
                return Err("deep_pointer_prefix requires an active mode and one valid group count per round".into());
            }
        }
        if self.deep_pointer_mode != DeepPointerMode::Off {
            if !self.values_only || self.index_form != IndexForm::Mirrored
                || self.enable_partition_stores || self.enable_lazy_partition || self.enable_trace_ids
            {
                return Err("deep pointer mode needs untraced values-only mirrored traversal without partitioning".into());
            }
            if self.batch_size == 0
                || self.forest_height >= 31
                || self.n_nodes != (1usize << (self.forest_height + 1)) - 1
            {
                return Err("deep pointer mode needs the complete tree and a nonempty batch".into());
            }
        }

        if !self.deep_pointer_scalar_payload.is_empty() {
            let (active, _, _) = self.deep_pointer_plan();
            let mut seen = std::collections::BTreeSet::new();
            for &[round, group] in &self.deep_pointer_scalar_payload {
                let carries = |r: usize| {
                    active.get(r).and_then(|groups| groups.get(group)).copied() == Some(true)
                };
                if self.deep_pointer_mode != DeepPointerMode::WindowFlow
                    || round == 0
                    || !carries(round)
                    || !carries(round - 1)
                    || self.round_depth(round) + 1 != self.tree_height()
                    || !seen.insert((round, group))
                {
                    return Err("deep_pointer_scalar_payload needs distinct portable carried leaf visits".into());
                }
            }
        }

        if let Some(prefix) = &self.packet_address_reuse_prefix {
            let (active, _, _) = self.deep_pointer_plan();
            let ordinary_pointer = matches!(
                self.deep_pointer_mode,
                DeepPointerMode::Window | DeepPointerMode::WindowFlow | DeepPointerMode::Window7 | DeepPointerMode::Window8 | DeepPointerMode::Scalar
            );
            if self.index_form != IndexForm::Mirrored || self.enable_lazy_partition
                || self.enable_partition_stores || self.enable_trace_ids
                || prefix.len() != self.rounds
                || prefix.iter().enumerate().any(|(round, &count)| {
                    if count == 0 {
                        return false;
                    }
                    if count > self.n_groups() || self.packet_address_reuse_source(round).is_none() {
                        return true;
                    }
                    self.carry_visit(round).is_none() && (
                        // Groups outside the family never carry (`in_family` in the emitter).
                        !ordinary_pointer || (0..count).filter(|&group| self.in_family(group)).any(|group| {
                            !active[round][group] || active[round - 1][group]
                        })
                    )
                })
            {
                return Err("packet_address_reuse_prefix needs untraced mirrored traversal and groups with a compatible linear source at the next linear packet or deep pointer start".into());
            }
        }

        if self.packet_address_flow_bias
            && !self.packet_address_reuse_prefix.as_ref().is_some_and(|prefix| {
                prefix.iter().enumerate().any(|(round, &count)| {
                    count != 0 && self.carry_visit(round).is_none()
                        && self.packet_address_reuse_source(round).is_some_and(|(_, table)| {
                            self.round_depth(round) == table.depth + 3
                        })
                })
            })
        {
            return Err("packet_address_flow_bias needs a three-bit packet-to-tree address carry".into());
        }

        for &(round, group) in &self.packet_address_full_bias_sites {
            if !self.packet_address_full_bias_eligible(round, group) {
                return Err(format!("packet address full bias needs an eligible index-backed carry at {round}/{group}"));
            }
        }

        // A final-only rewrite has no live site when the output contract drops indices.
        // It is safe to reuse a full-output plan with that contract.
        let dead_final = self.values_only && self.index_early_terms == IndexEarlyTerms::Final;
        if !dead_final && self.index_early_terms != IndexEarlyTerms::None && self.index_form != IndexForm::Mirrored {
            return Err("index_early_terms (--index-early-terms) needs index_form = Mirrored \
                        (--index-form mirrored); otherwise it is ignored"
                .to_string());
        }
        // The early form needs an index update `n' = madd(n, 2, bit)` of a known index: the
        // round before is at depth >= 1 and is not the wrap round (which resets the index).
        let madd_update = |rnd: usize| {
            let d = self.round_depth(rnd);
            d >= 1 && d != self.forest_height
        };
        // `final`: the final index store after such an update (none with values_only, which
        // drops the index store). `first-gather`: also a group's first gather after a round in
        // which it did not gather, when that round's update is such an update.
        let final_applies = !self.values_only && self.rounds > 0 && madd_update(self.rounds - 1);
        let first_gather_applies = (1..self.rounds).any(|r| {
            let (d, dp) = (self.round_depth(r), self.round_depth(r - 1));
            madd_update(r - 1)
                && (0..self.n_groups()).any(|g| {
                    self.access_encoding(r, d, g) == AccessEncoding::Gather
                        && self.access_encoding(r - 1, dp, g) != AccessEncoding::Gather
                })
        });
        let early_applies = self.values_only || match self.index_early_terms {
            IndexEarlyTerms::None => true,
            IndexEarlyTerms::Final => final_applies,
            IndexEarlyTerms::FirstGather => final_applies || first_gather_applies,
        };
        if !early_applies {
            return Err(format!(
                "index_early_terms = {:?} (--index-early-terms) applies to no op of this kernel: the final index \
                 store needs a last round at depth >= 1 that is not the wrap round{}; \
                 otherwise it is ignored",
                self.index_early_terms,
                if self.index_early_terms == IndexEarlyTerms::FirstGather {
                    ", and no group gathers right after such a round without gathering in it"
                } else {
                    ""
                }
            ));
        }
        let any = |pred: &dyn Fn(usize, usize, AccessEncoding) -> bool| {
            (0..self.rounds).any(|r| {
                let d = self.round_depth(r);
                (0..self.n_groups()).any(|g| pred(r, d, self.access_encoding(r, d, g)))
            })
        };
        if self.select_xor_pushdown != SelectXorPushdown::None
            && !any(&|r, d, e| e.cached_select().map_or(false, |m| self.select_xor_pushdown_applies(Some(r), d, m)))
        {
            return Err(format!(
                "select_xor_pushdown = {:?} (--select-xor-pushdown) applies to no round of this kernel: it needs a \
                 select tree whose top is a SelectChoice (bits-flow from depth 1, bits from depth 2){}; otherwise \
                 it is ignored",
                self.select_xor_pushdown,
                if self.select_xor_pushdown == SelectXorPushdown::FirstPass { " in the first pass" } else { "" }
            ));
        }
        if self.reassociate_gather_xor && !any(&|_, _, e| e == AccessEncoding::Gather) {
            return Err("reassociate_gather_xor (--reassociate-gather-xor) applies to gather rounds and this kernel \
                        has none; otherwise it is ignored"
                .to_string());
        }
        Ok(())
    }

    /// Check `access_plan` against the problem shape: one row per round, one entry per group,
    /// and every entry available at its round's depth (`AccessEncoding::check_plannable`).
    ///
    /// # Returns
    /// `Ok(())` when there is no plan or it is valid, else a message naming the first bad entry.
    pub fn check_access_plan(&self) -> Result<(), String> {
        // Packet eligibility consults round/group access choices, so check the
        // complete plan shape before any packet validation can read them.
        if let Some(plan) = &self.access_plan {
            if plan.len() != self.rounds {
                return Err(format!(
                    "emission plan has {} rounds, the kernel has {}",
                    plan.len(),
                    self.rounds
                ));
            }
            for (rnd, row) in plan.iter().enumerate() {
                if row.len() != self.n_groups() {
                    return Err(format!(
                        "emission plan round {} has {} groups, the kernel has {}",
                        rnd,
                        row.len(),
                        self.n_groups()
                    ));
                }
            }
        }
        self.check_packet_records()?;
        if self.raw_root_groups > self.n_groups() || (self.rounds == 0 && self.raw_root_groups > 0) {
            return Err("raw_root_groups requires a round and must fit the batch group count".into());
        }
        if !matches!(self.packet_levels, 2 | 3) {
            return Err("packet_levels requires 2 or 3".into());
        }
        if self.packet_third_level_groups.is_some_and(|count| self.packet_levels != 3 || count > self.n_groups()) {
            return Err(format!("packet_third_level_groups requires packet_levels=3 and a count from 0 to {}", self.n_groups()));
        }
        if let Some(g) = self.shallow_scratch_groups.iter().find(|&&g| !self.in_family(g)) {
            return Err(format!("shallow_scratch_groups names group {g}, which packet_family_exclude removes from the family"));
        }
        if !matches!(self.shallow_scratch_polynomial_bits, 0 | 2 | 3)
            || (self.shallow_scratch_polynomial_bits != 0
                && (self.shallow_scratch_groups.is_empty() || self.shallow_scratch_fma_leaves != 0))
        {
            return Err("terminal scratch polynomial needs two or three path bits, selected groups, and no leaf override".into());
        }
        if !self.shallow_scratch_groups.is_empty() {
            let last_visit = self.rounds.saturating_sub(1) / self.tree_height();
            let last_packet = last_visit * self.tree_height() + 3;
            if self.shallow_scratch_groups.iter().any(|&group|
                self.packet_strided_parity(last_packet + 1, group).is_some()
            ) {
                return Err("a terminal scratch-selected packet has no vector loads for a strided child readout".into());
            }
            if last_visit == 0 || self.forest_height < 4 || last_packet + 2 != self.rounds
                || self.select_bit_source != SelectBitSource::Path
                || self.shallow_scratch_fma_leaves > 12
                || self.shallow_scratch_groups.iter().any(|&group| self.shallow_scratch_table(last_packet, group).is_none())
            {
                return Err("shallow scratch selection needs a terminal packed D3/D4 packet visit, path bits, and valid group and leaf choices".into());
            }
        }

        if self.packet_family_exclude.iter().any(|&g| g >= self.n_groups())
            || self.packet_family_exclude.iter().collect::<std::collections::BTreeSet<_>>().len() != self.packet_family_exclude.len()
        {
            return Err(format!("packet_family_exclude needs distinct groups below {}", self.n_groups()));
        }
        if !self.shallow_packet_groups.is_empty() {
            let visits = if self.rounds >= 5 && self.forest_height >= 4 {
                1 + (self.rounds - 5) / self.tree_height()
            } else { 0 };
            if self.shallow_packet_groups.len() != visits ||
                self.shallow_packet_groups.iter().any(|&n| n > self.n_groups()) {
                return Err(format!("shallow_packet_groups requires {visits} counts from 0 to {}", self.n_groups()));
            }
            if self.shallow_packet_groups.iter().any(|&n| n > 0) {
                let required = self.shallow_packet_table().read_end().next_multiple_of(VLEN);
                if self.n_nodes < 31 || self.batch_size < required || self.batch_size % VLEN != 0 || self.enable_partition_stores {
                    return Err(format!("shallow packets require 31 tree nodes, {required} index words, an aligned batch and no partition stores"));
                }
            }
        }
        if self.packet_groups > 0 {
            if self.packet_groups > self.n_groups() {
                return Err(format!("packet_groups exceeds the {} vector groups", self.n_groups()));
            }
            let table = self.deep_packet_table();
            let max_depth = table.depth + table.levels - 1;
            if self.forest_height < max_depth || self.n_nodes < table.tree_end() || self.rounds <= max_depth {
                return Err(format!("packet_groups requires a complete depth-{} to {max_depth} band (height >= {max_depth}, n_nodes >= {}, rounds >= {})", table.depth, table.tree_end(), max_depth + 1));
            }
            let required = table.read_end().next_multiple_of(VLEN);
            if self.batch_size < required || self.batch_size % VLEN != 0 {
                return Err(format!("packet_groups requires at least {required} index words and a vector-aligned batch"));
            }
            // Packet reads still consume the staging stores when the final index output is dead.
            if self.enable_partition_stores {
                return Err("packet_groups is incompatible with partition stores".into());
            }
        }
        let mut strided_sites = std::collections::HashSet::new();
        for &[round, group, parity] in &self.packet_strided_selects {
            if !strided_sites.insert((round, group)) {
                return Err(format!("duplicate demanded packet site {round}/{group}"));
            }
            let eligible = parity <= 2 && round > 0 && round < self.rounds
                && self.packet_visit_for(round, group).is_some_and(|(table, count, levels)| {
                    if let Some(layout) = table.shared.filter(|l| l.uses_signed_lookup()) {
                        if !layout.validate() { return false; }
                        let relative = self.round_depth(round).checked_sub(table.depth);
                        let [_, left, right] = layout.child_fields(relative == Some(3));
                        return group < count && self.packet_group_reads(table, table.depth, group)
                            && matches!(relative, Some(1 | 3))
                            && matches!((left, right), (0, 1) | (6, 7));
                    }
                    self.round_depth(round) == table.depth + 1
                        && group < count
                        && self.packet_levels_for_group(levels, group) == 2
                        && self.packet_group_reads(table, table.depth, group)
                        && table.shared.is_none()
                        // Anchor words are read by ALU ops right after each packet load, which
                        // packet_select::scratch_edges orders before the next overlapping load;
                        // an anchor bank reads the whole packet vector and cannot overlap.
                        && (table.anchor.is_none() || self.packet_anchor_bank(table.depth, group).is_none())
                        && matches!((table.read_prefix() + table.field(1), table.read_prefix() + table.field(2)),
                            (0, 1) | (6, 7))
                });
            if !eligible {
                return Err(format!("packet_strided_select needs a two-level child-first packet at {round}/{group} and parity 0, 1 or 2"));
            }
        }
        let Some(plan) = &self.access_plan else {
            return Ok(());
        };
        for (rnd, row) in plan.iter().enumerate() {
            let depth = self.round_depth(rnd);
            for (g, encoding) in row.iter().enumerate() {
                encoding
                    .check_plannable(depth)
                    .map_err(|e| format!("emission plan round {} (depth {}) group {}: {}", rnd, depth, g, e))?;
            }
        }
        Ok(())
    }

    /// Whether the packet family (deep or shallow tables) is in use.
    pub(super) fn family_active(&self) -> bool {
        self.packet_groups != 0 || self.shallow_packet_groups.iter().any(|&n| n > 0)
    }

    /// Packet records beside the packet family, as leases on index storage and on groups:
    /// 1. every record lists its users explicitly, and no user also reads a family table at a
    ///    depth the record covers (one table per group and visit);
    /// 2. no record user carries a family address (`packet_address_reuse_prefix`, deep
    ///    pointers), since carries are defined on the family's address spaces;
    /// 3. the word range each record table stores or reads is disjoint from the ranges the
    ///    family tables store or read (index storage is shared, the tables are written at entry
    ///    and live for the whole kernel, so their time windows always overlap).
    ///
    /// The Values tenants are covered elsewhere: anchor banks are checked against every record
    /// table in `check_packet_anchor_banks` (and the family lives in Indices only), and the R7
    /// grandchild bank's windows are chosen by `packet-grandchild-bank` with a physical lease
    /// check against every memory op of the program, record setup stores included.
    fn check_records_beside_family(&self) -> Result<(), String> {
        let deep = (self.packet_groups > 0).then(|| self.deep_packet_table());
        let shallow = self.shallow_packet_groups.iter().any(|&n| n > 0).then(|| self.shallow_packet_table());
        // Stored words run to offset + stored_words; reads to read_end. Take the larger end.
        let family_range = |t: PacketTable| {
            (t.start_offset().max(0) as usize, t.read_end().max(t.offset + t.stored_words()))
        };
        let family_ranges: Vec<(usize, usize)> = deep.into_iter().chain(shallow).map(family_range).collect();
        let max_shallow = self.shallow_packet_groups.iter().copied().max().unwrap_or(0);
        let carried = |g: usize| self.in_family(g) && (
            self.packet_address_reuse_prefix.as_ref().is_some_and(|p| p.iter().any(|&n| g < n))
                || self.deep_pointer_prefix.as_ref().is_some_and(|p| p.iter().any(|&n| g < n)));
        for record in &self.packet_records {
            let Some(users) = record.users.as_deref() else {
                return Err(format!("packet record at depth {} beside the packet family needs explicit users", record.depth));
            };
            let table = self.packet_table(record);
            let covered = record.depth..record.depth + table.levels;
            for &g in users {
                let in_deep = self.in_family(g) && deep.is_some_and(|t| g < self.packet_groups
                    && covered.clone().any(|d| (t.depth..t.depth + self.packet_levels_for_group(t.levels, g)).contains(&d)));
                let in_shallow = self.in_family(g) && shallow.is_some_and(|t| g < max_shallow
                    && covered.clone().any(|d| (t.depth..t.depth + t.levels).contains(&d)));
                if in_deep || in_shallow {
                    return Err(format!("group {g} reads both a packet record and a family table at depth {}", record.depth));
                }
                if carried(g) {
                    return Err(format!("group {g} uses a packet record at depth {} and a family address carry", record.depth));
                }
            }
            if table.region != crate::types::MemRegion::Indices && !record.lease_values {
                return Err("packet record beside the family must live in index storage or leased values".into());
            }
            let (lo, hi) = family_range(table);
            if let Some(&(a, b)) = family_ranges.iter().find(|&&(a, b)| lo < b && a < hi) {
                return Err(format!("packet record at depth {} words [{lo}, {hi}) overlap a family table [{a}, {b})", record.depth));
            }
        }
        Ok(())
    }

    /// A record table resident in tree memory (`PacketRecord::tree_resident`) overwrites tree
    /// words for good. Legal only when the contract may write the tree, and only over words
    /// nothing reads after the table's setup: every visit to a level the table covers is
    /// served without a raw tree read, every earlier setup that reads those words is emitted
    /// before this one, and no encoded gather stages that level.
    fn check_tree_resident_record(&self, index: usize, record: &PacketRecord, table: PacketTable) -> Result<(), String> {
        use crate::kernel_builder::memory_contract::benchmark::TREE;
        if record.tree_resident_restore {
            if !self.memory_contract.may_borrow(TREE) || table.stride() != 3
                || record.anchor.is_some()
                || record.bilinear.is_some() || record.terminal_two_hop
            {
                return Err("restored tree packet needs a borrowable three-word record band".into());
            }
        } else if !self.memory_contract.may_write(TREE) {
            return Err(format!(
                "tree-resident packet record at depth {} overwrites the tree; the memory contract does not allow it \
                 (use the graded contract)", record.depth));
        }
        if record.offset != 0 || record.lease_values || record.tree_lease.is_some() || record.lookbehind
            || record.shared.is_some()
        {
            return Err(format!("tree-resident packet record at depth {} must have offset 0 and no lease, \
                lookbehind or shared layout", record.depth));
        }
        let lo = table.offset;
        if lo >= self.n_nodes || table.read_end() > self.n_nodes {
            return Err(format!("tree-resident packet record at depth {} reads past the tree", record.depth));
        }
        if table.relocated_restore() {
            let source = table.heap_source_offset();
            let source_read_end = source + table.stored_words() + crate::types::VLEN - table.stride();
            if lo < source_read_end && source < table.read_end() {
                return Err("relocated restored packet overlaps the original packet window".into());
            }
            if record.lookup != RecordLookup::Mirrored {
                return Err("relocated restored packet needs a mirrored lookup".into());
            }
            // The source setup loads retain their original heap addresses. Audit
            // actual destination observers after emission, including vector tails
            // and the full windows of other record tables.
            return Ok(());
        }
        // Words past the table's own levels may only be padding, written back unchanged.
        let written = lo + table.stored_words();
        if (table.level_limit().max(lo)..written).any(|heap| !table.writes_through(heap - lo)) {
            return Err(format!("tree-resident packet record at depth {} writes record words past its levels",
                record.depth));
        }
        let hi = written.min(table.level_limit());
        let level = |depth: usize| ((1usize << depth) - 1, (1usize << (depth + 1)) - 1);
        let overlaps = |(a, b): (usize, usize)| a < hi && lo < b;
        for rnd in 0..self.rounds {
            let depth = self.round_depth(rnd);
            if !overlaps(level(depth)) {
                continue;
            }
            for g in 0..self.n_groups() {
                if self.raw_gather_site(rnd, g) {
                    return Err(format!(
                        "tree-resident packet record at depth {} covers heap [{lo}, {hi}), which round {rnd} \
                         group {g} still gathers from", record.depth));
                }
            }
        }
        if self.encoded_gather_depth.is_some_and(|depth| overlaps(level(depth))) {
            return Err(format!("tree-resident packet record at depth {} covers the encoded gather level", record.depth));
        }
        for later in &self.packet_records[index + 1..] {
            let source = self.packet_table(later);
            let parents = 1usize << source.depth;
            let band = (parents - 1, parents - 1 + source.record_words() * parents);
            if overlaps(band) {
                return Err(format!(
                    "packet record at depth {} reads tree words that the tree-resident record at depth {} \
                     overwrites; list the tree-resident record after it", later.depth, record.depth));
            }
        }
        Ok(())
    }

    /// A bilinear record table (`PacketRecord::bilinear`, chain part C): placed around its
    /// grandparent table, so it needs that table (same region, no split lease), every user of
    /// it to read that table too, records that fit the region without overlapping each other
    /// or the grandparent's, and stored blocks that touch no other table's words.
    fn check_bilinear_record(&self, record: &PacketRecord, table: PacketTable, capacity: usize) -> Result<(), String> {
        let placement = record.bilinear.unwrap();
        let fail = |why: &str| Err(format!("bilinear packet record at depth {}: {why}", record.depth));
        let Some(source) = self.packet_records.iter().find(|r| r.depth + 2 == record.depth) else {
            return fail("needs a packet record two levels up");
        };
        let source_table = self.packet_table(source);
        if self.family_active() {
            return fail("not beside the packet family");
        }
        if record.shared.is_some() || record.lookbehind || record.tree_lease.is_some() || record.tree_resident.is_some()
            || record.lookup != RecordLookup::Mirrored || record.anchor_users.is_some()
            || source.shared.is_some() || source.lookbehind || source.tree_lease.is_some()
            || source.tree_resident.is_some() || source.bilinear.is_some() || source.lease_values != record.lease_values
            || record.signed_product.is_some()
            || source.anchor.is_some_and(|anchor| anchor.target_depth == record.depth)
        {
            return fail("needs plain mirrored records here and two levels up, in the same region, with no anchor into it");
        }
        if placement.source_offset != source_table.offset || placement.source_stride != source_table.stride()
            || placement.source_signed_product != source_table.signed_product
        {
            return fail("source geometry must name the record table two levels up");
        }
        if (0..self.n_groups()).any(|g| record.uses_group(g) && !source.uses_group(g)) {
            return fail("every user must also read the table two levels up (its address is the base)");
        }
        self.check_scattered_record(record, table, capacity)
    }

    fn check_signed_product_record(&self, record: &PacketRecord, table: PacketTable, capacity: usize) -> Result<(), String> {
        let placement = record.signed_product.unwrap();
        let child = self.packet_records.iter().find(|r| r.depth == record.depth + 2);
        let incoming_anchor = self.packet_records.iter().any(|r| r.anchor.is_some_and(|a| a.target_depth == record.depth));
        if !ordinary_signed_product(record) || self.family_active() || incoming_anchor
            || self.deep_pointer_mode != DeepPointerMode::Off
            || self.encoded_gather_depth.is_some() || self.packet_address_reuse_prefix.is_some()
            || placement.pitch == 0 || placement.pitch > capacity || !placement.pitch.is_multiple_of(VLEN)
            || child.is_none_or(|r| !ordinary_signed_product(r)
                || r.bilinear.is_none_or(|p| p.source_signed_product != Some(placement)))
        {
            return Err(format!("signed-product parent at depth {} needs a plain relative child and disjoint index storage", record.depth));
        }
        if let Some((pitch, tree_offset)) = table.signed_split() {
            use crate::kernel_builder::memory_contract::{
                benchmark::{INDICES, TREE},
                FinalRule,
            };
            let disposable = |region: &str| {
                self.memory_contract.may_write(region)
                    && self.memory_contract.rule(region).is_some_and(|rule| rule.final_rule == FinalRule::MayOverwrite)
            };
            if !disposable(TREE)
                || !disposable(INDICES)
                || record.depth != 3
                || self.packet_records.len() != 2
                // Keep Tree[0] outside the staged blocks: the frozen header's
                // last physical lane can alias it.
                || tree_offset == 0 || !tree_offset.is_multiple_of(VLEN)
                || tree_offset.checked_add(pitch).is_none_or(|end| end > self.n_nodes)
            {
                return Err("split signed product needs two aligned prefix tiles in disposable Tree and Indices".into());
            }
        }
        self.check_scattered_record(record, table, capacity)
    }

    fn check_scattered_record(&self, record: &PacketRecord, table: PacketTable, capacity: usize) -> Result<(), String> {
        let name = if record.bilinear.is_some() { "bilinear" } else { "signed-product" };
        let fail = |why: &str| Err(format!("{name} packet record at depth {}: {why}", record.depth));
        let live_capacity = table.signed_split().map_or(capacity, |(pitch, _)| pitch.saturating_mul(2));
        if !(3..=VLEN).contains(&table.stride()) || (1usize << record.depth) > live_capacity / table.stride() {
            return fail("record words do not fit the vector read width or storage capacity");
        }
        let starts = table.scattered_starts().unwrap();
        if let Some((pitch, _)) = table.signed_split() {
            if pitch == 0 || pitch > capacity || pitch > i32::MAX as usize || !pitch.is_multiple_of(VLEN)
                || starts.iter().enumerate().any(|(ordinal, &start)| {
                    let tile = ordinal / (1 << (table.depth - 1));
                    let lo = (tile as i64) * (pitch as i64);
                    let hi = lo + pitch as i64;
                    start < lo || start.checked_add(VLEN as i64).is_none_or(|end| end > hi)
                })
            {
                return fail("full vector reads leave their original prefix tile");
            }
        } else if starts.iter().any(|&s| s < 0 || s.checked_add(VLEN as i64).is_none_or(|end| end as usize > capacity)) {
            return fail("records leave the region");
        }
        let mut ours = std::collections::BTreeSet::new();
        for &start in &starts {
            for field in 0..table.stride() {
                if !ours.insert(start as usize + field) {
                    return fail("two records overlap");
                }
            }
        }
        // Words of every other record table sharing this backing storage. An input lease
        // includes index storage, even when it also extends into the values array.
        let mut others = std::collections::BTreeSet::new();
        for other in self.packet_records.iter().filter(|r| r.depth != record.depth) {
            if other.depth < 3 || other.depth >= self.forest_height
                || other.stride.is_some_and(|stride| !(3..=VLEN).contains(&stride))
            {
                return fail("invalid depth or stride of a neighboring table");
            }
            let t = self.packet_table(other);
            if !t.shares_storage_with(table) {
                continue;
            }
            match t.scattered_starts() {
                Some(s) => {
                    let other_capacity = self.batch_size.saturating_mul(if other.lease_values { 2 } else { 1 });
                    let logical_capacity = t.signed_split().map_or(other_capacity, |(pitch, _)| pitch.saturating_mul(2));
                    if s.iter().any(|&start| start < 0 || start.checked_add(VLEN as i64).is_none_or(|end| end as usize > logical_capacity)) {
                        return fail("a neighboring table leaves the region");
                    }
                    others.extend(s.iter().flat_map(|&a| (0..t.stride()).map(move |f| a as usize + f)));
                }
                None => others.extend(t.offset..t.offset + t.input_words()),
            }
        }
        let touched: std::collections::BTreeSet<usize> = ours.iter().map(|w| w / VLEN).collect();
        if others.iter().any(|w| touched.contains(&(w / VLEN))) {
            return fail("a stored block would overwrite another record table");
        }
        Ok(())
    }

    pub(super) fn full_two_hop(&self) -> bool {
        self.rounds == 16 && self.packet_records.iter().any(|record| record.terminal_two_hop)
    }

    pub(super) fn two_hop_stored_prefix(&self) -> bool {
        self.packet_records.iter().any(|record| record.two_hop_stored_prefix)
    }

    fn check_terminal_two_hop(&self) -> Result<(), String> {
        let fail = |why: &str| Err(format!("terminal two-hop packet needs {why}"));
        if self.select_bit_source != SelectBitSource::Path || self.family_active()
            || self.encoded_gather_depth.is_some() || self.packet_address_reuse_prefix.is_some()
        {
            return fail("standalone path-bit reads and exclusive input storage");
        }
        if self.full_two_hop() {
            let carry = self.deep_pointer_prefix.as_deref().is_some_and(|counts| {
                counts.len() == 16 && counts.iter().enumerate()
                    .all(|(round, &count)| count == if round == 9 { self.n_groups() } else { 0 })
            });
            if self.forest_height != 10 || self.batch_size != 256
                || self.deep_pointer_mode != DeepPointerMode::WindowFlow || !carry
                || (9..=10).any(|round| (0..self.n_groups()).any(|g| !self.raw_gather_site(round, g)))
            {
                return fail("height 10, batch 256, and the native WindowFlow suffix at R9/R10");
            }
        } else if !matches!(self.rounds, 8 | 9) || self.forest_height < 8 || self.batch_size < 256
            || self.deep_pointer_mode != DeepPointerMode::Off
        {
            return fail("8 or 9 rounds, height >= 8, and a 256+ input lease");
        }
        let stored_prefix = self.two_hop_stored_prefix();
        if stored_prefix && !self.full_two_hop() {
            return fail("the full-depth native suffix for stored prefixes");
        }
        if self.packet_records.iter().any(|record| {
            let groups = &record.two_hop_prefix_copy_groups;
            !groups.is_empty() && (!stored_prefix || record.depth != 7
                || groups.iter().any(|&g| g >= self.n_groups())
                || groups.iter().collect::<std::collections::BTreeSet<_>>().len() != groups.len())
        }) {
            return fail("distinct direct-copy groups on the stored D7 prefix");
        }
        let expected_fields = if stored_prefix { TerminalTwoHop::PREFIX_FIELDS } else { TerminalTwoHop::FIELDS };
        let mut depths = self.packet_records.iter().map(|r| r.depth).collect::<Vec<_>>();
        depths.sort_unstable();
        if depths != [3, 5, 7] || self.packet_records.iter().any(|r| {
            !r.terminal_two_hop || r.two_hop_stored_prefix != stored_prefix
                || r.fields != expected_fields || r.offset != 0
                || !r.lease_values || r.lookup != RecordLookup::Mirrored
                || r.users.is_some() || r.anchor_users.is_some() || r.shared_users.is_some()
                || r.lookbehind || r.anchor.is_some() || r.shared.is_some()
                || r.tree_lease.is_some() || r.tree_resident.is_some() || r.stride.is_some()
                || r.bilinear.is_some() || r.signed_product.is_some() || !r.anchor_banks.is_empty() || r.anchor_bank_count.is_some()
                || r.continue_pointer || r.continue_pointer_flow || r.digit_flow
        }) {
            return fail("three child-first D3/D5/D7 records sharing the full input slab");
        }
        if stored_prefix {
            use crate::types::{MemLocation, MemRegion};
            let bank_offset = TerminalTwoHop::PREFIX_INPUT_WORDS - self.batch_size;
            let bank = MemLocation::block(MemRegion::Values, bank_offset as i64, VLEN as u32);
            if self.packet_records.iter().any(|record|
                self.packet_table(record).read_location().may_alias(&bank)
            ) {
                return fail("the early prefix transfer bank to be outside all packet reads");
            }
        }
        let capacity = self.batch_size.checked_mul(2).ok_or("terminal packet input lease overflows")?;
        let cells = if stored_prefix { TerminalTwoHop::PREFIX_CELLS } else { TerminalTwoHop::CELLS };
        let mut fields = vec![false; cells];
        for record in &self.packet_records {
            let table = self.packet_table(record);
            for start in table.terminal_starts() {
                let in_bounds = if stored_prefix {
                    -4 <= start && start + VLEN as i64 <= cells as i64
                } else {
                    0 <= start && start as usize + VLEN <= capacity
                };
                if !in_bounds {
                    return fail("every full VLOAD to fit in its restored backing");
                }
                let prefix = (stored_prefix && record.depth == 7).then_some(TerminalTwoHop::PREFIX_PORT);
                for field in record.fields.into_iter().chain(prefix) {
                    let Some(occupied) = fields.get_mut((start + field as i64) as usize) else {
                        return fail("all payload fields to fit in the staged words");
                    };
                    if std::mem::replace(occupied, true) {
                        return fail("distinct physical payload fields");
                    }
                }
            }
        }
        let initialized = fields.into_iter().filter(|&occupied| occupied).count();
        let required = TerminalTwoHop::CELLS + if stored_prefix { 128 } else { 0 };
        if initialized != required {
            return fail("one initialized cell for each declared packet field");
        }
        Ok(())
    }

    fn check_packet_records(&self) -> Result<(), String> {
        use crate::types::VLEN;

        if self.packet_records.is_empty() {
            return Ok(());
        }
        let sparse = self.packet_records.iter().any(|record| record.pitch.is_some());
        if sparse && 8 + self.n_nodes as u128 + 2 * self.batch_size as u128 > 1u128 << 32 {
            return Err("sparse packet layout exceeds the machine word address space".into());
        }
        if sparse && (self.family_active() || self.encoded_gather_depth.is_some()
            || self.packet_records.iter().any(|record| {
                record.shared.is_some() || record.bilinear.is_some() || record.signed_product.is_some()
                    || record.tree_lease.is_some() || record.signed_revisit_tree_offset.is_some() || record.terminal_two_hop
                    || record.two_hop_stored_prefix || !record.anchor_banks.is_empty()
                    || record.anchor_bank_count.is_some()
            }))
        {
            return Err("sparse packet pitch needs linear record tables without a second bank layout".into());
        }
        // Carries require the preceding physical address to exist for all
        // checked groups. Shared layouts have a separate second lookup.
        let carry = self.packet_address_reuse_prefix.is_some() || self.deep_pointer_mode != DeepPointerMode::Off;
        let ordinary_records = self.packet_records.iter().all(|record| {
            record.shared.is_none_or(|layout| layout.uses_signed_lookup()) && record.users.is_none()
        });
        let valid_pointer_mode = match self.deep_pointer_mode {
            DeepPointerMode::Off | DeepPointerMode::WindowFlow => true,
            DeepPointerMode::Window7 => self.memory_contract.layouts == ["frozen7"],
            DeepPointerMode::Window8 => self.memory_contract.layouts == ["local8"],
            _ => false,
        };
        if !valid_pointer_mode {
            return Err("packet records need a portable pointer mode or the matching fixed header contract".into());
        }
        if (carry && !ordinary_records && !self.family_active())
            || self.enable_partition_stores || self.enable_lazy_partition || self.index_form != IndexForm::Mirrored
            || !self.values_only || self.batch_size == 0 || self.batch_size % crate::types::VLEN != 0
            || self.forest_height >= 29 || self.n_nodes != (1 << (self.forest_height + 1)) - 1
        {
            return Err("packet records need a complete values-only mirrored tree and a vector-aligned batch".into());
        }
        if self.packet_records.iter().any(|record| record.terminal_two_hop || record.two_hop_stored_prefix
                || !record.two_hop_prefix_copy_groups.is_empty()) {
            self.check_terminal_two_hop()?;
        }
        if self.family_active() {
            if self.packet_records.iter().any(|record| record.signed_product.is_some()) {
                return Err("signed-product records require standalone index storage".into());
            }
            self.check_records_beside_family()?;
        }
        if let Some(record) = self.packet_records.iter().find(|record| record.signed_revisit_tree_offset.is_some()) {
            let offset = record.signed_revisit_tree_offset.unwrap();
            // After the normal packet setup the kernel reads these tree
            // depths only through records. Ordinary deep heap loads start
            // at D9. The chosen bank and its complete read windows stay
            // in the protected D6 band; four vector restores cover writes.
            let compatible = self.forest_height == 10 && self.batch_size == 256 && self.rounds == 16
                && record.depth == 3 && record.offset == 0 && !record.lease_values
                && offset >= 72 && offset.is_multiple_of(VLEN) && offset.checked_add(35).is_some_and(|end| end <= 127)
                && self.packet_records.len() == 3
                && [3, 5, 7].into_iter().all(|depth| self.packet_records.iter().any(|r| r.depth == depth))
                && self.packet_records.iter().all(|r| {
                    r.lookup == RecordLookup::Mirrored && r.users.is_none() && r.anchor.is_none()
                        && r.shared.is_none() && r.bilinear.is_none() && r.signed_product.is_none() && r.tree_lease.is_none()
                        && r.tree_resident.is_none() && !r.lookbehind && !r.continue_pointer
                        && r.anchor_banks.is_empty() && !r.terminal_two_hop
                        && (r.depth == 3 || r.signed_revisit_tree_offset.is_none())
                })
                && record.stride.unwrap_or(3) == 3 && !self.family_active()
                && self.shallow_scratch_groups.is_empty() && self.encoded_gather_depth.is_none();
            if !compatible {
                return Err("signed shallow revisit needs a protected D6 bank on the full native packet family".into());
            }
        }
        for (i, record) in self.packet_records.iter().enumerate() {
            let capacity = self.batch_size.checked_mul(if record.lease_values { 2 } else { 1 })
                .ok_or("packet record storage capacity overflows")?;
            if record.depth < 3 || record.depth >= self.forest_height || (record.depth + 1 >= self.rounds && !record.terminal_two_hop)
                || record.offset >= capacity
            {
                return Err(format!("invalid packet record depth or offset: {record:?}"));
            }
            let valid_mask = |users: &[usize]| {
                !users.is_empty() && users.iter().all(|&g| g < self.n_groups())
                    && users.iter().copied().collect::<std::collections::HashSet<_>>().len() == users.len()
            };
            if record.users.as_deref().is_some_and(|users| !valid_mask(users))
                || record.anchor_users.as_deref().is_some_and(|users| {
                    record.lookup != RecordLookup::Anchor || !valid_mask(users)
                        || users.iter().any(|&g| !record.uses_group(g))
                })
            {
                return Err(format!("invalid packet record user groups at depth {}", record.depth));
            }
            if let Some(users) = &record.shared_users {
                if record.shared.is_none() || users.iter().any(|&g| g >= self.n_groups() || !record.uses_group(g))
                    || users.iter().collect::<std::collections::BTreeSet<_>>().len() != users.len()
                {
                    return Err(format!("invalid shared lookup users: {users:?}"));
                }
            }
            if let Some(layout) = record.shared {
                let conflicting_lookup = layout.uses_signed_lookup()
                    && (record.shared_users.is_some() || record.users.is_some() || record.tree_lease.is_some()
                        || record.tree_resident.is_some() || record.bilinear.is_some());
                if conflicting_lookup || !layout.validate() || record.lookbehind || record.anchor.is_some()
                    || record.lookup != RecordLookup::Mirrored || record.depth + 3 > self.forest_height
                    || record.depth + 3 >= self.rounds || record.fields != layout.parent_fields
                {
                    return Err(format!("invalid shared record geometry: {record:?}"));
                }
            }
            let table = self.packet_table(record);
            if let Some(pitch) = record.pitch {
                if record.tree_resident.is_some() || record.lookbehind || record.anchor.is_some() || record.reverse_rows
                    || record.lookup != RecordLookup::Mirrored || record.continue_pointer
                    || !(3..=VLEN).contains(&table.stride()) || pitch <= table.stride()
                    || pitch > u32::MAX as usize
                {
                    return Err("sparse packet pitch needs a mirrored input table with pitch greater than its row width".into());
                }
                let Some(last_row) = ((1usize << record.depth) - 1).checked_mul(pitch)
                    .and_then(|span| record.offset.checked_add(span))
                    .filter(|&start| start <= capacity.saturating_sub(VLEN))
                else {
                    return Err("sparse packet full read windows leave the input lease".into());
                };
                let setup_end = (last_row + table.stride()).div_ceil(VLEN) * VLEN;
                if setup_end > capacity {
                    return Err("sparse packet setup blocks leave the input lease".into());
                }
            }
            if record.reverse_rows
                && (record.shared.is_some()
                    || record.anchor.is_some()
                    || table.is_scattered()
                    || record.tree_lease.is_some()
                    || record.tree_resident_restore
                    || record.continue_pointer
                    || record.signed_revisit_tree_offset.is_some()
                    || table.stored_words() % crate::types::VLEN != 0
                    || record.terminal_two_hop
                    || record.two_hop_stored_prefix)
            {
                return Err("reverse_rows needs a linear record band without shared, outward anchor fields, or restored setup".into());
            }
            if record.tree_resident_restore && record.tree_resident.is_none() {
                return Err("tree_resident_restore needs a tree_resident packet".into());
            }
            if record.tree_resident.is_some() {
                self.check_tree_resident_record(i, record, table)?;
            }
            if record.bilinear.is_some() {
                self.check_bilinear_record(record, table, capacity)?;
            }
            if record.signed_product.is_some() {
                self.check_signed_product_record(record, table, capacity)?;
            }
            if let Some(count) = record.anchor_bank_count {
                let single = record.anchor.is_some_and(|a| a.width() == 1);
                let values_observer = self.packet_records.iter().any(|r| r.lease_values || !r.anchor_banks.is_empty())
                    || self.encoded_gather_depth.is_some();
                if !single || count == 0 || count > self.n_groups() || values_observer {
                    return Err(format!("anchor_bank_count needs a single anchor, 1..=groups banks and no other \
                        value-block tenant, at depth {}", record.depth));
                }
            }
            if record.digit_flow && record.lookup != RecordLookup::Anchor && record.bilinear.is_none() {
                return Err(format!("digit_flow needs an anchor or bilinear lookup at depth {}", record.depth));
            }
            if record.continue_pointer_flow && !record.continue_pointer {
                return Err(format!("continue_pointer_flow needs continue_pointer at depth {}", record.depth));
            }
            if record.continue_pointer
                && (table.stride() != 4 || table.read_prefix() != 0 || record.shared.is_some()
                    || record.tree_resident.is_none()
                    || record.depth + 2 > self.forest_height)
            {
                return Err(format!("continue_pointer needs an unshared tree-resident 4-word record with no \
                    lookbehind and a level two below, at depth {}", record.depth));
            }
            if let Some(lease) = record.tree_lease {
                use crate::types::VLEN;
                if !record.lease_values || (!record.lookbehind && !lease.tree_first)
                    || record.shared.is_some()
                    || record.lookup != RecordLookup::Anchor || record.anchor_users.is_some()
                    || lease.first_parent == 0 || lease.first_parent >= 1 << record.depth
                    || lease.first_parent % 4 != 0 || table.input_words() % VLEN != 0
                    || lease.offset >= self.n_nodes
                {
                    return Err(format!("invalid split tree packet geometry at depth {}", record.depth));
                }
                let restore = table.restore_round().unwrap();
                let first = (1usize << restore) - 1;
                let end = level_last_index(restore) as usize + 1;
                if lease.offset < first + VLEN - 1 || lease.offset + table.tree_words() > end
                    || restore <= record.depth || restore >= self.rounds
                    || (lease.tree_first && (record.offset != 0 || lease.offset + table.tree_words() != self.n_nodes))
                    || (restore..self.rounds).any(|round| {
                        self.round_depth(round) == record.depth && round + 1 < self.rounds
                    })
                {
                    return Err(format!("tree packet at depth {} has no safe restore before the original tree visit",
                        record.depth));
                }
            }
            if record.tree_resident.is_none() && !table.is_scattered()
                && ((table.offset < table.read_prefix() && !record.tree_lease.is_some_and(|lease| lease.tree_first))
                    || table.read_end() > capacity)
            {
                return Err(format!("full vector read for packet record at depth {} escapes its {}-word input lease",
                    table.depth, capacity));
            }
            // Encoded gathers stage the level in a prefix of the input values.
            // Record setup starts at entry, so refuse spatial overlap without an
            // explicit proof that the two uses have disjoint lifetimes.
            if record.lease_values && !self.encoded_gather_in_place {
                if let Some(width) = self.encoded_gather_depth
                    .and_then(|depth| u32::try_from(depth).ok())
                    .and_then(|depth| 1usize.checked_shl(depth))
                {
                    let values_start = self.batch_size;
                    let values_end = values_start.saturating_add(width);
                    let overlaps = |lo, hi| lo < values_end && values_start < hi;
                    let collision = if let Some(starts) = table.scattered_starts() {
                        // Each record reads a full vector. The encoded band starts and ends
                        // on block boundaries, so its overlap with the aligned record
                        // stores is also covered by these reads.
                        starts.iter().any(|&start| overlaps(start as usize, start as usize + VLEN))
                    } else {
                        overlaps(table.offset.saturating_sub(table.read_prefix()), table.read_end())
                    };
                    if collision {
                        return Err("encoded gather values overlap the packet record input lease".into());
                    }
                }
            }
            if record.shared.is_some() && record.stride.is_some() {
                return Err(format!("a shared packet record sets its own row width; drop stride: {record:?}"));
            }
            if record.shared.is_none() {
                let mut fields = record.fields.to_vec();
                if let Some(anchor) = record.anchor {
                    if anchor.target_depth != record.depth + 2
                        || (!anchor.raw_tree && !self.packet_records.iter().any(|r| r.depth == anchor.target_depth))
                    {
                        return Err(format!("packet anchor at depth {} must target the record two levels below", record.depth));
                    }
                    if anchor.scalar_descendant_select {
                        let strided = (0..self.rounds).any(|round| {
                            self.round_depth(round) == record.depth
                                && (0..self.n_groups()).any(|g| {
                                    record.uses_group(g) && self.packet_strided_parity(round + 1, g).is_some()
                                })
                        });
                        if !anchor.per_descendant || anchor.direct_words || record.anchor_bank_count.is_some()
                            || !record.anchor_banks.is_empty() || strided
                        {
                            return Err("scalar descendant select needs four unbanked fields and nonoverlapping reads".into());
                        }
                    }
                    if anchor.direct_words && (anchor.width() != 1 || record.anchor_bank_count.is_some() || !record.anchor_banks.is_empty()) {
                        return Err("direct anchor words require one unbanked pointer".into());
                    }
                    if anchor.raw_tree && (anchor.target_depth > self.forest_height
                        || self.packet_records.iter().any(|r| r.depth == anchor.target_depth)
                        || (!anchor.per_descendant && !record.anchor_banks.is_empty())) {
                        return Err("raw tree anchors require reachable grandchildren and a direct record readout".into());
                    }
                    if anchor.coupled_child {
                        let strided = (0..self.rounds).any(|round| self.round_depth(round) == record.depth
                            && (0..self.n_groups()).any(|g| record.uses_group(g)
                                && self.packet_strided_parity(round + 1, g).is_some()));
                        if !anchor.per_descendant || record.fields != [6, 0, 1] || anchor.field != 2
                            || record.lookbehind || strided || anchor.scalar_descendant_select
                        {
                            return Err("coupled child needs nonoverlapping child fields 0/1 and four anchors from field 2".into());
                        }
                    }
                    if anchor.per_descendant && anchor.half_anchors {
                        return Err(format!("packet record at depth {} mixes two anchor layouts", record.depth));
                    }
                    if anchor.field >= table.stride() || anchor.width() > table.stride() - anchor.field {
                        return Err(format!("packet pointer fields escape the record at depth {}", record.depth));
                    }
                    fields.extend(anchor.field..anchor.field + anchor.width());
                }
                if record.lookup == RecordLookup::Anchor {
                    let source = self.packet_records.iter().find(|source| {
                        source.anchor.is_some_and(|anchor| anchor.target_depth == record.depth)
                    });
                    if source.is_none_or(|source| (0..self.n_groups())
                        .any(|g| record.uses_anchor(g) && !source.uses_group(g)))
                    {
                        return Err(format!("packet record at depth {} has no incoming anchor for a selected group", record.depth));
                    }
                }
                fields.sort_unstable();
                let width = fields.len();
                if !record.two_hop_stored_prefix && fields != (0..width).collect::<Vec<_>>() {
                    return Err(format!("packet record fields must cover the record exactly: {record:?}"));
                }
                // A padded stride only appends unread words after the record.
                if record.stride.is_some_and(|stride| stride < width || stride > VLEN) {
                    return Err(format!("packet record stride must be between its width {width} and {VLEN}: {record:?}"));
                }
            }
            for other in &self.packet_records[..i] {
                let other_table = self.packet_table(other);
                let earlier = if other.depth < record.depth { other } else { record };
                let depth_span = if earlier.shared.is_some() { 4 } else { 2 };
                // Tree words each table holds (a lease's band or a tree-resident table's words):
                // any two that meet overlap, whatever kind each is.
                let tree_overlap = table
                    .tree_word_span()
                    .zip(other_table.tree_word_span())
                    .is_some_and(|((a, b), (c, d))| a < d && c < b);
                let linear = !table.is_scattered() && !other_table.is_scattered()
                    && !record.terminal_two_hop && !other.terminal_two_hop;
                let input_overlap = table.shares_storage_with(other_table) && linear
                    && if table.sparse_pitch.is_some() || other_table.sparse_pitch.is_some() {
                        table.setup_overlaps(other_table)
                    } else {
                        table.offset < other_table.offset + other_table.input_words()
                            && other_table.offset < table.offset + table.input_words()
                    };
                if other.depth.abs_diff(record.depth) < depth_span || input_overlap || tree_overlap
                {
                    return Err(format!("packet records overlap at depths {} and {}", other.depth, record.depth));
                }
            }
        }
        self.check_packet_anchor_banks()
    }

    fn check_packet_anchor_banks(&self) -> Result<(), String> {
        use crate::types::{MemLocation, MemRegion, VLEN};

        let mut occupied = Vec::<MemLocation>::new();
        for record in self.packet_records.iter().filter(|r| !r.anchor_banks.is_empty()) {
            let Some(anchor) = record.anchor.filter(|a| {
                (a.half_anchors || a.per_descendant) && (a.field == 0 || a.coupled_child) && !record.lookbehind
            }) else {
                return Err(format!("packet anchor bank at depth {} needs leading half or descendant anchors", record.depth));
            };
            if anchor.per_descendant {
                let table = self.packet_table(record);
                let shift = if record.anchor_banks.iter().all(|bank| bank.demanded_views) {
                    0
                } else if anchor.coupled_child { 4 } else { 2 };
                if table.region != MemRegion::Indices || record.shared.is_some() || record.bilinear.is_some()
                    || record.terminal_two_hop || table.read_end().checked_add(shift).is_none_or(|end| end > self.batch_size)
                {
                    return Err(format!("paired anchor bank at depth {} needs both packet read windows in Indices", record.depth));
                }
            }
            let mut users = std::collections::BTreeSet::new();
            for bank in &record.anchor_banks {
                let width = VLEN * 3;
                let child = bank.child_offset.filter(|&offset| offset != bank.offset);
                if ((bank.child_offset.is_some() || bank.demanded_views) && !anchor.coupled_child)
                    || std::iter::once(bank.offset).chain(child).any(|offset| {
                        offset % VLEN != 0 || offset.checked_add(width).is_none_or(|end| end > self.batch_size)
                    })
                    || bank.users.is_empty()
                    || bank.users.iter().any(|&g| g >= self.n_groups() || !users.insert(g)
                        || !record.uses_group(g)
                        || (!anchor.raw_tree && !self.packet_record_uses_anchor(anchor.target_depth, g)))
                {
                    return Err(format!("invalid packet anchor bank or users at depth {}", record.depth));
                }
                for offset in std::iter::once(bank.offset).chain(child) {
                    let backing = MemLocation::block(MemRegion::Values, offset as i64, width as u32);
                    let packet_observer = self.packet_records.iter().any(|reader| {
                        let table = self.packet_table(reader);
                        let input = MemLocation::block(table.region, table.offset as i64, table.input_words() as u32);
                        input.may_alias(&backing) || table.read_location().may_alias(&backing)
                            || table.shared.is_some_and(|layout| table.shared_read_location(layout).may_alias(&backing))
                    });
                    let encoded = !self.encoded_gather_in_place && self.encoded_gather_depth
                        .is_some_and(|depth| offset < (1 << depth));
                    if packet_observer || encoded || occupied.iter().any(|other| other.may_alias(&backing)) {
                        return Err(format!("packet anchor bank at depth {} overlaps another memory observer", record.depth));
                    }
                    occupied.push(backing);
                }
            }
        }
        Ok(())
    }
}

/// Which scheduling pressure policy the greedy scheduler should use.
///
/// Controls how the scheduler reacts to rising scratch (register) pressure.
/// Modeled after LLVM's `GenericScheduler` register-pressure heuristics
/// (`RegExcess`/`RegCritical` in `MachineScheduler.cpp`).
///
/// Five policies available: Greedy, PressureThrottled, PressureGated,
/// Adaptive (default), and Cascade (LLVM-style strict priority).
///
/// See `ssa_greedy::pressure_policy` for implementation details.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum PressurePolicyKind {
    /// No pressure awareness: LUC sort, defer at hard budget only, always shift.
    Greedy,
    /// Soft throttling: re-sort by net pressure above 85% budget, suppress
    /// shift when ALU >8/12 used.
    PressureThrottled,
    /// Hard gating: above 95% budget, only schedule ops with non-positive net
    /// pressure. Suppress shift above critical threshold.
    PressureGated,
    /// Adaptive (default): transitions Greedy → Throttled → Gated as pressure rises.
    #[default]
    Adaptive,
    /// Cascade (LLVM-style): strict 5-level priority cascade
    /// (engine saturation → slack → LUC → net pressure → ASAP tiebreak).
    Cascade,
}

/// What the schedulers' scratch budget bounds.
///
/// `Words` (default): live words at every point of the schedule (greedy counter, CP-SAT
/// cumulative over all values). That does not guarantee addresses: for values of 1 and 8
/// words, a per-point fit does not imply a layout exists (docs/ALLOCATION_CONJECTURES.md).
/// `Pools`: `8 * max_v + max_s <= budget`, `max_v` / `max_s` the most vectors / scalars live
/// at once over the schedule. Address assignment (`address_assign::assign_two_pass`) always
/// fits such a schedule in `8 * max_v + max_s` words.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum ScratchModel {
    /// Live words at every point (default).
    #[default]
    Words,
    /// Separate vector and scalar maxima, `8 * max_v + max_s <= budget`.
    Pools,
}

impl ScratchModel {
    /// Parse the CLI/binding spelling.
    ///
    /// # Arguments
    /// * `s` - `"words"` or `"pools"`
    ///
    /// # Returns
    /// The model, or an error message naming the valid values.
    pub fn from_str(s: &str) -> Result<Self, String> {
        match s {
            "words" => Ok(ScratchModel::Words),
            "pools" => Ok(ScratchModel::Pools),
            other => Err(format!(
                "Invalid scratch_model '{}': must be 'words' or 'pools'",
                other
            )),
        }
    }

    /// True for `Pools`.
    pub fn is_pools(self) -> bool {
        self == ScratchModel::Pools
    }
}

/// How round barriers constrain the greedy scheduler.
///
/// Emission puts a barrier pseudo-op between rounds. With `Round`, every op of round r+1
/// depends on the barrier and the barrier depends on every op of round r, so the greedy
/// schedule runs rounds strictly one after another (and per-section CP-SAT repair can work
/// on one round at a time). With `None`, the barriers are dropped before dependencies are
/// computed and the ready queue may mix rounds; the kernel is then a single section.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum GreedyBarrierMode {
    /// Hard barrier between rounds (default).
    #[default]
    Round,
    /// No barriers: only data dependencies order the ops.
    None,
}

impl GreedyBarrierMode {
    /// Parse the CLI/binding spelling.
    ///
    /// # Arguments
    /// * `s` - `"round"` or `"none"`
    ///
    /// # Returns
    /// The mode, or an error message naming the valid values.
    pub fn from_str(s: &str) -> Result<Self, String> {
        match s {
            "round" => Ok(GreedyBarrierMode::Round),
            "none" => Ok(GreedyBarrierMode::None),
            other => Err(format!(
                "Invalid greedy_barriers '{}': must be 'round' or 'none'",
                other
            )),
        }
    }

    /// The CLI/binding spelling.
    pub fn as_str(&self) -> &'static str {
        match self {
            GreedyBarrierMode::Round => "round",
            GreedyBarrierMode::None => "none",
        }
    }
}

/// Ready-queue order of the greedy scheduler (`--greedy-priority`).
///
/// See `ssa_greedy::wavefront` for the wavefront key.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum GreedyPriorityKind {
    /// First-come-first-served by ready cycle, then emission order (default).
    #[default]
    Fifo,
    /// Stagger the independent group chains (`greedy_stagger_cycles`, `greedy_groups_in_flight`).
    Wavefront,
}

impl GreedyPriorityKind {
    /// Parse the CLI/binding spelling.
    ///
    /// # Arguments
    /// * `s` - `"fifo"` or `"wavefront"`
    ///
    /// # Returns
    /// The kind, or an error message naming the valid values.
    pub fn from_str(s: &str) -> Result<Self, String> {
        match s {
            "fifo" => Ok(GreedyPriorityKind::Fifo),
            "wavefront" => Ok(GreedyPriorityKind::Wavefront),
            other => Err(format!(
                "Invalid greedy_priority '{}': must be 'fifo' or 'wavefront'",
                other
            )),
        }
    }

    /// The CLI/binding spelling.
    pub fn as_str(&self) -> &'static str {
        match self {
            GreedyPriorityKind::Fifo => "fifo",
            GreedyPriorityKind::Wavefront => "wavefront",
        }
    }
}

/// Default virtual start delay between consecutive group chains, in cycles
/// (`--greedy-stagger-cycles`). About three quarters of one round's critical path.
pub const DEFAULT_GREEDY_STAGGER_CYCLES: u32 = 12;

/// Default number of group chains allowed to run at once (`--greedy-groups-in-flight`).
pub const DEFAULT_GREEDY_GROUPS_IN_FLIGHT: usize = 16;

/// Overrides for the pressure policies' thresholds, as fractions of the scratch budget.
///
/// `None` keeps the policy's built-in value (soft 0.85, critical 0.95, inflation 0.80). The
/// built-in values were tuned before the greedy's live-word counter was exact. A policy
/// ignores the thresholds it does not have (`Greedy` has none; `PressureThrottled` only
/// `soft`; `PressureGated` `soft` and `critical`).
#[derive(Debug, Clone, Copy, PartialEq, Default)]
pub struct PressureThresholds {
    /// Above this fraction the ready queue blends in net pressure and shifts are
    /// suppressed when the scalar ALU is busy.
    pub soft: Option<f64>,
    /// Above this fraction no vector op is shifted to the scalar ALU.
    pub critical: Option<f64>,
    /// Above this fraction producers with slack are deferred (ASAP inflation). A value of
    /// 1.0 or more turns inflation off.
    pub inflation: Option<f64>,
}

impl PressureThresholds {
    /// Check that every override is a positive finite number.
    ///
    /// # Returns
    /// `Err` naming the first invalid threshold.
    pub fn validate(&self) -> Result<(), String> {
        for (name, value) in [
            ("pressure_soft_threshold", self.soft),
            ("pressure_critical_threshold", self.critical),
            ("pressure_inflation_threshold", self.inflation),
        ] {
            if let Some(v) = value {
                if !(v.is_finite() && v > 0.0) {
                    return Err(format!("{} must be a positive finite number, got {}", name, v));
                }
            }
        }
        Ok(())
    }
}

/// Compilation concern: how to optimize and schedule.
///
/// Controls scheduling and optimization passes — these don't affect
/// what ops are emitted, only how they're scheduled/optimized.
#[derive(Debug, Clone)]
pub struct CompilerConfig {
    /// Enable VALU→ALU shifting during scheduling
    pub enable_valu_shift: bool,
    /// Enable SSA dead code elimination before scheduling.
    pub enable_ssa_dce: bool,
    /// Scheduling pressure policy for the greedy scheduler.
    ///
    /// Controls how the scheduler reacts to rising scratch (register) pressure.
    /// See `ssa_greedy::pressure_policy` module for details.
    pub scheduling_pressure_policy: PressurePolicyKind,
    /// After lowering, verify no two ops in the same cycle write overlapping scratch (return Err so
    /// export_partial_result_on_error can run). Default true. Disable via CLI --no-verify-scratch-conflict for debugging.
    pub verify_same_cycle_scratch: bool,
    /// Export a partially scheduled program after an error in ordinary builds.
    pub export_error_json: bool,
    /// When true with greedy-only, use Full bounds (ASAP deferral, clamping, capacity deferral).
    /// Used for comparing PolicyOnly vs Full greedy (feasibility investigation).
    pub greedy_use_full_bounds: bool,
    // === Hint passes (run after GreedySchedule; overwrite greedy_decisions only) ===
    /// When true, run ConstChoice hint pass after greedy: set add_imm where Flow has slack and Load is tight.
    /// Off by default. When enabled, greedy uses fixed default for ConstChoice so the pass owns the decision.
    pub enable_const_choice_hint_pass: bool,
    /// When true, run SelectChoice hint pass after greedy: free Flow slots where VALU has room for the multiply-add form.
    /// Off by default. When enabled, greedy uses fixed default for SelectChoice so the pass owns the decision.
    pub enable_select_choice_hint_pass: bool,
    /// When true, run VALU shift hint pass after greedy: add ops to shifted_ops where ALU has slack.
    /// Off by default. When enabled, greedy uses fixed no-shift default so the pass owns the decision.
    pub enable_valu_shift_hint_pass: bool,
    /// When true, run schedule-with-fixed-choices pass after hint passes: re-run greedy with encodings fixed.
    pub enable_schedule_with_fixed_choices: bool,
    /// Whether round barriers constrain the greedy scheduler (default: `Round`).
    pub greedy_barriers: GreedyBarrierMode,
    /// Ready-queue order of the greedy scheduler (default: `Fifo`).
    pub greedy_priority: GreedyPriorityKind,
    /// Wavefront priority: virtual start delay between consecutive group chains, in cycles.
    pub greedy_stagger_cycles: u32,
    /// Wavefront priority: group chains allowed to run at once; 0 = no limit.
    pub greedy_groups_in_flight: usize,
    /// Overrides for the pressure policy's thresholds (default: none).
    pub pressure_thresholds: PressureThresholds,
    /// Words the greedy keeps free below the scratch budget (default: 0). Address
    /// assignment can need a few words more than the greedy's counter reports.
    pub greedy_budget_headroom: usize,
    /// Let a shifted vector op straddle two cycles so all 12 scalar slots can carry shifted
    /// work (default: false). When CP-SAT follows it applies only with
    /// `cpsat_split_shift_hint`.
    pub greedy_split_shift: bool,
    /// Defer split shifts to justification while keeping the initial schedule whole.
    pub greedy_split_justify_only: bool,
    /// Restrict the parallel mux FMA transform to matched displacements.
    /// An empty selection reports its matches without changing the source.
    pub parallel_mux_displacements: Option<Vec<i32>>,
    /// Most forward/backward justification iterations applied to the greedy schedule
    /// (default: 0 = off). See `ssa_greedy::justify`.
    pub greedy_justify_iterations: usize,
    // === Relaxed-scratch reference (analysis only) ===
    /// Scratch words the greedy, the per-section repair, CP-SAT and address assignment may use
    /// (default: the machine's `SCRATCH_SIZE`, 1,536). Smaller values are valid kernels; larger
    /// ones are the relaxed-scratch reference and do not run on the real machine (see
    /// `is_relaxed_scratch` and docs/RELAXED_SCRATCH_REFERENCE.md).
    pub scratch_size: usize,
    /// Whether the CP-SAT model contains the scratch cumulative and liveness intervals (default
    /// true). False drops them, so the model has no scratch constraint at all; the greedy and the
    /// allocator still use `scratch_size`, which should then be large
    /// (`UNBOUNDED_SCRATCH_WORDS`).
    pub cpsat_scratch_constraint: bool,
    /// What the scratch budget bounds in both schedulers (default: `Words`).
    pub scratch_model: ScratchModel,
    /// With `greedy_split_shift` and CP-SAT: keep the greedy's split shifts and hint CP-SAT
    /// each lane at its own cycle (default: false, the greedy that feeds CP-SAT makes no
    /// split shifts).
    pub cpsat_split_shift_hint: bool,
    /// When CP-SAT follows: use bounds only for pressure policy and budget that policy
    /// against assignable scratch words, as the greedy-only pipeline does. Matching
    /// encoding options can then carry over the standalone calendar. The default
    /// (`Full`) uses ASAP deferral, clamping and capacity deferral.
    pub cpsat_greedy_policy_bounds: bool,
    /// Window spec for the CP-SAT path (`--window-contract`; JSON in the
    /// `cpsat_scheduler::window::WindowProbeSpec` format). `None`: the `CPSAT_WINDOW_PROBE`
    /// environment variable still applies. Either replaces the whole-program solve.
    pub window_spec_json: Option<String>,
    /// When the greedy shifts a vector op to the scalar ALU (default: `WhenFull`).
    pub greedy_shift_policy: GreedyShiftPolicyKind,
    /// Pace target for `greedy_shift_policy` `Pace`/`ReservePace`: vector ops to run as 8
    /// scalar ops over the whole schedule; `None` = the balanced split of the emitted counts.
    pub greedy_shift_target: Option<usize>,
    /// Wavefront: which ready loads get the load slots (default: `Key`, the wavefront key).
    pub greedy_load_priority: super::ssa_greedy::LoadPriority,
    /// Wavefront: which ready flow ops get the flow slot (default: `Key`).
    pub greedy_flow_priority: super::ssa_greedy::FlowPriority,
    /// Where a SelectChoice with a one-op multiply_add form may run (default: `Never`, flow).
    pub greedy_select_overflow: super::ssa_greedy::SelectOverflow,
    /// Scratch model `words`: when a budget-deferred op is forced (default: `SameCycle`).
    pub greedy_budget_force: super::ssa_greedy::BudgetForce,
    /// Wavefront: native scalar ops before vector ops on the scalar ALU (default: `Key`).
    pub greedy_alu_priority: super::ssa_greedy::AluPriority,
    pub greedy_store_fanout_first: bool,
    /// Where the greedy materialises ConstChoices (default: `Default`); greedy-only.
    pub greedy_const_policy: super::ssa_greedy::ConstPolicy,
    /// Greedy-only: offer and resolve alternative groups before the greedy schedules
    /// (`--greedy-alt-policy`; default `Off`, no groups offered). See
    /// `pipeline::passes::resolve_alt_groups`.
    pub greedy_alt_policy: super::pipeline::passes::resolve_alt_groups::GreedyAltPolicy,
    /// Wavefront: a different stagger for the first groups (default: none).
    pub greedy_early_stagger: Option<super::ssa_greedy::EarlyStagger>,
    /// Encodings forced by `--const-choice`, `--select-choice`, `--valu-shift` in a greedy-only
    /// build (with CP-SAT they come from the CP-SAT config). Default: none forced.
    pub greedy_forced: GreedyForcedChoices,
    /// Rewrite rules applied to the finished SSA program before dependency computation
    /// (`TransformPass`), in this order (default: none, the program is scheduled as emitted).
    /// Unlike the other fields these change the ops; they are compiler passes, not emission
    /// options, because they read only the program, never emitter state (except
    /// `TransformKind::TreeAccess`, whose alternatives the emitter builds; see there).
    pub transforms: Vec<TransformKind>,
    /// Group prefix by branch production round for early-bit transforms. None selects all matches.
    pub early_branch_bit_groups: Option<Vec<usize>>,
    /// Maximum number of eligible affine packet address sites to rewrite.
    pub affine_packet_limit: Option<usize>,
    /// Maximum certified Values addresses to lower to an immediate FLOW add.
    pub pointer_immediate_limit: usize,
    /// Keep the common Indices header lane available to late store addresses.
    pub retain_index_header_lane: bool,
    /// Research, off by default: affine-packet-address emits its two inner selects as
    /// shared-delta SelectChoices (mirrors `ProblemSpec::select_choice_forms`).
    pub select_choice_forms: bool,
    /// Maximum eligible two-bit path sites by producer round.
    pub two_bit_path_prefix: Option<Vec<usize>>,
    /// Address form per three-bit packet address site (transform/address_forms.rs): 'a' (emitted
    /// cover), 'b', 'c', 'd', or 'e' (rank-fed carry). Keyed by (round, group), or by the address op's
    /// destination VReg id. Empty = untouched.
    pub address_forms:
        std::collections::BTreeMap<crate::kernel_builder::transform::address_forms::AddressFormKey, char>,
    /// Batch size of the problem, for the transforms' memory layout facts (where the indices
    /// array ends). Set by the kernel builder from `ProblemSpec::batch_size`; `None` makes
    /// `prune-index` and `values-only` refuse to run.
    pub transform_batch_size: Option<usize>,
    /// Tree size of the problem, for the transforms' memory layout (the tree's extent, so a
    /// tree access can be shown not to alias the indices). `None`: no tree access is taken to
    /// be inside the tree (sound, less precise).
    pub transform_n_nodes: Option<usize>,
    /// The memory ABI's header words (word k = value), for transforms that read a header lane
    /// as a constant (`constant_materialization`). Set by the greedy kernel builder from the
    /// problem spec (rounds, n_nodes, batch_size, forest_height); `None`: no header lane is
    /// taken as known.
    pub transform_header: Option<[Option<u32>; crate::types::VLEN]>,
    /// The plan of the `tree-access` transform (`TransformKind::TreeAccess`): `[round][group]`
    /// encodings, as `ProblemSpec::access_plan`. `Some` exactly when that transform is in
    /// `transforms` (`KernelConfig::check_transforms`). Default `None`.
    pub transform_access_plan: Option<Vec<Vec<AccessEncoding>>>,
    /// Optional zero-based ordinal for the terminal one-site lane routing transform.
    pub route_lane_site: Option<usize>,
    /// Ordered catalog ordinals for an atomic scratch route, or an empty list to discover.
    pub route_lane_sites: Option<Vec<usize>>,
    /// Maximum number of eligible grandchild bank sites in discovery order.
    pub packet_grandchild_bank_limit: Option<usize>,
    /// Reuse the same leased discard window across disjoint packet reload banks.
    pub packet_grandchild_shared_sink: bool,
    /// Discovered site ordinals that select scalar payloads before writing.
    pub packet_bank_payload_select_groups: Vec<usize>,
    /// Discovered site ordinals whose selected lanes define two register vectors directly.
    pub packet_bank_register_select_groups: Vec<usize>,
    /// Maximum distinct leased reload banks. None uses the transform's usual four.
    pub packet_grandchild_reload_banks: Option<usize>,
    /// Select a checked reload palette and its child routes using CP-SAT.
    pub packet_grandchild_cpsat_choice: bool,
    pub packet_grandchild_cpsat_seed_bounded: bool,
    /// Route selected children through a distinct reload bank.
    pub packet_child_dedicated_bank: bool,
    /// Exchange the two leased windows between child and descendant writes.
    pub packet_child_exchanged_bank_sites: Vec<(usize, usize)>,
    /// Omit sink-only WAW edges with an unobserved interval and guaranteed restore.
    pub relax_dead_sink_waw: bool,
    /// Offer a certified shared-window scalar broadcast alternative to whole-kernel CP-SAT.
    pub broadcast_reload_limit: usize,
    /// Select every certified staged form in an explicit experimental control.
    pub force_broadcast_reload: bool,
    /// Permit tied, program-ordered real STORE slots in straight-line SSA.
    pub allow_ordered_store_ties: bool,
    /// Child selectors borrowing the bank and first route of a matched grandchild.
    pub packet_child_shared_bank_sites: Vec<(usize, usize)>,
    /// Explicit (round, group) grandchild bank sites, mutually exclusive with the limit.
    pub packet_grandchild_bank_sites: Option<Vec<(usize, usize)>>,
    /// Optional counts of compiler-discovered pack XOR sites by consumer round.
    pub pack_xor_prefix: Option<Vec<usize>>,
    /// Selected round, group and bitmask of child arms assembled through a leased window.
    pub child_arm_banks: Vec<(usize, usize, u8)>,
    pub shared_route: Option<[usize; 3]>,
    /// Explicit pure CSE class mask. None shares all when the rule is enabled.
    pub pure_cse_classes: Option<Vec<usize>>,
    /// Signature of the SSA that produced the class IDs.
    pub pure_cse_signature: Option<String>,
}

/// A rewrite rule the pipeline can apply to the finished program (`--transform`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub enum TransformKind {
    /// Hash stages 2+3 in three ops (`transform::hash_merge`, catalogue rule 3, proof R8).
    HashMerge,
    /// Wrap-round zero shared, depth-0 index update from a provably zero index, initial index
    /// load dead (`transform::prune_index`, catalogue rules 5-7, proof R12). Declares the input
    /// precondition "initial indices are 0".
    PruneIndex,
    /// Declares the output contract "final indices are not observed": index stores stop being
    /// roots and dead code elimination does the rest (`transform::values_only`, rule 9).
    ValuesOnly,
    /// Bit-driven tree access reads the branch bits of earlier rounds instead of extracting
    /// them from the index (`transform::select_bits`, rule 11, proofs R15): the program
    /// `select_bit_source = path` emits. Declares the input precondition "initial indices are
    /// 0" (the zero-based chain of the first pass starts at the loaded index).
    SelectBitsPath,
    /// Every index value to the mirrored form `n = L_d - idx`, or none
    /// (`transform::mirror_index`, rule 8, proofs R10, R15): the program
    /// `index_form = mirrored` emits. Declares the input precondition "initial indices are 0".
    MirrorIndex,
    /// `val ^ (node ^ K)` as `(val ^ K) ^ node` at every gather (`transform::critical_path`,
    /// proof R16): the program `reassociate_gather_xor` emits.
    ReassociateGatherXor,
    /// The final index conversion `V - (2p + b)` as `multiply_add(p, -2, V) - b`
    /// (`transform::critical_path`, proof R17): the program `index_early_terms = Final` emits.
    IndexEarlyFinal,
    /// Also each group's first gather address: the program `index_early_terms = FirstGather`
    /// emits.
    IndexEarlyFirstGather,
    /// The round XOR below the top select, `val ^ sel(c, a, b)` as `sel(c, val ^ a, val ^ b)`,
    /// in the rounds up to the first wrap (`transform::critical_path`, proof R18): the program
    /// `select_xor_pushdown = FirstPass` emits. Needs the tree size (for the forest height).
    SelectXorPushdownFirstPass,
    /// The same in every round: the program `select_xor_pushdown = All` emits.
    SelectXorPushdownAll,
    /// Compute the branch bit feeding a nearby load independently of the last hash XOR.
    EarlyBranchBit,
    /// Compute the predicate of a live cached select independently of the last hash XOR.
    EarlySelectBit,
    /// `(e ^ u) ^ K` as `(e ^ K) ^ u` where `u` is computed from `e` and the lazy word `e ^ u`
    /// has no other reader (`transform::critical_path`, proof R28): the restore of the true
    /// hash no longer waits for the lazy tail XOR. Same op count.
    HashTailFold,
    /// The tree access of every round and group as `CompilerConfig::transform_access_plan`
    /// says (`transform::apply`, catalogue rules 10, 10a and 15): the program
    /// `ProblemSpec::access_plan` emits. Unlike the other rules its alternatives are not built
    /// from the ops alone: the kernel builder emits the canonical program (gather at every
    /// choice site) with every alternative of every choice site built next to it by the
    /// emitter's own per-encoding builders (dead code), and the transform rewires each site to
    /// the planned alternative, reorders, and removes the rest. It must therefore be the first
    /// transform, on a program that comes from the kernel builder
    /// (`KernelConfig::check_transforms`).
    TreeAccess,
    /// Forward a preceding store of the same value width to an in-bounds load.
    MemoryForward,
    /// Recover exclusive address packs from live packet fields.
    LoadedAddressField,
    /// Offer a Boolean select's existing direct FMA arm when both columns have a constant displacement.
    CollectedFieldSelectDelta,
    /// Offer the direct FMA when the arms of two parallel muxes have a common displacement.
    ParallelMuxDelta,
    /// Force that FMA and retire its unused upper mux.
    ParallelMuxFma,
    /// Force the proved direct FMA and remove dead column assembly producers.
    CollectedFieldSelectFma,
    /// Share one in-bounds vector read among adjacent scalar loads.
    CoalesceLoads,
    /// Read the header pointers with one vector load from the zero word, and drop `p + 0`
    /// address copies (`transform::header_read`).
    HeaderRead,
    /// Reuse an earlier live header vector lane in place of a duplicate scalar header read.
    HeaderLoadForward,
    /// Rebase `B + 8k` addresses on earlier addresses of `B` (`transform::pointer_increments`).
    PointerIncrements,
    /// Elide scalar sources of VSTORE words that no observer can read.
    DeadVstorePadding,
    /// Compact an exclusive three-field spill whose root is already consumed.
    CompactChildStaging,
    /// Consider a vector select backed by restored output memory under the conservative cost policy.
    MemoryBankSelect,
    /// Materialize one legal vector select regardless of cost, for experiments.
    MemoryBankSelectForceOne,
    /// Stage a packed scalar select row in two restored Tree packets.
    SnapshotTable,
    /// Route one eligible select's producer lanes into a scratch vector group.
    RouteLanesScratchOne,
    /// Route one eligible select's producer lanes through a restored output slice.
    RouteLanesBankOne,
    /// Load an in-tree window and fold lane extraction into the first XOR.
    FusedLoadWindow,
    /// Compute a terminal packed-tree address through flow selects of shared offsets.
    AffinePacketAddress,
    /// Force the proved late-bit affine join used by the optional native CP-SAT choice.
    AffineBitJoin,
    /// Fold translated affine inputs into scalar intercepts and select arms.
    AffineDisplacement,
    /// Compute a two-bit path update through vector flow selects.
    TwoBitPath,
    /// Discover legal bank route sites without changing SSA.
    RouteLanesBankSites,
    /// Reuse an earlier identical pure expression.
    PureCse,
    /// Reuse equal expressions after deferred packet addresses become live.
    LatePureCse,
    /// Canonicalize equal scalar addresses after all memory lowering.
    AddressCse,
    /// Materialize exact unit-coefficient FMAs as full-width add and subtraction.
    UnitScaleFma,
    /// Order VLOADs only against stores that can affect demanded lanes.
    ObservedVloadLanes,
    /// Reuse an already-required uniform vector lane as a scalar literal.
    ResidentVectorLiteral,
    PackXor,
    PackXorStrided,
    CancelXorMasks,
    /// Fold the high bit of an exclusive three-bit packet address into a shared bias.
    PacketAddressMixed,
    PacketGrandchildBank,
    SharedRoute,
    /// Small lane-uniform constant vectors derived from a dependency-free ones vector
    /// (`z == z`) instead of broadcast from scalar constants.
    VectorConstants,
    /// Offer the `vector-constants` derivations as per-constant alternatives (the scheduler
    /// chooses) instead of applying them.
    VectorConstantsChoice,
}

/// Height of the full tree used to choose first-pass rounds for select XOR pushdown.
pub(super) fn full_tree_height(n: usize) -> Result<usize, String> {
    let size = n.checked_add(1).filter(|s| n > 0 && s.is_power_of_two())
        .ok_or_else(|| format!("select-xor-pushdown-first-pass: {} nodes is not a full binary tree of representable size", n))?;
    Ok(size.trailing_zeros() as usize - 1)
}

impl TransformKind {
    /// Every transform, in declaration order.
    pub const ALL: [TransformKind; 51] = [
        TransformKind::HashMerge,
        TransformKind::PruneIndex,
        TransformKind::ValuesOnly,
        TransformKind::SelectBitsPath,
        TransformKind::MirrorIndex,
        TransformKind::ReassociateGatherXor,
        TransformKind::IndexEarlyFinal,
        TransformKind::IndexEarlyFirstGather,
        TransformKind::SelectXorPushdownFirstPass,
        TransformKind::SelectXorPushdownAll,
        TransformKind::EarlyBranchBit,
        TransformKind::EarlySelectBit,
        TransformKind::TreeAccess,
        TransformKind::MemoryForward,
        TransformKind::LoadedAddressField,
        TransformKind::CollectedFieldSelectDelta,
        TransformKind::ParallelMuxDelta,
        TransformKind::ParallelMuxFma,
        TransformKind::CollectedFieldSelectFma,
        TransformKind::CoalesceLoads,
        TransformKind::MemoryBankSelect,
        TransformKind::MemoryBankSelectForceOne,
        TransformKind::SnapshotTable,
        TransformKind::RouteLanesScratchOne,
        TransformKind::RouteLanesBankOne,
        TransformKind::FusedLoadWindow,
        TransformKind::AffinePacketAddress,
        TransformKind::AffineBitJoin,
        TransformKind::AffineDisplacement,
        TransformKind::TwoBitPath,
        TransformKind::RouteLanesBankSites,
        TransformKind::PureCse,
        TransformKind::LatePureCse,
        TransformKind::AddressCse,
        TransformKind::UnitScaleFma,
        TransformKind::ObservedVloadLanes,
        TransformKind::ResidentVectorLiteral,
        TransformKind::PackXor,
        TransformKind::PackXorStrided,
        TransformKind::CancelXorMasks,
        TransformKind::PacketAddressMixed,
        TransformKind::PacketGrandchildBank,
        TransformKind::SharedRoute,
        TransformKind::HeaderRead,
        TransformKind::HeaderLoadForward,
        TransformKind::PointerIncrements,
        TransformKind::DeadVstorePadding,
        TransformKind::CompactChildStaging,
        TransformKind::VectorConstants,
        TransformKind::VectorConstantsChoice,
        TransformKind::HashTailFold,
    ];

    /// Parse the CLI/binding spelling.
    ///
    /// # Arguments
    /// * `s` - One of the spellings `as_str` returns (`"hash-merge"`, ...,
    ///   `"select-xor-pushdown-all"`).
    ///
    /// # Returns
    /// The transform, or an error message naming the valid values.
    pub fn from_str(s: &str) -> Result<Self, String> {
        Self::ALL.iter().copied().find(|t| t.as_str() == s).ok_or_else(|| {
            let names: Vec<String> = Self::ALL.iter().map(|t| format!("'{}'", t.as_str())).collect();
            format!("Invalid transform '{}': must be one of {}", s, names.join(", "))
        })
    }

    /// The CLI/binding spelling.
    pub fn as_str(&self) -> &'static str {
        match self {
            TransformKind::HashMerge => "hash-merge",
            TransformKind::PruneIndex => "prune-index",
            TransformKind::ValuesOnly => "values-only",
            TransformKind::SelectBitsPath => "select-bits-path",
            TransformKind::MirrorIndex => "mirror-index",
            TransformKind::ReassociateGatherXor => "reassociate-gather-xor",
            TransformKind::IndexEarlyFinal => "index-early-final",
            TransformKind::IndexEarlyFirstGather => "index-early-first-gather",
            TransformKind::SelectXorPushdownFirstPass => "select-xor-pushdown-first-pass",
            TransformKind::SelectXorPushdownAll => "select-xor-pushdown-all",
            TransformKind::EarlyBranchBit => "early-branch-bit",
            TransformKind::EarlySelectBit => "early-select-bit",
            TransformKind::TreeAccess => "tree-access",
            TransformKind::MemoryForward => "memory-forward",
            TransformKind::LoadedAddressField => "loaded-address-field",
            TransformKind::ParallelMuxDelta => "parallel-mux-delta",
            TransformKind::ParallelMuxFma => "parallel-mux-fma",
            TransformKind::CollectedFieldSelectDelta => "collected-field-select-delta",
            TransformKind::CollectedFieldSelectFma => "collected-field-select-fma",
            TransformKind::CoalesceLoads => "coalesce-loads",
            TransformKind::MemoryBankSelect => "memory-bank-select",
            TransformKind::MemoryBankSelectForceOne => "memory-bank-select-force-one",
            TransformKind::SnapshotTable => "snapshot-table",
            TransformKind::RouteLanesScratchOne => "route-lanes-scratch-one",
            TransformKind::RouteLanesBankOne => "route-lanes-bank-one",
            TransformKind::FusedLoadWindow => "fused-load-window",
            TransformKind::AffinePacketAddress => "affine-packet-address",
            TransformKind::AffineBitJoin => "affine-bit-join",
            TransformKind::AffineDisplacement => "affine-displacement",
            TransformKind::TwoBitPath => "two-bit-path",
            TransformKind::RouteLanesBankSites => "route-lanes-bank-sites",
            TransformKind::PureCse => "pure-cse",
            TransformKind::LatePureCse => "late-pure-cse",
            TransformKind::AddressCse => "address-cse",
            TransformKind::UnitScaleFma => "unit-scale-fma",
            TransformKind::ObservedVloadLanes => "observed-vload-lanes",
            TransformKind::ResidentVectorLiteral => "resident-vector-literal",
            TransformKind::PacketGrandchildBank => "packet-grandchild-bank",
            TransformKind::PackXor => "pack-xor",
            TransformKind::PackXorStrided => "pack-xor-strided",
            TransformKind::CancelXorMasks => "cancel-xor-masks",
            TransformKind::PacketAddressMixed => "packet-address-mixed",
            TransformKind::SharedRoute => "shared-route",
            TransformKind::HeaderRead => "header-read",
            TransformKind::HeaderLoadForward => "header-load-forward",
            TransformKind::PointerIncrements => "pointer-increments",
            TransformKind::DeadVstorePadding => "dead-vstore-padding",
            TransformKind::CompactChildStaging => "compact-child-staging",
            TransformKind::VectorConstants => "vector-constants",
            TransformKind::VectorConstantsChoice => "vector-constants-choice",
            TransformKind::HashTailFold => "hash-tail-fold",
        }
    }
}


/// Forced encodings for a greedy-only build. `None` = the greedy decides.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct GreedyForcedChoices {
    /// Every ConstChoice as this encoding (`Load` or `AddImm`).
    pub const_choice: Option<crate::types::ConstChoiceEncoding>,
    /// Every SelectChoice as this encoding.
    pub select_choice: Option<crate::types::SelectChoiceEncoding>,
    /// `Some(true)`: every shiftable vector op on the scalar ALU; `Some(false)`: none.
    pub valu_shift: Option<bool>,
}

/// Scratch size used for "no scratch constraint" (`--no-scratch-constraint`): large enough that
/// no schedule of the benchmark kernel comes near it, small enough for the simulator to allocate.
pub const UNBOUNDED_SCRATCH_WORDS: usize = 1 << 20;

impl Default for CompilerConfig {
    fn default() -> Self {
        CompilerConfig {
            enable_valu_shift: true,
            enable_ssa_dce: true,
            scheduling_pressure_policy: PressurePolicyKind::default(),
            verify_same_cycle_scratch: true,
            export_error_json: true,
            greedy_use_full_bounds: false,
            enable_const_choice_hint_pass: false,
            enable_select_choice_hint_pass: false,
            enable_valu_shift_hint_pass: false,
            enable_schedule_with_fixed_choices: false,
            greedy_barriers: GreedyBarrierMode::default(),
            greedy_priority: GreedyPriorityKind::default(),
            greedy_stagger_cycles: DEFAULT_GREEDY_STAGGER_CYCLES,
            greedy_groups_in_flight: DEFAULT_GREEDY_GROUPS_IN_FLIGHT,
            greedy_split_shift: false,
            greedy_split_justify_only: false,
            parallel_mux_displacements: None,
            greedy_justify_iterations: 0,
            cpsat_split_shift_hint: false,
            cpsat_greedy_policy_bounds: false,
            window_spec_json: None,
            greedy_shift_policy: GreedyShiftPolicyKind::default(),
            greedy_shift_target: None,
            greedy_load_priority: super::ssa_greedy::LoadPriority::Key,
            greedy_flow_priority: super::ssa_greedy::FlowPriority::Key,
            greedy_select_overflow: super::ssa_greedy::SelectOverflow::Never,
            greedy_budget_force: super::ssa_greedy::BudgetForce::SameCycle,
            greedy_alu_priority: super::ssa_greedy::AluPriority::Key,
            greedy_store_fanout_first: false,
            greedy_const_policy: super::ssa_greedy::ConstPolicy::Default,
            greedy_alt_policy: super::pipeline::passes::resolve_alt_groups::GreedyAltPolicy::Off,
            greedy_early_stagger: None,
            greedy_forced: GreedyForcedChoices::default(),
            pressure_thresholds: PressureThresholds::default(),
            greedy_budget_headroom: 0,
            scratch_size: SCRATCH_SIZE,
            cpsat_scratch_constraint: true,
            scratch_model: ScratchModel::default(),
            transforms: Vec::new(),
            early_branch_bit_groups: None,
            affine_packet_limit: None,
            pointer_immediate_limit: 0,
            retain_index_header_lane: false,
            select_choice_forms: false,
            two_bit_path_prefix: None,
            address_forms: std::collections::BTreeMap::new(),
            transform_batch_size: None,
            transform_n_nodes: None,
            transform_header: None,
            transform_access_plan: None,
            route_lane_site: None,
            packet_grandchild_bank_limit: None,
            packet_grandchild_shared_sink: false,
            packet_bank_payload_select_groups: Vec::new(),
            packet_bank_register_select_groups: Vec::new(),
            packet_grandchild_reload_banks: None,
            packet_grandchild_cpsat_choice: false,
            packet_grandchild_cpsat_seed_bounded: false,
            packet_child_dedicated_bank: false,
            packet_child_exchanged_bank_sites: Vec::new(),
            relax_dead_sink_waw: false,
            broadcast_reload_limit: 0,
            force_broadcast_reload: false,
            allow_ordered_store_ties: false,
            packet_child_shared_bank_sites: Vec::new(),
            packet_grandchild_bank_sites: None,
            route_lane_sites: None,
            pack_xor_prefix: None,
            child_arm_banks: Vec::new(),
            shared_route: None,
            pure_cse_classes: None,
            pure_cse_signature: None,
        }
    }
}

impl CompilerConfig {
    pub(crate) fn has_transforms(&self) -> bool {
        !self.transforms.is_empty() || !self.address_forms.is_empty()
    }

    /// True when the scratch limit is relaxed beyond the machine's: a kernel built this way is
    /// an analysis reference, not a kernel for the real machine.
    pub fn is_relaxed_scratch(&self) -> bool {
        self.scratch_size > SCRATCH_SIZE || !self.cpsat_scratch_constraint
    }

    /// Scratch words the schedulers may count as live: `scratch_size`, less the word reserved
    /// for the zero register when there is one.
    ///
    /// # Arguments
    /// * `zero_vreg_reserved` - Address 0 is reserved for the zero register
    pub fn effective_scratch_budget(&self, zero_vreg_reserved: bool) -> usize {
        super::tick_tock_ssa::effective_scratch_budget(self.scratch_size, zero_vreg_reserved)
    }

    /// Scratch budget handed to a CP-SAT solve: `effective_scratch_budget`, or 0 (no scratch
    /// section in the model) when `cpsat_scratch_constraint` is false.
    ///
    /// # Arguments
    /// * `zero_vreg_reserved` - Address 0 is reserved for the zero register
    pub fn cpsat_scratch_budget(&self, zero_vreg_reserved: bool) -> usize {
        if self.cpsat_scratch_constraint {
            self.effective_scratch_budget(zero_vreg_reserved)
        } else {
            0
        }
    }

    /// The configured pressure policy with any threshold overrides applied.
    pub fn pressure_policy(&self) -> Box<dyn super::ssa_greedy::pressure_policy::PressurePolicy> {
        use super::ssa_greedy::pressure_policy::{
            AdaptivePolicy, CascadePolicy, GreedyPolicy, PressureGatedPolicy,
            PressureThrottledPolicy,
        };
        let t = &self.pressure_thresholds;
        match self.scheduling_pressure_policy {
            PressurePolicyKind::Greedy => Box::new(GreedyPolicy),
            PressurePolicyKind::PressureThrottled => {
                let mut policy = PressureThrottledPolicy::default();
                policy.soft_threshold_fraction = t.soft.unwrap_or(policy.soft_threshold_fraction);
                Box::new(policy)
            }
            PressurePolicyKind::PressureGated => {
                let mut policy = PressureGatedPolicy::default();
                policy.soft_threshold_fraction = t.soft.unwrap_or(policy.soft_threshold_fraction);
                policy.critical_threshold_fraction =
                    t.critical.unwrap_or(policy.critical_threshold_fraction);
                Box::new(policy)
            }
            PressurePolicyKind::Adaptive => {
                let mut policy = AdaptivePolicy::default();
                policy.soft_threshold_fraction = t.soft.unwrap_or(policy.soft_threshold_fraction);
                policy.critical_threshold_fraction =
                    t.critical.unwrap_or(policy.critical_threshold_fraction);
                policy.inflation_threshold_fraction =
                    t.inflation.unwrap_or(policy.inflation_threshold_fraction);
                Box::new(policy)
            }
            PressurePolicyKind::Cascade => {
                let mut policy = CascadePolicy::default();
                policy.soft_threshold_fraction = t.soft.unwrap_or(policy.soft_threshold_fraction);
                policy.critical_threshold_fraction =
                    t.critical.unwrap_or(policy.critical_threshold_fraction);
                policy.inflation_threshold_fraction =
                    t.inflation.unwrap_or(policy.inflation_threshold_fraction);
                Box::new(policy)
            }
        }
    }

    /// The scratch budget the greedy schedules against: `budget` less the configured headroom.
    pub fn greedy_scratch_budget(&self, budget: usize) -> usize {
        budget.saturating_sub(self.greedy_budget_headroom)
    }

    /// Schedule-shape switches for the greedy scheduler, as configured here.
    pub fn greedy_shape(&self) -> super::ssa_greedy::GreedyShape {
        use super::ssa_greedy::{GreedyPriority, GreedyShape};
        GreedyShape {
            priority: match self.greedy_priority {
                GreedyPriorityKind::Fifo => GreedyPriority::Fifo,
                GreedyPriorityKind::Wavefront => GreedyPriority::Wavefront {
                    stagger_cycles: self.greedy_stagger_cycles,
                    groups_in_flight: (self.greedy_groups_in_flight > 0)
                        .then_some(self.greedy_groups_in_flight),
                },
            },
            split_shift: self.greedy_split_shift,
            scratch_pools: self.scratch_model.is_pools(),
            pool_caps: None,
            // Set by the scheduling passes from the pipeline configuration.
            forced_shift_ops: Default::default(),
            load_priority: self.greedy_load_priority,
            flow_priority: self.greedy_flow_priority,
            select_overflow: self.greedy_select_overflow,
            budget_force: self.greedy_budget_force,
            alu_priority: self.greedy_alu_priority,
            store_fanout_first: self.greedy_store_fanout_first,
            const_policy: self.greedy_const_policy,
            early_stagger: self.greedy_early_stagger,
            shift_policy: {
                use super::ssa_greedy::ShiftPolicy;
                let target = self.greedy_shift_target;
                match self.greedy_shift_policy {
                    GreedyShiftPolicyKind::WhenFull => ShiftPolicy::WhenFull,
                    GreedyShiftPolicyKind::Reserve => ShiftPolicy::Reserve,
                    GreedyShiftPolicyKind::Pace => ShiftPolicy::Pace { target },
                    GreedyShiftPolicyKind::ReservePace => ShiftPolicy::ReservePace { target },
                }
            },
        }
    }
}

/// When the greedy runs a shiftable vector op on the scalar ALU (`--greedy-shift-policy`).
///
/// See `ssa_greedy::ShiftPolicy`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum GreedyShiftPolicyKind {
    /// Only when the vector slots are full (default).
    #[default]
    WhenFull,
    /// Also when the free vector slots are wanted by non-shiftable ops later in the cycle.
    Reserve,
    /// Also whenever behind the pace toward a target number of shifts.
    Pace,
    /// `Reserve` or `Pace`.
    ReservePace,
}

impl GreedyShiftPolicyKind {
    /// Parse the CLI/binding spelling.
    ///
    /// # Arguments
    /// * `s` - `"when-full"`, `"reserve"`, `"pace"` or `"reserve-pace"`
    ///
    /// # Returns
    /// The kind, or an error message naming the valid values.
    pub fn from_str(s: &str) -> Result<Self, String> {
        match s {
            "when-full" => Ok(GreedyShiftPolicyKind::WhenFull),
            "reserve" => Ok(GreedyShiftPolicyKind::Reserve),
            "pace" => Ok(GreedyShiftPolicyKind::Pace),
            "reserve-pace" => Ok(GreedyShiftPolicyKind::ReservePace),
            other => Err(format!(
                "Invalid greedy_shift_policy '{}': must be 'when-full', 'reserve', 'pace' or 'reserve-pace'",
                other
            )),
        }
    }
}

/// Kernel configuration parameters.
///
/// Thin wrapper combining `ProblemSpec` (what to emit) and `CompilerConfig`
/// (how to optimize). Delegation methods on `KernelConfig` forward to `spec`
/// so that callers using `config.n_groups()` etc. continue to work.
#[derive(Debug, Clone)]
pub struct KernelConfig {
    /// Emission concern: problem dimensions and what to emit.
    pub spec: ProblemSpec,
    /// Compilation concern: scheduling and optimization options.
    pub compiler: CompilerConfig,
}

impl Default for KernelConfig {
    fn default() -> Self {
        KernelConfig {
            spec: ProblemSpec::default(),
            compiler: CompilerConfig::default(),
        }
    }
}

impl KernelConfig {
    /// Create a new kernel configuration
    pub fn new(forest_height: usize, n_nodes: usize, batch_size: usize, rounds: usize) -> Self {
        KernelConfig {
            spec: ProblemSpec {
                forest_height,
                n_nodes,
                batch_size,
                rounds,
                ..Default::default()
            },
            compiler: CompilerConfig::default(),
        }
    }

    /// True if the `tree-access` transform is requested (`CompilerConfig::transforms`).
    pub fn tree_access_transform(&self) -> bool {
        self.compiler.transforms.contains(&TransformKind::TreeAccess)
    }

    /// Check the `tree-access` transform against the emission options: it needs its plan,
    /// must run first, and must be the only thing that chooses the tree access.
    ///
    /// # Returns
    /// `Err` when the transform has no plan or a plan is given without the transform; when it
    /// is not the first transform or is given twice; when the emitter is also told how to
    /// access the tree (`access_plan`, `cached_select`, `depth4_select_after_wrap_only`, or a
    /// nonzero `shallow_packet_groups` prefix); when the index is not mirrored (the branch bits of a
    /// zero-based index chain are not matched), or `mirror-index` is among the transforms (it
    /// would have nothing to rewrite); with the critical-path rewrites R16 to R18
    /// (the alternatives are built without them); or when the plan does not fit the problem.
    pub fn check_transforms(&self) -> Result<(), String> {
        // Coalescing checks the whole load footprint and intervening writes.
        // RouteLanesScratchOne routes through scalar selects without allocating a memory bank.
        // PackXor is scratch-only when no child-arm bank is requested.
        // Child staging proves disjointness from all other original effects and stays in Indices.
        let changes_memory = !self.compiler.child_arm_banks.is_empty()
            || self.compiler.transforms.iter().any(|kind| !matches!(kind,
                TransformKind::PureCse | TransformKind::LatePureCse | TransformKind::AddressCse | TransformKind::UnitScaleFma | TransformKind::ObservedVloadLanes | TransformKind::ResidentVectorLiteral | TransformKind::ParallelMuxDelta | TransformKind::ParallelMuxFma | TransformKind::TwoBitPath | TransformKind::AffinePacketAddress | TransformKind::AffineBitJoin
                    | TransformKind::PackXor | TransformKind::RouteLanesScratchOne | TransformKind::CoalesceLoads | TransformKind::PacketGrandchildBank
                    | TransformKind::HeaderRead | TransformKind::HeaderLoadForward | TransformKind::PointerIncrements
                    | TransformKind::HashTailFold | TransformKind::VectorConstants | TransformKind::EarlySelectBit
                    | TransformKind::CompactChildStaging));
        if self.spec.packet_records.iter().any(|r| r.lease_values) && changes_memory {
            return Err("leasing input values for packet records requires exclusive native memory effects".into());
        }
        if self.compiler.transforms.contains(&TransformKind::PacketGrandchildBank)
            && self.spec.packet_records.iter().any(|r| r.tree_lease.is_some_and(|lease| !lease.tree_first))
        {
            return Err("packet-grandchild-bank requires a single affine packet address".into());
        }

        if self.spec.deep_pointer_mode != DeepPointerMode::Off
            && self.compiler.transforms.contains(&TransformKind::TreeAccess)
        {
            return Err("deep pointer mode cannot instantiate a separate tree access plan".into());
        }

        if let Some(sites) = &self.compiler.route_lane_sites {
            let terminal = self.compiler.transforms.iter().rfind(|&&kind| !matches!(kind, TransformKind::LatePureCse | TransformKind::AddressCse | TransformKind::UnitScaleFma | TransformKind::ObservedVloadLanes | TransformKind::ResidentVectorLiteral | TransformKind::ParallelMuxDelta | TransformKind::ParallelMuxFma | TransformKind::AffineBitJoin));
            if self.compiler.route_lane_site.is_some() || terminal != Some(&TransformKind::RouteLanesScratchOne) {
                return Err("route_lane_sites requires terminal route-lanes-scratch-one without route_lane_site".into());
            }
            let unique: std::collections::HashSet<_> = sites.iter().collect();
            if unique.len() != sites.len() {
                return Err("route_lane_sites must contain distinct ordinals".into());
            }
        }
        if let Some(prefix) = &self.compiler.early_branch_bit_groups {
            if !self.compiler.transforms.iter().any(|t| matches!(t, TransformKind::EarlyBranchBit | TransformKind::EarlySelectBit)) {
                return Err("early_branch_bit_groups needs --transform early-branch-bit or early-select-bit".into());
            }
            if prefix.len() != self.spec.rounds || prefix.iter().any(|&n| n > self.spec.n_groups()) {
                return Err(format!("early_branch_bit_groups requires {} counts from 0 to {}",
                    self.spec.rounds, self.spec.n_groups()));
            }
        }
        let mut exchanged = std::collections::HashSet::new();
        if self.compiler.packet_child_exchanged_bank_sites.iter().any(|site| {
            !self.compiler.packet_child_shared_bank_sites.contains(site) || !exchanged.insert(site)
        }) {
            return Err("exchanged child banks require distinct selected child sites".into());
        }
        if !exchanged.is_empty()
            && (self.compiler.packet_grandchild_cpsat_choice
                || !self.compiler.packet_bank_payload_select_groups.is_empty()
                || !self.compiler.packet_bank_register_select_groups.is_empty())
        {
            return Err("exchanged child banks require fixed ordinary store routing".into());
        }
        if self.compiler.packet_child_dedicated_bank && self.compiler.packet_child_shared_bank_sites.is_empty() {
            return Err("packet_child_dedicated_bank requires selected child sites".into());
        }
        if !self.compiler.packet_child_shared_bank_sites.is_empty() {
            let mut seen = std::collections::HashSet::new();
            if !self.compiler.transforms.contains(&TransformKind::PacketGrandchildBank)
                || self.compiler.packet_child_shared_bank_sites.iter().any(|&(r, g)| {
                    r >= self.spec.rounds || g >= self.spec.n_groups() || !seen.insert((r, g))
                }) {
                return Err("packet_child_shared_bank_sites requires packet-grandchild-bank and distinct in-range round/group pairs".into());
            }
        }
        if (!self.compiler.packet_bank_payload_select_groups.is_empty() || !self.compiler.packet_bank_register_select_groups.is_empty()) && !self.compiler.transforms.contains(&TransformKind::PacketGrandchildBank) {
            return Err("packet bank payload and register select groups require packet-grandchild-bank".into());
        }
        if self.compiler.packet_grandchild_shared_sink && !self.compiler.transforms.contains(&TransformKind::PacketGrandchildBank) {
            return Err("packet_grandchild_shared_sink requires packet-grandchild-bank".into());
        }
        if let Some(count) = self.compiler.packet_grandchild_reload_banks {
            if count == 0 || !self.compiler.transforms.contains(&TransformKind::PacketGrandchildBank) {
                return Err("packet_grandchild_reload_banks requires a positive count and packet-grandchild-bank".into());
            }
        }
        if self.compiler.packet_grandchild_cpsat_seed_bounded && !self.compiler.packet_grandchild_cpsat_choice {
            return Err("packet_grandchild_cpsat_seed_bounded requires packet_grandchild_cpsat_choice".into());
        }
        if self.compiler.packet_grandchild_cpsat_choice
            && !self.compiler.transforms.contains(&TransformKind::PacketGrandchildBank)
        {
            return Err("packet_grandchild_cpsat_choice requires packet-grandchild-bank".into());
        }
        if self.compiler.packet_grandchild_bank_limit.is_some()
            && !self.compiler.transforms.contains(&TransformKind::PacketGrandchildBank)
        {
            return Err("packet_grandchild_bank_limit requires packet-grandchild-bank".into());
        }
        if let Some(sites) = &self.compiler.packet_grandchild_bank_sites {
            if self.compiler.packet_grandchild_bank_limit.is_some()
                || !self.compiler.transforms.contains(&TransformKind::PacketGrandchildBank)
            {
                return Err("packet_grandchild_bank_sites requires packet-grandchild-bank without a bank limit".into());
            }
            let mut seen = std::collections::HashSet::new();
            if sites.iter().any(|&(r, g)| {
                r >= self.spec.rounds || g >= self.spec.n_groups() || !seen.insert((r, g))
            }) {
                return Err("packet_grandchild_bank_sites requires distinct in-range round/group pairs".into());
            }
        }
        let mut bank_groups = std::collections::HashSet::new();
        for &(round, group, mask) in &self.compiler.child_arm_banks {
            if !self.compiler.transforms.contains(&TransformKind::PackXor)
                || round >= self.spec.rounds || group >= self.spec.n_groups()
                || !matches!(mask, 1..=3 | 4) || !bank_groups.insert((round, group))
            {
                return Err("child_arm_banks requires pack-xor and distinct in-range round/group rows with an arm mask in 1..=3, or 4 for the bit-addressed route".into());
            }
        }
        if self.compiler.pack_xor_prefix.is_some() && !self.compiler.transforms.contains(&TransformKind::PackXor) {
            return Err("pack_xor_prefix requires the pack-xor transform".into());
        }
        let path_count = self.compiler.transforms.iter().filter(|&&t| t == TransformKind::TwoBitPath).count();
        if path_count > 1 || (path_count == 0 && self.compiler.two_bit_path_prefix.is_some()) {
            return Err("two_bit_path_prefix requires exactly one --transform two-bit-path".into());
        }
        if let Some(prefix) = &self.compiler.two_bit_path_prefix {
            if prefix.len() != self.spec.rounds || prefix.iter().any(|&n| n > self.spec.n_groups()) {
                return Err("two_bit_path_prefix needs one valid group limit per round".into());
            }
        }
        let affine_count = self.compiler.transforms.iter().filter(|&&t| t == TransformKind::AffinePacketAddress).count();
        if affine_count > 1 || (affine_count == 0 && self.compiler.affine_packet_limit.is_some()) {
            return Err("affine_packet_limit requires exactly one --transform affine-packet-address".into());
        }
        for (enabled, kind, option) in [
            (self.compiler.pointer_immediate_limit > 0, TransformKind::PointerIncrements, "pointer_immediate_limit"),
            (self.compiler.retain_index_header_lane, TransformKind::HeaderRead, "retain_index_header_lane"),
        ] {
            if enabled && self.compiler.transforms.iter().filter(|&&t| t == kind).count() != 1 {
                return Err(format!("{option} requires exactly one --transform {}", kind.as_str()));
            }
        }
        if self.compiler.shared_route.is_some() && !self.compiler.transforms.contains(&TransformKind::SharedRoute) {
            return Err("shared_route needs --transform shared-route".into());
        }
        let late_cse_count = self.compiler.transforms.iter().filter(|&&t| t == TransformKind::LatePureCse).count();
        if late_cse_count > 1 {
            return Err("--transform late-pure-cse may be given only once".into());
        }
        if self.compiler.transforms.iter().filter(|&&t| t == TransformKind::UnitScaleFma).count() > 1 {
            return Err("--transform unit-scale-fma may be given only once".into());
        }
        if self.compiler.transforms.iter().filter(|&&t| t == TransformKind::AddressCse).count() > 1 {
            return Err("--transform address-cse may be given only once".into());
        }
        if self.compiler.transforms.iter().filter(|&&t| t == TransformKind::ResidentVectorLiteral).count() > 1 {
            return Err("--transform resident-vector-literal may be given only once".into());
        }
        let pure_cse_count = self.compiler.transforms.iter().filter(|&&t| t == TransformKind::PureCse).count();
        if pure_cse_count > 1 {
            return Err("--transform pure-cse may be given only once".into());
        }
        if pure_cse_count == 0 && (self.compiler.pure_cse_classes.is_some() || self.compiler.pure_cse_signature.is_some()) {
            return Err("a pure-cse mask requires --transform pure-cse".into());
        }
        if self.compiler.transforms.contains(&TransformKind::SelectXorPushdownFirstPass)
            && full_tree_height(self.spec.n_nodes)? != self.spec.forest_height
        {
            return Err(format!("select-xor-pushdown-first-pass: {} nodes do not match forest height {}",
                               self.spec.n_nodes, self.spec.forest_height));
        }
        let count = self.compiler.transforms.iter().filter(|&&t| t == TransformKind::TreeAccess).count();
        let plan = match (count, &self.compiler.transform_access_plan) {
            (0, None) => return Ok(()),
            (0, Some(_)) => {
                return Err("a transform plan (--transform-plan) is given without --transform tree-access".into())
            }
            (_, None) => return Err("--transform tree-access needs a plan (--transform-plan PATH)".into()),
            (_, Some(plan)) => plan,
        };
        if count > 1 || self.compiler.transforms.first() != Some(&TransformKind::TreeAccess) {
            return Err("--transform tree-access must be given once and before every other transform: it chooses \
                        among alternatives the emitter built next to each site of the program as emitted"
                .into());
        }
        if self.spec.access_plan.is_some()
            || self.spec.cached_select != CachedSelect::Standard
            || self.spec.depth4_select_after_wrap_only
            || self.spec.shallow_packet_groups.iter().any(|&n| n != 0)
        {
            return Err("--transform tree-access chooses the tree access of every round and group from the canonical \
                        emission; do not combine it with --emission-plan, --cached-select, \
                        --depth4-select-rounds or nonzero --shallow-packet-groups (the same sites would be chosen twice)"
                .into());
        }
        if self.spec.index_form != IndexForm::Mirrored {
            return Err("--transform tree-access needs --index-form mirrored: the branch bits of a zero-based index \
                        chain are not matched yet, so it cannot follow --transform mirror-index either"
                .into());
        }
        if self.compiler.transforms.contains(&TransformKind::MirrorIndex) {
            return Err("--transform tree-access cannot be combined with --transform mirror-index: the index is \
                        already mirrored by the emitter (--index-form mirrored), so mirror-index would rewrite nothing"
                .into());
        }
        if self.spec.reassociate_gather_xor
            || self.spec.index_early_terms != IndexEarlyTerms::None
            || self.spec.select_xor_pushdown != SelectXorPushdown::None
        {
            return Err("--transform tree-access does not support --reassociate-gather-xor, --index-early-terms or \
                        --select-xor-pushdown (R16 to R18 are emitter options; the alternatives are built without \
                        them); use --emission-plan"
                .into());
        }
        ProblemSpec { access_plan: Some(plan.clone()), ..self.spec.clone() }
            .check_access_plan()
            .map_err(|e| format!("transform plan: {}", e))
    }

    // --- Delegation to ProblemSpec ---

    /// Number of groups (batch_size / VLEN)
    pub fn n_groups(&self) -> usize {
        self.spec.n_groups()
    }

    /// Number of iterations (ceil(n_groups / 8) so that 1..7 groups still get one iter)
    pub fn n_iters(&self) -> usize {
        self.spec.n_iters()
    }

    /// Tree height (forest_height + 1)
    pub fn tree_height(&self) -> usize {
        self.spec.tree_height()
    }

    /// Get encoding flags for pseudo-consts
    pub fn encoding_flags(&self) -> ConstEncodingFlags {
        self.spec.encoding_flags()
    }

    /// True if tree-reduce selection should be used at the given tree depth.
    pub fn use_tree_reduce_at_depth(&self, depth: usize) -> bool {
        self.spec.use_tree_reduce_at_depth(depth)
    }
}

/// Check if a hash stage can use FMA (fused multiply-add) optimization
/// FMA is applicable when: op1='+', op2='+', op3='<<'
pub fn can_use_fma(stage: usize) -> bool {
    let (op1, _, op2, op3, _) = HASH_STAGES[stage];
    op1 == '+' && op2 == '+' && op3 == '<'
}

/// Get the FMA multiplier for a stage (1 + 2^shift)
pub fn fma_multiplier(stage: usize) -> Option<i64> {
    if can_use_fma(stage) {
        let (_, _, _, _, shift) = HASH_STAGES[stage];
        Some(1 + (1 << shift))
    } else {
        None
    }
}

/// First of the two adjacent hash stages that `ProblemSpec::merge_hash_stages` merges.
pub const MERGED_HASH_STAGE: usize = 2;

/// Constants of the merged form of hash stages `first` and `first + 1`.
///
/// When stage `first` fuses to `a * m + c` and the next stage is `(x + d) ^ (x << k)`,
/// the two stages together equal `(a * m1 + c1) ^ (a * m2 + c2)` with `m1 = m`,
/// `c1 = c + d`, `m2 = m << k`, `c2 = c << k`, all modulo 2^32 (the left shift distributes
/// over the multiply_add). Proved for stages 2 and 3 by `R8-hash-stage-merge` in
/// `verification/rewrites.py`, which derives the same constants.
///
/// # Arguments
/// * `first` - Index of the first stage of the pair.
///
/// # Returns
/// `Some((m1, c1, m2, c2))`, each in `0..2^32`, or `None` if the pair does not have this form.
pub fn merged_hash_stage_constants(first: usize) -> Option<(i64, i64, i64, i64)> {
    if first + 1 >= HASH_STAGES.len() {
        return None;
    }
    let mult = fma_multiplier(first)?;
    let (_, c, _, _, _) = HASH_STAGES[first];
    let (op1, d, op2, op3, k) = HASH_STAGES[first + 1];
    if !(op1 == '+' && op2 == '^' && op3 == '<') {
        return None;
    }
    const MASK: i64 = 0xFFFF_FFFF;
    Some((mult & MASK, (c + d) & MASK, (mult << k) & MASK, (c << k) & MASK))
}

/// Reject greedy shape options that would be silently ignored (review of #76).
///
/// * `greedy_select_overflow_limit` only applies with `greedy_select_overflow = "valu"` or `"valu2"`.
/// * `greedy_flow_priority = "feeds-load-first"` is a wavefront ordering; the FIFO priority
///   never reads it.
/// * `greedy_select_overflow = "valu"` or `"valu2"` decides each select's form in the greedy; a fixed
///   select encoding (`select_choice` other than `optimize`), the select-choice hint pass or
///   `schedule_with_fixed_choices` owns that decision, and the greedy then never overflows.
///
/// # Returns
/// `Err` with the offending combination, else `Ok(())`.
#[allow(clippy::too_many_arguments)]
pub fn check_greedy_shape_combinations(
    greedy_priority: GreedyPriorityKind,
    greedy_load_priority: &str,
    greedy_flow_priority: &str,
    greedy_alu_priority: &str,
    greedy_select_overflow: &str,
    greedy_select_overflow_limit: Option<usize>,
    select_choice: &str,
    enable_select_choice_hint_pass: bool,
    enable_schedule_with_fixed_choices: bool,
) -> Result<(), String> {
    let overflow_enabled = matches!(greedy_select_overflow, "valu" | "valu2");
    if greedy_select_overflow_limit.is_some() && !overflow_enabled {
        return Err("greedy_select_overflow_limit (--greedy-select-overflow-limit) needs \
                    greedy_select_overflow = 'valu' or 'valu2'; otherwise it is ignored"
            .to_string());
    }
    if greedy_load_priority != "key" && greedy_priority != GreedyPriorityKind::Wavefront {
        return Err(format!(
            "greedy_load_priority = '{}' (--greedy-load-priority) orders the wavefront priority only; \
             it needs greedy_priority = 'wavefront' (--greedy-priority wavefront)",
            greedy_load_priority
        ));
    }
    if greedy_flow_priority != "key" && greedy_priority != GreedyPriorityKind::Wavefront {
        return Err(format!(
            "greedy_flow_priority = '{}' (--greedy-flow-priority) orders the wavefront priority only; \
             it needs greedy_priority = 'wavefront' (--greedy-priority wavefront)",
            greedy_flow_priority
        ));
    }
    if greedy_alu_priority != "key" && greedy_priority != GreedyPriorityKind::Wavefront {
        return Err(format!(
            "greedy_alu_priority = '{}' (--greedy-alu-priority) orders the wavefront priority only; \
             it needs greedy_priority = 'wavefront' (--greedy-priority wavefront)",
            greedy_alu_priority
        ));
    }
    if overflow_enabled {
        let owner = if select_choice != "optimize" {
            Some(format!("select_choice = '{}' (--select-choice {})", select_choice, select_choice))
        } else if enable_select_choice_hint_pass {
            Some("the select-choice hint pass (--select-choice-hint-pass / --hint-passes)".to_string())
        } else if enable_schedule_with_fixed_choices {
            Some("schedule_with_fixed_choices (--schedule-with-fixed-choices)".to_string())
        } else {
            None
        };
        if let Some(owner) = owner {
            return Err(format!(
                "greedy_select_overflow = '{greedy_select_overflow}' (--greedy-select-overflow {greedy_select_overflow}) \
                 is ignored when {owner} owns the select encoding"
            ));
        }
    }
    Ok(())
}

/// Reject encoding options another option would silently override or ignore (the same
/// rules as `kernel_build_args.check_encoding_option_combinations`; review of #86).
///
/// # Returns
/// `Err` naming the options for: an early stagger without the wavefront priority; a forced
/// `const_choice` / `select_choice` / `valu_shift` (not "optimize") with the hint pass that
/// would overwrite it; a `greedy_const_policy` other than "default" under CP-SAT, with a
/// forced `const_choice`, or with the const-choice hint pass.
#[allow(clippy::too_many_arguments)]
pub fn check_encoding_option_combinations(
    greedy_priority: GreedyPriorityKind,
    greedy_early_stagger: Option<(usize, u32)>,
    use_cpsat: bool,
    const_choice: &str,
    select_choice: &str,
    valu_shift: &str,
    enable_const_choice_hint_pass: bool,
    enable_select_choice_hint_pass: bool,
    enable_valu_shift_hint_pass: bool,
    greedy_const_policy: &str,
) -> Result<(), String> {
    if greedy_early_stagger.is_some() && greedy_priority != GreedyPriorityKind::Wavefront {
        return Err("greedy_early_stagger (--greedy-early-stagger) staggers the wavefront priority only; \
                    it needs greedy_priority = 'wavefront' (--greedy-priority wavefront)"
            .to_string());
    }
    for (name, forced, hint) in [
        ("const_choice", const_choice, enable_const_choice_hint_pass),
        ("select_choice", select_choice, enable_select_choice_hint_pass),
        ("valu_shift", valu_shift, enable_valu_shift_hint_pass),
    ] {
        if forced != "optimize" && hint {
            return Err(format!(
                "{} = '{}' forces the encoding, and the {} hint pass would overwrite it; use one or the other",
                name, forced, name
            ));
        }
    }
    if greedy_const_policy != "default" {
        let owner = if use_cpsat {
            Some("CP-SAT (the policy is greedy-only: the CP-SAT hint cannot name an ALU derivation)".to_string())
        } else if const_choice != "optimize" {
            Some(format!("const_choice = '{}'", const_choice))
        } else if enable_const_choice_hint_pass {
            Some("the const-choice hint pass".to_string())
        } else {
            None
        };
        if let Some(owner) = owner {
            return Err(format!(
                "greedy_const_policy = '{}' (--greedy-const-policy) is ignored when {} owns the ConstChoice encoding",
                greedy_const_policy, owner
            ));
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    #[test]
    fn test_check_encoding_option_combinations() {
        use super::{check_encoding_option_combinations as check, GreedyPriorityKind::*};
        let ok = |p, s, cpsat, cc: &str, sc: &str, vs: &str, h: (bool, bool, bool), pol: &str| {
            check(p, s, cpsat, cc, sc, vs, h.0, h.1, h.2, pol)
        };
        let none = (false, false, false);
        assert!(ok(Fifo, None, true, "optimize", "optimize", "optimize", none, "default").is_ok());
        assert!(ok(Wavefront, Some((8, 3)), false, "load", "fma", "alu", none, "default").is_ok());
        assert!(ok(Wavefront, None, false, "optimize", "optimize", "optimize", (true, true, true), "default").is_ok());
        assert!(ok(Wavefront, None, false, "optimize", "optimize", "optimize", (false, true, true), "alu-first").is_ok());
        // Each ignored or overridden combination is an error.
        assert!(ok(Fifo, Some((8, 3)), false, "optimize", "optimize", "optimize", none, "default").is_err());
        assert!(ok(Fifo, None, false, "load", "optimize", "optimize", (true, false, false), "default").is_err());
        assert!(ok(Fifo, None, false, "optimize", "vselect", "optimize", (false, true, false), "default").is_err());
        assert!(ok(Fifo, None, false, "optimize", "optimize", "valu", (false, false, true), "default").is_err());
        assert!(ok(Fifo, None, true, "optimize", "optimize", "optimize", none, "alu-first").is_err());
        assert!(ok(Fifo, None, false, "add_imm", "optimize", "optimize", none, "alu-first").is_err());
        assert!(ok(Fifo, None, false, "optimize", "optimize", "optimize", (true, false, false), "alu-when-load-full").is_err());
    }

    #[test]
    fn test_check_greedy_shape_combinations() {
        use super::{check_greedy_shape_combinations as check, GreedyPriorityKind::*};
        // Defaults and the documented combinations are accepted.
        assert!(check(Fifo, "key", "key", "key", "never", None, "optimize", false, false).is_ok());
        assert!(check(Wavefront, "final-last", "feeds-load-first", "key", "valu", Some(3), "optimize", false, false).is_ok());
        // Each ignored combination is an error.
        assert!(check(Wavefront, "key", "key", "key", "never", Some(3), "optimize", false, false).is_err());
        assert!(check(Fifo, "key", "feeds-load-first", "key", "never", None, "optimize", false, false).is_err());
        assert!(check(Fifo, "final-last", "key", "key", "never", None, "optimize", false, false).is_err());
        assert!(check(Fifo, "tail", "key", "key", "never", None, "optimize", false, false).is_err());
        assert!(check(Wavefront, "key", "key", "key", "valu", None, "fma", false, false).is_err());
        assert!(check(Wavefront, "key", "key", "key", "valu", None, "vselect", false, false).is_err());
        assert!(check(Wavefront, "key", "key", "key", "valu", None, "optimize", true, false).is_err());
        assert!(check(Wavefront, "key", "key", "key", "valu", None, "optimize", false, true).is_err());
        assert!(check(Fifo, "key", "key", "native-first", "never", None, "optimize", false, false).is_err());
        assert!(check(Wavefront, "key", "chain-first", "native-first", "never", None, "optimize", false, false).is_ok());
        // Without overflow, the hint pass and fixed encodings are fine.
        assert!(check(Wavefront, "key", "key", "key", "never", None, "fma", true, true).is_ok());
    }

    use super::*;

    /// Same values as verification/rewrites.py level_last_index (tests/test_rewrite_proofs.py).
    #[test]
    fn test_level_last_index() {
        assert_eq!(
            (0..6).map(level_last_index).collect::<Vec<_>>(),
            vec![0, 2, 6, 14, 30, 62]
        );
        for d in 0..11 {
            assert_eq!(level_last_index(d + 1), 2 * level_last_index(d) + 2);
        }
    }

    #[test]
    fn test_cached_select_from_str() {
        assert_eq!(CachedSelect::from_str("standard"), Ok(CachedSelect::Standard));
        assert_eq!(CachedSelect::from_str("bits"), Ok(CachedSelect::Bits));
        assert_eq!(CachedSelect::from_str("bits-flow"), Ok(CachedSelect::BitsFlow));
        assert_eq!(CachedSelect::from_str("mobius"), Ok(CachedSelect::Mobius));
        assert!(CachedSelect::from_str("flow").is_err());
        assert_eq!(CachedSelect::default(), CachedSelect::Standard);
    }

    #[test]
    fn test_selects_cached_level() {
        let spec = |max_depth, after_wrap_only| ProblemSpec {
            tree_reduce_max_depth: max_depth,
            depth4_select_after_wrap_only: after_wrap_only,
            ..Default::default()
        };
        // Default: levels 0 to 3 are cached on every visit, level 4 never.
        for rnd in [3, 14] {
            assert!(spec(3, false).selects_cached_level(rnd, 3));
        }
        assert!(!spec(3, false).selects_cached_level(4, 4));
        assert!(!spec(3, true).selects_cached_level(15, 4));
        // Depth 4 cached: every visit, or only after the first wrap (round 11 for height 10).
        assert!(spec(4, false).selects_cached_level(4, 4));
        assert!(spec(4, false).selects_cached_level(15, 4));
        assert!(!spec(4, true).selects_cached_level(4, 4));
        assert!(spec(4, true).selects_cached_level(15, 4));
        // The option only concerns depth 4.
        assert!(spec(4, true).selects_cached_level(3, 3));
        assert!(!spec(4, true).selects_cached_level(5, 5));
    }

    #[test]
    fn test_access_encoding_from_flags() {
        let spec = ProblemSpec {
            cached_select: CachedSelect::Bits,
            tree_reduce_max_depth: 4,
            depth4_select_after_wrap_only: true,
            ..Default::default()
        };
        assert_eq!(spec.access_encoding(0, 0, 5), AccessEncoding::Bits);
        assert_eq!(spec.access_encoding(4, 4, 5), AccessEncoding::Gather);
        assert_eq!(spec.access_encoding(15, 4, 5), AccessEncoding::Bits);
        assert_eq!(spec.access_encoding(5, 5, 0), AccessEncoding::Gather);
        let standard = ProblemSpec::default();
        assert_eq!(standard.access_encoding(2, 2, 0), AccessEncoding::Standard);
        assert!(standard.uses_access(3, AccessEncoding::Standard));
        assert!(!standard.uses_access(4, AccessEncoding::Standard));
        assert!(standard.uses_access(4, AccessEncoding::Gather));
    }

    #[test]
    fn test_access_plan_overrides_flags_and_is_checked() {
        let n_groups = 4;
        let rounds = 16;
        let mut plan: Vec<Vec<AccessEncoding>> = (0..rounds)
            .map(|r| {
                let depth = r % 11;
                vec![if depth == 0 { AccessEncoding::Bits } else { AccessEncoding::Gather }; n_groups]
            })
            .collect();
        plan[15][1] = AccessEncoding::Mobius;
        let mut spec = ProblemSpec {
            batch_size: n_groups * VLEN,
            rounds,
            cached_select: CachedSelect::Bits,
            access_plan: Some(plan),
            ..Default::default()
        };
        assert_eq!(spec.check_access_plan(), Ok(()));
        assert_eq!(spec.access_encoding(2, 2, 0), AccessEncoding::Gather);
        assert_eq!(spec.access_encoding(15, 4, 1), AccessEncoding::Mobius);
        assert!(spec.uses_access(4, AccessEncoding::Mobius));
        assert!(!spec.uses_access(3, AccessEncoding::Mobius));

        let bad = |spec: &mut ProblemSpec, rnd: usize, g: usize, e: AccessEncoding| {
            let saved = spec.access_plan.as_ref().unwrap()[rnd][g];
            spec.access_plan.as_mut().unwrap()[rnd][g] = e;
            let result = spec.check_access_plan();
            spec.access_plan.as_mut().unwrap()[rnd][g] = saved;
            result
        };
        assert!(bad(&mut spec, 0, 0, AccessEncoding::Gather).unwrap_err().contains("depth 0"));
        assert!(bad(&mut spec, 5, 0, AccessEncoding::Bits).unwrap_err().contains("depth 5"));
        assert!(bad(&mut spec, 2, 3, AccessEncoding::Standard).unwrap_err().contains("standard"));
        spec.access_plan.as_mut().unwrap().pop();
        assert!(spec.check_access_plan().unwrap_err().contains("15 rounds"));
    }

    #[test]
    fn test_full_two_hop_rejects_malformed_access_plan() {
        let mut carry = vec![0; 16];
        carry[9] = 32;
        let records = [3, 5, 7].into_iter().map(|depth| {
            serde_json::from_value(serde_json::json!({
                "depth": depth,
                "offset": 0,
                "fields": [2, 0, 1],
                "lease_values": true,
                "terminal_two_hop": true
            })).unwrap()
        }).collect();
        let mut spec = ProblemSpec {
            forest_height: 10,
            n_nodes: 2047,
            batch_size: 256,
            rounds: 16,
            values_only: true,
            index_form: IndexForm::Mirrored,
            select_bit_source: SelectBitSource::Path,
            deep_pointer_mode: DeepPointerMode::WindowFlow,
            deep_pointer_prefix: Some(carry),
            packet_records: records,
            access_plan: Some(Vec::new()),
            ..Default::default()
        };
        assert!(spec.check_access_plan().unwrap_err().contains("0 rounds"));

        let mut plan: Vec<_> = (0..16).map(|round| {
            let encoding = if round % 11 == 0 { AccessEncoding::Bits } else { AccessEncoding::Gather };
            vec![encoding; 32]
        }).collect();
        spec.access_plan = Some(plan[..9].to_vec());
        assert!(spec.check_access_plan().unwrap_err().contains("9 rounds"));

        plan[9].pop();
        spec.access_plan = Some(plan);
        assert!(spec.check_access_plan().unwrap_err().contains("round 9 has 31 groups"));
        spec.access_plan.as_mut().unwrap()[9].push(AccessEncoding::Gather);
        assert_eq!(spec.check_access_plan(), Ok(()));
    }

    #[test]
    fn partition_stores_are_refused_unless_the_contract_targets_local8_only() {
        use crate::kernel_builder::memory_contract::benchmark::{absent_regions, frame_preserving, LOCAL8};
        let mut s = ProblemSpec { forest_height: 3, n_nodes: 15, batch_size: 16, rounds: 4, ..Default::default() };
        s.enable_partition_stores = true;
        let err = s.check_critical_path_options().unwrap_err();
        assert!(err.contains("enable_partition_stores") && err.contains("frame-preserving"), "{err}");
        let mut local = frame_preserving();
        local.layouts = vec![LOCAL8.into()];
        local.absent = absent_regions(&local.layouts);
        s.memory_contract = local;
        assert_eq!(s.check_critical_path_options(), Ok(()));
    }

    /// Critical-path options that would be silent no-ops are rejected for any caller of
    /// `ProblemSpec` (review of #91), and `first-pass` is the rounds up to the first wrap.
    #[test]
    fn test_check_critical_path_options() {
        let spec = |f: &dyn Fn(&mut ProblemSpec)| {
            let mut s = ProblemSpec { forest_height: 3, n_nodes: 15, batch_size: 16, rounds: 9, values_only: false, ..Default::default() };
            s.index_form = IndexForm::Mirrored;
            s.tree_reduce_max_depth = 2;
            s.cached_select = CachedSelect::BitsFlow;
            f(&mut s);
            s
        };
        assert_eq!(spec(&|_| {}).check_critical_path_options(), Ok(()));
        // index_early_terms needs the mirrored index.
        let e = spec(&|s| {
            s.index_early_terms = IndexEarlyTerms::Final;
            s.index_form = IndexForm::ZeroBased;
        });
        assert!(e.check_critical_path_options().unwrap_err().contains("index_early_terms"));
        // Pushdown: fine for bits-flow; a no-op for standard, mobius, and bits at depth 1 only.
        for mode in [SelectXorPushdown::FirstPass, SelectXorPushdown::All] {
            assert_eq!(spec(&|s| s.select_xor_pushdown = mode).check_critical_path_options(), Ok(()));
            for (cs, depth) in [(CachedSelect::Standard, 2), (CachedSelect::Mobius, 2), (CachedSelect::Bits, 1)] {
                let s = spec(&|s| {
                    s.select_xor_pushdown = mode;
                    s.cached_select = cs;
                    s.tree_reduce_max_depth = depth;
                });
                assert!(s.check_critical_path_options().unwrap_err().contains("select_xor_pushdown"), "{:?}", cs);
            }
            let bits2 = spec(&|s| {
                s.select_xor_pushdown = mode;
                s.cached_select = CachedSelect::Bits;
            });
            assert_eq!(bits2.check_critical_path_options(), Ok(()));
        }
        // index_early_terms that applies to no op: `final` with the last round at depth 0 (9
        // rounds), or at the wrap round (8); fine at depth 2 (7 rounds).
        // `first-gather` at 9 rounds still has the gather of round 3 after round 2 (depth 2).
        let early = |rounds: usize, t: IndexEarlyTerms, values_only: bool| {
            spec(&|s| {
                s.rounds = rounds;
                s.index_early_terms = t;
                s.values_only = values_only;
            })
            .check_critical_path_options()
        };
        assert_eq!(early(7, IndexEarlyTerms::Final, false), Ok(()));
        for rounds in [8, 9] {
            assert!(early(rounds, IndexEarlyTerms::Final, false).unwrap_err().contains("applies to no op"));
        }
        assert_eq!(early(7, IndexEarlyTerms::Final, true), Ok(()));
        assert_eq!(spec(&|s| {
            s.values_only = true;
            s.index_form = IndexForm::ZeroBased;
            s.index_early_terms = IndexEarlyTerms::Final;
        }).check_critical_path_options(), Ok(()));
        assert_eq!(early(9, IndexEarlyTerms::FirstGather, false), Ok(()));
        // Reassociation needs a gather round: none when every level is cached.
        assert_eq!(spec(&|s| s.reassociate_gather_xor = true).check_critical_path_options(), Ok(()));
        let all_cached = spec(&|s| {
            s.reassociate_gather_xor = true;
            s.tree_reduce_max_depth = 3;
        });
        assert!(all_cached.check_critical_path_options().unwrap_err().contains("reassociate_gather_xor"));
        // First pass: rounds 0 to forest_height (the first wrap round), each at depth = round.
        let s = spec(&|_| {});
        for r in 0..s.rounds {
            assert_eq!(s.is_first_pass_round(r), r <= 3);
            if s.is_first_pass_round(r) {
                assert_eq!(s.round_depth(r), r);
            }
        }
    }

    #[test]
    fn test_access_encoding_from_str() {
        for (s, e) in [
            ("gather", AccessEncoding::Gather),
            ("bits", AccessEncoding::Bits),
            ("bits-flow", AccessEncoding::BitsFlow),
            ("mobius", AccessEncoding::Mobius),
        ] {
            assert_eq!(AccessEncoding::from_str(s), Ok(e));
        }
        assert!(AccessEncoding::from_str("standard").is_err());
    }

    #[test]
    fn test_select_bit_source_from_str() {
        assert_eq!(SelectBitSource::from_str("index"), Ok(SelectBitSource::Index));
        assert_eq!(SelectBitSource::from_str("path"), Ok(SelectBitSource::Path));
        assert!(SelectBitSource::from_str("idx").is_err());
        assert_eq!(SelectBitSource::default(), SelectBitSource::Index);
    }

    #[test]
    fn test_index_form_from_str() {
        assert_eq!(IndexForm::from_str("zero-based"), Ok(IndexForm::ZeroBased));
        assert_eq!(IndexForm::from_str("mirrored"), Ok(IndexForm::Mirrored));
        assert!(IndexForm::from_str("one-based").is_err());
        assert_eq!(IndexForm::default(), IndexForm::ZeroBased);
    }

    /// Same numbers as tests/test_rewrite_proofs.py checks for verification/rewrites.py.
    #[test]
    fn test_merged_hash_stage_constants_match_the_proof() {
        assert_eq!(
            merged_hash_stage_constants(MERGED_HASH_STAGE),
            Some((33, 0xE9F8_CC1D, 16896, 0xACCF_6200))
        );
        for first in [0, 1, 3, 4, 5] {
            assert_eq!(merged_hash_stage_constants(first), None, "stages {first}, {}", first + 1);
        }
    }

    /// n_iters must be ceiling(n_groups/8) so 1..7 groups get one iter.
    #[test]
    fn test_n_iters_ceiling_small_groups() {
        let cfg = KernelConfig {
            spec: ProblemSpec {
                forest_height: 5,
                n_nodes: 31,
                batch_size: 8, // n_groups = 1
                rounds: 1,
                ..Default::default()
            },
            ..Default::default()
        };
        assert_eq!(cfg.n_groups(), 1, "batch 8 -> 1 group");
        assert_eq!(cfg.n_iters(), 1, "1 group must get 1 iter (ceiling)");
    }

    #[test]
    fn test_n_iters_ceiling_two_groups() {
        let cfg = KernelConfig {
            spec: ProblemSpec {
                forest_height: 5,
                n_nodes: 31,
                batch_size: 16, // n_groups = 2
                rounds: 2,
                ..Default::default()
            },
            ..Default::default()
        };
        assert_eq!(cfg.n_groups(), 2);
        assert_eq!(cfg.n_iters(), 1, "2 groups -> ceil(2/8)=1");
    }

    #[test]
    fn test_n_iters_eight_groups() {
        let cfg = KernelConfig {
            spec: ProblemSpec {
                forest_height: 5,
                n_nodes: 31,
                batch_size: 64, // n_groups = 8
                rounds: 4,
                ..Default::default()
            },
            ..Default::default()
        };
        assert_eq!(cfg.n_groups(), 8);
        assert_eq!(cfg.n_iters(), 1);
    }

    #[test]
    fn test_n_iters_nine_groups() {
        let cfg = KernelConfig {
            spec: ProblemSpec {
                forest_height: 5,
                n_nodes: 31,
                batch_size: 72, // n_groups = 9
                rounds: 4,
                ..Default::default()
            },
            ..Default::default()
        };
        assert_eq!(cfg.n_groups(), 9);
        assert_eq!(cfg.n_iters(), 2, "9 groups -> ceil(9/8)=2");
    }
}
