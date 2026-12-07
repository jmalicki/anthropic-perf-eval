//! SSA-based scratch memory context.
//!
//! This module contains the SsaScratchContext struct that holds VRegs
//! instead of concrete addresses. Unlike ScratchContext, VRegs are created
//! dynamically during emission and addresses are assigned after scheduling.

use std::collections::HashMap;

use crate::types::VReg;

/// One leaf pair of a cached level's select tree (`CachedSelect::Bits` / `BitsFlow`): the
/// two node values whose positions differ only in the oldest branch bit.
#[derive(Debug, Clone, Copy)]
pub struct CachedSelectPair {
    /// Vector of the node value for bit = 0.
    pub base: VReg,
    /// Vector of (value for bit = 1) - (value for bit = 0). Always emitted by default; with
    /// `cached_pair_high_broadcast` only when some group uses `CachedSelect::Bits` at this
    /// level (its leaf selects are multiply_adds that need it). `BitsFlow` leaf selects are plain SelectChoices whose FMA form computes
    /// the difference itself, once per pair when CP-SAT shares it (a CSE group, present
    /// only if some select of the pair takes the FMA form).
    pub delta: Option<VReg>,
    /// Vector of the node value for bit = 1: `base + delta` by default, or with
    /// `cached_pair_high_broadcast` a broadcast of the scalar node value (equal by R5:
    /// `t0 + (t1 - t0) = t1`). Only for `CachedSelect::BitsFlow`, whose leaf selects may become
    /// `vselect`s.
    pub high: Option<VReg>,
}

/// Constants for selecting the node value of one cached tree level from the branch bits.
/// Every node value already carries the deferred stage-5 constant. Holds what the
/// bit-driven encodings used at this level need; with an emission plan several can be in
/// use at once (e.g. `Bits` in some groups, `Mobius` in others).
#[derive(Debug, Clone, Default)]
pub struct CachedLevelTable {
    /// Depth 0: the root value, shared by every group.
    pub root: Option<VReg>,
    /// `CachedSelect::Bits` / `BitsFlow`: `2^(d-1)` leaf pairs, pair `j` holding table
    /// entries `2j` and `2j+1` (table index = branch bits with the oldest bit lowest).
    /// `high` is set when some group uses `BitsFlow`.
    pub pairs: Option<Vec<CachedSelectPair>>,
    /// `CachedSelect::Mobius`: `2^d` vectors of multilinear coefficients, indexed by the
    /// set of bits they multiply (oldest bit lowest).
    pub coefficients: Option<Vec<VReg>>,
}

/// SSA scratch context - holds VRegs for all kernel values.
///
/// Unlike ScratchContext which pre-allocates concrete addresses, this struct
/// holds VRegs that are created dynamically by SsaEmitContext. Addresses are
/// assigned after scheduling via linear scan allocation.
#[derive(Debug, Clone, Default)]
pub struct SsaScratchContext {
    // =========================================================================
    // Pointers (loaded from memory at init)
    // =========================================================================
    pub forest_p: Option<VReg>,  // Pointer to forest data
    pub idx_p: Option<VReg>,     // Pointer to indices
    pub val_p: Option<VReg>,     // Pointer to values
    pub n_nodes_s: Option<VReg>, // Number of nodes (scalar)

    // =========================================================================
    // Scalar Temporaries
    // =========================================================================
    pub st: [Option<VReg>; 16], // General-purpose scalar temps
    pub c: [Option<VReg>; 16],  // Constants 0-15

    // =========================================================================
    // Hash Constants
    // =========================================================================
    pub hc: [Option<VReg>; 6], // Hash constants (scalar)
    pub hs: [Option<VReg>; 6], // Hash shifts (scalar)

    // =========================================================================
    // Tree Cache (depths 0-2)
    // =========================================================================
    pub tc: [Option<VReg>; 7],      // tree[0..6] cached values
    pub tc_addr: [Option<VReg>; 7], // Address registers for parallel tree cache load
    pub td_1: Option<VReg>,         // tree[1] - tree[2] (delta for depth 1)
    pub td_4: Option<VReg>,         // tree[4] - tree[3] (delta for depth 2)
    pub td_5: Option<VReg>,         // tree[5] - tree[3]
    pub td_6: Option<VReg>,         // tree[6] - tree[3]

    // =========================================================================
    // Depth 3 Cache
    // =========================================================================
    pub tc_r3: [Option<VReg>; 8], // tree[7..14] for depth 3 VALU selection
    pub tc_r3_addr: [Option<VReg>; 8], // Address registers for parallel depth 3 cache load
    pub c_r3: [Option<VReg>; 8],  // Constants 7-14

    // =========================================================================
    // Depth 4 Cache (tree[15..30])
    // =========================================================================
    pub tc_r4: [Option<VReg>; 16],       // tree[15..30] scalar values
    pub tc_r4_addr: [Option<VReg>; 16],  // address registers (short-lived)
    pub c_r4: [Option<VReg>; 16],        // constants 15-30

    // Depth 4 Tree-Reduce Deltas (8 pairs)
    pub td_r4: [Option<VReg>; 8], // td_r4[i] = tc_r4[2i+1] - tc_r4[2i]

    // Depth 4 vector broadcasts (lazy init)
    pub v_tc_r4_even: [Option<VReg>; 8], // broadcasts of tc_r4[0,2,4,...,14] (even-indexed bases)
    pub v_td_r4: [Option<VReg>; 8],      // broadcasts of td_r4[0..8] (deltas)

    // =========================================================================
    // Stage 5 XOR Optimization
    // =========================================================================
    pub stage5_xor_s: Option<VReg>, // 0xB55A4F09 scalar

    // =========================================================================
    // Per-Group Vectors
    // These are dynamically sized based on n_groups
    // =========================================================================
    /// [n_groups] - index vectors. With `IndexForm::Mirrored` this holds `n = L_d - idx`,
    /// and `None` means `n = 0` (depth 0: before the first round and after the wrap).
    pub all_idx: Vec<Option<VReg>>,
    /// Pending descendants in breadth-first order. Reduce the last four to two
    /// once the first branch bit becomes available.
    pub packet_children: Vec<Vec<VReg>>,
    /// Raw packet vectors and their decomposed lanes for the selected child readout.
    pub packet_select_inputs: Vec<Vec<(VReg, Vec<VReg>)>>,
    pub shallow_packet_words: Vec<VReg>,
    /// Most recent packet producer round and physical address vector by group.
    pub packet_address: Vec<Option<(usize, VReg)>>,
    /// The linear parent pointer saved at a bilinear lookup, tagged with the parent's round.
    pub packet_ancestor_address: Vec<Option<(usize, VReg)>>,
    /// Partial raw tree rank across the first D3/D5/D7 visits of a two-hop packet.
    pub two_hop_rank: Vec<Option<VReg>>,
    pub packet_digit: Vec<Option<(usize, VReg)>>,
    /// One rightmost target anchor or four ordinary-order target addresses per group.
    pub packet_anchors: Vec<Vec<VReg>>,
    /// The original VLOAD vectors for groups with a banked anchor transfer.
    pub packet_anchor_rows: Vec<Vec<VReg>>,
    /// The second views of even rows for a paired anchor transfer.
    pub packet_anchor_views: Vec<Vec<VReg>>,
    pub packet_child_bank_route: Vec<Option<(VReg, usize)>>,
    /// Shared address vectors by restored values-bank start.
    pub packet_anchor_bank_setup: std::collections::BTreeMap<usize, (VReg, VReg, VReg)>,
    /// Per single-anchor bank k: its eight word addresses (`PacketRecord::anchor_bank_count`).
    pub single_anchor_banks: std::collections::BTreeMap<usize, Vec<VReg>>,
    /// Anchor lanes keyed by target depth, physical region and region-relative word offset.
    pub packet_staging_addresses: HashMap<(usize, crate::types::MemRegion, i64), VReg>,
    /// Shared (true value, delta, base) vectors of constant-arm SelectChoices, by (true, false).
    pub constant_select_pairs: std::collections::BTreeMap<(i64, i64), (VReg, VReg, VReg)>,
    /// The producer has already mixed its node into the round input.
    pub packet_mixed: Vec<bool>,
    pub all_val: Vec<Option<VReg>>,   // [n_groups] - val vectors
    /// [n_groups] - branch bits (`val & 1` on the optimised-form value) of the rounds since
    /// the indices were last at depth 0, oldest first. At depth `d` it has `d` entries.
    pub path_bits: Vec<Vec<VReg>>,
    /// [n_groups] - the tracked index as it was before the latest branch update, i.e. at the
    /// depth of the round just emitted (same form and `None` convention as `all_idx`).
    pub prev_idx: Vec<Option<VReg>>,
    /// Per group: `(n, bit)` when the current mirrored index is `madd(n, 2, bit)` (the last
    /// branch updated a known index); `None` otherwise. For `IndexEarlyTerms`.
    pub idx_update: Vec<Option<(VReg, VReg)>>,
    /// Per group: the last round in which it gathered (for `IndexEarlyTerms::FirstGather`).
    pub last_gather_round: Vec<Option<usize>>,
    /// Address for the next gather, or its parity-independent part before the branch.
    pub deep_pointer: Vec<Option<VReg>>,
    /// True hash value prepared for both parity and the next window's node XOR.
    pub deep_pointer_input: Vec<Option<VReg>>,
    /// Broadcast of k + 2 - forest_p for the layout-independent recurrence.
    pub deep_pointer_bias: Option<VReg>,
    pub deep_pointer_bias_minus_one: Option<VReg>,
    pub deep_terminal_scalar_bias: Option<(VReg, VReg)>,
    /// `[n_iters][UNROLL]`: `v_nv` is the raw loaded node, the deferred constant still to be
    /// XORed (into the value) by `emit_xor` (`reassociate_gather_xor`).
    pub nv_raw: Vec<Vec<bool>>,
    /// `[n_iters][UNROLL]`: `(bit, hi, lo)` of a top select left for `emit_xor`, which emits
    /// `select(bit, val ^ hi, val ^ lo)` (`select_xor_pushdown`); `v_nv` is unused then.
    pub select_pushdown: Vec<Vec<Option<(VReg, VReg, VReg)>>>,
    /// [depth] - select constants per cached level (bit-driven `AccessEncoding`s).
    pub cached_tables: Vec<Option<CachedLevelTable>>,
    pub v_nv: Vec<Vec<Option<VReg>>>, // [n_iters][UNROLL] - tree value vectors
    pub v_t: Vec<Vec<Option<VReg>>>,  // [n_iters][UNROLL] - temp vectors

    // =========================================================================
    // Vector Constants
    // =========================================================================
    pub v_0: Option<VReg>,          // Vector of 0s
    pub v_1: Option<VReg>,          // Vector of 1s
    pub v_2: Option<VReg>,          // Vector of 2s
    pub v_nn: Option<VReg>,         // Vector of n_nodes
    pub v_const: [Option<VReg>; 8], // Vector constants 0-7

    // =========================================================================
    // Vector Hash Constants
    // =========================================================================
    pub v_hc: [Option<VReg>; 6], // Vector hash constants
    pub v_hs: [Option<VReg>; 6], // Vector hash shifts

    // =========================================================================
    // Vector Tree Cache
    // =========================================================================
    pub v_td_1: Option<VReg>, // Vector td_1
    pub v_td_4: Option<VReg>, // Vector td_4
    pub v_td_5: Option<VReg>, // Vector td_5
    pub v_td_6: Option<VReg>, // Vector td_6
    pub v_tc1: Option<VReg>,  // Vector tc[1] (computed as v_tc2 + v_td_1)
    pub v_tc2: Option<VReg>,  // Vector tc[2]
    pub v_tc3: Option<VReg>,  // Vector tc[3]
    pub v_tc4: Option<VReg>,  // Vector tc[4] (computed as v_tc3 + v_td_4)
    pub v_tc5: Option<VReg>,  // Vector tc[5] (computed as v_tc3 + v_td_5)
    pub v_tc6: Option<VReg>,  // Vector tc[6] (computed as v_tc3 + v_td_6)

    // =========================================================================
    // Depth 3 Vectors
    // =========================================================================
    pub v_tc_r3: [Option<VReg>; 8],    // Vector broadcasts of tc_r3
    pub v_const_r3: [Option<VReg>; 8], // Vector broadcasts of c_r3

    // =========================================================================
    // Depth 3 Tree-Reduce Deltas
    // =========================================================================
    pub td_r3_01: Option<VReg>, // tree[8] - tree[7]
    pub td_r3_23: Option<VReg>, // tree[10] - tree[9]
    pub td_r3_45: Option<VReg>, // tree[12] - tree[11]
    pub td_r3_67: Option<VReg>, // tree[14] - tree[13]

    // Vector broadcasts of tree-reduce deltas
    pub v_td_r3_01: Option<VReg>,
    pub v_td_r3_23: Option<VReg>,
    pub v_td_r3_45: Option<VReg>,
    pub v_td_r3_67: Option<VReg>,

    // Per-group scratch registers for tree-reduce
    pub v_tr_s1: Vec<Vec<Option<VReg>>>, // [n_iters][UNROLL]
    pub v_tr_s2: Vec<Vec<Option<VReg>>>, // [n_iters][UNROLL]
    pub v_tr_s3: Vec<Vec<Option<VReg>>>, // [n_iters][UNROLL]
    pub v_tr_s4: Vec<Vec<Option<VReg>>>, // [n_iters][UNROLL]

    // =========================================================================
    // Stage 5 XOR Vector
    // =========================================================================
    pub v_stage5_xor: Option<VReg>,

    // =========================================================================
    // FMA Multipliers for Hash Optimization
    // =========================================================================
    pub hash_fma_mult: [Option<i64>; 6], // Pre-computed FMA multipliers
    pub hash_fma_mult_s: HashMap<usize, VReg>, // stage -> scalar VReg
    pub v_hash_mult: HashMap<usize, VReg>, // stage -> vector VReg
    /// Merged hash stages 2+3 (`ProblemSpec::merge_hash_stages`): vectors of
    /// `(c1, m2, c2)` in `(a * m1 + c1) ^ (a * m2 + c2)`; `m1` is `v_hash_mult[2]`.
    pub v_hash_merged: Option<(VReg, VReg, VReg)>,

    // =========================================================================
    // Partition-specific (TickTock)
    // =========================================================================
    pub extra_room_p: Option<VReg>, // Pointer to extra_room memory
    pub partition_idx_offset: Option<VReg>, // Offset to idx section in partition buffer
    pub partition_val_offset: Option<VReg>, // Offset to val section in partition buffer
    pub part_left_count: Option<VReg>, // Partition counter
    pub part_right_count: Option<VReg>, // Partition counter

    /// Snapshot of all_val after round (rounds-2) hash. Used by emission to attach
    /// keep_live on the StoreData xor so the allocator keeps that hash output live
    /// until the final xor (transitive pipeline dependency).
    pub round_before_last_hash: Option<Vec<Option<VReg>>>,
}

impl SsaScratchContext {
    /// Create a new SSA scratch context with pre-sized vectors.
    pub fn new(n_groups: usize, n_iters: usize) -> Self {
        let unroll = 8;
        SsaScratchContext {
            all_idx: vec![None; n_groups],
            packet_children: vec![Vec::new(); n_groups],
            packet_select_inputs: vec![Vec::new(); n_groups],
            shallow_packet_words: Vec::new(),
            packet_address: vec![None; n_groups],
            packet_ancestor_address: vec![None; n_groups],
            two_hop_rank: vec![None; n_groups],
            packet_digit: vec![None; n_groups],
            packet_anchors: vec![Vec::new(); n_groups],
            packet_anchor_rows: vec![Vec::new(); n_groups],
            packet_anchor_views: vec![Vec::new(); n_groups],
            packet_child_bank_route: vec![None; n_groups],
            packet_anchor_bank_setup: Default::default(),
            single_anchor_banks: Default::default(),
            packet_staging_addresses: Default::default(),
            constant_select_pairs: Default::default(),
            packet_mixed: vec![false; n_groups],
            all_val: vec![None; n_groups],
            path_bits: vec![Vec::new(); n_groups],
            prev_idx: vec![None; n_groups],
            idx_update: vec![None; n_groups],
            last_gather_round: vec![None; n_groups],
            deep_pointer: vec![None; n_groups],
            deep_pointer_input: vec![None; n_groups],
            deep_pointer_bias: None,
            deep_pointer_bias_minus_one: None,
            deep_terminal_scalar_bias: None,
            nv_raw: (0..n_iters).map(|_| vec![false; unroll]).collect(),
            select_pushdown: (0..n_iters).map(|_| vec![None; unroll]).collect(),
            v_nv: (0..n_iters).map(|_| vec![None; unroll]).collect(),
            v_t: (0..n_iters).map(|_| vec![None; unroll]).collect(),
            v_tr_s1: (0..n_iters).map(|_| vec![None; unroll]).collect(),
            v_tr_s2: (0..n_iters).map(|_| vec![None; unroll]).collect(),
            v_tr_s3: (0..n_iters).map(|_| vec![None; unroll]).collect(),
            v_tr_s4: (0..n_iters).map(|_| vec![None; unroll]).collect(),
            ..Default::default()
        }
    }
}
