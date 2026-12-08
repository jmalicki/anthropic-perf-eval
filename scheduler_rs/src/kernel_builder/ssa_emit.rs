//! SSA emission methods for the TickTock kernel builder.
//!
//! This module contains all the emit_* methods that generate SSA ops
//! for different kernel phases: initialization, data load/store, tree access,
//! XOR, hash, and branch.
//!
//! The SSA path uses only emit_const_choice() for constants. The per-section scratch
//! budget model counts one VReg per ConstChoice op; scratch usage is the same whether
//! we later lower to Load or AddImm, so no extra logic is needed there.

use crate::types::{
    EmissionPhase, Engine, MemLocation, MemOffset, MemRegion, Opcode, Operand, RegionKind, VarType, VReg, VLEN,
};

use super::config::{
    level_last_index, merged_hash_stage_constants, AccessEncoding, CachedSelect, DeepPointerMode, IndexForm,
    SelectBitSource, HASH_STAGES, MAX_TREE_REDUCE_DEPTH, MERGED_HASH_STAGE, STAGE5_XOR_CONST,
};
use super::context_ssa::{CachedLevelTable, CachedSelectPair};
use super::packet_setup::{PacketTable, TerminalTwoHop};
use super::tick_tock_ssa::{
    SsaTickTockKernelBuilder, TICK_STORE_DEPTHS, TOCK_STORE_DEPTHS, UNROLL,
};

/// Node and running hash must use the same XOR convention at their join.
#[derive(Clone, Copy)]
pub(super) enum GatherNodeForm {
    Raw,
    Stage5Adjusted,
}

#[derive(Clone, Copy)]
enum PacketCarryScale {
    Fma(VReg),
    Add,
    Sub,
}

/// Packed constants shared across all groups for one address carry.
struct PacketAddressTerms {
    scale: PacketCarryScale,
    biases: Vec<VReg>,
    tail: Vec<VReg>,
    full: Vec<VReg>,
    uses_saved_digit: bool,
}

enum ShallowScratchReadout {
    LeafMux([[(VReg, VReg); 4]; 3]),
    Polynomial { coefficients: [[VReg; 8]; 3], bits: usize },
}

fn inverse_odd_word(value: u32) -> u32 {
    debug_assert_eq!(value & 1, 1);
    // Newton iteration doubles the number of correct low bits each step.
    let mut inverse = 1u32;
    for _ in 0..5 {
        inverse = inverse.wrapping_mul(2u32.wrapping_sub(value.wrapping_mul(inverse)));
    }
    inverse
}

impl SsaTickTockKernelBuilder {
    /// Internal build logic.
    pub(super) fn build_internal(&mut self) {
        let n_groups = self.config.spec.n_groups();
        let n_iters = self.config.spec.n_iters();

        // Emit initialization (phase already set to Init by default)
        self.emit.set_phase(EmissionPhase::Init);
        self.emit_common_init();

        self.emit.set_phase(EmissionPhase::ValuSelectionInit);
        self.emit_valu_selection_init();
        self.emit_cached_select_init();

        // Load data
        self.emit.set_phase(EmissionPhase::LoadData);
        self.emit.clear_round_context();
        if self.config.spec.emit_pause_op {
            // Per-yield contract: the pause is an op, first in program order, so the memory
            // edges order it before every store that may write the compared memory.
            self.emit.emit_pause();
        }
        self.emit_load_data(n_groups);
        if self.config.spec.packet_groups > 0 {
            self.emit_packet_setup(self.config.spec.deep_packet_table());
        }
        if self.config.spec.shallow_packet_groups.iter().any(|&n| n > 0) {
            self.emit_packet_setup(self.config.spec.shallow_packet_table());
        }
        let record_tables: Vec<_> = self.config.spec.packet_records.iter()
            .map(|record| self.config.spec.packet_table(record)).collect();
        let mut tree_restores = std::collections::BTreeMap::<usize, Vec<_>>::new();
        let mut final_tree_restores = Vec::new();
        let mut split_signed_data = Vec::new();
        if self.config.spec.two_hop_stored_prefix() {
            let saved = self.emit_stored_prefix_setup(&record_tables);
            tree_restores.insert(15, saved);
        } else if record_tables.iter().any(|table| table.terminal_two_hop) {
            self.emit_terminal_two_hop_setup(&record_tables);
        } else {
            for table in record_tables {
                if table.signed_split().is_some() {
                    let heap = self.packet_heap_words(table);
                    split_signed_data.push((table, heap));
                    continue;
                }
                let saved = self.emit_packet_setup(table);
                if table.tree_resident_restore {
                    final_tree_restores.extend(saved);
                } else if let Some(round) = table.restore_round() {
                    tree_restores.entry(round).or_default().extend(saved);
                }
            }
        }

        if let Some(table) = self.config.spec.signed_revisit_table() {
            let saved = self.emit_signed_revisit_setup(table);
            tree_restores.entry(15).or_default().extend(saved);
        }

        // Main loop
        let tree_height = self.config.spec.tree_height();
        let mut tree_depth = 0;
        for rnd in 0..self.config.spec.rounds {
            let is_last_round = rnd == self.config.spec.rounds - 1;
            self.emit.set_round_context(rnd, tree_depth);
            if tree_depth == 3 && !split_signed_data.is_empty() {
                // Raw prefix reads and both heap captures precede every staging
                // store in program order. The memory pass derives their WAR edges.
                self.emit.set_phase(EmissionPhase::LoadData);
                for (table, heap) in split_signed_data.drain(..) {
                    self.emit_split_signed_setup(table, &heap);
                }
            }
            if let Some(saved) = tree_restores.remove(&rnd) {
                self.emit.set_phase(EmissionPhase::LoadData);
                self.emit_tree_packet_restore(saved);
            }
            // Order the first covering writes immediately before the first
            // lookup. Earlier banks can borrow the same value words.
            if self.config.spec.encoded_gather_depth == Some(rnd) {
                self.emit_encoded_gather_setup(tree_depth);
            }
            self.emit_round(rnd, tree_depth, n_groups, n_iters, is_last_round);
            // Snapshot round-(rounds-2) hash output so StoreData xor can attach keep_live
            if self.config.spec.rounds >= 2 && rnd == self.config.spec.rounds - 2 {
                self.ctx.round_before_last_hash = Some(self.ctx.all_val.clone());
            }

            // Emit barrier between rounds as a hint: we do pre-optimization between
            // barriers (per-section), then full-kernel optimization (LTO-style).
            if !is_last_round {
                self.emit.emit_barrier();
            }

            // Update tree depth with wrap
            tree_depth += 1;
            if tree_depth >= tree_height {
                tree_depth = 0;
            }
        }

        if self.config.spec.encoded_gather_in_place {
            self.emit.clear_round_context();
            // Restore the protected tree, reloading the encoded blocks so no
            // full band of scratch remains live throughout the traversal.
            self.emit_encoded_gather_setup(self.config.spec.encoded_gather_depth.unwrap());
        }

        // Convert values back from optimized form (finalization)
        self.emit.clear_round_context();
        self.emit.set_phase(EmissionPhase::StoreData);
        self.emit_tree_packet_restore(final_tree_restores);
        let v_stage5_xor = self.ctx.v_stage5_xor.unwrap();
        for g in 0..n_groups {
            self.emit.set_next_var_type(VarType::BatchData);
            // Keep round-(rounds-2) hash output live until this xor (transitive pipeline dep)
            if let Some(ref rb) = self.ctx.round_before_last_hash {
                if let Some(v) = rb.get(g).and_then(|o| *o) {
                    self.emit.set_next_keep_live(vec![v]);
                }
            }
            let val = self.ctx.all_val[g].unwrap();
            self.ctx.all_val[g] = Some(self.emit.emit_valu(Opcode::Xor, val, v_stage5_xor));
        }

        // Capture StoreData xor results and current idx so vstores use exactly these VRegs
        // (avoids any risk of reading stale or wrong ctx slot during emit_store_data).
        let store_data_vals: Vec<crate::types::VReg> = (0..n_groups)
            .map(|g| self.ctx.all_val[g].unwrap())
            .collect();
        // `tree_depth` is now the depth the indices are at after the last round.
        // With values_only nothing is stored for the indices, so nothing is converted either.
        let store_data_idxs: Option<Vec<crate::types::VReg>> = if self.config.spec.values_only {
            None
        } else {
            Some((0..n_groups).map(|g| self.final_index(g, tree_depth)).collect())
        };

        // Store data
        self.emit_store_data(n_groups, store_data_idxs.as_deref(), &store_data_vals);
    }

    // =========================================================================
    // Index Form
    // =========================================================================

    /// True if the tree-access emitter being run emits group `g`: `g` exists and is one of
    /// `access_groups` (every group when that is `None`).
    pub(super) fn emits_group(&self, g: usize, n_groups: usize) -> bool {
        g < n_groups && self.access_groups.as_ref().map_or(true, |groups| groups[g])
    }

    /// True when the kernel tracks the mirrored index `n = L_d - idx` (`IndexForm::Mirrored`).
    pub(super) fn mirrored_index(&self) -> bool {
        self.config.spec.index_form == IndexForm::Mirrored
    }

    /// Vector of a constant, reusing what the kernel already has.
    ///
    /// The scalar is the init constant `c[value]` when there is one (0 to 15), else a
    /// deduplicated `ConstChoice`; the vector is a deduplicated `vbroadcast` of it. For the
    /// constants the default emission compares against (4 to 7) this returns the very
    /// vectors it always used and emits nothing.
    ///
    /// # Arguments
    /// * `value` - The constant to broadcast.
    ///
    /// # Returns
    /// The vector VReg holding `value` in every lane.
    pub(super) fn v_constant(&mut self, value: i64) -> crate::types::VReg {
        let known = usize::try_from(value)
            .ok()
            .and_then(|i| self.ctx.c.get(i).copied().flatten());
        let scalar = match known {
            Some(scalar) => scalar,
            None => {
                if !self.emit.const_cache.contains_key(&value) {
                    self.emit.set_next_var_type(VarType::Constant);
                }
                self.emit.emit_const_choice(value)
            }
        };
        if !self.emit.broadcast_cache.contains_key(&scalar) {
            self.emit.set_next_var_type(VarType::Constant);
        }
        self.emit.emit_vbroadcast(scalar)
    }

    /// Vector that cached-level selection compares the tracked index against to test
    /// `idx == tree_index` at `tree_depth`.
    ///
    /// # Arguments
    /// * `tree_depth` - Depth the indices are at.
    /// * `tree_index` - Reference (zero-based) tree index to test for.
    ///
    /// # Returns
    /// Vector of `tree_index` for `IndexForm::ZeroBased`, of `L_d - tree_index` for
    /// `IndexForm::Mirrored` (`idx == k` iff `n == L_d - k`, `R10-mirrored-index-uses`).
    pub(super) fn v_index_compare(
        &mut self,
        tree_depth: usize,
        tree_index: usize,
    ) -> crate::types::VReg {
        let value = if self.mirrored_index() {
            level_last_index(tree_depth) - tree_index as i64
        } else {
            tree_index as i64
        };
        self.v_constant(value)
    }

    /// Emit the position of group `g`'s indices from the left end of their level:
    /// `idx - (2^d - 1)`, in `0..2^d`.
    ///
    /// # Arguments
    /// * `g` - Group.
    /// * `v_level_first` - Vector of `2^d - 1`, the first index of the level.
    ///
    /// # Returns
    /// The vector VReg: `idx - first` for `IndexForm::ZeroBased`, `first - n` for
    /// `IndexForm::Mirrored` (equal because `L_d = 2 * first`, `R10-mirrored-index-uses`).
    pub(super) fn emit_level_position(
        &mut self,
        g: usize,
        v_level_first: crate::types::VReg,
    ) -> crate::types::VReg {
        let idx = self.ctx.all_idx[g].unwrap();
        if self.mirrored_index() {
            self.emit.emit_valu(Opcode::Sub, v_level_first, idx)
        } else {
            self.emit.emit_valu(Opcode::Sub, idx, v_level_first)
        }
    }

    /// The reference (zero-based) index vector of group `g` for the final index store.
    ///
    /// # Arguments
    /// * `g` - Group.
    /// * `tree_depth` - Depth the indices are at after the last round.
    ///
    /// # Returns
    /// `all_idx[g]` for `IndexForm::ZeroBased`. For `IndexForm::Mirrored`, `L_d - n`
    /// (one SUB per group), or a shared vector of zeros at depth 0.
    fn final_index(&mut self, g: usize, tree_depth: usize) -> crate::types::VReg {
        if !self.mirrored_index() {
            return self.ctx.all_idx[g].unwrap();
        }
        match self.ctx.all_idx[g] {
            None => self.v_constant(0),
            Some(n) => {
                let v_last = self.v_constant(level_last_index(tree_depth));
                if let (true, Some((prev, bit))) = (
                    self.config.spec.index_early_terms != crate::kernel_builder::config::IndexEarlyTerms::None,
                    self.ctx.idx_update[g],
                ) {
                    // L - (2 prev + bit) = madd(prev, -2, L) - bit (R17-index-early-terms).
                    return self.early_index_term(prev, bit, v_last, VarType::BatchData);
                }
                self.emit.set_next_var_type(VarType::BatchData);
                self.emit.emit_valu(Opcode::Sub, v_last, n)
            }
        }
    }

    /// `v - (2 prev + bit)` as `madd(prev, -2, v) - bit` (`R17-index-early-terms`): the
    /// multiply_add needs only `prev`, so only the SUB waits for the newest branch bit.
    fn early_index_term(
        &mut self,
        prev: crate::types::VReg,
        bit: crate::types::VReg,
        v: crate::types::VReg,
        var_type: VarType,
    ) -> crate::types::VReg {
        let v_minus2 = self.v_constant(0xFFFF_FFFE); // -2 mod 2^32
        self.emit.set_next_var_type(var_type);
        let partial = self.emit.emit_fma(prev, v_minus2, v);
        self.emit.set_next_var_type(var_type);
        self.emit.emit_valu(Opcode::Sub, partial, bit)
    }

    // =========================================================================
    // Initialization
    // =========================================================================

    pub(super) fn emit_common_init(&mut self) {
        // Emit constant 0 - this VReg will be fixed at address 0.
        // IMPORTANT: Scratch memory is ALWAYS initialized to 0 at startup, so address 0
        // already contains 0 and never needs to be loaded. We emit a zero constant op
        // Reserve address 0 for zero - scratch[0] is always 0 by hardware initialization.
        // No op is emitted - we just reserve the VReg and assign it to address 0.
        let zero = self.emit.reserve_zero_vreg();
        self.zero_vreg = Some(zero);
        self.ctx.c[0] = Some(zero);

        // Bootstrap constants 1, 2, 4 (use ConstChoice for CP-SAT optimization)
        self.emit.set_next_var_type(VarType::Constant);
        self.ctx.c[1] = Some(self.emit.emit_const_choice(1));
        self.emit.set_next_var_type(VarType::Constant);
        self.ctx.c[2] = Some(self.emit.emit_const_choice(2));
        self.emit.set_next_var_type(VarType::Constant);
        self.ctx.c[4] = Some(self.emit.emit_const_choice(4));

        // Derive remaining constants via ALU
        let c1 = self.ctx.c[1].unwrap();
        let c2 = self.ctx.c[2].unwrap();
        let c4 = self.ctx.c[4].unwrap();

        self.ctx.c[3] = Some(self.emit.emit_alu(Opcode::Add, c2, c1));
        self.ctx.c[5] = Some(self.emit.emit_alu(Opcode::Add, c4, c1));
        self.ctx.c[6] = Some(self.emit.emit_alu(Opcode::Add, c4, c2));
        self.ctx.c[8] = Some(self.emit.emit_alu(Opcode::Add, c4, c4));

        let c3 = self.ctx.c[3].unwrap();
        let c5 = self.ctx.c[5].unwrap();
        let c6 = self.ctx.c[6].unwrap();
        let c8 = self.ctx.c[8].unwrap();

        self.ctx.c[7] = Some(self.emit.emit_alu(Opcode::Add, c4, c3));
        self.ctx.c[9] = Some(self.emit.emit_alu(Opcode::Add, c8, c1));
        self.ctx.c[10] = Some(self.emit.emit_alu(Opcode::Add, c5, c5));
        self.ctx.c[11] = Some(self.emit.emit_alu(Opcode::Add, c8, c3));
        self.ctx.c[12] = Some(self.emit.emit_alu(Opcode::Add, c6, c6));
        self.ctx.c[13] = Some(self.emit.emit_alu(Opcode::Add, c8, c5));

        let c7 = self.ctx.c[7].unwrap();

        self.ctx.c[14] = Some(self.emit.emit_alu(Opcode::Add, c7, c7));
        // c[15] needed for depth 4 tree-reduce (and as base for constants 16-30)
        if self.uses_depth4 {
            self.ctx.c[15] = Some(self.emit.emit_alu(Opcode::Add, c8, c7));
        }

        // Load pointers from memory (addresses 4, 5, 6, 7)
        // Note: n_nodes_s not needed in SSA version (was only for v_nn which is unused)
        self.emit.set_next_var_type(VarType::Pointer);
        self.emit.set_next_mem_loc(MemLocation::word(MemRegion::Header, 4));
        self.ctx.forest_p = Some(self.emit.emit_load_imm(4));
        self.emit.set_next_var_type(VarType::Pointer);
        self.emit.set_next_mem_loc(MemLocation::word(MemRegion::Header, 5));
        self.ctx.idx_p = Some(self.emit.emit_load_imm(5));
        self.emit.set_next_var_type(VarType::Pointer);
        self.emit.set_next_mem_loc(MemLocation::word(MemRegion::Header, 6));
        self.ctx.val_p = Some(self.emit.emit_load_imm(6));
        self.emit.set_next_var_type(VarType::Pointer);
        self.emit.set_next_mem_loc(MemLocation::word(MemRegion::Header, 7));
        self.ctx.extra_room_p = Some(self.emit.emit_load_imm(7));

        // Partition buffer offsets
        // Note: partition_idx_offset not needed in SSA version (offset is 0, implicit)
        self.emit.set_next_var_type(VarType::Constant);
        self.ctx.partition_val_offset =
            Some(self.emit.emit_const_choice(self.config.spec.batch_size as i64));

        // Load hash constants and create broadcasts.
        // Only emit constants/broadcasts that are actually used:
        // - FMA stages (0, 2, 4): use v_hc, but not v_hs
        // - Stage 5: uses v_hs[5], but not v_hc[5] (special XOR path)
        // - General stages (1, 3): use both v_hc and v_hs
        // With merged stages 2+3 neither stage's own constant nor the stage-3 shift is used.
        let merge = self.config.spec.merge_hash_stages;
        for i in 0..6 {
            if merge && (i == MERGED_HASH_STAGE || i == MERGED_HASH_STAGE + 1) {
                continue;
            }
            // v_hc needed for stages 0, 1, 2, 3, 4 (not 5)
            if i != 5 {
                self.emit.set_next_var_type(VarType::HashState);
                self.ctx.hc[i] = Some(self.emit.emit_const_choice(HASH_STAGES[i].1));
                self.emit.set_next_var_type(VarType::HashState);
                self.ctx.v_hc[i] = Some(self.emit.emit_vbroadcast(self.ctx.hc[i].unwrap()));
            }
            // v_hs needed for stages 1, 3, 5 (not 0, 2, 4 which use FMA)
            if i == 1 || i == 3 || i == 5 {
                self.emit.set_next_var_type(VarType::HashState);
                self.ctx.hs[i] = Some(self.emit.emit_const_choice(HASH_STAGES[i].4));
                self.emit.set_next_var_type(VarType::HashState);
                self.ctx.v_hs[i] = Some(self.emit.emit_vbroadcast(self.ctx.hs[i].unwrap()));
            }
        }

        // Broadcast vector constants
        self.emit.set_next_var_type(VarType::Constant);
        self.ctx.v_1 = Some(self.emit.emit_vbroadcast(self.ctx.c[1].unwrap()));
        self.emit.set_next_var_type(VarType::Constant);
        self.ctx.v_2 = Some(self.emit.emit_vbroadcast(self.ctx.c[2].unwrap()));

        // Only broadcast v_const[4..8], as [0..3] are unused
        for i in 4..8 {
            self.emit.set_next_var_type(VarType::Constant);
            self.ctx.v_const[i] = Some(self.emit.emit_vbroadcast(self.ctx.c[i].unwrap()));
        }

        // Stage 5 XOR constant
        self.emit.set_next_var_type(VarType::HashState);
        self.ctx.stage5_xor_s = Some(self.emit.emit_const_choice(STAGE5_XOR_CONST));
        self.emit.set_next_var_type(VarType::HashState);
        self.ctx.v_stage5_xor = Some(self.emit.emit_vbroadcast(self.ctx.stage5_xor_s.unwrap()));

        // Load tree cache
        let forest_p = self.ctx.forest_p.unwrap();
        for i in 0..7 {
            self.emit.set_next_var_type(VarType::Address);
            let addr = self
                .emit
                .emit_alu(Opcode::Add, forest_p, self.ctx.c[i].unwrap());
            self.ctx.tc_addr[i] = Some(addr);
            self.emit.set_next_var_type(VarType::TreeCache);
            self.emit.set_next_mem_loc(MemLocation::word(MemRegion::Tree, i as i64));
            self.ctx.tc[i] = Some(self.emit.emit_load(addr));
        }

        // Compute deltas
        let tc1 = self.ctx.tc[1].unwrap();
        let tc2 = self.ctx.tc[2].unwrap();
        let tc3 = self.ctx.tc[3].unwrap();
        let tc4 = self.ctx.tc[4].unwrap();
        let tc5 = self.ctx.tc[5].unwrap();
        let tc6 = self.ctx.tc[6].unwrap();

        self.emit.set_next_var_type(VarType::TreeCache);
        self.ctx.td_1 = Some(self.emit.emit_alu(Opcode::Sub, tc1, tc2));
        self.emit.set_next_var_type(VarType::TreeCache);
        self.ctx.td_4 = Some(self.emit.emit_alu(Opcode::Sub, tc4, tc3));
        self.emit.set_next_var_type(VarType::TreeCache);
        self.ctx.td_5 = Some(self.emit.emit_alu(Opcode::Sub, tc5, tc3));
        self.emit.set_next_var_type(VarType::TreeCache);
        self.ctx.td_6 = Some(self.emit.emit_alu(Opcode::Sub, tc6, tc3));

        self.emit.set_next_var_type(VarType::TreeCache);
        self.ctx.v_tc2 = Some(self.emit.emit_vbroadcast(tc2));
        self.emit.set_next_var_type(VarType::TreeCache);
        self.ctx.v_td_1 = Some(self.emit.emit_vbroadcast(self.ctx.td_1.unwrap()));
        // v_tc1 is no longer computed upfront - SelectChoice will compute it when needed
        self.emit.set_next_var_type(VarType::TreeCache);
        self.ctx.v_tc3 = Some(self.emit.emit_vbroadcast(tc3));
        self.emit.set_next_var_type(VarType::TreeCache);
        self.ctx.v_td_4 = Some(self.emit.emit_vbroadcast(self.ctx.td_4.unwrap()));
        // v_tc4 is no longer computed upfront - SelectChoice will compute it when needed
        self.emit.set_next_var_type(VarType::TreeCache);
        self.ctx.v_td_5 = Some(self.emit.emit_vbroadcast(self.ctx.td_5.unwrap()));
        // Compute v_tc5 = v_tc3 + v_td_5 for SelectChoice (true_val)
        self.emit.set_next_var_type(VarType::TreeCache);
        let v_tc5 = self.emit.emit_valu(
            Opcode::Add,
            self.ctx.v_tc3.unwrap(),
            self.ctx.v_td_5.unwrap(),
        );
        self.ctx.v_tc5 = Some(v_tc5);
        self.emit.set_next_var_type(VarType::TreeCache);
        self.ctx.v_td_6 = Some(self.emit.emit_vbroadcast(self.ctx.td_6.unwrap()));
        // Compute v_tc6 = v_tc3 + v_td_6 for SelectChoice (true_val)
        self.emit.set_next_var_type(VarType::TreeCache);
        let v_tc6 = self.emit.emit_valu(
            Opcode::Add,
            self.ctx.v_tc3.unwrap(),
            self.ctx.v_td_6.unwrap(),
        );
        self.ctx.v_tc6 = Some(v_tc6);

        // FMA multipliers
        for i in 0..6 {
            if let Some(mult) = self.ctx.hash_fma_mult[i] {
                self.emit.set_next_var_type(VarType::HashState);
                let mult_s = self.emit.emit_const_choice(mult);
                self.ctx.hash_fma_mult_s.insert(i, mult_s);
                self.emit.set_next_var_type(VarType::HashState);
                let v_mult = self.emit.emit_vbroadcast(mult_s);
                self.ctx.v_hash_mult.insert(i, v_mult);
            }
        }

        // Merged stages 2+3: (a * m1 + c1) ^ (a * m2 + c2); m1 is the stage-2 multiplier above.
        if merge {
            let (_m1, c1, m2, c2) = merged_hash_stage_constants(MERGED_HASH_STAGE)
                .expect("hash stages 2 and 3 have the mergeable form");
            let mut v_merged = [None; 3];
            for (slot, value) in v_merged.iter_mut().zip([c1, m2, c2]) {
                self.emit.set_next_var_type(VarType::HashState);
                let scalar = self.emit.emit_const_choice(value);
                self.emit.set_next_var_type(VarType::HashState);
                *slot = Some(self.emit.emit_vbroadcast(scalar));
            }
            self.ctx.v_hash_merged =
                Some((v_merged[0].unwrap(), v_merged[1].unwrap(), v_merged[2].unwrap()));
        }
    }

    pub(super) fn emit_valu_selection_init(&mut self) {
        if !self.uses_depth3 {
            return;
        }

        // Alias c_r3[i] = c[7+i]
        for i in 0..8 {
            self.ctx.c_r3[i] = self.ctx.c[7 + i];
        }

        // Load tree[7..14]
        let forest_p = self.ctx.forest_p.unwrap();
        for i in 0..8 {
            let addr = self
                .emit
                .emit_alu(Opcode::Add, forest_p, self.ctx.c_r3[i].unwrap());
            self.ctx.tc_r3_addr[i] = Some(addr);
            self.emit.set_next_mem_loc(MemLocation::word(MemRegion::Tree, 7 + i as i64));
            self.ctx.tc_r3[i] = Some(self.emit.emit_load(addr));
        }

        // Tree-reduce deltas (if enabled for depth 3)
        if self.config.use_tree_reduce_at_depth(3) {
            let tc_r3_0 = self.ctx.tc_r3[0].unwrap();
            let tc_r3_1 = self.ctx.tc_r3[1].unwrap();
            let tc_r3_2 = self.ctx.tc_r3[2].unwrap();
            let tc_r3_3 = self.ctx.tc_r3[3].unwrap();
            let tc_r3_4 = self.ctx.tc_r3[4].unwrap();
            let tc_r3_5 = self.ctx.tc_r3[5].unwrap();
            let tc_r3_6 = self.ctx.tc_r3[6].unwrap();
            let tc_r3_7 = self.ctx.tc_r3[7].unwrap();

            self.ctx.td_r3_01 = Some(self.emit.emit_alu(Opcode::Sub, tc_r3_1, tc_r3_0));
            self.ctx.td_r3_23 = Some(self.emit.emit_alu(Opcode::Sub, tc_r3_3, tc_r3_2));
            self.ctx.td_r3_45 = Some(self.emit.emit_alu(Opcode::Sub, tc_r3_5, tc_r3_4));
            self.ctx.td_r3_67 = Some(self.emit.emit_alu(Opcode::Sub, tc_r3_7, tc_r3_6));
        }

        // Depth 4 initialization: constants 15-30, load tree[15..30], compute deltas
        if self.uses_depth4 {
            let c8 = self.ctx.c[8].unwrap();
            let c15 = self.ctx.c[15].unwrap();
            let c1 = self.ctx.c[1].unwrap();
            let c2 = self.ctx.c[2].unwrap();
            let c3 = self.ctx.c[3].unwrap();
            let c4 = self.ctx.c[4].unwrap();
            let c5 = self.ctx.c[5].unwrap();
            let c6 = self.ctx.c[6].unwrap();
            let c7 = self.ctx.c[7].unwrap();

            // c_r4[0] = c[15] (alias for constant 15)
            self.ctx.c_r4[0] = Some(c15);
            // Derive constants 16-30 via ALU
            let c16 = self.emit.emit_alu(Opcode::Add, c8, c8);
            self.ctx.c_r4[1] = Some(c16);
            self.ctx.c_r4[2] = Some(self.emit.emit_alu(Opcode::Add, c16, c1));
            self.ctx.c_r4[3] = Some(self.emit.emit_alu(Opcode::Add, c16, c2));
            self.ctx.c_r4[4] = Some(self.emit.emit_alu(Opcode::Add, c16, c3));
            self.ctx.c_r4[5] = Some(self.emit.emit_alu(Opcode::Add, c16, c4));
            self.ctx.c_r4[6] = Some(self.emit.emit_alu(Opcode::Add, c16, c5));
            self.ctx.c_r4[7] = Some(self.emit.emit_alu(Opcode::Add, c16, c6));
            self.ctx.c_r4[8] = Some(self.emit.emit_alu(Opcode::Add, c16, c7));
            let c24 = self.emit.emit_alu(Opcode::Add, c16, c8);
            self.ctx.c_r4[9] = Some(c24);
            self.ctx.c_r4[10] = Some(self.emit.emit_alu(Opcode::Add, c24, c1));
            self.ctx.c_r4[11] = Some(self.emit.emit_alu(Opcode::Add, c24, c2));
            self.ctx.c_r4[12] = Some(self.emit.emit_alu(Opcode::Add, c24, c3));
            self.ctx.c_r4[13] = Some(self.emit.emit_alu(Opcode::Add, c24, c4));
            self.ctx.c_r4[14] = Some(self.emit.emit_alu(Opcode::Add, c24, c5));
            self.ctx.c_r4[15] = Some(self.emit.emit_alu(Opcode::Add, c24, c6));

            // Load tree[15..30] via forest_p + c_r4[i]
            let forest_p = self.ctx.forest_p.unwrap();
            for i in 0..16 {
                self.emit.set_next_var_type(VarType::Address);
                let addr = self.emit.emit_alu(Opcode::Add, forest_p, self.ctx.c_r4[i].unwrap());
                self.ctx.tc_r4_addr[i] = Some(addr);
                self.emit.set_next_var_type(VarType::TreeCache);
                self.emit.set_next_mem_loc(MemLocation::word(MemRegion::Tree, 15 + i as i64));
                self.ctx.tc_r4[i] = Some(self.emit.emit_load(addr));
            }

            // Compute 8 pair deltas: td_r4[i] = tc_r4[2i+1] - tc_r4[2i]
            for i in 0..8 {
                self.emit.set_next_var_type(VarType::TreeCache);
                self.ctx.td_r4[i] = Some(self.emit.emit_alu(
                    Opcode::Sub,
                    self.ctx.tc_r4[2 * i + 1].unwrap(),
                    self.ctx.tc_r4[2 * i].unwrap(),
                ));
            }
        }
    }

    /// Ensure depth 3 broadcasts are initialized (lazy init).
    pub(super) fn ensure_depth3_broadcasts(&mut self) {
        if self.depth3_broadcasts_initialized {
            return;
        }
        self.depth3_broadcasts_initialized = true;

        for i in 0..8 {
            self.ctx.v_tc_r3[i] = Some(self.emit.emit_vbroadcast(self.ctx.tc_r3[i].unwrap()));
        }

        for i in 0..8 {
            self.ctx.v_const_r3[i] = Some(self.emit.emit_vbroadcast(self.ctx.c_r3[i].unwrap()));
        }

        if self.config.use_tree_reduce_at_depth(3) {
            self.ctx.v_td_r3_01 = Some(self.emit.emit_vbroadcast(self.ctx.td_r3_01.unwrap()));
            self.ctx.v_td_r3_23 = Some(self.emit.emit_vbroadcast(self.ctx.td_r3_23.unwrap()));
            self.ctx.v_td_r3_45 = Some(self.emit.emit_vbroadcast(self.ctx.td_r3_45.unwrap()));
            self.ctx.v_td_r3_67 = Some(self.emit.emit_vbroadcast(self.ctx.td_r3_67.unwrap()));
        }
    }

    /// Ensure depth 4 broadcasts are initialized (lazy init).
    pub(super) fn ensure_depth4_broadcasts(&mut self) {
        if self.depth4_broadcasts_initialized {
            return;
        }
        self.depth4_broadcasts_initialized = true;

        // Broadcast 8 even-indexed bases: tc_r4[0], tc_r4[2], ..., tc_r4[14]
        for i in 0..8 {
            self.emit.set_next_var_type(VarType::TreeCache);
            self.ctx.v_tc_r4_even[i] =
                Some(self.emit.emit_vbroadcast(self.ctx.tc_r4[2 * i].unwrap()));
        }

        // Broadcast 8 deltas: td_r4[0..8]
        for i in 0..8 {
            self.emit.set_next_var_type(VarType::TreeCache);
            self.ctx.v_td_r4[i] =
                Some(self.emit.emit_vbroadcast(self.ctx.td_r4[i].unwrap()));
        }
    }

    // =========================================================================
    // Data Load/Store
    // =========================================================================

    pub(super) fn emit_load_data(&mut self, n_groups: usize) {
        let idx_p = self.ctx.idx_p.unwrap();
        let val_p = self.ctx.val_p.unwrap();
        // The mirrored index starts at n = 0 (`all_idx[g] = None`): the initial indices are
        // taken to be 0, as the root broadcast of round 0 already assumes, and not loaded.
        // prune_dead_index makes the same assumption for the zero-based form, which then reads
        // no index before storing it; with no rounds the stored index is the loaded one, so
        // the load stays.
        let prune_load = self.config.spec.prune_dead_index && self.config.spec.rounds > 0;
        let load_idx = !self.mirrored_index() && !prune_load;

        // Op order per group (constant, index address, value address, index load, value
        // load) is the same with and without the index load, so the default emission is
        // unchanged op for op.
        for g in 0..n_groups {
            let offset = (g * VLEN) as i64;
            self.emit.set_next_var_type(VarType::Constant);
            let off = self.emit.emit_const_choice(offset);
            let idx_addr = load_idx.then(|| {
                self.emit.set_next_var_type(VarType::Address);
                self.emit.emit_alu(Opcode::Add, idx_p, off)
            });
            self.emit.set_next_var_type(VarType::Address);
            let val_addr = self.emit.emit_alu(Opcode::Add, val_p, off);
            if let Some(idx_addr) = idx_addr {
                self.emit.set_next_var_type(VarType::BatchData);
                self.emit.set_next_mem_loc(MemLocation::block(MemRegion::Indices, offset, VLEN as u32));
                self.ctx.all_idx[g] = Some(self.emit.emit_vload(idx_addr));
            }
            self.emit.set_next_var_type(VarType::BatchData);
            self.emit.set_next_mem_loc(MemLocation::block(MemRegion::Values, offset, VLEN as u32));
            self.ctx.all_val[g] = Some(self.emit.emit_vload(val_addr));
        }

        // Only the groups using the deferred-XOR root need the matching input XOR here.
        let v_stage5_xor = self.ctx.v_stage5_xor.unwrap();
        for g in self.config.spec.raw_root_groups..n_groups {
            self.emit.set_next_var_type(VarType::BatchData);
            let val = self.ctx.all_val[g].unwrap();
            self.ctx.all_val[g] = Some(self.emit.emit_valu(Opcode::Xor, val, v_stage5_xor));
        }
    }

    /// Emit the final stores.
    ///
    /// # Arguments
    /// * `n_groups` - Number of groups.
    /// * `store_data_idxs` - Per-group reference index vectors, or `None` to store no
    ///   indices (`ProblemSpec::values_only`).
    /// * `store_data_vals` - Per-group value vectors (true form).
    pub(super) fn emit_store_data(
        &mut self,
        n_groups: usize,
        store_data_idxs: Option<&[crate::types::VReg]>,
        store_data_vals: &[crate::types::VReg],
    ) {
        if let Some(idxs) = store_data_idxs {
            assert_eq!(idxs.len(), n_groups);
        }
        assert_eq!(store_data_vals.len(), n_groups);

        let idx_p = self.ctx.idx_p.unwrap();
        let val_p = self.ctx.val_p.unwrap();

        for g in 0..n_groups {
            let offset = (g * VLEN) as i64;
            self.emit.set_next_var_type(VarType::Constant);
            let off = self.emit.emit_const_choice(offset);
            let idx_addr = store_data_idxs.map(|_| {
                self.emit.set_next_var_type(VarType::Address);
                self.emit.emit_alu(Opcode::Add, idx_p, off)
            });
            self.emit.set_next_var_type(VarType::Address);
            let val_addr = self.emit.emit_alu(Opcode::Add, val_p, off);
            if let (Some(idxs), Some(idx_addr)) = (store_data_idxs, idx_addr) {
                self.emit.set_next_mem_loc(MemLocation::block(MemRegion::Indices, offset, VLEN as u32));
                self.emit.emit_vstore(idx_addr, idxs[g]);
            }
            self.emit.set_next_mem_loc(MemLocation::block(MemRegion::Values, offset, VLEN as u32));
            self.emit.emit_vstore(val_addr, store_data_vals[g]);
        }
    }

    // =========================================================================
    // Round Emission
    // =========================================================================

    pub(super) fn emit_round(
        &mut self,
        rnd: usize,
        tree_depth: usize,
        n_groups: usize,
        n_iters: usize,
        is_last_round: bool,
    ) {
        // Tree access: one emitter call per encoding used in this round, over the groups that
        // use it, in the order of the first group using each. Without an emission plan every
        // group shares one encoding, so this is a single call over all groups as before.
        self.emit.set_phase(EmissionPhase::TreeAccess);
        let encodings: Vec<AccessEncoding> = (0..n_groups)
            .map(|g| self.config.spec.access_encoding(rnd, tree_depth, g))
            .collect();
        let mut order: Vec<AccessEncoding> = Vec::new();
        for &encoding in &encodings {
            if !order.contains(&encoding) {
                order.push(encoding);
            }
        }
        let mixed = order.len() > 1;
        for encoding in order {
            self.access_groups = mixed.then(|| encodings.iter().map(|&e| e == encoding).collect());
            // Per-group ops take their group from `set_iter_group`; ops emitted before the
            // group loop are the part shared by the groups using this encoding.
            self.emit.set_region(RegionKind::TreeAccess(encoding), None);
            if let Some(mode) = encoding.cached_select() {
                self.emit_cached_level_select(tree_depth, mode, n_iters, n_groups);
                continue;
            }
            match (encoding, tree_depth) {
                (AccessEncoding::Standard, 0) => self.emit_depth0_access(n_iters, n_groups),
                (AccessEncoding::Standard, 1) => self.emit_depth1_access(n_iters, n_groups),
                (AccessEncoding::Standard, 2) => self.emit_depth2_access(n_iters, n_groups),
                (AccessEncoding::Standard, 3) => self.emit_depth3_access(n_iters, n_groups),
                (AccessEncoding::Standard, 4) => self.emit_depth4_access(n_iters, n_groups),
                (AccessEncoding::Gather, _) => self.emit_scattered_access(n_iters, n_groups, tree_depth),
                (other, depth) => panic!("no emitter for {:?} at depth {}", other, depth),
            }
        }
        self.access_groups = None;
        self.emit.clear_region();
        if self.instantiation.is_some() && (1..=MAX_TREE_REDUCE_DEPTH as usize).contains(&tree_depth) {
            self.instantiate_tree_access_round(rnd);
        }

        // XOR
        self.emit.set_phase(EmissionPhase::Xor);
        self.emit_xor(n_groups);

        // Hash
        self.emit.set_phase(EmissionPhase::Hash);
        self.emit_hash(n_groups, n_iters);

        // Branch
        self.emit.set_phase(EmissionPhase::Branch);
        self.emit_branch(n_groups, n_iters, tree_depth, is_last_round);
    }

    // =========================================================================
    // Selection Primitives (2-way, 4-way, 8-way)
    // =========================================================================
    //
    // These build tree selection from SelectChoice pseudo-ops (vselect or FMA per op).
    // 2-way: one select. 4-way: linear chain of 3 selects or bit-tree (2 parallel + 1).
    // 8-way: bit-tree of 7 selects (4 + 2 + 1 levels).

    /// 2-way selection: cond ? true_val : false_val (one SelectChoice).
    fn select_2way(
        &mut self,
        cond: crate::types::VReg,
        true_val: crate::types::VReg,
        false_val: crate::types::VReg,
    ) -> crate::types::VReg {
        self.emit.emit_select_choice(cond, true_val, false_val)
    }

    /// `cond ? t : f` over two constants as one SelectChoice: flow VSELECT, or one multiply_add
    /// `cond * (t - f) + f`. The pair's vectors are emitted once and shared.
    fn select_constants(&mut self, cond: crate::types::VReg, t: i64, f: i64) -> crate::types::VReg {
        let (true_val, delta, base) = match self.ctx.constant_select_pairs.get(&(t, f)) {
            Some(&pair) => pair,
            None => {
                let base = self.v_constant(f);
                let delta = self.v_constant(t.wrapping_sub(f));
                let true_val = self.emit.emit_valu(Opcode::Add, base, delta);
                self.ctx.constant_select_pairs.insert((t, f), (true_val, delta, base));
                (true_val, delta, base)
            }
        };
        self.emit.emit_select_choice_shared_delta(cond, true_val, delta, base)
    }

    /// 2-way selection with precomputed delta: cond ? (base + delta) : base (one SelectChoice).
    fn select_2way_with_delta(
        &mut self,
        cond: crate::types::VReg,
        delta: crate::types::VReg,
        base: crate::types::VReg,
    ) -> crate::types::VReg {
        self.emit.emit_select_choice_with_delta(cond, delta, base)
    }

    /// 4-way selection via linear chain: start with v0, then select v1 if idx==base_idx+1, v2 if base_idx+2, v3 if base_idx+3.
    fn select_4way_linear(
        &mut self,
        idx: crate::types::VReg,
        base_idx: usize,
        v0: crate::types::VReg,
        v1: crate::types::VReg,
        v2: crate::types::VReg,
        v3: crate::types::VReg,
    ) -> crate::types::VReg {
        let c1 = base_idx + 1;
        let c2 = base_idx + 2;
        let c3 = base_idx + 3;
        self.emit.set_next_var_type(VarType::Condition);
        let cond1 = self
            .emit
            .emit_valu(Opcode::Eq, idx, self.ctx.v_const[c1].unwrap());
        self.emit.set_next_var_type(VarType::Temporary);
        let mut result = self.select_2way(cond1, v1, v0);
        self.emit.set_next_var_type(VarType::Condition);
        let cond2 = self
            .emit
            .emit_valu(Opcode::Eq, idx, self.ctx.v_const[c2].unwrap());
        self.emit.set_next_var_type(VarType::Temporary);
        result = self.select_2way(cond2, v2, result);
        self.emit.set_next_var_type(VarType::Condition);
        let cond3 = self
            .emit
            .emit_valu(Opcode::Eq, idx, self.ctx.v_const[c3].unwrap());
        self.emit.set_next_var_type(VarType::Temporary);
        result = self.select_2way(cond3, v3, result);
        result
    }

    /// 4-way selection via linear chain with first pair as (base, delta) to avoid materializing base+delta.
    ///
    /// # Arguments
    /// * `idx` - The tracked index vector (in the kernel's index form).
    /// * `compare` - Vectors the index equals when the 2nd, 3rd and 4th value is wanted
    ///   (`v_index_compare`).
    /// * `base`, `delta` - 1st value and (2nd - 1st).
    /// * `v2`, `v3` - 3rd and 4th value.
    ///
    /// # Returns
    /// The selected vector.
    fn select_4way_linear_first_delta(
        &mut self,
        idx: crate::types::VReg,
        compare: [crate::types::VReg; 3],
        base: crate::types::VReg,
        delta: crate::types::VReg,
        v2: crate::types::VReg,
        v3: crate::types::VReg,
    ) -> crate::types::VReg {
        self.emit.set_next_var_type(VarType::Condition);
        let cond1 = self.emit.emit_valu(Opcode::Eq, idx, compare[0]);
        self.emit.set_next_var_type(VarType::Temporary);
        let mut result = self.select_2way_with_delta(cond1, delta, base);
        self.emit.set_next_var_type(VarType::Condition);
        let cond2 = self.emit.emit_valu(Opcode::Eq, idx, compare[1]);
        self.emit.set_next_var_type(VarType::Temporary);
        result = self.select_2way(cond2, v2, result);
        self.emit.set_next_var_type(VarType::Condition);
        let cond3 = self.emit.emit_valu(Opcode::Eq, idx, compare[2]);
        self.emit.set_next_var_type(VarType::Temporary);
        result = self.select_2way(cond3, v3, result);
        result
    }

    /// 4-way selection via bit-tree: idx_adj = idx - base_idx (0..4), bit0 = low bit, bit1 = high bit.
    /// Level 0: two parallel 2-way (v0,v1) by bit0 and (v2,v3) by bit0. Level 1: one 2-way by bit1.
    /// Requires v_const[base_idx] for idx_adj. Tree levels set for symmetry breaking.
    fn select_4way_bit_tree(
        &mut self,
        idx: crate::types::VReg,
        base_idx: usize,
        v0: crate::types::VReg,
        v1: crate::types::VReg,
        v2: crate::types::VReg,
        v3: crate::types::VReg,
    ) -> crate::types::VReg {
        let v_const_base = self.ctx.v_const[base_idx].unwrap();
        let v_1 = self.ctx.v_1.unwrap();
        self.emit.set_next_var_type(VarType::Temporary);
        let idx_adj = self.emit.emit_valu(Opcode::Sub, idx, v_const_base);
        let bit0 = self.emit.emit_valu(Opcode::And, idx_adj, v_1);
        let idx_adj_shr = self.emit.emit_valu(Opcode::Shr, idx_adj, v_1);
        let bit1 = self.emit.emit_valu(Opcode::And, idx_adj_shr, v_1);
        self.emit.set_next_var_type(VarType::Temporary);
        self.emit.set_symmetry_hint(0);
        let p01 = self.select_2way(bit0, v1, v0);
        let p23 = self.select_2way(bit0, v3, v2);
        self.emit.set_symmetry_hint(1);
        let result = self.select_2way(bit1, p23, p01);
        self.emit.clear_symmetry_hint();
        result
    }

    /// 4-way bit-tree with first pair as (base, delta) to avoid materializing v1.
    fn select_4way_bit_tree_first_delta(
        &mut self,
        idx: crate::types::VReg,
        base_idx: usize,
        base01: crate::types::VReg,
        delta1: crate::types::VReg,
        v2: crate::types::VReg,
        v3: crate::types::VReg,
    ) -> crate::types::VReg {
        let v_const_base = self.ctx.v_const[base_idx].unwrap();
        let v_1 = self.ctx.v_1.unwrap();
        self.emit.set_next_var_type(VarType::Temporary);
        let idx_adj = self.emit.emit_valu(Opcode::Sub, idx, v_const_base);
        let bit0 = self.emit.emit_valu(Opcode::And, idx_adj, v_1);
        let idx_adj_shr = self.emit.emit_valu(Opcode::Shr, idx_adj, v_1);
        let bit1 = self.emit.emit_valu(Opcode::And, idx_adj_shr, v_1);
        self.emit.set_next_var_type(VarType::Temporary);
        let p01 = self.select_2way_with_delta(bit0, delta1, base01);
        let p23 = self.select_2way(bit0, v3, v2);
        self.select_2way(bit1, p23, p01)
    }

    /// 8-way selection via bit-tree: idx_adj = idx - base_idx (0..8), bit0/bit1/bit2.
    /// Level 0: four parallel 2-way by bit0. Level 1: two 2-way by bit1. Level 2: one 2-way by bit2.
    /// Uses SelectChoice only (no direct FMA). Requires v_const[base_idx] and v_1.
    /// Tree levels are set for symmetry breaking in CP-SAT (leaves in order, then level 1, then level 2).
    fn select_8way_bit_tree(
        &mut self,
        idx: crate::types::VReg,
        base_idx: usize,
        values: &[crate::types::VReg; 8],
    ) -> crate::types::VReg {
        let v_const_base = self.ctx.v_const[base_idx].unwrap();
        let v_1 = self.ctx.v_1.unwrap();
        self.emit.set_next_var_type(VarType::Temporary);
        let idx_adj = self.emit.emit_valu(Opcode::Sub, idx, v_const_base);
        let bit0 = self.emit.emit_valu(Opcode::And, idx_adj, v_1);
        let idx_adj_shr1 = self.emit.emit_valu(Opcode::Shr, idx_adj, v_1);
        let bit1 = self.emit.emit_valu(Opcode::And, idx_adj_shr1, v_1);
        let bit2 = self.emit.emit_valu(Opcode::Lt, v_1, idx_adj_shr1);
        self.emit.set_next_var_type(VarType::Temporary);
        self.emit.set_symmetry_hint(0);
        let p01 = self.select_2way(bit0, values[1], values[0]);
        let p23 = self.select_2way(bit0, values[3], values[2]);
        let p45 = self.select_2way(bit0, values[5], values[4]);
        let p67 = self.select_2way(bit0, values[7], values[6]);
        self.emit.set_symmetry_hint(1);
        let q03 = self.select_2way(bit1, p23, p01);
        let q47 = self.select_2way(bit1, p67, p45);
        self.emit.set_symmetry_hint(2);
        let result = self.select_2way(bit2, q47, q03);
        self.emit.clear_symmetry_hint();
        result
    }

    // =========================================================================
    // Cached-Level Selection from Path Bits
    // =========================================================================
    //
    // At depth d the node is tree[L_d - n], n = b_0 b_1 .. b_(d-1) in binary, b_r the branch
    // bit of the round at depth r (R9, R13). The node table, already XORed with C, is built
    // once from scalars; every group then selects with its own bits, with no compare,
    // per-group root broadcast or XOR with C.
    //
    // The select tree consumes the bits oldest first: b_0 selects within the leaf pairs and
    // the newest bit b_(d-1), the only one that depends on the previous round's hash, drives
    // the single select at the root. So the table is indexed by m = b_(d-1) .. b_1 b_0, the
    // bit reversal of n: U[m] = tree[L_d - reverse_d(m)] ^ C.

    /// Scalar VReg of a cached tree node (levels 0 to 4, loaded at init).
    ///
    /// # Arguments
    /// * `tree_index` - Reference tree index, `0..=30`.
    ///
    /// # Returns
    /// The scalar VReg holding `tree[tree_index]`.
    fn cached_node(&self, tree_index: usize) -> crate::types::VReg {
        match tree_index {
            0..=6 => self.ctx.tc[tree_index].unwrap(),
            7..=14 => self.ctx.tc_r3[tree_index - 7].unwrap(),
            15..=30 => self.ctx.tc_r4[tree_index - 15].unwrap(),
            _ => panic!("tree[{}] is not a cached node", tree_index),
        }
    }

    /// Build the select constants of every cached level that some group selects with the
    /// branch bits (`AccessEncoding::Bits`, `BitsFlow`, `Mobius`); nothing when none does.
    ///
    /// Per level: the XORed node table, then the leaf pairs if `Bits` or `BitsFlow` is used
    /// there (with `high` if `BitsFlow` is), then the Mobius coefficients if `Mobius` is.
    pub(super) fn emit_cached_select_init(&mut self) {
        let max_depth = MAX_TREE_REDUCE_DEPTH as usize;
        // When instantiating alternatives, every visited level above the root gets every table.
        let instantiating = self.instantiation.is_some();
        let used: Vec<[bool; 3]> = (0..=max_depth)
            .map(|depth| {
                let visited = (0..self.config.spec.rounds).any(|r| self.config.spec.round_depth(r) == depth);
                [AccessEncoding::Bits, AccessEncoding::BitsFlow, AccessEncoding::Mobius]
                    .map(|e| self.config.spec.uses_access(depth, e) || (instantiating && depth >= 1 && visited))
            })
            .collect();
        if used.iter().all(|u| u.iter().all(|&x| !x)) {
            return;
        }
        let stage5 = self.ctx.stage5_xor_s.unwrap();
        self.ctx.cached_tables = vec![None; max_depth + 1];

        for depth in 0..=max_depth {
            let [bits, bits_flow, mobius] = used[depth];
            if !(bits || bits_flow || mobius) {
                continue;
            }
            self.emit.set_setup_region(depth);
            // U[m] = tree[L_d - n] ^ C, where n (the position in the level from the right)
            // is m with its `depth` bits reversed.
            let last = level_last_index(depth) as usize;
            let mut table = Vec::with_capacity(1 << depth);
            for m in 0..1usize << depth {
                let n = (0..depth).fold(0, |n, i| (n << 1) | ((m >> i) & 1));
                let node = self.cached_node(last - n);
                self.emit.set_next_var_type(VarType::TreeCache);
                table.push(self.emit.emit_alu(Opcode::Xor, node, stage5));
            }

            let mut level = CachedLevelTable::default();
            if depth == 0 {
                self.emit.set_next_var_type(VarType::TreeCache);
                level.root = Some(self.emit.emit_vbroadcast(table[0]));
                self.ctx.cached_tables[depth] = Some(level);
                continue;
            }
            if bits || bits_flow {
                // Leaf pairs: entries 2j and 2j+1 differ in the oldest branch bit only.
                let mut pairs = Vec::with_capacity(table.len() / 2);
                // `cached_pair_high_broadcast` (--cached-pair-high broadcast): the delta serves the
                // `Bits` leaf multiply_adds only. `high` is broadcast from its scalar node value,
                // not built as `base + delta` (same VALU cost), so a `BitsFlow` level needs no
                // delta: its leaf selects are plain SelectChoices, and one that takes the FMA form
                // computes `high - base` itself (CP-SAT shares that subtraction per pair as a CSE
                // group, present only if some select of the pair takes the FMA form). When
                // alternatives are instantiated the delta is emitted and dead code elimination drops
                // it if no `Bits` group remains. Default (`sum`): `high = base + delta` and every
                // pair has its delta, as the pinned kernels were built.
                let broadcast_high = self.config.spec.cached_pair_high_broadcast;
                for j in 0..table.len() / 2 {
                    let delta_s = (bits || !broadcast_high).then(|| {
                        self.emit.set_next_var_type(VarType::TreeCache);
                        self.emit.emit_alu(Opcode::Sub, table[2 * j + 1], table[2 * j])
                    });
                    self.emit.set_next_var_type(VarType::TreeCache);
                    let base = self.emit.emit_vbroadcast(table[2 * j]);
                    let delta = delta_s.map(|delta_s| {
                        self.emit.set_next_var_type(VarType::TreeCache);
                        self.emit.emit_vbroadcast(delta_s)
                    });
                    let high = bits_flow.then(|| {
                        self.emit.set_next_var_type(VarType::TreeCache);
                        match delta {
                            Some(delta) if !broadcast_high => self.emit.emit_valu(Opcode::Add, base, delta),
                            _ => self.emit.emit_vbroadcast(table[2 * j + 1]),
                        }
                    });
                    pairs.push(CachedSelectPair { base, delta, high });
                }
                level.pairs = Some(pairs);
            }
            if mobius {
                // Mobius transform: a[m] = sum over subsets s of m of (-1)^(|m| - |s|) U[s], so
                // that U[m] = sum of a[s] over the subsets s of m (R14).
                let mut coeff = table.clone();
                for bit in 0..depth {
                    for m in 0..coeff.len() {
                        if m & (1 << bit) != 0 {
                            self.emit.set_next_var_type(VarType::TreeCache);
                            coeff[m] =
                                self.emit.emit_alu(Opcode::Sub, coeff[m], coeff[m ^ (1 << bit)]);
                        }
                    }
                }
                let mut vectors = Vec::with_capacity(coeff.len());
                for scalar in coeff {
                    self.emit.set_next_var_type(VarType::TreeCache);
                    vectors.push(self.emit.emit_vbroadcast(scalar));
                }
                level.coefficients = Some(vectors);
            }
            self.ctx.cached_tables[depth] = Some(level);
        }
        self.emit.clear_region();
    }

    /// The branch bits `b_0 .. b_(d-1)` group `g` selects with at `tree_depth = d`.
    ///
    /// `SelectBitSource::Path` returns the recorded bits. `SelectBitSource::Index` returns
    /// the newest recorded bit and extracts the older `d - 1` from the index before the last
    /// update, `n = b_0 .. b_(d-2)` in binary (`R15-bits-from-index`): AND and shift per bit,
    /// with a final unsigned comparison for a BitsFlow predicate. A zero-based index is
    /// first mirrored with one SUB. For `d <= 2` nothing is extracted: the one older bit is `b_0`,
    /// which is what the mirrored index holds at depth 1.
    ///
    /// # Arguments
    /// * `g` - Group.
    /// * `tree_depth` - Depth the indices are at.
    ///
    /// # Returns
    /// `tree_depth` 0/1 vectors, oldest first.
    fn emit_select_bits(
        &mut self,
        g: usize,
        tree_depth: usize,
        mode: CachedSelect,
    ) -> Vec<crate::types::VReg> {
        let path = self.ctx.path_bits[g].clone();
        let prev = self.ctx.prev_idx[g];
        let v_1 = self.ctx.v_1.unwrap();
        self.emit_select_bits_from(&path, prev, v_1, tree_depth, mode)
    }

    /// `emit_select_bits` on explicit operands: what one group's bit-driven tree access
    /// needs from its index step, without reading the builder's per-group state.
    ///
    /// # Arguments
    /// * `path` - The `tree_depth` branch bits since the last wrap, oldest first.
    /// * `prev` - The index before the last update; read only when the older bits are
    ///   extracted (`SelectBitSource::Index` at depth 3 or more).
    /// * `v_1` - Vector of ones.
    /// * `tree_depth` - Depth the indices are at.
    /// * `mode` - BitsFlow needs a Boolean predicate. Bits and Mobius use the numeric fragment.
    ///
    /// # Returns
    /// `tree_depth` 0/1 vectors, oldest first (as `emit_select_bits`).
    pub(crate) fn emit_select_bits_from(
        &mut self,
        path: &[crate::types::VReg],
        prev: Option<crate::types::VReg>,
        v_1: crate::types::VReg,
        tree_depth: usize,
        mode: CachedSelect,
    ) -> Vec<crate::types::VReg> {
        let path = path.to_vec();
        if self.config.spec.select_bit_source == SelectBitSource::Path || tree_depth <= 2 {
            return path;
        }
        let older = tree_depth - 1;
        let prev = prev.expect("the index before the last update, to extract the older bits from");
        let mut cur = if self.mirrored_index() {
            prev
        } else {
            let v_last = self.v_constant(level_last_index(older));
            self.emit.set_next_var_type(VarType::Temporary);
            self.emit.emit_valu(Opcode::Sub, v_last, prev)
        };
        // Lowest bit of n is the newest of the older bits, b_(d-2); the top bit is b_0.
        let mut bits = vec![cur; tree_depth];
        for k in (1..older).rev() {
            self.emit.set_next_var_type(VarType::Temporary);
            bits[k] = self.emit.emit_valu(Opcode::And, cur, v_1);
            self.emit.set_next_var_type(VarType::Temporary);
            cur = if k == 1 && mode == CachedSelect::BitsFlow {
                // Convert the final shift to a Boolean predicate. For any unsigned word,
                // 1 < cur is exactly the nonzero test of cur >> 1.
                self.emit.emit_valu(Opcode::Lt, v_1, cur)
            } else {
                self.emit.emit_valu(Opcode::Shr, cur, v_1)
            };
        }
        bits[0] = cur;
        bits[older] = path[older];
        bits
    }

    /// Tree access on a cached level, selecting with the branch bits (bit-driven
    /// `AccessEncoding`, i.e. `CachedSelect` other than `Standard`). Sets `v_nv` to the node value already XORed with the deferred
    /// stage-5 constant.
    ///
    /// Per group: nothing at depth 0 (one shared root vector); otherwise `2^d - 1` selects
    /// (see `CachedSelect` for their encoding) plus the bit extraction of
    /// `emit_select_bits`. The oldest bit selects within leaf pairs, newer bits higher up.
    ///
    /// # Arguments
    /// * `tree_depth` - Depth the indices are at; `path_bits[g]` holds that many bits.
    /// * `mode` - `Bits`, `BitsFlow` or `Mobius` (not `Standard`).
    /// * `n_iters`, `n_groups` - Loop bounds as in the other access emitters; only the groups
    ///   of `access_groups` are emitted.
    pub(super) fn emit_cached_level_select(
        &mut self,
        tree_depth: usize,
        mode: CachedSelect,
        n_iters: usize,
        n_groups: usize,
    ) {
        assert_ne!(mode, CachedSelect::Standard, "standard selection has its own emitters");
        let table = self.ctx.cached_tables[tree_depth]
            .clone()
            .unwrap_or_else(|| panic!("no select constants for cached depth {}", tree_depth));

        for it in 0..n_iters {
            let base_g = it * UNROLL;
            for i in 0..UNROLL {
                let g = base_g + i;
                if !self.emits_group(g, n_groups) {
                    continue;
                }
                self.emit.set_iter_group(it, g);
                if self.emit.current_round == Some(0) && tree_depth == 0 && g < self.config.spec.raw_root_groups {
                    self.emit.set_next_var_type(VarType::TreeCache);
                    self.ctx.v_nv[it][i] = Some(self.emit.emit_vbroadcast(self.ctx.tc[0].unwrap()));
                    continue;
                }
                let bits = self.emit_select_bits(g, tree_depth, mode);
                // Push the round XOR below the top select (R18) when the top is a SelectChoice.
                let pushdown = self.config.spec.select_xor_pushdown_applies(
                    self.emit.current_round.map(|r| r as usize),
                    tree_depth,
                    mode,
                );
                match self.emit_select_tree(mode, &bits, &table, tree_depth, pushdown) {
                    SelectTree::Node(node) => self.ctx.v_nv[it][i] = Some(node),
                    SelectTree::Top { bit, high, low } => {
                        // Top level left for emit_xor: select(bit, val ^ high, val ^ low).
                        self.ctx.select_pushdown[it][i] = Some((bit, high, low));
                        self.ctx.v_nv[it][i] = None;
                    }
                }
            }
        }
        self.emit.clear_iter_group();
    }

    /// Select one group's node value among a cached level's constants with its branch bits:
    /// the per-group body of `emit_cached_level_select`, on explicit operands.
    ///
    /// # Arguments
    /// * `mode` - `Bits`, `BitsFlow` or `Mobius` (not `Standard`).
    /// * `bits` - `tree_depth` 0/1 vectors, oldest first (`emit_select_bits_from`).
    /// * `table` - The level's select constants; must hold what `mode` needs.
    /// * `tree_depth` - The level.
    ///
    /// # Returns
    /// The node value, already XORed with the deferred stage-5 constant.
    pub(crate) fn emit_select_from_table(
        &mut self,
        mode: CachedSelect,
        bits: &[crate::types::VReg],
        table: &CachedLevelTable,
        tree_depth: usize,
    ) -> crate::types::VReg {
        match self.emit_select_tree(mode, bits, table, tree_depth, false) {
            SelectTree::Node(node) => node,
            SelectTree::Top { .. } => unreachable!("the top select is emitted unless left out"),
        }
    }

    /// [`Self::emit_select_from_table`], optionally leaving out the top select of a `Bits` /
    /// `BitsFlow` tree (for R18, `--select-xor-pushdown`): then the result is the top's bit
    /// and its two inputs, for `emit_xor` to select between `val ^ high` and `val ^ low`.
    pub(crate) fn emit_select_tree(
        &mut self,
        mode: CachedSelect,
        bits: &[crate::types::VReg],
        table: &CachedLevelTable,
        tree_depth: usize,
        leave_top: bool,
    ) -> SelectTree {
        assert_ne!(mode, CachedSelect::Standard, "standard selection has its own emitters");
        let missing = format!("no {:?} select constants for cached depth {}", mode, tree_depth);
        assert_eq!(bits.len(), tree_depth, "one branch bit per level above depth {}", tree_depth);
        // Bit that selects at level `level` of the select tree (0 = leaves): oldest first.
        let bit_at = |level: usize| bits[level];
        let leave_top = leave_top && tree_depth > 0 && mode != CachedSelect::Mobius;

        if tree_depth == 0 {
            SelectTree::Node(table.root.expect(&missing))
        } else if mode != CachedSelect::Mobius {
            let pairs = table.pairs.as_ref().expect(&missing);
            if leave_top && tree_depth == 1 {
                // BitsFlow at depth 1: the top select is the leaf pair itself. (`Bits` leaves
                // are multiply_adds and have no `high`; `select_xor_pushdown_applies` excludes it.)
                debug_assert!(mode == CachedSelect::BitsFlow, "R18 at depth 1 needs bits-flow, got {:?}", mode);
                let pair = &pairs[0];
                return SelectTree::Top { bit: bit_at(0), high: pair.high.expect(&missing), low: pair.base };
            }
            self.emit.set_symmetry_hint(0);
            let mut cur: Vec<crate::types::VReg> = Vec::with_capacity(pairs.len());
            for pair in pairs {
                self.emit.set_next_var_type(VarType::Temporary);
                cur.push(if mode == CachedSelect::BitsFlow {
                    // vselect(bit, high, base), or bit * delta + base with the pair's delta
                    // (`high = base + delta`); with a broadcast `high` and no delta, the FMA form
                    // computes high - base itself, shared per pair by CP-SAT's CSE groups.
                    let high = pair.high.expect(&missing);
                    match pair.delta {
                        Some(delta) if !self.config.spec.cached_pair_high_broadcast => {
                            self.emit.emit_select_choice_shared_delta(bit_at(0), high, delta, pair.base)
                        }
                        _ => self.emit.emit_select_choice(bit_at(0), high, pair.base),
                    }
                } else {
                    // bit * delta + base (R4-fma-select).
                    self.emit.emit_fma(bit_at(0), pair.delta.expect(&missing), pair.base)
                });
            }
            let last_level = if leave_top { tree_depth - 1 } else { tree_depth };
            for level in 1..last_level {
                self.emit.set_symmetry_hint(level as u8);
                let mut next = Vec::with_capacity(cur.len() / 2);
                for k in 0..cur.len() / 2 {
                    self.emit.set_next_var_type(VarType::Temporary);
                    next.push(self.select_2way(bit_at(level), cur[2 * k + 1], cur[2 * k]));
                }
                cur = next;
            }
            self.emit.clear_symmetry_hint();
            if leave_top {
                debug_assert_eq!(cur.len(), 2);
                return SelectTree::Top { bit: bit_at(tree_depth - 1), high: cur[1], low: cur[0] };
            }
            SelectTree::Node(cur[0])
        } else {
            let mut cur = table.coefficients.clone().expect(&missing);
            for level in 0..tree_depth {
                self.emit.set_symmetry_hint(level as u8);
                let mut next = Vec::with_capacity(cur.len() / 2);
                for k in 0..cur.len() / 2 {
                    self.emit.set_next_var_type(VarType::Temporary);
                    next.push(self.emit.emit_fma(bit_at(level), cur[2 * k + 1], cur[2 * k]));
                }
                cur = next;
            }
            self.emit.clear_symmetry_hint();
            SelectTree::Node(cur[0])
        }
    }

    // =========================================================================
    // Tree Access by Depth
    // =========================================================================

    pub(super) fn emit_depth0_access(&mut self, n_iters: usize, n_groups: usize) {
        // Depth 0: All at root - broadcast tree[0]
        let tc0 = self.ctx.tc[0].unwrap();
        let v_stage5_xor = self.ctx.v_stage5_xor.unwrap();

        for it in 0..n_iters {
            let base_g = it * UNROLL;
            for i in 0..UNROLL {
                if !self.emits_group(base_g + i, n_groups) {
                    continue;
                }
                self.emit.set_iter_group(it, base_g + i);
                self.emit.set_next_var_type(VarType::Temporary);
                if self.emit.current_round == Some(0) && base_g + i < self.config.spec.raw_root_groups {
                    self.ctx.v_nv[it][i] = Some(self.emit.emit_vbroadcast(tc0));
                    continue;
                }
                let v_nv = self.emit.emit_vbroadcast_force(tc0);
                self.emit.set_next_var_type(VarType::RoundState);
                self.ctx.v_nv[it][i] = Some(self.emit.emit_valu(Opcode::Xor, v_nv, v_stage5_xor));
            }
        }
        self.emit.clear_iter_group();
    }

    pub(super) fn emit_depth1_access(&mut self, n_iters: usize, n_groups: usize) {
        // Depth 1: 2-way selection (indices 1, 2) via select_2way_with_delta.
        let v_is_1 = self.v_index_compare(1, 1);
        let v_td_1 = self.ctx.v_td_1.unwrap();
        let v_tc2 = self.ctx.v_tc2.unwrap();
        let v_stage5_xor = self.ctx.v_stage5_xor.unwrap();

        for it in 0..n_iters {
            let base_g = it * UNROLL;
            for i in 0..UNROLL {
                if !self.emits_group(base_g + i, n_groups) {
                    continue;
                }
                self.emit.set_iter_group(it, base_g + i);
                let idx = self.ctx.all_idx[base_g + i].unwrap();
                self.emit.set_next_var_type(VarType::Condition);
                let cond = self.emit.emit_valu(Opcode::Eq, idx, v_is_1);
                self.emit.set_next_var_type(VarType::Temporary);
                let v_nv = self.select_2way_with_delta(cond, v_td_1, v_tc2);
                self.emit.set_next_var_type(VarType::RoundState);
                self.ctx.v_nv[it][i] = Some(self.emit.emit_valu(Opcode::Xor, v_nv, v_stage5_xor));
            }
        }
        self.emit.clear_iter_group();
    }

    pub(super) fn emit_depth2_access(&mut self, n_iters: usize, n_groups: usize) {
        // Depth 2: 4-way selection (indices 3,4,5,6). First pair (tc3,tc4) as (base, delta); rest as full values.
        let v_tc3 = self.ctx.v_tc3.unwrap();
        let v_td_4 = self.ctx.v_td_4.unwrap();
        let v_tc5 = self.ctx.v_tc5.unwrap();
        let v_tc6 = self.ctx.v_tc6.unwrap();
        let v_stage5_xor = self.ctx.v_stage5_xor.unwrap();
        const BASE_IDX: usize = 3;
        let compare: [crate::types::VReg; 3] =
            std::array::from_fn(|k| self.v_index_compare(2, BASE_IDX + 1 + k));

        for it in 0..n_iters {
            let base_g = it * UNROLL;
            for i in 0..UNROLL {
                if !self.emits_group(base_g + i, n_groups) {
                    continue;
                }
                self.emit.set_iter_group(it, base_g + i);
                let idx = self.ctx.all_idx[base_g + i].unwrap();
                self.emit.set_next_var_type(VarType::Temporary);
                let v_nv =
                    self.select_4way_linear_first_delta(idx, compare, v_tc3, v_td_4, v_tc5, v_tc6);
                self.emit.set_next_var_type(VarType::RoundState);
                self.ctx.v_nv[it][i] = Some(self.emit.emit_valu(Opcode::Xor, v_nv, v_stage5_xor));
            }
        }
        self.emit.clear_iter_group();
    }

    pub(super) fn emit_depth3_access(&mut self, n_iters: usize, n_groups: usize) {
        // Ensure depth 3 broadcasts are initialized
        self.ensure_depth3_broadcasts();

        let v_stage5_xor = self.ctx.v_stage5_xor.unwrap();

        if self.config.use_tree_reduce_at_depth(3) {
            // Tree-reduce: direct FMA at level 0 (with precomputed deltas) +
            // SelectChoice at levels 1-2.
            //
            // Level 0 uses direct FMA because FMA with precomputed delta is strictly
            // better than vselect: multiply_add(bit, delta, base) = 1 VALU op, whereas
            // vselect needs add(base, delta) + vselect = 1 VALU + 1 Flow = more ops + latency.
            //
            // Levels 1-2 use SelectChoice(bit, high, low) — solver picks vselect (1 Flow)
            // or FMA (sub+fma, 2 VALU). Here vselect IS beneficial: it saves 2 VALU ops
            // at the cost of 1 Flow op, helping when VALU is saturated.
            let v_const_7 = self.ctx.v_const[7].unwrap();
            let v_1 = self.ctx.v_1.unwrap();
            let v_td_r3_01 = self.ctx.v_td_r3_01.unwrap();
            let v_td_r3_23 = self.ctx.v_td_r3_23.unwrap();
            let v_td_r3_45 = self.ctx.v_td_r3_45.unwrap();
            let v_td_r3_67 = self.ctx.v_td_r3_67.unwrap();
            let v_tc_r3_0 = self.ctx.v_tc_r3[0].unwrap();
            let v_tc_r3_2 = self.ctx.v_tc_r3[2].unwrap();
            let v_tc_r3_4 = self.ctx.v_tc_r3[4].unwrap();
            let v_tc_r3_6 = self.ctx.v_tc_r3[6].unwrap();

            for it in 0..n_iters {
                let base_g = it * UNROLL;
                for i in 0..UNROLL {
                    if !self.emits_group(base_g + i, n_groups) {
                        continue;
                    }
                    self.emit.set_iter_group(it, base_g + i);

                    // Bit extraction
                    self.emit.set_next_var_type(VarType::Temporary);
                    let idx_adj = self.emit_level_position(base_g + i, v_const_7);
                    let bit0 = self.emit.emit_valu(Opcode::And, idx_adj, v_1);
                    let idx_adj_shr = self.emit.emit_valu(Opcode::Shr, idx_adj, v_1);
                    let bit1 = self.emit.emit_valu(Opcode::And, idx_adj_shr, v_1);
                    // The top select tests the final shift for nonzero. Make that
                    // predicate explicitly Boolean for its optional multiply-add form.
                    let bit2 = self.emit.emit_valu(Opcode::Lt, v_1, idx_adj_shr);

                    // Level 0: 4 direct FMA with precomputed deltas (8→4)
                    // multiply_add(bit0, delta, base) = bit0 * delta + base
                    self.emit.set_symmetry_hint(0);
                    self.emit.set_next_var_type(VarType::Temporary);
                    let p01 = self.emit.emit_fma(bit0, v_td_r3_01, v_tc_r3_0);
                    self.emit.set_next_var_type(VarType::Temporary);
                    let p23 = self.emit.emit_fma(bit0, v_td_r3_23, v_tc_r3_2);
                    self.emit.set_next_var_type(VarType::Temporary);
                    let p45 = self.emit.emit_fma(bit0, v_td_r3_45, v_tc_r3_4);
                    self.emit.set_next_var_type(VarType::Temporary);
                    let p67 = self.emit.emit_fma(bit0, v_td_r3_67, v_tc_r3_6);

                    // Level 1: 2 SelectChoice (4→2)
                    // vselect saves 2 VALU ops vs FMA (sub+fma) at cost of 1 Flow op
                    self.emit.set_symmetry_hint(1);
                    self.emit.set_next_var_type(VarType::Temporary);
                    let q03 = self.select_2way(bit1, p23, p01);
                    self.emit.set_next_var_type(VarType::Temporary);
                    let q47 = self.select_2way(bit1, p67, p45);

                    // Level 2: 1 SelectChoice (2→1)
                    self.emit.set_symmetry_hint(2);
                    self.emit.set_next_var_type(VarType::Temporary);
                    let result = self.select_2way(bit2, q47, q03);
                    self.emit.clear_symmetry_hint();

                    self.ctx.v_nv[it][i] =
                        Some(self.emit.emit_valu(Opcode::Xor, result, v_stage5_xor));
                }
            }
        } else {
            // Original FMA approach (16 VALU ops). Not reachable from emit_round, which only
            // calls this function when tree-reduce is enabled at depth 3.
            assert!(
                !self.mirrored_index(),
                "depth-3 selection without tree-reduce supports only the zero-based index form"
            );
            for it in 0..n_iters {
                let base_g = it * UNROLL;
                for i in 0..UNROLL {
                    if !self.emits_group(base_g + i, n_groups) {
                        continue;
                    }
                    let idx = self.ctx.all_idx[base_g + i].unwrap();

                    // First iteration: Mul
                    let cond0 =
                        self.emit
                            .emit_valu(Opcode::Eq, idx, self.ctx.v_const_r3[0].unwrap());
                    let mut v_nv =
                        self.emit
                            .emit_valu(Opcode::Mul, cond0, self.ctx.v_tc_r3[0].unwrap());

                    // Remaining iterations: FMA
                    for ti in 1..8 {
                        let cond =
                            self.emit
                                .emit_valu(Opcode::Eq, idx, self.ctx.v_const_r3[ti].unwrap());
                        v_nv = self
                            .emit
                            .emit_fma(cond, self.ctx.v_tc_r3[ti].unwrap(), v_nv);
                    }

                    self.ctx.v_nv[it][i] =
                        Some(self.emit.emit_valu(Opcode::Xor, v_nv, v_stage5_xor));
                }
            }
        }
    }

    pub(super) fn emit_depth4_access(&mut self, n_iters: usize, n_groups: usize) {
        // Ensure depth 4 broadcasts are initialized
        self.ensure_depth4_broadcasts();

        let v_stage5_xor = self.ctx.v_stage5_xor.unwrap();

        // 4-level tree for 16-way selection (tree indices 15-30).
        // Uses precomputed broadcasts: v_tc_r4_even[0..8] (even bases) and v_td_r4[0..8] (deltas).
        //
        // Level 0: 8 direct FMA with precomputed deltas (16→8)
        //   FMA is strictly better than vselect here: multiply_add(bit, delta, base) = 1 VALU op,
        //   vs vselect needing add(base, delta) + vselect = 1 VALU + 1 Flow + extra VReg.
        // Levels 1-3: SelectChoice(bit, high, low) → solver picks vselect (1 Flow) or FMA (sub+fma, 2 VALU)
        //   Here vselect IS beneficial: saves 2 VALU ops at cost of 1 Flow op.

        // Broadcast of constant 15 for idx adjustment
        let c15 = self.ctx.c[15].unwrap();
        let v_c15 = self.emit.emit_vbroadcast(c15);
        let v_1 = self.ctx.v_1.unwrap();

        // Cache broadcast references
        let v_td_r4: [crate::types::VReg; 8] = std::array::from_fn(|i| {
            self.ctx.v_td_r4[i].unwrap()
        });
        let v_tc_r4_even: [crate::types::VReg; 8] = std::array::from_fn(|i| {
            self.ctx.v_tc_r4_even[i].unwrap()
        });

        for it in 0..n_iters {
            let base_g = it * UNROLL;
            for i in 0..UNROLL {
                if !self.emits_group(base_g + i, n_groups) {
                    continue;
                }
                self.emit.set_iter_group(it, base_g + i);

                // Bit extraction: idx_adj = idx - 15, then extract bits 0-3
                self.emit.set_next_var_type(VarType::Temporary);
                let idx_adj = self.emit_level_position(base_g + i, v_c15);
                let bit0 = self.emit.emit_valu(Opcode::And, idx_adj, v_1);
                let idx_adj_shr1 = self.emit.emit_valu(Opcode::Shr, idx_adj, v_1);
                let bit1 = self.emit.emit_valu(Opcode::And, idx_adj_shr1, v_1);
                let idx_adj_shr2 = self.emit.emit_valu(Opcode::Shr, idx_adj_shr1, v_1);
                let bit2 = self.emit.emit_valu(Opcode::And, idx_adj_shr2, v_1);
                let bit3 = self.emit.emit_valu(Opcode::Lt, v_1, idx_adj_shr2);

                // Level 0: 8 direct FMA with precomputed deltas (16→8)
                // multiply_add(bit0, delta, base) = bit0 * delta + base
                self.emit.set_symmetry_hint(0);
                self.emit.set_next_var_type(VarType::Temporary);
                let p0 = self.emit.emit_fma(bit0, v_td_r4[0], v_tc_r4_even[0]);
                self.emit.set_next_var_type(VarType::Temporary);
                let p1 = self.emit.emit_fma(bit0, v_td_r4[1], v_tc_r4_even[1]);
                self.emit.set_next_var_type(VarType::Temporary);
                let p2 = self.emit.emit_fma(bit0, v_td_r4[2], v_tc_r4_even[2]);
                self.emit.set_next_var_type(VarType::Temporary);
                let p3 = self.emit.emit_fma(bit0, v_td_r4[3], v_tc_r4_even[3]);
                self.emit.set_next_var_type(VarType::Temporary);
                let p4 = self.emit.emit_fma(bit0, v_td_r4[4], v_tc_r4_even[4]);
                self.emit.set_next_var_type(VarType::Temporary);
                let p5 = self.emit.emit_fma(bit0, v_td_r4[5], v_tc_r4_even[5]);
                self.emit.set_next_var_type(VarType::Temporary);
                let p6 = self.emit.emit_fma(bit0, v_td_r4[6], v_tc_r4_even[6]);
                self.emit.set_next_var_type(VarType::Temporary);
                let p7 = self.emit.emit_fma(bit0, v_td_r4[7], v_tc_r4_even[7]);

                // Level 1: 4 SelectChoice (8→4)
                // vselect path: vselect(bit1, p_high, p_low) (1 Flow)
                // FMA path: sub + fma (2 VALU) — sub managed by SelectChoice internally
                self.emit.set_symmetry_hint(1);
                self.emit.set_next_var_type(VarType::Temporary);
                let q0 = self.select_2way(bit1, p1, p0);
                self.emit.set_next_var_type(VarType::Temporary);
                let q1 = self.select_2way(bit1, p3, p2);
                self.emit.set_next_var_type(VarType::Temporary);
                let q2 = self.select_2way(bit1, p5, p4);
                self.emit.set_next_var_type(VarType::Temporary);
                let q3 = self.select_2way(bit1, p7, p6);

                // Level 2: 2 SelectChoice (4→2)
                self.emit.set_symmetry_hint(2);
                self.emit.set_next_var_type(VarType::Temporary);
                let r0 = self.select_2way(bit2, q1, q0);
                self.emit.set_next_var_type(VarType::Temporary);
                let r1 = self.select_2way(bit2, q3, q2);

                // Level 3: 1 SelectChoice (2→1)
                self.emit.set_symmetry_hint(3);
                self.emit.set_next_var_type(VarType::Temporary);
                let result = self.select_2way(bit3, r1, r0);
                self.emit.clear_symmetry_hint();

                self.emit.set_next_var_type(VarType::RoundState);
                self.ctx.v_nv[it][i] =
                    Some(self.emit.emit_valu(Opcode::Xor, result, v_stage5_xor));
            }
        }
        self.emit.clear_iter_group();
    }

    /// Address each record relative to the first parent in this table.
    /// Mirroring reverses the lane stride because n = last_index - idx.
    fn packet_address_terms(&mut self, table: PacketTable) -> (crate::types::VReg, crate::types::VReg) {
        let mirrored = self.mirrored_index();
        if table.signed_product.is_some() {
            if let Some((_, tree_offset)) = table.signed_split() {
                debug_assert!(mirrored);
                // Rank one selects the Tree tile relative to the Index tile.
                // Take the displacement from the actual header pointers.
                let offset = self.emit.emit_const_choice(tree_offset as i64);
                let tree = self.emit.emit_alu(Opcode::Add, self.ctx.forest_p.unwrap(), offset);
                let indices = self.ctx.idx_p.unwrap();
                let displacement = self.emit.emit_alu(Opcode::Sub, tree, indices);
                let stride = self.emit.emit_vbroadcast(displacement);
                let origin = self.emit.emit_const_choice(table.offset as i64);
                let base = self.emit.emit_alu(Opcode::Add, indices, origin);
                return (stride, self.emit.emit_vbroadcast(base));
            }
        }
        let (width, origin) = if table.terminal_two_hop && table.depth == 3 {
            (TerminalTwoHop::PITCH as i64, TerminalTwoHop::CENTER as i64)
        } else {
            (table.signed_stride(), table.carry_origin())
        };
        let (width, rank_bits) = table.signed_product.map_or((width, table.depth), |placement| {
            (placement.pitch as i64, table.depth - 2)
        });
        let stride = self.v_constant(if mirrored { -width } else { width });
        let shift = width * ((1i64 << rank_bits) - 1);
        let bias = origin + if mirrored { shift } else { -shift };
        let offset = self.emit.emit_const_choice(bias.abs());
        // The table's own memory: tree words for a tree-resident table (setup writes it at
        // forest_p + offset, `packet_storage_base`), the index side otherwise.
        let storage = self.packet_storage_base(table.region);
        let base = self.emit.emit_alu(if bias >= 0 { Opcode::Add } else { Opcode::Sub }, storage, offset);
        (stride, self.emit.emit_vbroadcast(base))
    }

    fn emit_signed_packet_hop(&mut self, group: usize, depth: usize, base: VReg, steps: [i64; 2], digit_flow: bool) -> VReg {
        let first = self.ctx.path_bits[group][depth - 2];
        let step = self.select_constants(first, steps[1], steps[0]);
        let signed = if digit_flow {
            let low = self.ctx.path_bits[group][depth - 1];
            self.select_constants(low, -1, -2)
        } else {
            let not_one = self.v_constant(!1i64);
            let lazy = self.ctx.all_val[group].unwrap();
            self.emit.emit_valu(Opcode::Or, lazy, not_one)
        };
        self.emit.emit_fma(step, signed, base)
    }

    /// Biases for mirrored D3 bit pairs before the final low-bit FMA.
    fn stored_packet_d3_terms(&mut self) -> (VReg, [VReg; 4]) {
        let forest = self.ctx.forest_p.unwrap();
        let indices = self.ctx.idx_p.unwrap();
        let biases = std::array::from_fn(|prefix| {
            let ordinal = 7 - 2 * prefix;
            let (storage, first, row) = if ordinal < TerminalTwoHop::PREFIX_TREE_TILES {
                (forest, TerminalTwoHop::PREFIX_TREE_START, ordinal)
            } else {
                (indices, 0, ordinal - TerminalTwoHop::PREFIX_TREE_TILES)
            };
            let offset = first + TerminalTwoHop::PREFIX_CENTER + row * TerminalTwoHop::PREFIX_PITCH;
            let offset = self.emit.emit_const_choice(offset as i64);
            let pointer = self.emit.emit_alu(Opcode::Add, storage, offset);
            self.emit.emit_vbroadcast(pointer)
        });
        (self.v_constant(-(TerminalTwoHop::PREFIX_PITCH as i64)), biases)
    }

    /// Rebase A from an odd-stride packet into the next address space.
    ///
    /// A = I + O + old_stride*p, and p' = 2^k*p + 2^k - 1 - q for the
    /// suffix q of left-child bits. Choose M with M*old_stride = 2^k*stride
    /// modulo 2^32. Then the new address is M*A + (B + O' - M*(I+O))
    /// + stride*(2^k - 1 - q), where B is the dynamic target memory base.
    fn packet_address_reuse_terms(
        &mut self,
        old: PacketTable,
        depth: usize,
        target_base: VReg,
        offset: u32,
        stride: i64,
        full_bias: bool,
    ) -> PacketAddressTerms {
        let k = depth - old.depth;
        let span = 1u32 << k;
        let (numerator, divisor) = old.carry_scale_terms(stride, k).expect("validated packet carry scale");
        let multiplier = numerator.wrapping_mul(inverse_odd_word(divisor));
        let stride_word = stride as u32;
        let bias = offset
            .wrapping_add(stride_word.wrapping_mul(span - 1))
            .wrapping_sub(multiplier.wrapping_mul(old.carry_origin() as u32));
        let index_base = self.packet_storage_base(old.region);
        let factor = multiplier.wrapping_sub(u32::from(index_base == target_base));
        let product = match factor {
            0 => None,
            1 => Some(index_base),
            _ => {
                let factor = self.emit.emit_const_choice(factor as i64);
                Some(self.emit.emit_alu(Opcode::Mul, index_base, factor))
            }
        };
        let mut adjusted_bias = |offset| {
            let constant = self.emit.emit_const_choice(offset as i64);
            let input = if index_base == target_base {
                constant
            } else {
                self.emit.emit_alu(Opcode::Add, target_base, constant)
            };
            let scalar = product.map_or(input, |product| self.emit.emit_alu(Opcode::Sub, input, product));
            self.emit.emit_vbroadcast(scalar)
        };
        if let Some(layout) = old.shared.filter(|l| k == 4 && l.joint_digit_stride.is_some()) {
            let step = layout.joint_digit_stride.unwrap();
            let displacement = layout.starts[3] as i64 - layout.legacy_start as i64;
            // Decode the exact quantity saved by the first lookup. Its scale is
            // one when the displacement has already been folded into the digit.
            let (saved_scale, saved_offset) = if let Some(offset) = layout.signed_digit_offset() {
                (1, offset)
            } else if displacement == 0 {
                (1, 0)
            } else {
                (step, displacement)
            };
            let coefficient =
                0u32.wrapping_sub(4u32.wrapping_mul(stride_word).wrapping_mul(inverse_odd_word(saved_scale as u32)));
            let base = bias.wrapping_sub(coefficient.wrapping_mul(saved_offset as u32));
            let low_biases = vec![adjusted_bias(base), adjusted_bias(base.wrapping_sub(2u32.wrapping_mul(stride_word)))];
            let paired = if full_bias {
                vec![low_biases[0], adjusted_bias(base.wrapping_sub(stride_word)), low_biases[1],
                     adjusted_bias(base.wrapping_sub(3u32.wrapping_mul(stride_word)))]
            } else { Vec::new() };
            return PacketAddressTerms {
                scale: PacketCarryScale::Fma(self.v_constant(multiplier as i64)), biases: low_biases,
                tail: vec![self.v_constant(coefficient as i64), self.v_constant(-stride)],
                full: paired, uses_saved_digit: true,
            };
        }
        // A three-bit entry into ordinary tree memory can trade two more flow
        // slots for a vector FMA. Its final left bit is an ordinary subtract.
        let wide = self.config.spec.packet_address_flow_bias
            && index_base != target_base && k == 3 && stride == 1;
        let biases = if wide {
            (0..4)
                .map(|prefix| adjusted_bias(bias.wrapping_sub(stride_word.wrapping_mul(prefix << 1))))
                .collect()
        } else {
            let left = adjusted_bias(bias.wrapping_sub(stride_word.wrapping_mul(span / 2)));
            let right = adjusted_bias(bias);
            vec![right, left]
        };
        let full = if full_bias {
            // Reuse the two baseline arm constants. Additional constants
            // fold the second bit into the rebase. The subsequent bits still
            // use the tail terms on a carry across a bilinear packet.
            let second_weight = stride_word.wrapping_mul(span / 4);
            vec![biases[0], adjusted_bias(bias.wrapping_sub(second_weight)),
                 biases[1], adjusted_bias(bias.wrapping_sub(3u32.wrapping_mul(second_weight)))]
        } else {
            Vec::new()
        };
        let scale = match (old.unit_carry, multiplier) {
            (true, 1) => PacketCarryScale::Add,
            (true, u32::MAX) => PacketCarryScale::Sub,
            _ => PacketCarryScale::Fma(self.v_constant(multiplier as i64)),
        };
        let tail = if wide {
            Vec::new()
        } else {
            (0..k - 1).rev().map(|bit| self.v_constant(-(stride << bit))).collect()
        };
        PacketAddressTerms { scale, biases, tail, full, uses_saved_digit: false }
    }

    fn emit_scaled_packet_address(
        emit: &mut super::emit_ssa::SsaEmitContext,
        address: VReg,
        scale: PacketCarryScale,
        bias: VReg,
    ) -> VReg {
        match scale {
            PacketCarryScale::Fma(weight) => emit.emit_fma(address, weight, bias),
            PacketCarryScale::Add => emit.emit_valu(Opcode::Add, bias, address),
            PacketCarryScale::Sub => emit.emit_valu(Opcode::Sub, bias, address),
        }
    }

    /// Produce b-2 for a Boolean lane b. When b was extracted with AND 1
    /// the OR can directly consume its source, allowing the old AND to die.
    fn signed_packet_bit(&mut self, bit: VReg) -> VReg {
        let source = self.emit.vreg_def.get(&bit).and_then(|&index| self.emit.ops.get(index));
        let input = source.and_then(|op| match (op.engine, op.opcode, op.srcs.as_slice()) {
            (Engine::Valu, Opcode::And, [Operand::VReg(a), Operand::VReg(b)]) if op.dest == Some(bit) => {
                if self.ctx.v_1 == Some(*a) {
                    Some(*b)
                } else if self.ctx.v_1 == Some(*b) {
                    Some(*a)
                } else {
                    None
                }
            }
            _ => None,
        }).unwrap_or(bit);
        let mask = self.v_constant(!1i64);
        self.emit.emit_valu(Opcode::Or, input, mask)
    }

    fn emit_reused_packet_address(
        &mut self,
        group: usize,
        prior: usize,
        depth: usize,
        terms: &PacketAddressTerms,
        full_bias: bool,
    ) -> VReg {
        let (_, old_address) = [
            self.ctx.packet_address[group],
            self.ctx.packet_ancestor_address[group],
        ].into_iter().flatten().find(|&(visited, _)| visited == prior).unwrap_or_else(|| {
            panic!("packet address reuse for group {group} at round {:?} needs a prior packet address (prior round {prior}, depth {depth})", self.emit.current_round)
        });
        let PacketAddressTerms { scale, biases: narrow, tail, full, uses_saved_digit } = terms;
        if *uses_saved_digit {
            let (digit_round, digit) = self.ctx.packet_digit[group]
                .expect("a joint carry requires its typed descendant-window lookup");
            assert_eq!(digit_round, prior + 2);
            assert_eq!(self.emit.current_round, Some(digit_round + 2));
            let path = &self.ctx.path_bits[group];
            let (first, second) = (path[depth + 2], path[depth + 3]);
            let bias = if full_bias {
                // Resolve both early-bit choices during the following hash; the later
                // branch bit then lies on only the final select's input path.
                let even = self.emit.emit_vselect(first, full[2], full[0]);
                let odd = self.emit.emit_vselect(first, full[3], full[1]);
                self.emit.emit_vselect(second, odd, even)
            } else {
                self.emit.emit_vselect(first, narrow[1], narrow[0])
            };
            let base = Self::emit_scaled_packet_address(&mut self.emit, old_address, *scale, bias);
            let address = self.emit.emit_fma(digit, tail[0], base);
            return if full_bias { address } else { self.emit.emit_fma(second, tail[1], address) };
        }
        let biases = if full_bias { full } else { narrow };
        let path = &self.ctx.path_bits[group];
        let bias = match biases.as_slice() {
            [right, left] => self.emit.emit_vselect(path[depth], *left, *right),
            [rr, rl, lr, ll] => {
                let right = self.emit.emit_vselect(path[depth + 1], *rl, *rr);
                let left = self.emit.emit_vselect(path[depth + 1], *ll, *lr);
                self.emit.emit_vselect(path[depth], left, right)
            }
            _ => unreachable!("packet address bias cardinality"),
        };
        let mut address = Self::emit_scaled_packet_address(&mut self.emit, old_address, *scale, bias);
        if !full_bias && biases.len() == 4 {
            address = self.emit.emit_valu(Opcode::Sub, address, path[depth + 2]);
        } else {
            let folded = usize::from(full_bias);
            for (&bit, &weight) in path[depth + 1 + folded..].iter().zip(&tail[folded..]) {
                address = self.emit.emit_fma(bit, weight, address);
            }
        }
        address
    }

    /// Keep the original address as the live one while the earlier transforms
    /// prove memory leases against it. The equal alternative takes its place
    /// afterwards, preserving every user, footprint, and address lane.
    fn defer_packet_address(&mut self, original: VReg, alternative: VReg) -> VReg {
        let op = self.emit.ops.last_mut().unwrap();
        assert_eq!(op.dest, Some(original));
        assert!(op.keep_live.is_none());
        op.keep_live = Some(vec![alternative]);
        op.packet_address_alternative = true;
        original
    }

    fn shallow_scratch_word(&self, table: PacketTable, row: usize, field: usize) -> VReg {
        self.ctx.shallow_packet_words[table.row_position(row) * table.stride() + table.field(field)]
    }

    /// Keep the existing three-word packet contract, but share the staged scalar
    /// words across groups. A complemented path bit chooses the left half.
    fn shallow_scratch_leaves(&mut self, table: PacketTable) -> [[(VReg, VReg); 4]; 3] {
        std::array::from_fn(|field| std::array::from_fn(|pair| {
            let left = self.shallow_scratch_word(table, 2 * pair, field);
            let right = self.shallow_scratch_word(table, 2 * pair + 1, field);
            let left_or_delta = if field * 4 + pair < self.config.spec.shallow_scratch_fma_leaves {
                self.emit.emit_alu(Opcode::Sub, left, right)
            } else {
                left
            };
            let left_or_delta = self.emit.emit_vbroadcast(left_or_delta);
            let right = self.emit.emit_vbroadcast(right);
            (left_or_delta, right)
        }))
    }

    fn prepare_shallow_scratch(&mut self, table: PacketTable) -> ShallowScratchReadout {
        let bits = self.config.spec.shallow_scratch_polynomial_bits;
        if bits == 0 {
            return ShallowScratchReadout::LeafMux(self.shallow_scratch_leaves(table));
        }
        let oldest_leaf_first = self.config.spec.shallow_scratch_polynomial_early;
        let coefficients = std::array::from_fn(|field| {
            // A one means left, so a path's bit pattern is the reverse heap row.
            let mut coefficients: [VReg; 8] = std::array::from_fn(|mask: usize| {
                let path = if oldest_leaf_first { mask.reverse_bits() >> (usize::BITS - 3) } else { mask };
                self.shallow_scratch_word(table, 7 - path, field)
            });
            // Finite differences in Z/(2^32). For two bits the high bit still
            // selects one of two independent coefficient tables.
            for bit in 0..bits {
                let flag = 1 << bit;
                for mask in 0..coefficients.len() {
                    if mask & flag != 0 {
                        coefficients[mask] = self.emit.emit_alu(
                            Opcode::Sub, coefficients[mask], coefficients[mask ^ flag],
                        );
                    }
                }
            }
            coefficients.map(|value| self.emit.emit_vbroadcast(value))
        });
        ShallowScratchReadout::Polynomial { coefficients, bits }
    }

    fn evaluate_shallow_polynomial(&mut self, path: &[VReg], coefficients: &[VReg], bits: usize) -> VReg {
        let Some((&bit, rest)) = path.split_first() else {
            return coefficients[0];
        };
        let (base, high) = coefficients.split_at(coefficients.len() / 2);
        let base = self.evaluate_shallow_polynomial(rest, base, bits);
        let high = self.evaluate_shallow_polynomial(rest, high, bits);
        if path.len() <= bits {
            self.emit.emit_fma(bit, high, base)
        } else {
            self.emit.emit_vselect(bit, high, base)
        }
    }

    fn emit_shallow_scratch_parent(&mut self, group: usize, readout: &ShallowScratchReadout) {
        let path: [VReg; 3] = self.ctx.path_bits[group][..3].try_into().unwrap();
        let [parent, left, right] = match readout {
            ShallowScratchReadout::LeafMux(leaves) => std::array::from_fn(|field| {
                let [ll, lr, rl, rr] = std::array::from_fn(|pair| {
                    let (left, right) = leaves[field][pair];
                    if field * 4 + pair < self.config.spec.shallow_scratch_fma_leaves {
                        self.emit.emit_fma(path[2], left, right)
                    } else {
                        self.emit.emit_vselect(path[2], left, right)
                    }
                });
                let first = self.emit.emit_vselect(path[1], ll, lr);
                let last = self.emit.emit_vselect(path[1], rl, rr);
                self.emit.emit_vselect(path[0], first, last)
            }),
            ShallowScratchReadout::Polynomial { coefficients, bits } => {
                let mut path = path;
                if self.config.spec.shallow_scratch_polynomial_early {
                    path.reverse();
                }
                coefficients.map(|field| self.evaluate_shallow_polynomial(&path, &field, *bits))
            }
        };
        let incoming = self.ctx.all_val[group].unwrap();
        self.ctx.all_val[group] = Some(self.emit.emit_valu(Opcode::Xor, parent, incoming));
        self.ctx.packet_children[group] = vec![left, right];
        self.ctx.packet_mixed[group] = true;
    }

    /// Select the continuation directly in each loaded record. The final scalar
    /// destinations form the usual pointer vector, without transposing its arms.
    fn emit_scalar_descendant_address(&mut self, first: VReg, second: VReg, fields: &[VReg]) -> VReg {
        assert_eq!(fields.len(), 4 * VLEN);
        let first = self.emit.decompose_vector(first);
        let second = self.emit.decompose_vector(second);
        let (pointer, words) = self.emit.fresh_vector_group();
        for (((first, second), dest), row) in first.into_iter().zip(second).zip(words).zip(fields.chunks_exact(4)) {
            let left = self.emit.emit_select(first, row[0], row[2]);
            let right = self.emit.emit_select(first, row[1], row[3]);
            self.emit.emit_select_into(second, left, right, dest);
        }
        pointer
    }

    /// If the matching source record was visited, take its physical heap anchor.
    /// All pointers are input-header relative, including on the extended ABI.
    fn raw_tree_anchor(&mut self, depth: usize, group: usize, lane: usize) -> Option<VReg> {
        let round = self.emit.current_round?;
        let (visited, _) = self.ctx.packet_address[group]?;
        if visited + 2 != round || depth < 2 { return None; }
        let source = self.config.spec.packet_records.iter().find(|r| {
            r.depth + 2 == depth && r.uses_group(group)
                && r.anchor.is_some_and(|a| a.raw_tree && a.target_depth == depth)
        })?;
        let anchor = source.anchor?;
        let bits = &self.ctx.path_bits[group];
        let (first, second) = (*bits.get(depth - 2)?, *bits.get(depth - 1)?);
        let address = if let Some(bank) = self.config.spec.packet_paired_anchor_bank(depth - 2, group) {
            self.emit_paired_anchor_transfer(group, bank, first, second)
        } else {
            let (first, second) = if anchor.coupled_child { (second, first) } else { (first, second) };
            self.emit_raw_packet_anchor(anchor, group, first, second)?
        };
        if lane == 0 { Some(address) } else {
            let displacement = self.v_constant(lane as i64);
            Some(self.emit.emit_valu(Opcode::Sub, address, displacement))
        }
    }

    fn emit_paired_anchor_transfer(&mut self, group: usize, bank: usize, first: VReg, second: VReg) -> VReg {
        let rows = std::mem::take(&mut self.ctx.packet_anchor_rows[group]);
        let views = std::mem::take(&mut self.ctx.packet_anchor_views[group]);
        let child_route = self.ctx.packet_child_bank_route[group].take();
        let (first, second) = if child_route.is_some() { (second, first) } else { (first, second) };
        let round = self.emit.current_round.unwrap();
        let demanded_views = self.config.spec.packet_demanded_views(self.config.spec.round_depth(round) - 2, group);
        self.emit_paired_packet_anchor_bank(bank, first, second, &rows, &views, child_route, demanded_views)
    }

    fn emit_raw_packet_anchor(
        &mut self, anchor: super::packet_setup::PacketAnchor, group: usize, first: VReg, second: VReg,
    ) -> Option<VReg> {
        let anchors = &self.ctx.packet_anchors[group];
        let direct = anchor.direct_words && anchors.len() == VLEN;
        let scalar_descendants = anchor.scalar_descendant_select && anchors.len() == 4 * VLEN;
        if !direct && !scalar_descendants && anchors.len() != anchor.width() { return None; }
        let anchors = std::mem::take(&mut self.ctx.packet_anchors[group]);
        Some(match anchors.as_slice() {
            fields if scalar_descendants => self.emit_scalar_descendant_address(first, second, fields),
            sources if direct => {
                let high = self.select_constants(second, 3, 2);
                let digit = self.select_2way(first, high, second);
                let digits = self.emit.decompose_vector(digit);
                let (pointer, result) = self.emit.fresh_vector_group();
                for ((&source, digit), dest) in sources.iter().zip(digits).zip(result) {
                    self.emit.emit_alu_into(Opcode::Sub, source, digit, dest);
                }
                pointer
            }
            [rightmost] => {
                let high = self.select_constants(second, 3, 2);
                let digit = self.select_2way(first, high, second);
                self.emit.emit_valu(Opcode::Sub, *rightmost, digit)
            }
            [left, right] => {
                let half = self.select_2way(first, *left, *right);
                self.emit.emit_valu(Opcode::Sub, half, second)
            }
            [ll, lr, rl, rr] => {
                let a = self.select_2way(first, *ll, *rl);
                let b = self.select_2way(first, *lr, *rr);
                self.select_2way(second, a, b)
            }
            _ => unreachable!("validated anchor width"),
        })
    }

    /// Transpose only the demanded words, even if the full vector load
    /// also touches the next record or the next table.
    fn emit_packet_parent(
        &mut self,
        g: usize,
        table: PacketTable,
        levels: usize,
        addr: VReg,
        footprint: MemLocation,
    ) {
        let addresses = self.emit.decompose_vector(addr);
        let incoming = self.emit.decompose_vector(self.ctx.all_val[g].unwrap());
        let (mixed, values) = self.emit.fresh_vector_group();
        let strided = self.emit.current_round.is_some_and(|round| {
            self.config.spec.packet_strided_parity(round + 1, g).is_some()
        });
        let bank_anchors = self.config.spec.packet_anchor_bank(table.depth, g).is_some();
        let paired_anchors = self.config.spec.packet_paired_anchor_bank(table.depth, g).is_some();
        let coupled_child = paired_anchors && self.config.spec.packet_coupled_child(table.depth);
        let ordinary_bank = table.anchor.filter(|_| !bank_anchors).and_then(|anchor| {
            let count = self.config.spec.packet_records.iter()
                .find(|r| r.depth == table.depth)?.anchor_bank_count?;
            Some((anchor.field, g % count))
        });
        let stored_prefix = table.two_hop_stored_prefix && table.depth == 7;
        let copy_prefix = stored_prefix && self.config.spec.packet_records.iter()
            .find(|record| record.depth == 7).unwrap().two_hop_prefix_copy_groups.contains(&g);
        let copied_prefix = copy_prefix.then(|| self.emit.fresh_vector_group());
        let single_bank = if stored_prefix && !copy_prefix {
            let bank = (TerminalTwoHop::PREFIX_INPUT_WORDS - self.config.spec.batch_size) / VLEN;
            Some((TerminalTwoHop::PREFIX_PORT, bank))
        } else {
            ordinary_bank
        };
        let bank_words = single_bank.map(|(_, bank)| self.single_anchor_bank(bank));
        let mut packets = Vec::new();
        let descendants: Vec<_> = if strided || coupled_child {
            Vec::new()
        } else {
            (2..1usize << levels).map(|_| self.emit.fresh_vector_group()).collect()
        };
        // An overlapping child readout can overwrite the loaded anchor
        // before the grandchild hash. Save that word immediately there.
        let direct_field = table.anchor.filter(|a| a.direct_words && (!a.raw_tree || !strided))
            .map(|a| table.read_prefix() + a.field);
        let scalar_descendants = table.anchor.filter(|a| a.scalar_descendant_select)
            .map(|a| table.read_prefix() + a.field);
        let mut direct_words = [self.zero_vreg.unwrap(); VLEN];
        let mut descendant_words = Vec::new();
        let mut bank_rows = Vec::new();
        let mut paired_views = Vec::new();
        let pointers: Vec<_> = table.anchor.filter(|_| direct_field.is_none() && scalar_descendants.is_none()
            && !bank_anchors && single_bank.is_none())
            .into_iter().flat_map(|a| a.field..a.field + a.width())
            .map(|field| (field, self.emit.fresh_vector_group())).collect();
        let zero = self.zero_vreg.unwrap();
        let reversed = strided && table.read_prefix() + table.field(1) == 6;
        for ordinal in 0..VLEN {
            let lane = if reversed { VLEN - 1 - ordinal } else { ordinal };
            let address = addresses[lane];
            self.emit.set_next_mem_loc(footprint);
            let packet = self.emit.emit_vload(address);
            let words = self.emit.decompose_vector(packet);
            // The parent transpose also performs the node XOR.
            self.emit.emit_alu_into(Opcode::Xor, words[table.read_prefix() + table.field(0)], incoming[lane], values[lane]);
            for (role, (_, lanes)) in descendants.iter().enumerate() {
                self.emit.emit_alu_into(Opcode::Add, words[table.read_prefix() + table.field(role + 1)], zero, lanes[lane]);
            }
            if let Some(field) = direct_field {
                let parity = self.emit.current_round.and_then(|round| self.config.spec.packet_strided_parity(round + 1, g));
                let overlaps = parity.is_some_and(|p| p == 2 || p == lane % 2);
                let overwritten = ordinal + 2 < VLEN && super::packet_select::overlaps_next_packet(reversed, field);
                direct_words[lane] = if overlaps && overwritten {
                    self.emit.emit_alu(Opcode::Add, words[field], zero)
                } else {
                    words[field]
                };
            }
            if let Some(field) = scalar_descendants {
                descendant_words.extend_from_slice(&words[field..field + 4]);
            }
            for (field, (_, lanes)) in &pointers {
                self.emit.emit_alu_into(Opcode::Add, words[table.read_prefix() + *field], zero, lanes[lane]);
            }
            if let Some((_, lanes)) = &copied_prefix {
                self.emit.emit_alu_into(Opcode::Add, words[TerminalTwoHop::PREFIX_PORT], zero, lanes[lane]);
            }
            if let (Some((field, bank)), Some(addresses)) = (single_bank, bank_words.as_ref()) {
                // Right after the load, before the next overlapping one (packet_select).
                self.emit.set_next_mem_loc(MemLocation::word(MemRegion::Values, (VLEN * bank + lane) as i64));
                self.emit.emit_store(addresses[lane], words[table.read_prefix() + field]);
            }
            if strided {
                packets.push((packet, words));
            }
            if bank_anchors {
                bank_rows.push(packet);
                if paired_anchors && lane % 2 == 0 && !self.config.spec.packet_demanded_views(table.depth, g) {
                    // Keep two physical VLOADs explicit until the allocator can
                    // represent both VSTORE source windows of one packet.
                    let shifts: &[i64] = if coupled_child { &[2, 4] } else { &[2] };
                    for &shift in shifts {
                        let alternate = self.emit.emit_add_imm(address, shift);
                        let (lo, end) = footprint.word_range();
                        self.emit.set_next_mem_loc(MemLocation {
                            region: footprint.region,
                            offset: MemOffset::Range { lo: lo + shift, hi: end + shift + 1 - VLEN as i64 },
                            width: VLEN as u32,
                        });
                        paired_views.push(self.emit.emit_vload(alternate));
                    }
                }
            }
        }
        if bank_anchors {
            self.ctx.packet_anchor_rows[g] = bank_rows;
            self.ctx.packet_anchor_views[g] = paired_views;
        }
        if strided {
            if reversed {
                packets.reverse();
            }
            self.ctx.packet_select_inputs[g] = packets;
        }
        self.ctx.packet_anchors[g] = if scalar_descendants.is_some() {
            descendant_words
        } else if direct_field.is_some() {
            direct_words.to_vec()
        } else {
            pointers.into_iter().map(|(_, (vector, _))| vector).collect()
        };
        if let (Some((_, bank)), Some(addresses)) = (single_bank, bank_words) {
            // Read the bank back at once, so a later group may reuse it (exact memory edges
            // order the next group's stores after this load).
            self.emit.set_next_mem_loc(MemLocation::block(MemRegion::Values, (VLEN * bank) as i64, VLEN as u32));
            let reloaded = self.emit.emit_vload(addresses[0]);
            if stored_prefix {
                self.ctx.two_hop_rank[g] = Some(reloaded);
            } else {
                self.ctx.packet_anchors[g] = vec![reloaded];
            }
        }
        if let Some((vector, _)) = copied_prefix {
            self.ctx.two_hop_rank[g] = Some(vector);
        }
        self.ctx.packet_children[g] = descendants.into_iter().map(|(vector, _)| vector).collect();
        self.ctx.packet_mixed[g] = true;
        self.ctx.all_val[g] = Some(mixed);
    }

    /// The eight word addresses of single-anchor bank `bank` (value block `bank`), shared by
    /// every group that uses it.
    fn single_anchor_bank(&mut self, bank: usize) -> Vec<VReg> {
        if let Some(words) = self.ctx.single_anchor_banks.get(&bank) {
            return words.clone();
        }
        let values = self.ctx.val_p.unwrap();
        let words: Vec<_> = (0..VLEN).map(|lane| {
            let offset = (VLEN * bank + lane) as i64;
            if offset == 0 {
                values
            } else {
                let constant = self.emit.emit_const_choice(offset);
                self.emit.emit_alu(Opcode::Add, values, constant)
            }
        }).collect();
        self.ctx.single_anchor_banks.insert(bank, words.clone());
        words
    }

    fn emit_packet_child_xor(&mut self, group: usize, bit: VReg, selected: usize, offset: usize) {
        let packets = std::mem::take(&mut self.ctx.packet_select_inputs[group]);
        assert_eq!(packets.len(), VLEN, "selected packet producer");
        let (mixed, lanes) = self.emit.fresh_vector_group();
        let incoming = self.ctx.all_val[group].unwrap();
        let inputs = self.emit.vector_group_lanes.get(&incoming).cloned()
            .unwrap_or_else(|| self.emit.decompose_vector(incoming));
        let condition = (selected != 2).then(|| self.emit.vector_group_lanes.get(&bit).cloned()
            .unwrap_or_else(|| self.emit.decompose_vector(bit)));

        for parity in 0..2 {
            if selected == parity || selected == 2 {
                let packets = std::array::from_fn(|i| packets[2 * i + parity].0);
                let select = self.emit.emit_demanded_packet_select(bit, packets, parity, offset == 6);
                let words = self.emit.decompose_vector(select);
                for lane in (parity..VLEN).step_by(2) {
                    self.emit.emit_alu_into(Opcode::Xor, words[lane], inputs[lane], lanes[lane]);
                }
            } else {
                let condition = condition.as_ref().unwrap();
                for lane in (parity..VLEN).step_by(2) {
                    let words = &packets[lane].1;
                    let child = self.emit.emit_select(condition[lane], words[offset], words[offset + 1]);
                    self.emit.emit_alu_into(Opcode::Xor, child, inputs[lane], lanes[lane]);
                }
            }
        }
        self.ctx.all_val[group] = Some(mixed);
        self.ctx.packet_mixed[group] = true;
    }

    fn emit_shared_packet(
        &mut self,
        group: usize,
        table: PacketTable,
        layout: super::packet_setup::SharedRecord,
    ) {
        let path = &self.ctx.path_bits[group];
        let first_bit = path[table.depth];
        let second_bit = path[table.depth + 1];
        let (_, address) = self.ctx.packet_address[group].unwrap();
        if layout.uses_signed_lookup() {
            let addresses = if let Some(step) = layout.joint_digit_stride {
                let displacement = layout.starts[3] as i64 - layout.legacy_start as i64;
                let offset = layout.signed_digit_offset();
                let (digit, addr) = if displacement == 0 || offset.is_some() {
                    let high = if offset == Some(-4) { self.signed_packet_bit(first_bit) } else { first_bit };
                    let low = if offset == Some(-2) { self.signed_packet_bit(second_bit) } else { second_bit };
                    let digit = self.emit.emit_fma(high, self.ctx.v_2.unwrap(), low);
                    let factor = self.v_constant(step);
                    (digit, self.emit.emit_fma(digit, factor, address))
                } else {
                    let base = self.select_constants(first_bit, displacement + 2 * step, displacement);
                    let factor = self.v_constant(step);
                    let delta = self.emit.emit_fma(second_bit, factor, base);
                    (delta, self.emit.emit_valu(Opcode::Add, address, delta))
                };
                self.ctx.packet_digit[group] = Some((self.emit.current_round.unwrap(), digit));
                addr
            } else {
                let steps = layout.signed_steps.unwrap();
                let step = self.select_constants(first_bit, steps[1], steps[0]);
                let lazy = self.ctx.all_val[group].unwrap();
                let mask = self.v_constant(!1i64);
                let signed = self.emit.emit_valu(Opcode::Or, lazy, mask);
                self.emit.emit_fma(step, signed, address)
            };
            let view = PacketTable {
                depth: table.depth + 2, levels: 2, fields: layout.child_fields(true), shared: None, ..table
            };
            self.emit_packet_parent(group, view, 2, addresses, table.shared_read_location(layout));
            self.ctx.last_gather_round[group] = self.emit.current_round;
            return;
        }
        let delta = layout.starts[3] as i64 - layout.legacy_start as i64;
        let offset = self.v_constant(delta);
        let first_stride = self.v_constant(-(layout.digit_stride[0] as i64));
        let second_stride = self.v_constant(-(layout.digit_stride[1] as i64));
        let base = self.emit.emit_valu(Opcode::Add, address, offset);
        let partial = self.emit.emit_fma(first_bit, first_stride, base);
        let addresses = self.emit.emit_fma(second_bit, second_stride, partial);
        let mut required = std::collections::BTreeMap::new();
        for role in 0..3 {
            for lane in layout.lanes(role) {
                required.entry(lane).or_insert_with(|| self.emit.fresh_vector_group());
            }
        }
        let zero = self.zero_vreg.unwrap();
        for (item, scalar) in self.emit.decompose_vector(addresses).into_iter().enumerate() {
            self.emit.set_next_mem_loc(table.shared_read_location(layout));
            let loaded = self.emit.emit_vload(scalar);
            let words = self.emit.decompose_vector(loaded);
            for (lane, (_, lanes)) in &required {
                self.emit.emit_alu_into(Opcode::Add, words[*lane], zero, lanes[item]);
            }
        }
        let payload: Vec<_> = (0..3).map(|role| {
            let [a, b, c, d] = layout.lanes(role).map(|lane| required[&lane].0);
            if a == b && a == c && a == d {
                return a;
            }
            if a != b && b == c && b == d {
                let both_left = self.emit.emit_valu(Opcode::And, first_bit, second_bit);
                return self.select_2way(both_left, a, b);
            }
            let left = if a == b { a } else { self.select_2way(second_bit, a, b) };
            let right = if c == d { c } else { self.select_2way(second_bit, c, d) };
            if left == right { left } else { self.select_2way(first_bit, left, right) }
        }).collect();
        let incoming = self.ctx.all_val[group].unwrap();
        let mixed = self.emit.emit_valu(Opcode::Xor, incoming, payload[0]);
        self.ctx.all_val[group] = Some(mixed);
        self.ctx.packet_children[group] = payload[1..].to_vec();
        self.ctx.packet_mixed[group] = true;
        self.ctx.last_gather_round[group] = self.emit.current_round;
    }

    fn deep_pointer_enabled(&self, round: usize, group: usize) -> bool {
        self.deep_pointer_active.get(round).is_some_and(|groups| groups[group])
    }

    fn scalar_terminal_payload(&self, round: usize, group: usize) -> bool {
        self.config.spec.deep_pointer_scalar_payload.contains(&[round, group])
    }

    fn mixed_scalar_payload(&mut self, group: usize, address: VReg, depth: usize, form: GatherNodeForm) {
        let last = level_last_index(depth);
        let first = last / 2;
        let addresses = self.emit.decompose_vector(address);
        let (payload, lanes) = self.emit.fresh_vector_group();
        for (address, lane) in addresses.into_iter().zip(lanes) {
            self.emit.set_next_mem_loc(MemLocation::word_in(MemRegion::Tree, first, last + 1));
            self.emit.emit_load_into(address, lane);
        }
        let input = self.input_for_node(group, form);
        self.ctx.all_val[group] = Some(self.emit.emit_valu(Opcode::Xor, payload, input));
        self.ctx.packet_mixed[group] = true;
    }

    fn scalar_terminal_bias(&mut self) -> (VReg, VReg) {
        if let Some(bias) = self.ctx.deep_terminal_scalar_bias {
            return bias;
        }
        // A left-bit b selects heap child 2*i + 2 - b. Starting from
        // P = B + i - k, the scalar address is 2*P + (2*k + 2 - B) - b.
        // B is the runtime tree pointer, shared by both header layouts.
        let lane = self.config.spec.deep_pointer_mode.window_lane().unwrap();
        let offset = self.emit.emit_const_choice((2 * lane + 2) as i64);
        let scalar = self.emit.emit_alu(Opcode::Sub, offset, self.ctx.forest_p.unwrap());
        let base = self.emit.emit_vbroadcast(scalar);
        // With select_choice_forms: base + (-1), so the addend select can be a SelectChoice.
        let minus_one = if self.config.spec.select_choice_forms {
            let negative_one = self.v_constant(-1);
            self.emit.emit_valu(Opcode::Add, base, negative_one)
        } else {
            self.emit.emit_valu(Opcode::Sub, base, self.ctx.v_1.unwrap())
        };
        self.ctx.deep_terminal_scalar_bias = Some((base, minus_one));
        (base, minus_one)
    }

    /// Encode tree words into the selected backing. On the protected tree
    /// this operation is an involution. In the values array, output stores
    /// terminate the temporary table's lifetime.
    fn emit_encoded_gather_setup(&mut self, depth: usize) {
        let width = 1usize << depth;
        let tree = self.ctx.forest_p.unwrap();
        let values = self.ctx.val_p.unwrap();
        let mask = self.ctx.v_stage5_xor.unwrap();
        for offset in (0..width).step_by(VLEN) {
            let heap = (width - 1 + offset) as i64;
            let source = self.emit.emit_add_imm(tree, heap);
            self.emit.set_next_mem_loc(MemLocation::block(MemRegion::Tree, heap, VLEN as u32));
            let raw = self.emit.emit_vload(source);
            let encoded = self.emit.emit_valu(Opcode::Xor, raw, mask);
            let (dest, region, word) = if self.config.spec.encoded_gather_in_place {
                (source, MemRegion::Tree, heap)
            } else {
                let off = self.emit.emit_const_choice(offset as i64);
                (self.emit.emit_alu(Opcode::Add, values, off), MemRegion::Values, offset as i64)
            };
            self.emit.set_next_mem_loc(MemLocation::block(region, word, VLEN as u32));
            self.emit.emit_vstore(dest, encoded);
        }
    }

    /// Consume an adjusted node with the lazy hash. The existing raw physical
    /// pointer remains available to the next level's pointer recurrence.
    fn mix_encoded_gather(&mut self, group: usize, pointer: VReg, delta: VReg, width: usize) {
        let addr = self.emit.emit_valu(Opcode::Add, pointer, delta);
        let addresses = self.emit.decompose_vector(addr);
        let (nodes, lanes) = self.emit.fresh_vector_group();
        for (address, dest) in addresses.into_iter().zip(lanes) {
            self.emit.set_next_mem_loc(MemLocation::word_in(MemRegion::Values, 0, width as i64));
            self.emit.emit_load_into(address, dest);
        }
        let state = self.input_for_node(group, GatherNodeForm::Stage5Adjusted);
        self.ctx.all_val[group] = Some(self.emit.emit_valu(Opcode::Xor, state, nodes));
        self.ctx.packet_mixed[group] = true;
    }

    pub(super) fn input_for_node(&mut self, group: usize, form: GatherNodeForm) -> VReg {
        let restored = self.ctx.deep_pointer_input[group].take();
        let lazy = self.ctx.all_val[group].unwrap();
        match form {
            GatherNodeForm::Raw => restored.unwrap_or_else(|| {
                self.emit.emit_valu(Opcode::Xor, lazy, self.ctx.v_stage5_xor.unwrap())
            }),
            GatherNodeForm::Stage5Adjusted => lazy,
        }
    }

    fn mixed_window(&mut self, group: usize, address: VReg, depth: usize, lane: usize, form: GatherNodeForm) {
        let n_nodes = self.config.spec.n_nodes as i64;
        let last = level_last_index(depth);
        let first = last / 2;
        let addresses = self.emit.decompose_vector(address);
        let input = self.input_for_node(group, form);
        let inputs = self.emit.decompose_vector(input);
        let (mixed, outputs) = self.emit.fresh_vector_group();
        for ((address, incoming), output) in addresses.into_iter().zip(inputs).zip(outputs) {
            // The lane-6 terminal window can reach indices[0]. Describe that extra
            // read so packet stores into index storage get the required ordering.
            let (region, bias) = if last + ((VLEN - 1 - lane) as i64) < n_nodes {
                (MemRegion::Tree, lane as i64)
            } else {
                (MemRegion::TreeAndIndexTail, lane as i64 + n_nodes)
            };
            self.emit.set_next_mem_loc(MemLocation {
                region,
                offset: MemOffset::Range { lo: first - bias, hi: last - bias + 1 },
                width: VLEN as u32,
            });
            let packet = self.emit.emit_vload(address);
            let words = self.emit.decompose_vector(packet);
            self.emit.emit_alu_into(Opcode::Xor, words[lane], incoming, output);
        }
        self.ctx.all_val[group] = Some(mixed);
        self.ctx.packet_mixed[group] = true;
    }

    fn prepare_deep_pointer(&mut self, group: usize, pointer: VReg, more: bool) {
        let mode = self.config.spec.deep_pointer_mode;
        let mut next = pointer;
        if more && matches!(mode,
            DeepPointerMode::Window | DeepPointerMode::WindowFlow | DeepPointerMode::Scalar)
        {
            // For P = B + i - k, the next pointer is 2*P + (k + 2 - B) - b,
            // where b is complemented parity. Hoist the address terms alongside
            // the current gather.
            let bias = match self.ctx.deep_pointer_bias {
                Some(bias) => bias,
                None => {
                    let k = mode.window_lane().unwrap_or(0);
                    let base = self.emit.emit_const_choice((k + 2) as i64);
                    let bias = self.emit.emit_alu(Opcode::Sub, base, self.ctx.forest_p.unwrap());
                    let bias = self.emit.emit_vbroadcast(bias);
                    self.ctx.deep_pointer_bias = Some(bias);
                    bias
                }
            };
            if mode == DeepPointerMode::WindowFlow {
                if self.ctx.deep_pointer_bias_minus_one.is_none() {
                    // With select_choice_forms: bias + (-1), the addend SelectChoice's true value.
                    let minus_one = if self.config.spec.select_choice_forms {
                        let negative_one = self.v_constant(-1);
                        self.emit.emit_valu(Opcode::Add, bias, negative_one)
                    } else {
                        self.emit.emit_valu(Opcode::Sub, bias, self.ctx.v_1.unwrap())
                    };
                    self.ctx.deep_pointer_bias_minus_one = Some(minus_one);
                }
            } else {
                next = self.emit.emit_fma(pointer, self.ctx.v_2.unwrap(), bias);
            }
        }
        self.ctx.deep_pointer[group] = Some(next);
    }

    fn advance_deep_pointer(&mut self, group: usize, value: VReg) {
        let mode = self.config.spec.deep_pointer_mode;
        let one = self.ctx.v_1.unwrap();
        let pointer = self.ctx.deep_pointer[group].unwrap();
        let next = if matches!(mode, DeepPointerMode::Window7 | DeepPointerMode::Window8) {
            // P = i + 1 for these layouts. Its FMA uses true parity.
            let input = self.emit.emit_valu(Opcode::Xor, value, self.ctx.v_stage5_xor.unwrap());
            self.ctx.deep_pointer_input[group] = Some(input);
            let parity = self.emit.emit_valu(Opcode::And, input, one);
            self.emit.emit_fma(pointer, self.ctx.v_2.unwrap(), parity)
        } else if mode == DeepPointerMode::WindowFlow {
            let bit = self.emit.emit_valu(Opcode::And, value, one);
            let next_round = self.emit.current_round.unwrap() + 1;
            let (base, minus_one) = if self.scalar_terminal_payload(next_round, group) {
                self.scalar_terminal_bias()
            } else {
                (self.ctx.deep_pointer_bias.unwrap(), self.ctx.deep_pointer_bias_minus_one.unwrap())
            };
            let addend = if self.config.spec.select_choice_forms {
                // Flow VSELECT or one multiply_add (bit * -1 + base), the scheduler's pick.
                let negative_one = self.v_constant(-1);
                self.emit.emit_select_choice_shared_delta(bit, minus_one, negative_one, base)
            } else {
                self.emit.emit_vselect(bit, minus_one, base)
            };
            self.emit.emit_fma(pointer, self.ctx.v_2.unwrap(), addend)
        } else {
            let bit = self.emit.emit_valu(Opcode::And, value, one);
            self.emit.emit_valu(Opcode::Sub, pointer, bit)
        };
        self.ctx.deep_pointer[group] = Some(next);
    }

    pub(super) fn emit_scattered_access(
        &mut self,
        n_iters: usize,
        n_groups: usize,
        tree_depth: usize,
    ) {
        // Scatter load via vector address computation + scalar decomposition.
        //
        // Each of the 8 batch items in a group has its own tree node index
        // (stored per-element in the vector VReg `all_idx[g]`). We:
        //   1. Compute all 8 addresses in one VALU add: vadd(v_idx, v_forest_p)
        //   2. Decompose the address vector into 8 scalar elements
        //   3. Load each tree node value via scalar load
        //   4. Assemble the 8 scalar results into a vector for downstream ops
        //
        // The vbroadcast of forest_p is CSE'd (broadcast_cache), so it's shared
        // across all groups and rounds. Each group costs 1 vadd (shiftable) +
        // 8 loads instead of 8 ALU adds + 8 loads.

        //
        // With the mirrored index n = L_d - idx the address is (forest_p + L_d) - n: still
        // one vector op, against a per-level constant (R10-mirrored-index-uses).

        // Packet records and the packet family may serve disjoint groups in the same round
        // (`check_packet_records`); each group reads the table `packet_visit_for` names.
        let record = self.emit.current_round.and_then(|rnd| self.config.spec.record_visit(rnd));
        let family = self.emit.current_round.and_then(|rnd| self.config.spec.family_visit(rnd));
        let scratch_table = self.emit.current_round
            .filter(|&round| round + 2 == self.config.spec.rounds && tree_depth == 3)
            .and_then(|round| {
                self.config.spec.shallow_scratch_groups.iter()
                    .find(|&&group| self.emits_group(group, n_groups))
                    .and_then(|&group| self.config.spec.shallow_scratch_table(round, group))
            });
        let scratch_leaves = scratch_table.map(|table| self.prepare_shallow_scratch(table));
        let record_terms = record
            .filter(|(table, _, _)| tree_depth == table.depth)
            .map(|(table, _, _)| self.packet_address_terms(table));
        let family_terms = family
            .filter(|(table, _, _)| tree_depth == table.depth)
            .map(|(table, _, _)| self.packet_address_terms(table));
        let signed_revisit = if self.emit.current_round == Some(14) {
            self.config.spec.signed_revisit_table().map(|table| {
                let placement = table.bilinear.unwrap();
                let forest = self.ctx.forest_p.unwrap();
                let mut pointer = |offset| {
                    let value = self.emit.emit_const_choice(offset as i64);
                    let base = self.emit.emit_alu(Opcode::Add, forest, value);
                    self.emit.emit_vbroadcast(base)
                };
                let low = pointer(placement.source_offset);
                let high = pointer(placement.source_offset + placement.source_stride);
                let left_step = self.v_constant(placement.strides[1]);
                let right_step = self.v_constant(placement.strides[0]);
                let signed_mask = self.v_constant(!1i64);
                (table, low, high, left_step, right_step, signed_mask)
            })
        } else {
            None
        };
        let forest_p = self.ctx.forest_p.unwrap();
        // A raw pointer P points at tree[i]-lane; the table entry is
        // values[i-first]. Both bases come from the header on either layout.
        let encoded_here = self.config.spec.encoded_gather_depth == Some(tree_depth);
        let encoded_delta = (encoded_here && !self.config.spec.encoded_gather_in_place).then(|| {
            let width = 1usize << tree_depth;
            let diff = self.emit.emit_alu(Opcode::Sub, self.ctx.val_p.unwrap(), forest_p);
            let table = self.emit.emit_add_imm(diff, 1 - width as i64);
            let ordinary = self.emit.emit_vbroadcast(table);
            let window = self.config.spec.deep_pointer_mode.window_lane().map(|lane| {
                let delta = self.emit.emit_add_imm(table, lane as i64);
                self.emit.emit_vbroadcast(delta)
            });
            (width, ordinary, window)
        });
        let defer_packet_reuse = !self.config.compiler.transforms.is_empty();
        let packet_reuse = self.emit.current_round
            .and_then(|round| self.config.spec.packet_address_reuse_source(round))
            .map(|(prior, old)| {
                let round = self.emit.current_round.unwrap();
                let prefix = self.config.spec.packet_address_reuse_prefix.as_ref().unwrap()[round];
                // Carries land in the family's table, or in the record table when the family
                // is inactive; record users beside the family never carry (checked).
                let (target_base, offset, stride) = match self.config.spec.carry_visit(round) {
                    Some((next, _, _)) => (
                        self.packet_storage_base(next.region),
                        next.carry_origin() as u32,
                        next.signed_stride(),
                    ),
                    None => {
                        let lane = self.config.spec.deep_pointer_mode.window_lane().unwrap_or(0);
                        (forest_p, (level_last_index(tree_depth) / 2 - lane as i64) as u32, 1)
                    }
                };
                let full = self.config.spec.packet_address_full_bias_sites.iter().any(|&(r, _)| r == round);
                let terms = self.packet_address_reuse_terms(old, tree_depth, target_base, offset, stride, full);
                (prior, old.depth, prefix, terms)
            });
        let mirrored = self.mirrored_index();
        let v_base = if mirrored {
            self.emit.set_next_var_type(VarType::Constant);
            let last = self.emit.emit_const_choice(level_last_index(tree_depth));
            self.emit.set_next_var_type(VarType::Pointer);
            let level_end_p = self.emit.emit_alu(Opcode::Add, forest_p, last);
            self.emit.emit_vbroadcast(level_end_p)
        } else {
            self.emit.emit_vbroadcast(forest_p)
        };
        let v_stage5_xor = self.ctx.v_stage5_xor.unwrap();
        let mode = self.config.spec.deep_pointer_mode;
        let round = self.emit.current_round;
        let stored_d3 = if self.config.spec.two_hop_stored_prefix() && tree_depth == 3 {
            Some(self.stored_packet_d3_terms())
        } else {
            None
        };
        let two_hop_rank_terms = if round == Some(3) && self.config.spec.full_two_hop()
            && !self.config.spec.two_hop_stored_prefix()
        {
            // For p3 = F + 2047 + 30 + 63*g, convert directly to the rank origin
            // F + 566 - 7 + 64*g in word arithmetic. Only p3 reads n3, so the
            // existing affine packet-address rewrite may remove its index chain.
            let multiplier = 64u32.wrapping_mul(inverse_odd_word(TerminalTwoHop::PITCH as u32));
            let forest_scale = self.emit.emit_const_choice(i64::from(1u32.wrapping_sub(multiplier)));
            let offset = 559u32.wrapping_sub(multiplier.wrapping_mul(2047 + TerminalTwoHop::CENTER as u32));
            let offset = self.emit.emit_const_choice(i64::from(offset));
            let forest_bias = self.emit.emit_alu(Opcode::Mul, forest_p, forest_scale);
            let base = self.emit.emit_alu(Opcode::Add, forest_bias, offset);
            Some((self.v_constant(i64::from(multiplier)), self.emit.emit_vbroadcast(base)))
        } else {
            None
        };
        let pointer_start_base = round.and_then(|round| {
            if round == 9 && self.config.spec.full_two_hop() {
                return None;
            }
            let lane = mode.window_lane()?;
            let needs_base = (0..n_groups).any(|g| self.deep_pointer_enabled(round, g)
                && self.ctx.deep_pointer[g].is_none());
            if !needs_base {
                return None;
            }
            let last = self.emit.emit_const_choice(level_last_index(tree_depth) - lane as i64);
            let base = self.emit.emit_alu(Opcode::Add, forest_p, last);
            Some(self.emit.emit_vbroadcast(base))
        });

        for it in 0..n_iters {
            let base_g = it * UNROLL;
            for i in 0..UNROLL {
                if !self.emits_group(base_g + i, n_groups) {
                    continue;
                }
                let g = base_g + i;
                self.emit.set_iter_group(it, g);
                let (visit, packet_terms) = match record {
                    Some(v) if self.config.spec.packet_group_reads(v.0, tree_depth, g) => (Some(v), record_terms),
                    _ if self.config.spec.in_family(g) => (family, family_terms),
                    _ => (None, None),
                };
                let group_packet = visit.and_then(|(table, count, levels)| {
                    let used = self.config.spec.packet_levels_for_group(levels, g);
                    (g < count && tree_depth < table.depth + used
                        && self.config.spec.packet_group_reads(table, tree_depth, g))
                        .then_some((table, used))
                });
                if let Some(leaves) = scratch_leaves.as_ref().filter(|_| self.config.spec.shallow_scratch_groups.contains(&g)) {
                    debug_assert!(group_packet.is_some());
                    self.emit_shallow_scratch_parent(g, leaves);
                    continue;
                }
                if let Some((table, levels)) = group_packet {
                    if let Some((signed_table, low, high, left_step, right_step, signed_mask)) = signed_revisit {
                        let path = &self.ctx.path_bits[g];
                        let origin = self.emit.emit_vselect(path[0], low, high);
                        let step = self.emit.emit_vselect(path[1], left_step, right_step);
                        let lazy = self.ctx.all_val[g].unwrap();
                        let factor = self.emit.emit_valu(Opcode::Or, lazy, signed_mask);
                        let addr = self.emit.emit_fma(step, factor, origin);
                        self.ctx.last_gather_round[g] = Some(14);
                        self.ctx.packet_address[g] = Some((14, addr));
                        self.emit_packet_parent(g, signed_table, levels, addr, signed_table.read_location());
                    } else if let Some((stride, base)) = packet_terms {
                        let round = self.emit.current_round.unwrap();
                        self.ctx.last_gather_round[g] = Some(round);
                        let anchored = self.config.spec.packet_record_uses_anchor(tree_depth, g);
                        let digit_flow = self.config.spec.packet_records.iter()
                            .any(|r| r.depth == tree_depth && r.digit_flow);
                        let addr = if anchored {
                            let anchors = std::mem::take(&mut self.ctx.packet_anchors[g]);
                            let path = &self.ctx.path_bits[g];
                            let (left, right) = (path[tree_depth - 2], path[tree_depth - 1]);
                            match anchors.as_slice() {
                                fields if fields.len() == 4 * VLEN => self.emit_scalar_descendant_address(left, right, fields),
                                [] => {
                                    let offset = self.config.spec.packet_anchor_bank(tree_depth - 2, g).unwrap();
                                    if self.config.spec.packet_paired_anchor_bank(tree_depth - 2, g).is_some() {
                                        self.emit_paired_anchor_transfer(g, offset, left, right)
                                    } else {
                                        let rows = std::mem::take(&mut self.ctx.packet_anchor_rows[g]);
                                        let half = self.emit_packet_anchor_bank(offset, left, &rows);
                                        let step = self.v_constant(-table.signed_stride());
                                        self.emit.emit_fma(right, step, half)
                                    }
                                }
                                words if words.len() == VLEN => {
                                    // Each scalar consumes its own loaded address. Only aliases overwritten
                                    // by the child readout were copied when the parent packet was read.
                                    let step = table.signed_stride();
                                    let high = self.select_constants(right, 4 * step, 3 * step);
                                    let low = self.select_constants(right, 2 * step, step);
                                    let delta = self.select_2way(left, high, low);
                                    let digits = self.emit.decompose_vector(delta);
                                    let (pointer, lanes) = self.emit.fresh_vector_group();
                                    for ((&word, digit), lane) in words.iter().zip(digits).zip(lanes) {
                                        self.emit.emit_alu_into(Opcode::Sub, word, digit, lane);
                                    }
                                    pointer
                                }
                                [lr, rr] => {
                                    let half = self.select_2way(left, *lr, *rr);
                                    let step = self.v_constant(-table.signed_stride());
                                    self.emit.emit_fma(right, step, half)
                                }
                                [anchor] => {
                                    let digit = if digit_flow {
                                        // 2b + b' for bits b, b' in {0, 1}.
                                        // SelectChoices: flow VSELECT or the multiply_add form, the solver's pick.
                                        let high = self.select_constants(right, 3, 2);
                                        self.select_2way(left, high, right)
                                    } else {
                                        self.emit.emit_fma(left, self.ctx.v_2.unwrap(), right)
                                    };
                                    let negative_stride = self.v_constant(-table.signed_stride());
                                    self.emit.emit_fma(digit, negative_stride, *anchor)
                                }
                                [ll, lr, rl, rr] => {
                                    let (left, right) = if self.config.spec.packet_coupled_child(tree_depth - 2) {
                                        (right, left)
                                    } else {
                                        (left, right)
                                    };
                                    let first = self.select_2way(left, *ll, *rl);
                                    let second = self.select_2way(left, *lr, *rr);
                                    let pointer = self.select_2way(right, first, second);
                                    if self.config.compiler.transforms.contains(&super::config::TransformKind::PacketGrandchildBank) {
                                        // The table stores exactly the address computed by the
                                        // mirrored form. Keep its arithmetic footprint until leases
                                        // are proved, then install the selected pointer value.
                                        let zero = self.v_constant(0);
                                        let alias = self.emit.emit_valu(Opcode::Sub, pointer, zero);
                                        let mirror = self.emit.emit_fma(self.ctx.all_idx[g].unwrap(), stride, base);
                                        self.defer_packet_address(mirror, alias)
                                    } else {
                                        pointer
                                    }
                                }
                                _ => unreachable!("validated source record must supply its configured pointers"),
                            }
                        } else if let Some((scale, [rr, rl, lr, ll])) = stored_d3.filter(|_| table.two_hop_stored_prefix) {
                            let path = &self.ctx.path_bits[g];
                            let (b0, b1, b2) = (path[0], path[1], path[2]);
                            let right = self.emit.emit_vselect(b1, rl, rr);
                            let left = self.emit.emit_vselect(b1, ll, lr);
                            let base = self.emit.emit_vselect(b0, left, right);
                            self.emit.emit_fma(b2, scale, base)
                        } else if table.terminal_two_hop && tree_depth > 3 {
                            let (visited, grandparent) = self.ctx.packet_address[g]
                                .expect("terminal packet visits its base record two levels up");
                            debug_assert_eq!(visited + 2, round);
                            let first = self.ctx.path_bits[g][tree_depth - 2];
                            let [right, left] = if table.two_hop_stored_prefix {
                                TerminalTwoHop::prefix_steps(tree_depth)
                            } else {
                                TerminalTwoHop::steps(tree_depth)
                            };
                            let step = self.select_constants(first, left, right);
                            let factor = if tree_depth == 5 {
                                let low = self.ctx.path_bits[g][tree_depth - 1];
                                self.select_constants(low, 1, -1)
                            } else {
                                let not_one = self.v_constant(!1i64);
                                let lazy = self.ctx.all_val[g].unwrap();
                                self.emit.emit_valu(Opcode::Or, lazy, not_one)
                            };
                            if self.config.spec.full_two_hop() && !table.two_hop_stored_prefix {
                                // Prefix the raw D9 heap rank beside the physical packet address.
                                // At D7 the low term is b6 - 2, paid above for the packet hop.
                                let rank = self.ctx.two_hop_rank[g].expect("the first packet visit seeds the rank");
                                let low = if tree_depth == 5 { self.ctx.path_bits[g][tree_depth - 1] } else { factor };
                                let two = self.ctx.v_2.unwrap();
                                let digit = self.emit.emit_fma(first, two, low);
                                let weight = self.v_constant(if tree_depth == 5 { -16 } else { -4 });
                                self.ctx.two_hop_rank[g] = Some(self.emit.emit_fma(digit, weight, rank));
                            }
                            self.emit.emit_fma(step, factor, grandparent)
                        } else if let Some(placement) = table.signed_product {
                            // The high mirrored prefix selects a tile. The two low bits address
                            // its parent row with the same signed digit used by the relative child.
                            let prefix = if tree_depth == 3 {
                                self.ctx.path_bits[g][0]
                            } else {
                                let two = self.ctx.v_2.unwrap();
                                self.emit.emit_valu(Opcode::Shr, self.ctx.all_idx[g].unwrap(), two)
                            };
                            let tile = self.emit.emit_fma(prefix, stride, base);
                            self.emit_signed_packet_hop(g, tree_depth, tile, placement.strides, false)
                        } else if let Some(placement) = table.bilinear {
                            // Chain part C: p = FMA(select(b, s1, s0), lazy | !1, p_grandparent)
                            // (R31: lazy | !1 = b' - 2; R38: equals BilinearPlacement::start).
                            let (visited, grandparent) = self.ctx.packet_address[g]
                                .expect("a bilinear record's users visit the record two levels up");
                            debug_assert_eq!(visited + 2, round);
                            self.ctx.packet_ancestor_address[g] = Some((visited, grandparent));
                            self.emit_signed_packet_hop(g, tree_depth, grandparent, placement.strides, digit_flow)
                        } else if let Some((prior, depth, _, terms)) =
                            packet_reuse.as_ref().filter(|(_, _, prefix, _)| g < *prefix && self.config.spec.in_family(g))
                        {
                            let full = self.config.spec.packet_address_full_bias_sites.contains(&(round, g));
                            let alternative = self.emit_reused_packet_address(g, *prior, *depth, terms, full);
                            if defer_packet_reuse {
                                let original = self.emit.emit_fma(self.ctx.all_idx[g].unwrap(), stride, base);
                                self.defer_packet_address(original, alternative)
                            } else {
                                alternative
                            }
                        } else {
                            self.emit.emit_fma(self.ctx.all_idx[g].unwrap(), stride, base)
                        };
                        if let Some((scale, base)) = two_hop_rank_terms {
                            self.ctx.two_hop_rank[g] = Some(self.emit.emit_fma(addr, scale, base));
                        }
                        self.ctx.packet_address[g] = Some((round, addr));
                        let depth_levels = if table.shared.is_some_and(|l| l.uses_signed_lookup()) {
                            2 // The second lookup materializes levels three and four.
                        } else {
                            table.levels.min(levels)
                        };
                        self.emit_packet_parent(g, table, depth_levels, addr, table.read_location());
                    } else if let Some(layout) = table.shared.filter(|_| tree_depth == table.depth + 2
                        && self.config.spec.shared_record_user(table.depth, g))
                    {
                        self.emit_shared_packet(g, table, layout);
                    } else {
                        let children = std::mem::take(&mut self.ctx.packet_children[g]);
                        // emit_branch_bit is one on the left branch.
                        let bit = *self.ctx.path_bits[g].last().unwrap();
                        if tree_depth == table.depth + 1 {
                            if let Some(bank) = self.config.spec.packet_coupled_child_offset(table.depth, g) {
                                let rows = self.ctx.packet_anchor_rows[g].clone();
                                let (node, route) = self.emit_packet_child_bank(bank, bit, &rows);
                                self.ctx.packet_child_bank_route[g] = Some((route, bank));
                                self.ctx.v_nv[it][i] = Some(node);
                                continue;
                            }
                        }
                        if let Some(parity) = self.emit.current_round.and_then(|round| {
                            self.config.spec.packet_strided_parity(round, g)
                        }) {
                            let left = if let Some(layout) = table.shared.filter(|l| l.uses_signed_lookup()) {
                                layout.child_fields(tree_depth == table.depth + 3)[1]
                            } else {
                                table.read_prefix() + table.field(1)
                            };
                            self.emit_packet_child_xor(g, bit, parity, left);
                            continue;
                        }
                        self.ctx.v_nv[it][i] = Some(self.select_2way(bit, children[0], children[1]));
                        if let [_, _, ll, lr, rl, rr] = children.as_slice() {
                            let left = self.select_2way(bit, *ll, *rl);
                            let right = self.select_2way(bit, *lr, *rr);
                            self.ctx.packet_children[g] = vec![left, right];
                        }
                    }
                    continue;
                }
                let carried = round.is_some_and(|r| self.deep_pointer_enabled(r, g));

                // Vector address computation: forest_p + idx[item] for all 8 items
                let round = self.emit.current_round;
                let first_gather = round.is_some()
                    && self.ctx.last_gather_round[g].map_or(true, |r| Some(r + 1) != round);
                self.ctx.last_gather_round[g] = round;
                let early = mirrored
                    && first_gather
                    && self.config.spec.index_early_terms
                        == crate::kernel_builder::config::IndexEarlyTerms::FirstGather;
                let v_addr = if let Some(pointer) = self.ctx.deep_pointer[g].filter(|_| carried) {
                    pointer
                } else if round == Some(9) && self.config.spec.full_two_hop() {
                    let rank = self.ctx.two_hop_rank[g].take().expect("D7 completed the carried raw rank");
                    let (b7, b8) = (self.ctx.path_bits[g][7], self.ctx.path_bits[g][8]);
                    let minus_two = self.v_constant(-2);
                    let penultimate = self.emit.emit_fma(b7, minus_two, rank);
                    self.emit.set_next_var_type(VarType::Address);
                    self.emit.emit_valu(Opcode::Sub, penultimate, b8)
                } else if let Some(pointer) = self.raw_tree_anchor(tree_depth, g, if carried { mode.window_lane().unwrap_or(0) } else { 0 }) {
                    pointer
                } else if let Some(table) = round.and_then(|r| self.config.spec.record_pointer_source(r, g)) {
                    // Chain part B: heap-ordered 4-word records at heap h put node m at
                    // forest_p + h + 4 (m - first_d); its grandchild 4m + 6 - 2b - b' is then
                    // p - 2b - b' + (6 - h + 4 first_d), less the window lane when carried.
                    let (visited, record_address) = self.ctx.packet_address[g]
                        .expect("a continue_pointer record visit sets the group's address");
                    debug_assert_eq!(Some(visited + 2), round);
                    let path = &self.ctx.path_bits[g];
                    let (first, second) = (path[tree_depth - 2], path[tree_depth - 1]);
                    let lane = if carried { mode.window_lane().unwrap_or(0) } else { 0 };
                    let first_index = (1i64 << (tree_depth - 2)) - 1;
                    let k = 6 - table.offset as i64 + 4 * first_index - lane as i64;
                    let flow = self.config.spec.packet_records.iter()
                        .any(|r| r.depth == tree_depth - 2 && r.continue_pointer_flow);
                    if flow {
                        // K - 2b - b' as a select tree over four constants (bits are 1 on the left).
                        // SelectChoices: flow VSELECT or the multiply_add form, the solver's pick.
                        let right_first = self.select_constants(second, k - 1, k);
                        let left_first = self.select_constants(second, k - 3, k - 2);
                        let offset = self.select_2way(first, left_first, right_first);
                        self.emit.set_next_var_type(VarType::Address);
                        self.emit.emit_valu(Opcode::Add, record_address, offset)
                    } else {
                        let tail = self.v_constant(k);
                        let tail = self.emit.emit_valu(Opcode::Sub, tail, second);
                        let minus_two = self.v_constant(-2);
                        let head = self.emit.emit_fma(first, minus_two, record_address);
                        self.emit.set_next_var_type(VarType::Address);
                        self.emit.emit_valu(Opcode::Add, head, tail)
                    }
                } else if let Some((prior, depth, _, terms)) =
                    packet_reuse.as_ref().filter(|(_, _, prefix, _)| carried && g < *prefix && visit.is_none() && self.config.spec.in_family(g))
                {
                    let full = self.config.spec.packet_address_full_bias_sites.contains(&(round.unwrap(), g));
                    let alternative = self.emit_reused_packet_address(g, *prior, *depth, terms, full);
                    if defer_packet_reuse {
                        let base = pointer_start_base.unwrap_or(v_base);
                        let idx = self.ctx.all_idx[g].unwrap();
                        self.emit.set_next_var_type(VarType::Address);
                        let original = self.emit.emit_valu(Opcode::Sub, base, idx);
                        self.defer_packet_address(original, alternative)
                    } else {
                        alternative
                    }
                } else {
                    let base = pointer_start_base.filter(|_| carried).unwrap_or(v_base);
                    let idx = self.ctx.all_idx[g].unwrap();
                    match (early && !carried, self.ctx.idx_update[g]) {
                        // (forest_p + L) - (2 prev + bit) = madd(prev, -2, forest_p + L) - bit.
                        (true, Some((prev, bit))) => self.early_index_term(prev, bit, v_base, VarType::Address),
                        _ => {
                            self.emit.set_next_var_type(VarType::Address);
                            if mirrored {
                                self.emit.emit_valu(Opcode::Sub, base, idx)
                            } else {
                                self.emit.emit_valu(Opcode::Add, idx, v_base)
                            }
                        }
                    }
                };
                if carried {
                    let more = round.is_some_and(|r| self.deep_pointer_enabled(r + 1, g));
                    self.prepare_deep_pointer(g, v_addr, more);
                    let scalar = round.is_some_and(|r| self.scalar_terminal_payload(r, g));
                    if let Some((width, ordinary, window)) = encoded_delta {
                        let delta = if scalar { ordinary } else { window.unwrap_or(ordinary) };
                        self.mix_encoded_gather(g, v_addr, delta, width);
                        continue;
                    }
                    let form = if encoded_here { GatherNodeForm::Stage5Adjusted } else { GatherNodeForm::Raw };
                    if scalar {
                        self.mixed_scalar_payload(g, v_addr, tree_depth, form);
                        continue;
                    }
                    if let Some(lane) = mode.window_lane() {
                        self.mixed_window(g, v_addr, tree_depth, lane, form);
                        continue;
                    }
                }

                if let Some((width, delta, _)) = encoded_delta {
                    self.mix_encoded_gather(g, v_addr, delta, width);
                    continue;
                }
                // Decompose address vector into 8 scalar addresses
                let addr_elements = self.emit.decompose_vector(v_addr);

                // Result vector group: 8 scalar load results assembled into a vector
                self.emit.set_next_var_type(VarType::Temporary);
                let (v_nv, result_elements) = self.emit.fresh_vector_group();

                // Mirrored traversal has a proved level-local index range. An ordinary
                // index may start away from the root, so keep its whole-tree annotation.
                let n_nodes = self.config.spec.n_nodes as i64;
                let (first, end) = if mirrored && self.config.spec.packet_records.iter().any(|record| {
                    record.tree_lease.is_some() || record.tree_resident_restore
                }) {
                    let last = level_last_index(tree_depth);
                    (last / 2, last + 1)
                } else {
                    (0, n_nodes)
                };
                for elem in 0..VLEN {
                    self.emit.set_next_var_type(VarType::Temporary);
                    self.emit.set_next_mem_loc(MemLocation::word_in(MemRegion::Tree, first, end));
                    self.emit.emit_load_into(addr_elements[elem], result_elements[elem]);
                }

                if encoded_here {
                    self.ctx.v_nv[it][i] = Some(v_nv);
                } else if self.config.spec.reassociate_gather_xor {
                    // The deferred constant goes into the value in emit_xor (R16).
                    self.ctx.v_nv[it][i] = Some(v_nv);
                    self.ctx.nv_raw[it][i] = true;
                } else {
                    // XOR with stage5 constant
                    self.emit.set_next_var_type(VarType::RoundState);
                    self.ctx.v_nv[it][i] =
                        Some(self.emit.emit_valu(Opcode::Xor, v_nv, v_stage5_xor));
                }
            }
        }
        self.emit.clear_iter_group();
    }

    // =========================================================================
    // XOR Phase
    // =========================================================================

    pub(super) fn emit_xor(&mut self, n_groups: usize) {
        let n_iters = if n_groups == 0 {
            0
        } else {
            (n_groups + UNROLL - 1) / UNROLL
        };

        for it in 0..n_iters {
            let base_g = it * UNROLL;
            for i in 0..UNROLL {
                let g = base_g + i;
                if g >= n_groups {
                    continue;
                }
                if std::mem::take(&mut self.ctx.packet_mixed[g]) {
                    // Packet parent already mixed into all_val while transposing.
                    continue;
                }
                let val = self.ctx.all_val[g].unwrap();
                // Every op of this group's node XOR (with R16 / R18 too) is in its region.
                self.emit.set_region(RegionKind::NodeXor, Some(g));
                if let Some((bit, hi, lo)) = self.ctx.select_pushdown[it][i].take() {
                    // val ^ select(bit, hi, lo) = select(bit, val ^ hi, val ^ lo) (R18).
                    self.emit.set_next_var_type(VarType::RoundState);
                    let x_hi = self.emit.emit_valu(Opcode::Xor, val, hi);
                    self.emit.set_next_var_type(VarType::RoundState);
                    let x_lo = self.emit.emit_valu(Opcode::Xor, val, lo);
                    self.ctx.all_val[g] = Some(self.select_2way(bit, x_hi, x_lo));
                    continue;
                }
                let v_nv = self.ctx.v_nv[it][i].unwrap();
                let val = if std::mem::take(&mut self.ctx.nv_raw[it][i]) {
                    // val ^ (node ^ K) = (val ^ K) ^ node: the node arrives last (R16).
                    let k = self.ctx.v_stage5_xor.unwrap();
                    self.emit.set_next_var_type(VarType::RoundState);
                    self.emit.emit_valu(Opcode::Xor, val, k)
                } else {
                    val
                };
                self.ctx.all_val[g] = Some(self.emit.emit_valu(Opcode::Xor, val, v_nv));
            }
        }
        self.emit.clear_region();
    }

    // =========================================================================
    // Hash Phase
    // =========================================================================

    pub(super) fn emit_hash(&mut self, n_groups: usize, n_iters: usize) {
        let rnd = self.emit.current_round.unwrap_or(0);
        let enable_trace = self.config.spec.enable_trace_ids;
        let debug = std::env::var("SCHEDULER_DEBUG").is_ok();

        let merge = self.config.spec.merge_hash_stages;

        for hi in 0..6 {
            let (op1, _, op2, op3, _) = HASH_STAGES[hi];
            // Stage 3 is emitted together with stage 2 when the two are merged.
            if merge && hi == MERGED_HASH_STAGE + 1 {
                continue;
            }

            for it in 0..n_iters {
                let base_g = it * UNROLL;
                for i in 0..UNROLL {
                    let g = base_g + i;
                    if g >= n_groups {
                        continue;
                    }
                    let val = self.ctx.all_val[g].unwrap();
                    self.emit.set_region(RegionKind::Hash, Some(g));

                    if merge && hi == MERGED_HASH_STAGE {
                        // Stages 2+3 in 3 ops: (val * m1 + c1) ^ (val * m2 + c2)
                        // (R8-hash-stage-merge in verification/rewrites.py).
                        let v_m1 = *self.ctx.v_hash_mult.get(&hi).unwrap();
                        let (v_c1, v_m2, v_c2) = self.ctx.v_hash_merged.unwrap();
                        let left = self.emit.emit_fma(val, v_m1, v_c1);
                        let right = self.emit.emit_fma(val, v_m2, v_c2);
                        self.ctx.all_val[g] = Some(self.emit.emit_valu(Opcode::Xor, left, right));
                        continue;
                    }

                    // Debug: log Round N hash reading Round N-1 hash (or initial value)
                    if debug && hi == 0 && it == 0 && i == 0 {
                        eprintln!(
                            "[EMISSION DEBUG] Round {} hash phase: reading all_val[{}] = VReg {:?} (Round {} hash output)",
                            rnd, g, val, if rnd > 0 { rnd - 1 } else { 0 }
                        );
                    }

                    if self.ctx.hash_fma_mult[hi].is_some() {
                        // FMA optimization
                        if enable_trace && hi == 5 {
                            self.emit
                                .set_next_trace_id(format!("r{}_g{}_hashed_val", rnd, g));
                        }
                        let v_mult = *self.ctx.v_hash_mult.get(&hi).unwrap();
                        let v_hc = self.ctx.v_hc[hi].unwrap();
                        let new_val = self.emit.emit_fma(val, v_mult, v_hc);
                        // Debug: log Round N hash updating all_val[g]
                        if debug && hi == 5 && it == 0 && i == 0 {
                            eprintln!(
                                "[EMISSION DEBUG] Round {} hash phase (stage 5 FMA): updating all_val[{}] = VReg {:?} -> {:?}",
                                rnd, g, val, new_val
                            );
                        }
                        self.ctx.all_val[g] = Some(new_val);
                    } else if hi == 5 {
                        // Stage 5 special handling (Shr + Xor; Xor produces hashed_val)
                        let v_hs = self.ctx.v_hs[hi].unwrap();
                        let t = self.emit.emit_valu(Opcode::Shr, val, v_hs);
                        if enable_trace {
                            self.emit
                                .set_next_trace_id(format!("r{}_g{}_hashed_val", rnd, g));
                        }
                        let new_val = self.emit.emit_valu(Opcode::Xor, val, t);
                        // Debug: log Round N hash updating all_val[g]
                        if debug && it == 0 && i == 0 {
                            eprintln!(
                                "[EMISSION DEBUG] Round {} hash phase (stage 5): updating all_val[{}] = VReg {:?} -> {:?}",
                                rnd, g, val, new_val
                            );
                        }
                        self.ctx.all_val[g] = Some(new_val);
                    } else {
                        // General case
                        let v_hc = self.ctx.v_hc[hi].unwrap();
                        let v_hs = self.ctx.v_hs[hi].unwrap();

                        let op1_code = match op1 {
                            '+' => Opcode::Add,
                            '^' => Opcode::Xor,
                            _ => Opcode::Add,
                        };
                        let op2_code = match op2 {
                            '+' => Opcode::Add,
                            '^' => Opcode::Xor,
                            _ => Opcode::Add,
                        };
                        let op3_code = match op3 {
                            '<' => Opcode::Shl,
                            '>' => Opcode::Shr,
                            _ => Opcode::Shl,
                        };

                        let t = self.emit.emit_valu(op1_code, val, v_hc);
                        let shifted = self.emit.emit_valu(op3_code, val, v_hs);
                        if enable_trace && hi == 5 {
                            self.emit
                                .set_next_trace_id(format!("r{}_g{}_hashed_val", rnd, g));
                        }
                        self.ctx.all_val[g] = Some(self.emit.emit_valu(op2_code, t, shifted));
                    }
                }
            }
        }
        self.emit.clear_region();
    }

    // =========================================================================
    // Branch Phase
    // =========================================================================

    /// Emit the branch bit of group `g`, `val & 1` on the optimised-form value, and record
    /// it in the group's path (`path_bits`), which restarts at depth 0.
    ///
    /// # Arguments
    /// * `g` - Group.
    /// * `tree_depth` - Depth of the round being emitted.
    ///
    /// # Returns
    /// The 0/1 vector: 1 where the reference takes the left child (`R3`, `R9`).
    fn emit_branch_bit(&mut self, g: usize, tree_depth: usize) -> crate::types::VReg {
        let val = self.ctx.all_val[g].unwrap();
        let v_1 = self.ctx.v_1.unwrap();
        let bit = self.emit.emit_valu(Opcode::And, val, v_1);
        if tree_depth == 0 {
            self.ctx.path_bits[g].clear();
        }
        self.ctx.path_bits[g].push(bit);
        bit
    }

    pub(super) fn emit_branch(
        &mut self,
        n_groups: usize,
        n_iters: usize,
        tree_depth: usize,
        is_last_round: bool,
    ) {
        let is_wrap_round = tree_depth == self.config.spec.forest_height;
        let v_1 = self.ctx.v_1.unwrap();
        let v_2 = self.ctx.v_2.unwrap();
        let zero = self.zero_vreg.unwrap();

        // Determine which groups need idx updates.
        // On the last round, ALL groups need updates because emit_store_data
        // stores all groups to the output. The partition store pattern (TICK/TOCK)
        // only affects which groups get stored to the partition buffer mid-computation,
        // but all groups must have their final values computed for the final store.
        let (idx_update_start, idx_update_end) = (0, n_groups);

        for it in 0..n_iters {
            let base_g = it * UNROLL;
            for i in 0..UNROLL {
                let g = base_g + i;

                // Skip idx update if this group won't be consumed
                if g < idx_update_start || g >= idx_update_end {
                    continue;
                }

                let val = self.ctx.all_val[g].unwrap();
                self.ctx.prev_idx[g] = self.ctx.all_idx[g];
                self.emit.set_region(RegionKind::IndexStep, Some(g));

                if self.emit.current_round.is_some_and(|round| self.deep_pointer_enabled(round, g)) {
                    self.ctx.all_idx[g] = None;
                    self.ctx.idx_update[g] = None;
                    if !is_wrap_round && !is_last_round {
                        self.advance_deep_pointer(g, val);
                    } else {
                        self.ctx.deep_pointer[g] = None;
                        self.ctx.path_bits[g].clear();
                    }
                    continue;
                }

                if self.mirrored_index() {
                    // Mirrored index n = L_d - idx (R9-mirrored-index-step):
                    //   wrap round: every index becomes 0, so n = 0 (None), no op;
                    //   depth 0:    n' = bit (n = 0), one op;
                    //   otherwise:  n' = 2n + bit, two ops.
                    self.ctx.idx_update[g] = None;
                    self.ctx.all_idx[g] = if is_wrap_round {
                        self.ctx.path_bits[g].clear();
                        None
                    } else {
                        let bit = self.emit_branch_bit(g, tree_depth);
                        Some(match self.ctx.all_idx[g] {
                            None => bit,
                            Some(n) => {
                                self.ctx.idx_update[g] = Some((n, bit));
                                self.emit.emit_fma(n, v_2, bit)
                            }
                        })
                    };
                    continue;
                }

                // Debug: log what VReg all_val[g] contains when branch runs
                let debug = std::env::var("SCHEDULER_DEBUG").is_ok();
                if debug {
                    let rnd = self.emit.current_round.unwrap_or(0);
                    eprintln!(
                        "[EMISSION DEBUG] Round {} branch phase: reading all_val[{}] = VReg {:?} (group {})",
                        rnd, g, val, g
                    );
                }

                let prune = self.config.spec.prune_dead_index;
                if is_wrap_round {
                    // Wrap to index 0
                    self.ctx.path_bits[g].clear();
                    self.ctx.all_idx[g] = Some(if prune {
                        // One shared vector of zeros for every group.
                        self.v_constant(0)
                    } else {
                        self.emit.emit_vbroadcast_force(zero)
                    });
                } else if prune && tree_depth == 0 {
                    // Every index is 0 at depth 0, so idx * 2 + offset is the offset
                    // (R12-index-update-from-root).
                    let bit = self.emit_branch_bit(g, tree_depth);
                    self.ctx.all_idx[g] = Some(self.emit.emit_valu(Opcode::Sub, v_2, bit));
                } else {
                    // Normal branching: idx = idx * 2 + (2 - (val & 1))
                    let idx = self.ctx.all_idx[g].unwrap();
                    let bit = self.emit_branch_bit(g, tree_depth);
                    let offset = self.emit.emit_valu(Opcode::Sub, v_2, bit);
                    let fma_result = self.emit.emit_fma(idx, v_2, offset);
                    if std::env::var("SCHEDULER_DEBUG").is_ok() {
                        if is_last_round {
                            eprintln!("[DEBUG emit_branch] Last round g={} tree_depth={}: FMA result {:?}, old all_idx[g]={:?}",
                                g, tree_depth, fma_result, self.ctx.all_idx[g]);
                        }
                        // Also log FMAs in range 6590-6650 to find the dead stores
                        if fma_result.id >= 6590 && fma_result.id <= 6650 {
                            eprintln!("[DEBUG emit_branch] DEAD STORE CANDIDATE? g={} tree_depth={} is_last_round={}: FMA result {:?}",
                                g, tree_depth, is_last_round, fma_result);
                        }
                    }
                    self.ctx.all_idx[g] = Some(fma_result);
                }
            }
        }

        self.emit.clear_region();

        // Partition stores (tick-tock) - only if enabled
        if self.config.spec.enable_partition_stores {
            assert!(
                !self.mirrored_index(),
                "partition stores support only the zero-based index form"
            );
            if TICK_STORE_DEPTHS.contains(&tree_depth) {
                if std::env::var("SCHEDULER_DEBUG").is_ok() && is_last_round {
                    eprintln!("[DEBUG emit_branch] About to emit partition stores for groups 0..{}, tree_depth={}", n_groups/2, tree_depth);
                    for g in 0..n_groups / 2 {
                        eprintln!("  all_idx[{}] = {:?}", g, self.ctx.all_idx[g]);
                    }
                }
                self.emit_partition_stores(0, n_groups / 2);
            } else if TOCK_STORE_DEPTHS.contains(&tree_depth) {
                self.emit_partition_stores(n_groups / 2, n_groups);
            }
        }
    }

    pub(super) fn emit_partition_stores(&mut self, start_g: usize, end_g: usize) {
        let debug = std::env::var("SCHEDULER_DEBUG").is_ok();
        let extra_room_p = self.ctx.extra_room_p.unwrap();
        let partition_val_offset = self.ctx.partition_val_offset.unwrap();

        // Compute base addresses
        let base_offset = self.emit.emit_const_choice((start_g * VLEN) as i64);
        let mut idx_addr = self.emit.emit_alu(Opcode::Add, extra_room_p, base_offset);
        let mut val_addr = self
            .emit
            .emit_alu(Opcode::Add, idx_addr, partition_val_offset);
        let vlen_const = self.emit.emit_const_choice(VLEN as i64);

        // Store all groups
        for g in start_g..end_g {
            let idx_vreg = self.ctx.all_idx[g].unwrap();
            let val_vreg = self.ctx.all_val[g].unwrap();
            if debug {
                eprintln!("[DEBUG emit_partition_stores] g={}: vstore(idx_addr={:?}, idx={:?}), vstore(val_addr={:?}, val={:?})",
                    g, idx_addr, idx_vreg, val_addr, val_vreg);
            }
            // Extra room: indices of group g at word g * VLEN, values at batch_size + g * VLEN
            // (partition_val_offset).
            let idx_word = (g * VLEN) as i64;
            let val_word = (self.config.spec.batch_size + g * VLEN) as i64;
            self.emit.set_next_mem_loc(MemLocation::block(MemRegion::ExtraRoom, idx_word, VLEN as u32));
            self.emit.emit_vstore(idx_addr, idx_vreg);
            self.emit.set_next_mem_loc(MemLocation::block(MemRegion::ExtraRoom, val_word, VLEN as u32));
            self.emit.emit_vstore(val_addr, val_vreg);

            // Increment addresses for next group
            if g < end_g - 1 {
                idx_addr = self.emit.emit_alu(Opcode::Add, idx_addr, vlen_const);
                val_addr = self.emit.emit_alu(Opcode::Add, val_addr, vlen_const);
            }
        }
    }
}

/// Result of [`SsaTickTockKernelBuilder::emit_select_tree`]: the selected node, or (with the top select
/// left out) the top's bit and inputs.
pub(crate) enum SelectTree {
    Node(crate::types::VReg),
    Top { bit: crate::types::VReg, high: crate::types::VReg, low: crate::types::VReg },
}
