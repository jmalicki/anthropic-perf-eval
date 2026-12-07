//! Reuse proved equal scalar address expressions after memory lowering.
//!
//! Only select pure address arithmetic for removal. Rewritten memory consumers
//! retain their original footprints and typed metadata.

use std::collections::{BTreeMap, HashMap, HashSet};

use crate::kernel_builder::SsaProgram;
use crate::types::{Engine, Opcode, Operand, VReg};

use super::graph::SsaGraph;
use super::pure_cse::{protected_registers, supported};
use super::report::{dce_counts, RuleReport};
use super::surgery::{Finished, Stamp, Surgery};
use super::values::{Address, MemoryLayout, ValueFacts};

fn canonical_address(layout: &MemoryLayout, address: Address) -> Option<(i64, u32)> {
    if let Some(offset) = layout.relative_to_indices(address) {
        return Some((layout.indices_word, offset as u32));
    }
    // Without the tree extent only same-root tree pointers can be compared.
    (address.word == layout.tree_word).then_some((address.word, address.offset as u32))
}

/// Equal values can be interchanged only when consumers still follow
/// exactly the same potentially failing ancestors.
pub(super) fn can_reuse_address(
    graph: &SsaGraph,
    facts: &ValueFacts,
    layout: &MemoryLayout,
    removed: usize,
    retained: usize,
    zero: Option<VReg>,
) -> bool {
    address_difference_is_total(graph, facts, layout, removed, retained, zero)
        && address_difference_is_total(graph, facts, layout, retained, removed, zero)
}

fn address_difference_is_total(
    graph: &SsaGraph,
    facts: &ValueFacts,
    layout: &MemoryLayout,
    checked: usize,
    other: usize,
    zero: Option<VReg>,
) -> bool {
    let mut common = HashSet::new();
    let mut pending = vec![other];
    while let Some(index) = pending.pop() {
        if common.insert(index) {
            // Optional choice inputs are not mandatory ancestors.
            if !matches!(graph.ops[index].opcode, Opcode::ConstChoice | Opcode::SelectChoice) {
                for operand in &graph.ops[index].srcs {
                    if let Some(value) = operand.as_vreg() {
                        address_definers(graph, value, &mut pending);
                    }
                }
            }
        }
    }
    pending.push(checked);
    while let Some(index) = pending.pop() {
        if !common.insert(index) {
            continue;
        }
        let op = &graph.ops[index];
        if !address_ancestry_is_total(graph, facts, layout, index, zero) {
            return false;
        }
        for value in op.reads().chain(op.delta_vreg).chain(op.keep_live.iter().flatten().copied()) {
            address_definers(graph, value, &mut pending);
        }
        // Constant ALU encodings reference numeric tags, not VRegs. CP-SAT
        // picks the first tagged op, while greedy can use another ready scalar
        // producer. DCE can also change which tag occurs first. Reject any
        // ambiguous producer without a typed proof of the tagged word.
        // CP-SAT may also name a uniform broadcast by its first lane.
        for dependency in op.const_alternatives.iter().flatten().flat_map(|encoding| encoding.dependencies()) {
            let mut found = false;
            for (i, candidate) in
                graph.ops.iter().enumerate().filter(|(_, candidate)| candidate.produces_constant == Some(dependency))
            {
                let proven = match (candidate.engine, candidate.opcode, candidate.dest) {
                    (Engine::Load, Opcode::Const | Opcode::ConstChoice, Some(dest)) => {
                        dest.is_scalar() && graph.const_value(dest) == Some(dependency)
                    }
                    (Engine::Valu, Opcode::Vbroadcast, Some(dest)) => {
                        supported(candidate, dest)
                            && graph.broadcast_source(dest).and_then(|source| graph.const_value(source))
                                == Some(dependency)
                    }
                    _ => false,
                };
                if !proven {
                    return false;
                }
                pending.push(i);
                found = true;
            }
            if !found && !(dependency == 0 && zero.is_some()) {
                return false;
            }
        }
    }
    true
}

fn address_definers(graph: &SsaGraph, value: VReg, pending: &mut Vec<usize>) {
    if let Some(index) = graph.def_index(value) {
        pending.push(index);
    } else if let Some((vector, _)) = graph.element_of(value) {
        pending.extend(graph.def_index(vector));
    } else if let Some(lanes) = graph.group_lanes(value) {
        pending.extend(lanes.iter().filter_map(|&lane| graph.def_index(lane)));
    }
}

fn address_ancestry_is_total(
    graph: &SsaGraph,
    facts: &ValueFacts,
    layout: &MemoryLayout,
    index: usize,
    zero: Option<VReg>,
) -> bool {
    let op = &graph.ops[index];
    if op.trace_id.is_some() || op.keep_live.is_some() || op.live_out {
        return false;
    }
    let Some(dest) = op.dest else { return false };
    match (op.engine, op.opcode, op.srcs.as_slice()) {
        (Engine::Load, Opcode::Const | Opcode::ConstChoice, [Operand::Imm(value)]) => {
            graph.const_value(dest) == Some(*value)
        }
        (Engine::Load, Opcode::Load, [Operand::VReg(pointer)]) => {
            dest.is_scalar() && facts.value(graph, *pointer).is_some_and(|word| (0..7).contains(&word))
        }
        (Engine::Load, Opcode::Load, [Operand::Imm(0)]) => dest.is_scalar() && zero.is_some(),
        (Engine::Load, Opcode::Vload, _) => {
            // The shorter ABI supplies seven header words. The extent must
            // guarantee the eighth physical word before treating this read as total.
            dest.is_vector()
                && (layout.batch_size > 0 || layout.n_nodes.is_some_and(|n| n > 0))
                && facts.is_entry_header_vload(index)
        }
        _ => supported(op, dest),
    }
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
    let facts = ValueFacts::compute_for_address_cse(&graph, program.zero_vreg, &layout);
    let protected = protected_registers(&program);
    let assembled_lanes: HashSet<_> = program
        .vector_group_lanes
        .iter()
        .filter(|(group, _)| graph.def_index(**group).is_none())
        .flat_map(|(_, lanes)| lanes.iter().copied())
        .collect();
    let scratch_temps: HashSet<_> = program.ops.iter().filter_map(|op| op.sub_temp_vreg).collect();
    let live = graph.live();
    let mut leaders = HashMap::new();
    let mut replacements = Vec::new();
    let mut assembled_members = HashMap::new();
    let mut promotions = BTreeMap::new();
    for (i, op) in program.ops.iter().enumerate() {
        let Some(dest) = op.dest else { continue };
        // A directly defined member of an assembled vector can supply later
        // uses. Keep the member and its implicit assembly reader intact.
        let protected_dest = protected.contains(&dest);
        let assembled_supplier =
            assembled_lanes.contains(&dest) && graph.element_of(dest).is_none() && !scratch_temps.contains(&dest);
        if !live[i] || !dest.is_scalar() || (protected_dest && !assembled_supplier) {
            continue;
        }
        let Some(key) = facts.address(&graph, dest).and_then(|a| canonical_address(&layout, a)) else { continue };
        match (op.engine, op.opcode) {
            (Engine::Load, Opcode::Load) => {
                leaders.entry(key).or_insert(dest);
            }
            (Engine::Alu, Opcode::Add) | (Engine::Flow, Opcode::AddImm)
                if supported(op, dest)
                    && op.produces_constant.is_none()
                    && op.vector_const_alternatives.is_none()
                    && !op.packet_address_alternative =>
            {
                let earlier = *leaders.entry(key).or_insert(dest);
                if earlier == dest {
                    continue;
                }
                if assembled_supplier
                    && graph.readers(i).iter().any(|&reader| {
                        matches!(graph.ops[reader].opcode, Opcode::Vstore)
                            && graph.ops[reader].srcs.get(1).is_some_and(|payload| {
                                payload
                                    .as_vreg()
                                    .and_then(|v| graph.group_lanes(v))
                                    .is_some_and(|lanes| lanes.contains(&dest))
                            })
                    })
                {
                    assembled_members.entry(earlier).or_insert((i, dest));
                }
                if !protected_dest {
                    let earlier_index = graph.def_index(earlier).expect("scalar leader has a direct definition");
                    if !can_reuse_address(&graph, &facts, &layout, i, earlier_index, program.zero_vreg) {
                        continue;
                    }
                    replacements.push((i, dest, earlier));
                    if let Some(&(member_index, member)) = assembled_members.get(&earlier) {
                        let definition = &program.ops[earlier_index];
                        let stages_through_member = graph.readers(i).iter().any(|&reader| {
                            matches!(graph.ops[reader].opcode, Opcode::Vstore)
                                && graph.ops[reader].srcs.first() == Some(&Operand::VReg(dest))
                        });
                        // Earlier standalone ALU code can write the assembly lane at its
                        // original SSA position. Only offer this longer-lived binding for
                        // a class supplying both a packed payload and a later store address.
                        if stages_through_member
                            && !protected.contains(&earlier)
                            && (definition.engine, definition.opcode) == (Engine::Alu, Opcode::Add)
                            && can_reuse_address(
                                &graph,
                                &facts,
                                &layout,
                                member_index,
                                earlier_index,
                                program.zero_vreg,
                            )
                        {
                            promotions.entry(earlier_index).or_insert((earlier, member_index, member));
                        }
                    }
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
    for (&index, &(old, member_index, member)) in &promotions {
        let mut replacement = surgery.ops()[index].clone();
        let stamp = Stamp::of(&replacement);
        replacement.dest = Some(member);
        surgery.insert_before(index, replacement, &stamp);
        surgery.replace_uses(old, member);
        surgery.remove(index);
        surgery.remove(member_index);
    }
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
            if !promotions.is_empty() {
                report.sites.insert("assembled address binding", promotions.len());
            }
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
    use crate::types::{ConstEncoding, MemLocation, MemRegion, Operand, VReg};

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
        fixture_with_immediates(clobber, aliases, false, false)
    }

    fn fixture_with_immediates(
        clobber: bool,
        aliases: bool,
        first_imm: bool,
        later_imm: bool,
    ) -> (SsaProgram, VReg, VReg) {
        let mut e = SsaEmitContext::new();
        let zero = e.reserve_zero_vreg();
        e.set_next_mem_loc(MemLocation::block(MemRegion::Header, 0, 8));
        let header = e.emit_vload(zero);
        let lanes = e.decompose_vector(header);
        let indices = lanes[5];
        let values = lanes[6];
        let first = if first_imm {
            e.emit_add_imm(indices, BATCH as i64 + 2)
        } else {
            let cross = e.emit_const_choice(BATCH as i64 + 2);
            e.emit_alu(Opcode::Add, indices, cross)
        };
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
        let later = if later_imm {
            e.emit_add_imm(next_values, 2)
        } else {
            let two = e.emit_const_choice(2);
            e.emit_alu(Opcode::Add, two, next_values)
        };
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
        for (first_imm, later_imm) in [(false, false), (true, false), (false, true), (true, true)] {
            let (program, first, later) = fixture_with_immediates(false, false, first_imm, later_imm);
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
    }

    #[test]
    fn header_reload_after_clobber_has_no_canonical_address() {
        for later_imm in [false, true] {
            let (program, _, later) = fixture_with_immediates(true, false, false, later_imm);
            let (result, report) = apply_address_cse(program, MemoryLayout::problem_with_tree(NODES, BATCH)).unwrap();
            assert_eq!(report.n_sites(), 0);
            assert!(result.vreg_def.contains_key(&later));
            let indices = 7 + NODES;
            let mut memory: Vec<u32> = (0..128).collect();
            memory[4..7].copy_from_slice(&[7, indices as u32, (indices + BATCH) as u32]);
            interp::run(&result, &mut memory).unwrap();
            assert_eq!(memory[indices + 1], 92);
        }
    }

    #[test]
    fn an_implicit_assembly_lane_is_not_removed() {
        let (program, _, later) = fixture(false, true);
        let (result, report) = apply_address_cse(program, MemoryLayout::problem_with_tree(NODES, BATCH)).unwrap();
        assert_eq!(report.n_sites(), 0);
        assert!(result.vreg_def.contains_key(&later));
    }

    #[test]
    fn a_live_assembled_lane_supplies_a_later_address() {
        let mut e = SsaEmitContext::new();
        let indices = load_header_word(&mut e, 5);
        let (packet, lanes) = e.fresh_vector_group();
        let offset = e.emit_const_choice(16);
        let four = e.emit_const_choice(4);
        let earlier = e.emit_alu(Opcode::Add, indices, four);
        e.emit_alu_into(Opcode::Add, earlier, offset, lanes[0]);
        for lane in &lanes[1..] {
            e.emit_alu_into(Opcode::Add, indices, four, *lane);
        }
        e.set_next_mem_loc(MemLocation::block(MemRegion::Indices, 0, 8));
        e.emit_vstore(indices, packet);

        let twenty = e.emit_const_choice(20);
        let duplicate = e.emit_alu(Opcode::Add, indices, twenty);
        e.set_next_mem_loc(MemLocation::word(MemRegion::Values, 4));
        e.emit_store(duplicate, earlier);
        let program = finished(e);
        let (result, report) = apply_address_cse(clone_program(&program), MemoryLayout::problem(BATCH)).unwrap();
        assert_eq!(report.n_sites(), 1);
        assert!(result.vreg_def.contains_key(&lanes[0]));
        assert!(!result.vreg_def.contains_key(&duplicate));
        assert_eq!(result.vector_group_lanes[&packet], lanes);
        assert!(result
            .ops
            .iter()
            .any(|op| op.opcode == Opcode::Store && op.srcs == [Operand::VReg(lanes[0]), Operand::VReg(earlier),]));
        for header in [7, 8] {
            let indices = header + NODES;
            let mut before: Vec<u32> = (0..128).collect();
            before[4..7].copy_from_slice(&[header as u32, indices as u32, (indices + BATCH) as u32]);
            let mut after = before.clone();
            interp::run(&program, &mut before).unwrap();
            interp::run(&result, &mut after).unwrap();
            assert_eq!(before, after);
        }
    }

    #[test]
    fn an_early_address_definition_can_write_the_required_vstore_payload_lane() {
        let mut e = SsaEmitContext::new();
        let indices = load_header_word(&mut e, 5);
        let sixteen = e.emit_const_choice(16);
        let early = e.emit_alu(Opcode::Add, indices, sixteen);
        e.set_next_mem_loc(MemLocation::block(MemRegion::Values, 0, 8));
        let initial = e.emit_vload(early);

        let (packet, lanes) = e.fresh_vector_group();
        let four = e.emit_const_choice(4);
        let twelve = e.emit_const_choice(12);
        let chain = e.emit_alu(Opcode::Add, indices, twelve);
        e.emit_alu_into(Opcode::Add, chain, four, lanes[0]);
        for lane in &lanes[1..] {
            e.emit_alu_into(Opcode::Add, indices, four, *lane);
        }
        e.set_next_mem_loc(MemLocation::block(MemRegion::Indices, 0, 8));
        e.emit_vstore(indices, packet);

        let duplicate = e.emit_alu(Opcode::Add, chain, four);
        e.set_next_mem_loc(MemLocation::block(MemRegion::Values, 0, 8));
        e.emit_vstore(duplicate, initial);
        let program = finished(e);
        let (result, report) = apply_address_cse(clone_program(&program), MemoryLayout::problem(BATCH)).unwrap();
        assert_eq!(report.sites.get("assembled address binding"), Some(&1));
        assert!(!result.vreg_def.contains_key(&early));
        assert!(!result.vreg_def.contains_key(&duplicate));
        assert_eq!(result.vector_group_lanes[&packet], lanes);
        let member = lanes[0];
        assert!(result.ops.iter().any(|op| op.opcode == Opcode::Vload && op.srcs == [Operand::VReg(member)]));
        assert!(result
            .ops
            .iter()
            .any(|op| op.opcode == Opcode::Vstore && op.srcs == [Operand::VReg(member), Operand::VReg(initial),]));
        for header in [7, 8] {
            let indices = header + NODES;
            let mut before: Vec<u32> = (0..128).collect();
            before[4..7].copy_from_slice(&[header as u32, indices as u32, (indices + BATCH) as u32]);
            let mut after = before.clone();
            interp::run(&program, &mut before).unwrap();
            interp::run(&result, &mut after).unwrap();
            assert_eq!(before, after);
        }
    }

    fn absorbing_fault(e: &mut SsaEmitContext, fault: Opcode, input: VReg, offset: VReg) -> (VReg, VReg) {
        let error = match fault {
            Opcode::Div => {
                let one = e.emit_const_choice(1);
                e.emit_alu(Opcode::Div, one, input)
            }
            Opcode::Load => e.emit_load(input),
            Opcode::Vload => {
                let values = e.emit_vload(input);
                e.decompose_vector(values)[0]
            }
            _ => unreachable!(),
        };
        let zero = e.emit_const_choice(0);
        let discarded = e.emit_alu(Opcode::And, error, zero);
        (e.emit_alu(Opcode::Add, discarded, offset), error)
    }

    #[test]
    fn a_potentially_failing_address_operand_cannot_be_dropped() {
        for fault in [Opcode::Div, Opcode::Load, Opcode::Vload] {
            let mut e = SsaEmitContext::new();
            let indices = load_header_word(&mut e, 5);
            let input = load_header_word(&mut e, 0);
            let sixteen = e.emit_const_choice(16);
            let early = e.emit_alu(Opcode::Add, indices, sixteen);
            e.set_next_mem_loc(MemLocation::word(MemRegion::Values, 0));
            let payload = e.emit_load(early);

            let (dynamic_offset, _) = absorbing_fault(&mut e, fault, input, sixteen);
            let late = e.emit_alu(Opcode::Add, indices, dynamic_offset);
            e.set_next_mem_loc(MemLocation::word(MemRegion::Values, 0));
            e.emit_store(late, payload);

            let (result, report) = apply_address_cse(finished(e), MemoryLayout::problem(BATCH)).unwrap();
            assert_eq!(report.n_sites(), 0, "{fault:?}");
            assert!(result.vreg_def.contains_key(&late), "{fault:?}");
            assert!(result.ops.iter().any(|op| op.opcode == Opcode::Store && op.srcs[0] == Operand::VReg(late)));
        }
    }

    #[test]
    fn entry_header_vector_has_a_total_read_when_layout_supplies_the_eighth_word() {
        for batch in [0, BATCH] {
            let mut e = SsaEmitContext::new();
            let zero = e.reserve_zero_vreg();
            e.set_next_mem_loc(MemLocation::block(MemRegion::Header, 0, 8));
            let header = e.emit_vload(zero);
            let in_vector = e.decompose_vector(header)[5];
            let in_scalar = load_header_word(&mut e, 5);
            let sixteen = e.emit_const_choice(16);
            let early = e.emit_alu(Opcode::Add, in_vector, sixteen);
            e.set_next_mem_loc(MemLocation::word(MemRegion::Indices, 16));
            let value = e.emit_load(early);
            let late = e.emit_alu(Opcode::Add, in_scalar, sixteen);
            e.set_next_mem_loc(MemLocation::word(MemRegion::Indices, 16));
            e.emit_store(late, value);
            let (result, report) = apply_address_cse(finished(e), MemoryLayout::problem(batch)).unwrap();
            assert_eq!(report.n_sites(), usize::from(batch != 0));
            assert_eq!(result.vreg_def.contains_key(&late), batch == 0);
        }
    }

    #[test]
    fn an_existing_address_cannot_add_a_potentially_failing_dependency() {
        for fault in [Opcode::Div, Opcode::Load, Opcode::Vload] {
            let mut e = SsaEmitContext::new();
            let indices = load_header_word(&mut e, 5);
            let input = load_header_word(&mut e, 0);
            let sixteen = e.emit_const_choice(16);
            let (dynamic_offset, _) = absorbing_fault(&mut e, fault, input, sixteen);
            let (packet, lanes) = e.fresh_vector_group();
            e.emit_alu_into(Opcode::Add, indices, dynamic_offset, lanes[0]);
            for lane in &lanes[1..] {
                e.emit_alu_into(Opcode::Add, indices, sixteen, *lane);
            }
            e.set_next_mem_loc(MemLocation::block(MemRegion::Indices, 0, 8));
            e.emit_vstore(indices, packet);

            let late = e.emit_alu(Opcode::Add, indices, sixteen);
            e.set_next_mem_loc(MemLocation::word(MemRegion::Indices, 16));
            e.emit_store(late, sixteen);
            let (result, report) = apply_address_cse(finished(e), MemoryLayout::problem(BATCH)).unwrap();
            assert_eq!(report.n_sites(), 0, "{fault:?}");
            assert!(result.ops.iter().any(|op| op.opcode == Opcode::Store && op.srcs[0] == Operand::VReg(late)));
        }
    }

    #[test]
    fn the_packet_store_must_still_follow_a_potentially_failing_member() {
        for fault in [Opcode::Div, Opcode::Load, Opcode::Vload] {
            for another_user in [false, true] {
                let mut e = SsaEmitContext::new();
                let indices = load_header_word(&mut e, 5);
                let input = load_header_word(&mut e, 0);
                let sixteen = e.emit_const_choice(16);
                let early = e.emit_alu(Opcode::Add, indices, sixteen);
                e.set_next_mem_loc(MemLocation::block(MemRegion::Values, 0, 8));
                let initial = e.emit_vload(early);
                let (dynamic_offset, error) = absorbing_fault(&mut e, fault, input, sixteen);
                let (packet, lanes) = e.fresh_vector_group();
                e.emit_alu_into(Opcode::Add, indices, dynamic_offset, lanes[0]);
                for lane in &lanes[1..] {
                    e.emit_alu_into(Opcode::Add, indices, sixteen, *lane);
                }
                e.set_next_mem_loc(MemLocation::block(MemRegion::Indices, 0, 8));
                e.emit_vstore(indices, packet);

                let duplicate = e.emit_alu(Opcode::Add, indices, sixteen);
                e.set_next_mem_loc(MemLocation::block(MemRegion::Values, 0, 8));
                e.emit_vstore(duplicate, initial);
                if another_user {
                    e.set_next_mem_loc(MemLocation::word(MemRegion::Indices, 0));
                    e.emit_store(indices, error);
                }
                let original = finished(e);
                let (result, report) =
                    apply_address_cse(clone_program(&original), MemoryLayout::problem(BATCH)).unwrap();
                assert!(report.sites.get("assembled address binding").is_none(), "{fault:?}");
                let graph = SsaGraph::new(&result.ops, &result.vector_group_lanes);
                assert_eq!(graph.def_op(lanes[0]).unwrap().srcs[1], Operand::VReg(dynamic_offset));
                assert!(result.vreg_def.contains_key(&early));
                assert!(result.ops.iter().any(|op| op.opcode == fault));

                for header in [7, 8] {
                    let indices = header + NODES;
                    let mut memory: Vec<u32> = (0..128).collect();
                    memory[4..7].copy_from_slice(&[header as u32, indices as u32, (indices + BATCH) as u32]);
                    memory[0] = if fault == Opcode::Div { 0 } else { 128 };
                    let (mut before, mut after) = (memory.clone(), memory.clone());
                    for (program, actual) in [(&original, &mut before), (&result, &mut after)] {
                        let error = interp::run(program, actual).unwrap_err();
                        assert!(error.contains(if fault == Opcode::Div {
                            "division by zero"
                        } else {
                            "outside memory"
                        }));
                    }
                    assert_eq!(before, memory);
                    assert_eq!(after, memory);
                }
            }
        }
    }

    #[test]
    fn an_untyped_numeric_tag_cannot_hide_a_faulting_assembly_dependency() {
        for nominal in [0, 2] {
            for mixed_tag in [false, true] {
                let mut e = SsaEmitContext::new();
                e.reserve_zero_vreg();
                let indices = load_header_word(&mut e, 5);
                let input = load_header_word(&mut e, 0);
                let one = e.emit_const_choice(1);
                let sixteen = e.emit_const_choice(16);
                let early = e.emit_alu(Opcode::Add, indices, sixteen);
                e.set_next_mem_loc(MemLocation::block(MemRegion::Values, 0, 8));
                let initial = e.emit_vload(early);

                if mixed_tag {
                    let (offset, _) = absorbing_fault(&mut e, Opcode::Div, input, one);
                    let tag = if nominal == 0 {
                        e.emit_alu(Opcode::Sub, offset, one)
                    } else {
                        e.emit_alu(Opcode::Add, offset, one)
                    };
                    e.ops.last_mut().unwrap().produces_constant = Some(nominal);
                    let other_store = e.emit_const_choice(0);
                    e.set_next_mem_loc(MemLocation::word(MemRegion::Header, 0));
                    e.emit_store(other_store, tag);
                }
                if nominal != 0 {
                    let literal = e.emit_const_choice(nominal);
                    let uniform = e.emit_vbroadcast(literal);
                    e.set_next_mem_loc(MemLocation::block(MemRegion::Indices, 0, 8));
                    e.emit_vstore(indices, uniform);
                }
                let derived = e.emit_const_choice(nominal + 1);
                if nominal == 0 {
                    let derived_id = e.vreg_def[&derived];
                    let derived = e.ops.iter_mut().find(|op| op.id == derived_id).unwrap();
                    derived.const_alternatives = Some(vec![
                        ConstEncoding::Load,
                        ConstEncoding::AddImm { value: 1 },
                        ConstEncoding::Add { a_value: 0, b_value: 1 },
                    ]);
                } else {
                    e.ops.last_mut().unwrap().const_alternatives = Some(vec![
                        ConstEncoding::Load,
                        ConstEncoding::AddImm { value: 3 },
                        ConstEncoding::Add { a_value: 2, b_value: 1 },
                    ]);
                }
                let rest = e.emit_const_choice(15 - nominal);
                let offset = e.emit_alu(Opcode::Add, rest, derived);
                let (packet, lanes) = e.fresh_vector_group();
                e.emit_alu_into(Opcode::Add, indices, offset, lanes[0]);
                for lane in &lanes[1..] {
                    e.emit_alu_into(Opcode::Add, indices, sixteen, *lane);
                }
                e.set_next_mem_loc(MemLocation::block(MemRegion::Indices, 0, 8));
                e.emit_vstore(indices, packet);

                let duplicate = e.emit_alu(Opcode::Add, indices, sixteen);
                e.set_next_mem_loc(MemLocation::block(MemRegion::Values, 0, 8));
                e.emit_vstore(duplicate, initial);
                let (result, report) = apply_address_cse(finished(e), MemoryLayout::problem(BATCH)).unwrap();
                assert_eq!(report.sites.contains_key("assembled address binding"), !mixed_tag, "tag={nominal}");
                assert_eq!(result.vreg_def.contains_key(&early), mixed_tag, "tag={nominal}");
                let graph = SsaGraph::new(&result.ops, &result.vector_group_lanes);
                assert_eq!(
                    graph.def_op(lanes[0]).unwrap().srcs[1],
                    Operand::VReg(if mixed_tag { offset } else { sixteen }),
                    "tag={nominal}",
                );
            }
        }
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
