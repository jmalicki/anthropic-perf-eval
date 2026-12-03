//! Reuse proved equal scalar address expressions after memory lowering.
//!
//! Only select pure address arithmetic for removal. Rewritten memory consumers
//! retain their original footprints and typed metadata.

use std::collections::{HashMap, HashSet};

use crate::kernel_builder::SsaProgram;
use crate::types::{Engine, Opcode};

use super::graph::SsaGraph;
use super::pure_cse::{protected_registers, supported};
use super::report::{dce_counts, RuleReport};
use super::surgery::{Finished, Surgery};
use super::values::{Address, MemoryLayout, ValueFacts};

fn canonical_address(layout: &MemoryLayout, address: Address) -> Option<(i64, u32)> {
    if let Some(offset) = layout.relative_to_indices(address) {
        return Some((layout.indices_word, offset as u32));
    }
    // Without the tree extent only same-root tree pointers can be compared.
    (address.word == layout.tree_word).then_some((address.word, address.offset as u32))
}

pub(crate) fn apply_address_cse(program: SsaProgram, layout: MemoryLayout) -> Result<(SsaProgram, RuleReport), String> {
    let mut report = RuleReport { rule: "address-cse", ..Default::default() };
    if program.ops.iter().any(|op| {
        matches!(op.opcode, Opcode::Jump | Opcode::CondJump | Opcode::Halt)
            || op.select_choice_parent.is_some()
            || op.earliest_issue.is_some()
            || op.live_out
            || !op.fma_only_deps.is_empty()
            || !op.vselect_only_deps.is_empty()
    }) {
        report.refused =
            Some("requires straight-line emitter SSA before choice expansion and subprogram extraction".into());
        return Ok((program, report));
    }
    if let Err(reason) = Surgery::check(&program) {
        report.refused = Some(reason);
        return Ok((program, report));
    }

    let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
    // A lane of a defined vector must have a unique implicit definer. Assembly
    // groups without their own definition may still share scalar components.
    let mut defined_lanes = HashSet::new();
    for (group, lanes) in &program.vector_group_lanes {
        if graph.def_index(*group).is_some() && lanes.iter().any(|lane| !defined_lanes.insert(*lane)) {
            report.refused = Some("ambiguous vector lane definitions".into());
            return Ok((program, report));
        }
    }
    let facts = ValueFacts::compute(&graph, program.zero_vreg, &layout, &[]);
    let protected = protected_registers(&program);
    let live = graph.live();
    let mut leaders = HashMap::new();
    let mut replacements = Vec::new();
    for (i, op) in program.ops.iter().enumerate() {
        let Some(dest) = op.dest else { continue };
        // Keep the producer and its incoming operands early in SSA order.
        // Vector-group aliases and scheduler temps are outside the explicit rename.
        if !live[i] || !dest.is_scalar() || protected.contains(&dest) {
            continue;
        }
        let Some(key) = facts.address(&graph, dest).and_then(|a| canonical_address(&layout, a)) else { continue };
        match (op.engine, op.opcode) {
            (Engine::Load, Opcode::Load) => {
                leaders.entry(key).or_insert(dest);
            }
            (Engine::Alu, Opcode::Add)
                if supported(op, dest)
                    && op.produces_constant.is_none()
                    && op.vector_const_alternatives.is_none()
                    && !op.packet_address_alternative =>
            {
                let earlier = *leaders.entry(key).or_insert(dest);
                if earlier != dest {
                    replacements.push((i, dest, earlier));
                }
            }
            _ => {}
        }
    }
    if replacements.is_empty() {
        return Ok((program, report));
    }
    let before = dce_counts(&program);
    let mut surgery = Surgery::new(program)?;
    for &(index, old, new) in &replacements {
        surgery.replace_uses(old, new);
        surgery.remove(index);
    }
    match surgery.finish_or_refuse()? {
        Finished::Refused(p, reason) => {
            report.refused = Some(reason);
            Ok((p, report))
        }
        Finished::Done(p, edits) => {
            report.surgery = edits;
            report.sites.insert("duplicate", replacements.len());
            match before.and_then(|before| Ok((before, dce_counts(&p)?))) {
                Ok((before, after)) => report.close(&before, &after),
                Err(e) => report.cost_error = Some(e),
            }
            Ok((p, report))
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::kernel_builder::transform::{interp, tests::clone_program};
    use crate::kernel_builder::SsaEmitContext;
    use crate::types::{MemLocation, MemRegion, Operand, VReg};

    const NODES: usize = 31;
    const BATCH: usize = 16;

    fn finished(e: SsaEmitContext) -> SsaProgram {
        SsaProgram {
            ops: e.ops,
            vreg_def: e.vreg_def,
            vreg_count: e.next_vreg_id,
            const_alternatives: e.const_alternatives,
            zero_vreg: e.zero_vreg,
            vector_group_lanes: e.vector_group_lanes,
        }
    }

    fn load_header_word(e: &mut SsaEmitContext, word: i64) -> VReg {
        let at = e.emit_const_choice(word);
        e.set_next_mem_loc(MemLocation::word(MemRegion::Header, word));
        e.emit_load(at)
    }

    fn fixture(clobber: bool, aliases: bool) -> (SsaProgram, VReg, VReg) {
        let mut e = SsaEmitContext::new();
        let zero = e.reserve_zero_vreg();
        e.set_next_mem_loc(MemLocation::block(MemRegion::Header, 0, 8));
        let header = e.emit_vload(zero);
        let lanes = e.decompose_vector(header);
        let indices = lanes[5];
        let values = lanes[6];
        let cross = e.emit_const_choice(BATCH as i64 + 2);
        let first = e.emit_alu(Opcode::Add, indices, cross);
        e.set_next_mem_loc(MemLocation::word(MemRegion::Values, 2));
        let one = e.emit_load(first);
        e.set_next_mem_loc(MemLocation::word(MemRegion::Indices, 0));
        e.emit_store(indices, one);
        let next_values = if clobber {
            let at = e.emit_const_choice(6);
            let other = e.emit_const_choice(90);
            e.set_next_mem_loc(MemLocation::word(MemRegion::Header, 6));
            e.emit_store(at, other);
            load_header_word(&mut e, 6)
        } else {
            values
        };
        let two = e.emit_const_choice(2);
        let later = e.emit_alu(Opcode::Add, two, next_values);
        // When the scalar is a member of an assembled vector, the vector's
        // implicit lane uses are outside Surgery's explicit rename.
        let later_read = if aliases {
            let vector = e.fresh_vector();
            e.vector_group_lanes.insert(vector, vec![later; 8]);
            let off = e.emit_const_choice(8);
            let out = e.emit_alu(Opcode::Add, indices, off);
            e.set_next_mem_loc(MemLocation::block(MemRegion::Indices, 8, 8));
            e.emit_vstore(out, vector);
            one
        } else {
            if !clobber {
                e.set_next_mem_loc(MemLocation::word(MemRegion::Values, 2));
            }
            e.emit_load(later)
        };
        let off = e.emit_const_choice(1);
        let out = e.emit_alu(Opcode::Add, indices, off);
        e.set_next_mem_loc(MemLocation::word(MemRegion::Indices, 1));
        e.emit_store(out, later_read);
        (finished(e), first, later)
    }

    #[test]
    fn equal_cross_region_addresses_share_with_both_header_sizes() {
        let layout = MemoryLayout::problem_with_tree(NODES, BATCH);
        let (program, first, later) = fixture(false, false);
        let (result, report) = apply_address_cse(clone_program(&program), layout).unwrap();
        assert_eq!(report.n_sites(), 1);
        assert!(!result.vreg_def.contains_key(&later));
        assert_eq!(
            result.ops.iter().filter(|op| op.opcode == Opcode::Load && op.srcs == [Operand::VReg(first)]).count(),
            2
        );
        for tree in [7, 8] {
            let indices = tree + NODES;
            let values = indices + BATCH;
            let mut before: Vec<u32> = (0..128).collect();
            before[4..7].copy_from_slice(&[tree as u32, indices as u32, values as u32]);
            let mut after = before.clone();
            interp::run(&program, &mut before).unwrap();
            interp::run(&result, &mut after).unwrap();
            assert_eq!(before, after);
            assert_eq!(&after[indices..indices + 2], &[(values + 2) as u32; 2]);
        }
    }

    #[test]
    fn header_reload_after_clobber_has_no_canonical_address() {
        let (program, _, later) = fixture(true, false);
        let (result, report) = apply_address_cse(program, MemoryLayout::problem_with_tree(NODES, BATCH)).unwrap();
        assert_eq!(report.n_sites(), 0);
        assert!(result.vreg_def.contains_key(&later));
        let indices = 7 + NODES;
        let mut memory: Vec<u32> = (0..128).collect();
        memory[4..7].copy_from_slice(&[7, indices as u32, (indices + BATCH) as u32]);
        interp::run(&result, &mut memory).unwrap();
        assert_eq!(memory[indices + 1], 92);
    }

    #[test]
    fn an_implicit_assembly_lane_is_not_removed() {
        let (program, _, later) = fixture(false, true);
        let (result, report) = apply_address_cse(program, MemoryLayout::problem_with_tree(NODES, BATCH)).unwrap();
        assert_eq!(report.n_sites(), 0);
        assert!(result.vreg_def.contains_key(&later));
    }

    #[test]
    fn normalization_uses_word_arithmetic_and_requires_the_tree_extent() {
        let layout = MemoryLayout::problem_with_tree(NODES, BATCH);
        let index = Address { word: layout.indices_word, offset: 2 };
        let value = Address { word: layout.values_word, offset: (2u32.wrapping_sub(BATCH as u32)).into() };
        let tree = Address { word: layout.tree_word, offset: (NODES + 2) as i64 };
        assert_eq!(canonical_address(&layout, index), canonical_address(&layout, value));
        assert_eq!(canonical_address(&layout, index), canonical_address(&layout, tree));
        assert_ne!(canonical_address(&layout, tree), canonical_address(&MemoryLayout::problem(BATCH), tree));
    }
}
