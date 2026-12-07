//! CSE (Common Subexpression Elimination) groups for SelectChoice shared SUB.
//!
//! Multiple SelectChoice ops with the same (true_val, false_val) can share one SUB
//! that computes sub_temp = true_val - false_val. This module identifies such groups
//! and provides the structure for the CP-SAT shared-SUB model.

use std::collections::HashMap;

use crate::types::{Opcode, Operand, SsaOp, VReg, VRegWidth};

/// Maximum VReg ID that can be produced by normal emission (SsaEmitContext::next_vreg_id).
/// CSE sub_temp IDs are allocated above this via [cse_sub_temp_base], so this constant
/// documents the upper bound of the "normal" ID space for clarity; the allocator
/// guarantees no collision without relying on this limit.
pub const EMIT_VREG_ID_MAX: u32 = 0x1000000 - 1;

/// Returns the maximum VReg id that appears in any op (dest, srcs, delta_vreg, sub_temp_vreg).
/// Used to allocate CSE sub_temp IDs above all emission IDs.
fn max_vreg_id_in_ops(ops: &[SsaOp]) -> u32 {
    let mut max = 0u32;
    for op in ops {
        if let Some(d) = op.dest {
            max = max.max(d.id);
        }
        for src in &op.srcs {
            if let Operand::VReg(v) = src {
                max = max.max(v.id);
            }
        }
        if let Some(v) = op.delta_vreg {
            max = max.max(v.id);
        }
        if let Some(v) = op.sub_temp_vreg {
            max = max.max(v.id);
        }
    }
    max
}

/// Allocates a base ID for CSE group sub_temp VRegs so they do not collide with normal
/// emission VReg IDs. Returns `max_vreg_id_in_ops(ops) + 1`. Panics if the range
/// `[base, base + num_groups)` would overflow u32.
fn cse_sub_temp_base(ops: &[SsaOp], num_groups: usize) -> u32 {
    let max_emit = max_vreg_id_in_ops(ops);
    let base = max_emit.saturating_add(1);
    // Avoid silent truncation: num_groups must fit in u32
    let num_groups_u: u32 =
        num_groups.try_into().unwrap_or_else(|_| panic!("num_groups exceeds u32::MAX: num_groups={}", num_groups));
    // Ensure last allocated id (base + num_groups - 1) fits in u32
    assert!(
        num_groups_u == 0 || base <= u32::MAX - (num_groups_u - 1),
        "CSE sub_temp ID range would overflow: base={} num_groups={}",
        base,
        num_groups
    );
    base
}

/// One CSE group: SelectChoice ops sharing the same (true_val, false_val).
#[derive(Debug, Clone)]
pub struct CseGroup {
    /// true_val operand (srcs[1] of SelectChoice)
    pub true_val: VReg,
    /// false_val operand (srcs[2] of SelectChoice)
    pub false_val: VReg,
    /// Op indices in the ops slice (consumers)
    pub consumer_indices: Vec<usize>,
    /// Op index that defines true_val, if unique
    pub producer_true_idx: Option<usize>,
    /// Op index that defines false_val, if unique
    pub producer_false_idx: Option<usize>,
    /// True when true_val or false_val has no single producer (multi-def/phi).
    /// Per-lane dependency construction (Section 5.4) must use conservative
    /// handling when this is true; do not unwrap producer_true_idx/producer_false_idx.
    pub complex_phi: bool,
    /// Allocated VReg for the shared sub_temp (sub_temp = true_val - false_val)
    pub sub_temp_vreg: VReg,
}

#[cfg(feature = "cpsat")]
impl CseGroup {
    /// Resolve both vector operands to all local definitions of their scratch words.
    /// An assembled vector has one scalar definition per lane, and a segment live-in
    /// may have no local definition.
    pub(crate) fn input_producers(
        &self,
        definitions: &HashMap<VReg, usize>,
        aliases: &crate::kernel_builder::round_budget::ScratchAliases,
    ) -> Vec<usize> {
        let mut producers: Vec<_> = [&self.true_val, &self.false_val]
            .into_iter()
            .flat_map(|value| aliases.resolve(value))
            .filter_map(|owner| definitions.get(owner).copied())
            .collect();
        producers.sort_unstable();
        producers.dedup();
        producers
    }
}

/// Project shared SUB indices to a rewritten SSA order. Group order and
/// temporary VRegs identify the corresponding solver results.
pub(crate) fn remap_cse_indices(groups: &mut Vec<CseGroup>, old_to_new: &[Option<usize>]) -> Result<(), String> {
    let remap = |old: usize| {
        old_to_new
            .get(old)
            .copied()
            .flatten()
            .ok_or_else(|| format!("shared SUB references removed SSA op at index {old}"))
    };
    let mut remapped = groups.clone();
    for group in &mut remapped {
        for index in &mut group.consumer_indices {
            *index = remap(*index)?;
        }
        group.producer_true_idx = group.producer_true_idx.map(remap).transpose()?;
        group.producer_false_idx = group.producer_false_idx.map(remap).transpose()?;
    }
    *groups = remapped;
    Ok(())
}

/// Result from CP-SAT for one CSE group (Phase A: no sub_shift).
#[derive(Debug, Clone, Default)]
pub struct CseGroupResult {
    /// At least one consumer chose FMA
    pub sub_active: bool,
    /// Cycle when the shared SUB runs (only meaningful when sub_active)
    pub sub_cycle: i32,
}

/// Build CSE groups from SelectChoice ops.
///
/// Groups ops by (true_val, false_val) for SelectChoice ops that have sub_temp_vreg
/// and no delta_vreg (FMA path without precomputed delta). Excludes delta-path SelectChoices.
///
/// Returns groups in deterministic order. Each group gets a unique sub_temp_vreg.
pub fn build_cse_groups(ops: &[SsaOp]) -> Vec<CseGroup> {
    // Build vreg -> op index (defining op)
    let vreg_def: HashMap<VReg, usize> =
        ops.iter().enumerate().filter_map(|(idx, op)| op.dest.map(|d| (d, idx))).collect();

    // Group SelectChoice ops by (true_val, false_val)
    // Only include: Opcode::SelectChoice, sub_temp_vreg.is_some(), delta_vreg.is_none()
    // Ordered map: sub_temp VReg ids are handed out in iteration order below, and they must be
    // the same on every run (they break ties in address assignment).
    let mut key_to_indices: std::collections::BTreeMap<(VReg, VReg), Vec<usize>> = std::collections::BTreeMap::new();

    for (idx, op) in ops.iter().enumerate() {
        if op.opcode != Opcode::SelectChoice {
            continue;
        }
        if op.sub_temp_vreg.is_none() || op.delta_vreg.is_some() {
            continue;
        }
        if op.srcs.len() < 3 {
            continue;
        }
        let true_val = match op.srcs[1].as_vreg() {
            Some(v) => v,
            None => continue,
        };
        let false_val = match op.srcs[2].as_vreg() {
            Some(v) => v,
            None => continue,
        };
        key_to_indices.entry((true_val, false_val)).or_default().push(idx);
    }

    // Allocate CSE sub_temp IDs above all emission VReg IDs to avoid collision
    let num_groups = key_to_indices.len();
    let base = cse_sub_temp_base(ops, num_groups);

    // Convert to Vec<CseGroup> with allocated sub_temp_vreg per group.
    // Phase 1 validation: detect None for producer_true_idx/producer_false_idx (multi-def/phi)
    // and tag the group as complex_phi; use conservative dependency handling in the model.
    let mut groups = Vec::with_capacity(num_groups);
    for (g, ((true_val, false_val), consumer_indices)) in key_to_indices.into_iter().enumerate() {
        let producer_true_idx = vreg_def.get(&true_val).copied();
        let producer_false_idx = vreg_def.get(&false_val).copied();
        let complex_phi = producer_true_idx.is_none() || producer_false_idx.is_none();
        if complex_phi {
            eprintln!(
                "CSE group (true_val={:?}, false_val={:?}): operands have multiple producers or no single def (multi-def/phi); \
                 resolving their scratch-lane producers in the model",
                true_val, false_val
            );
        }
        let sub_temp_vreg = VReg { id: base + g as u32, width: VRegWidth::Vector };
        groups.push(CseGroup {
            true_val,
            false_val,
            consumer_indices,
            producer_true_idx,
            producer_false_idx,
            complex_phi,
            sub_temp_vreg,
        });
    }
    groups.sort_by_key(|g| (g.true_val, g.false_val));
    groups
}
