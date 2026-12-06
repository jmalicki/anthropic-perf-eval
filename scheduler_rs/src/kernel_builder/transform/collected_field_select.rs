//! Use a proved displacement between collected packet fields in a native SelectChoice.

use std::collections::{HashMap, HashSet};

use crate::kernel_builder::SsaProgram;
use crate::types::{Engine, Opcode, Operand, SsaOp, VReg, VLEN};

use super::address_bounds::{valid_operand_kinds, AddressBounds};
use super::boolean_select_fma::boolean_definition;
use super::graph::SsaGraph;
use super::report::{counts_of, dce_counts, sub, RuleReport};
use super::supplied_affine_select::{constant_producers, valid_constant_menus};
use super::surgery::{Finished, Stamp, Surgery};
use super::values::{reserved_zero_vector_equality, MemoryLayout, ValueFacts};

/// Recognize a packet lane, optionally routed through a scalar copy into a
/// contiguous assembled column. Only explicit, value-preserving copies qualify.
fn packet_field(graph: &SsaGraph, zero: Option<VReg>, mut lane: VReg, mut before: usize) -> Option<(usize, usize)> {
    while let Some(index) = graph.def_index(lane) {
        if index >= before {
            return None;
        }
        let copy = &graph.ops[index];
        if copy.trace_id.is_some()
            || copy.produces_constant.is_some()
            || copy.keep_live.is_some()
            || copy.live_out
            || copy.earliest_issue.is_some()
            || copy.packet_address_alternative
            || copy.select_choice_parent.is_some()
            || !copy.vselect_only_deps.is_empty()
            || !copy.fma_only_deps.is_empty()
        {
            return None;
        }
        lane = match (copy.engine, copy.opcode, copy.srcs.as_slice()) {
            (Engine::Alu, Opcode::Add, [Operand::VReg(a), Operand::VReg(b)])
                if a.is_scalar() && b.is_scalar() && Some(*b) == zero =>
            {
                *a
            }
            (Engine::Alu, Opcode::Add, [Operand::VReg(a), Operand::VReg(b)])
                if a.is_scalar() && b.is_scalar() && Some(*a) == zero =>
            {
                *b
            }
            (Engine::Flow, Opcode::AddImm, [Operand::VReg(src), Operand::Imm(0)]) if src.is_scalar() => *src,
            _ => return None,
        };
        before = index;
    }
    let (vector, field) = graph.element_of(lane)?;
    let index = graph.def_index(vector)?;
    let load = &graph.ops[index];
    (index < before && (load.engine, load.opcode) == (Engine::Load, Opcode::Vload)).then_some((index, field))
}

fn column_displacement(
    graph: &SsaGraph,
    zero: Option<VReg>,
    bounds: &AddressBounds<'_>,
    select: usize,
    yes: VReg,
    no: VReg,
) -> Option<i32> {
    if graph.def_index(yes).is_some() || graph.def_index(no).is_some() {
        return None;
    }
    let left = graph.group_lanes(no)?;
    let right = graph.group_lanes(yes)?;
    if left.len() != VLEN || right.len() != VLEN || !left.iter().chain(right).all(VReg::is_scalar) {
        return None;
    }
    let mut common = None;
    for (&left, &right) in left.iter().zip(right) {
        let (left_packet, left_field) = packet_field(graph, zero, left, select)?;
        let (right_packet, right_field) = packet_field(graph, zero, right, select)?;
        if left_packet != right_packet {
            return None;
        }
        let delta = bounds.loaded_field_displacement(left_packet, left_field, right_field)?;
        if delta == 0 || common.is_some_and(|old| old != delta) {
            return None;
        }
        common = Some(delta);
    }
    common
}

fn candidates(
    graph: &SsaGraph,
    facts: &ValueFacts,
    bounds: &AddressBounds<'_>,
    zero: Option<VReg>,
) -> Vec<(usize, i32)> {
    let mut bits = HashSet::new();
    let mut sites = Vec::new();
    for (index, op) in graph.ops.iter().enumerate() {
        let Some(dest) = op.dest else { continue };
        if (valid_operand_kinds(op) && boolean_definition(op, |v| Some(v) == zero || bits.contains(&v)))
            || reserved_zero_vector_equality(op, zero)
            || facts.value(graph, dest).is_some_and(|v| (0..=1).contains(&v))
        {
            bits.insert(dest);
        }
        let (Engine::Flow, Opcode::SelectChoice, [Operand::VReg(pred), Operand::VReg(yes), Operand::VReg(no)]) =
            (op.engine, op.opcode, op.srcs.as_slice())
        else {
            continue;
        };
        if op.delta_vreg.is_some()
            || op.select_choice_parent.is_some()
            || op.produces_constant.is_some()
            || op.packet_address_alternative
            || !op.vselect_only_deps.is_empty()
            || !op.fma_only_deps.is_empty()
            || !bits.contains(pred)
            || !valid_operand_kinds(op)
            || op.trace_id.is_some()
            || op.keep_live.is_some()
            || op.live_out
            || op.earliest_issue.is_some()
            || !graph.is_live(index)
        {
            continue;
        }
        if let Some(delta) = column_displacement(graph, zero, bounds, index, *yes, *no) {
            sites.push((index, delta));
        }
    }
    sites
}

pub(crate) fn apply_collected_field_select(
    program: SsaProgram,
    layout: MemoryLayout,
    force_fma: bool,
) -> Result<(SsaProgram, RuleReport), String> {
    let rule = if force_fma { "collected-field-select-fma" } else { "collected-field-select-delta" };
    let mut report = RuleReport { rule, ..Default::default() };
    if layout.n_nodes.is_none()
        || program.ops.iter().any(|op| {
            matches!(op.opcode, Opcode::Jump | Opcode::CondJump | Opcode::Halt | Opcode::Pause)
                || !(valid_operand_kinds(op) || reserved_zero_vector_equality(op, program.zero_vreg))
        })
    {
        report.refused =
            Some("collected-field select requires a known image shape and supported straight-line SSA".into());
        return Ok((program, report));
    }
    if let Err(reason) = Surgery::check(&program) {
        report.refused = Some(reason);
        return Ok((program, report));
    }
    let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
    if program
        .zero_vreg
        .is_some_and(|zero| !zero.is_scalar() || graph.def_index(zero).is_some() || graph.element_of(zero).is_some())
    {
        report.refused = Some("collected-field select requires an immutable reserved zero".into());
        return Ok((program, report));
    }
    let facts = ValueFacts::compute(&graph, program.zero_vreg, &layout, &[]);
    if !valid_constant_menus(&graph, program.zero_vreg, &facts, &constant_producers(&graph), false) {
        report.refused = Some("collected-field select requires proved constant encodings".into());
        return Ok((program, report));
    }
    let bounds = AddressBounds::compute(&graph, &facts, &layout);
    let sites: Vec<_> = candidates(&graph, &facts, &bounds, program.zero_vreg)
        .into_iter()
        .map(|(index, delta)| (index, program.ops[index].clone(), delta))
        .collect();
    if sites.is_empty() {
        return Ok((program, report));
    }

    const SITE: &str = "collected-field select";
    let n_sites = sites.len();
    let before = dce_counts(&program);
    let mut edit = Surgery::new(program)?;
    let mut deltas = HashMap::new();
    for (index, mut replacement, delta) in sites {
        let old = counts_of([&replacement]);
        let setup = *deltas.entry(delta).or_insert_with(|| {
            // Materialize a pure literal. Reusing an existing tagged value
            // could add unrelated dependencies when its ALU encoding runs.
            let stamp = Stamp::default();
            let scalar = edit.fresh(false);
            let vector = edit.fresh(true);
            let word = i64::from(delta as u32);
            let literal = SsaOp::new(0, Engine::Load, Opcode::Const, Some(scalar), vec![Operand::Imm(word)]);
            let broadcast = SsaOp::new(0, Engine::Valu, Opcode::Vbroadcast, Some(vector), vec![Operand::VReg(scalar)]);
            edit.insert_before(index, literal, &stamp);
            edit.insert_before(index, broadcast, &stamp);
            vector
        });
        replacement.sub_temp_vreg = None;
        if force_fma {
            replacement.engine = Engine::Valu;
            replacement.opcode = Opcode::MultiplyAdd;
            replacement.srcs[1] = Operand::VReg(setup);
            replacement.needs_subtraction = false;
            replacement.symmetry_hint = None;
        } else {
            replacement.delta_vreg = Some(setup);
        }
        if let (Ok(old), Ok(new)) = (old, counts_of([&replacement])) {
            *report.site_classes.entry((SITE, sub(&new, &old))).or_default() += 1;
        }
        let stamp = Stamp::of(&replacement);
        edit.remove(index);
        edit.insert_before(index, replacement, &stamp);
    }
    Ok(match edit.finish_preserving_faults()? {
        Finished::Done(program, surgery) => {
            report.surgery = surgery;
            report.sites.insert(SITE, n_sites);
            match (before, dce_counts(&program)) {
                (Ok(before), Ok(after)) => report.close(&before, &after),
                (Err(reason), _) | (_, Err(reason)) => report.cost_error = Some(reason),
            }
            report.add_facts(&[layout.fact()]);
            (program, report)
        }
        Finished::Refused(program, reason) => {
            report.refused = Some(reason);
            (program, report)
        }
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::kernel_builder::transform::{interp, tests::clone_program};
    use crate::kernel_builder::SsaEmitContext;
    use crate::types::{MemLocation, MemRegion};

    const NODES: usize = 127;
    const BATCH: usize = 64;

    fn fixture(mask: i64, different_lane: bool, computed_copy_zero: bool) -> SsaProgram {
        let mut emit = SsaEmitContext::new();
        let zero = emit.reserve_zero_vreg();
        let mut header = |word| {
            let address = emit.emit_const_choice(word);
            emit.set_next_mem_loc(MemLocation::word(MemRegion::Header, word));
            emit.emit_load(address)
        };
        let tree = header(4);
        let indices = header(5);
        let values = header(6);
        let (table, table_lanes) = emit.fresh_vector_group();
        for (offset, lane) in [8, 14, 22, 27, 0, 0, 0, 0].into_iter().zip(table_lanes) {
            let offset = emit.emit_const_choice(offset);
            emit.emit_alu_into(Opcode::Add, tree, offset, lane);
        }
        emit.set_next_mem_loc(MemLocation::block(MemRegion::Indices, 0, VLEN as u32));
        emit.emit_vstore(indices, table);
        emit.set_next_mem_loc(MemLocation::block(MemRegion::Values, 0, VLEN as u32));
        let raw = emit.emit_vload(values);
        let copy_zero = if computed_copy_zero {
            let divisor = emit.decompose_vector(raw)[0];
            let one = emit.emit_const_choice(1);
            let quotient = emit.emit_alu(Opcode::Div, one, divisor);
            // Preserve the division independently. Skipping the true column
            // must not advance the output store across a possible trap.
            emit.set_next_mem_loc(MemLocation::word(MemRegion::Values, 0));
            emit.emit_store(values, quotient);
            emit.emit_alu(Opcode::And, quotient, zero)
        } else {
            zero
        };
        let mask = emit.emit_const_choice(mask);
        let mask = emit.emit_vbroadcast(mask);
        let bit = emit.emit_valu(Opcode::And, raw, mask);
        let (yes, yes_lanes) = emit.fresh_vector_group();
        let (no, no_lanes) = emit.fresh_vector_group();
        for (index, (yes_lane, no_lane)) in yes_lanes.into_iter().zip(no_lanes).enumerate() {
            emit.set_next_mem_loc(MemLocation::block(MemRegion::Indices, 0, VLEN as u32));
            let packet = emit.emit_vload(indices);
            let fields = emit.decompose_vector(packet);
            let field = if different_lane && index == 7 { 2 } else { 0 };
            emit.emit_alu_into(Opcode::Add, fields[field], copy_zero, yes_lane);
            emit.emit_alu_into(Opcode::Add, fields[field + 1], zero, no_lane);
        }
        let chosen = emit.emit_select_choice(bit, yes, no);
        let address = emit.emit_add_imm(values, VLEN as i64);
        emit.set_next_mem_loc(MemLocation::block(MemRegion::Values, VLEN as i64, VLEN as u32));
        emit.emit_vstore(address, chosen);
        SsaProgram {
            ops: emit.ops,
            vreg_def: emit.vreg_def,
            vreg_count: emit.next_vreg_id,
            const_alternatives: emit.const_alternatives,
            zero_vreg: emit.zero_vreg,
            vector_group_lanes: emit.vector_group_lanes,
        }
    }

    fn images() -> impl Iterator<Item = Vec<u32>> {
        [7, 8].into_iter().flat_map(|header| {
            [0, 19, u32::MAX].into_iter().map(move |seed| {
                let indices = header + NODES;
                let values = indices + BATCH;
                let mut memory: Vec<_> =
                    (0..values + BATCH).map(|i| seed.wrapping_add((i as u32).wrapping_mul(0x9e3779b9))).collect();
                memory[4..7].copy_from_slice(&[header as u32, indices as u32, values as u32]);
                memory
            })
        })
    }

    #[test]
    fn signed_delta_preserves_memory_and_forced_arm_drops_one_column() {
        let layout = MemoryLayout::problem_with_tree(NODES, BATCH);
        let original = fixture(1, false, false);
        let (offered, report) = apply_collected_field_select(clone_program(&original), layout, false).unwrap();
        assert_eq!(report.n_sites(), 1, "{report:?}");
        let select = offered.ops.iter().find(|op| op.opcode == Opcode::SelectChoice).unwrap();
        assert!(select.delta_vreg.is_some());
        assert!(select.sub_temp_vreg.is_none());
        let (forced, report) = apply_collected_field_select(clone_program(&original), layout, true).unwrap();
        assert_eq!(report.n_sites(), 1, "{report:?}");
        assert_eq!(forced.ops.iter().filter(|op| op.opcode == Opcode::MultiplyAdd).count(), 1);
        assert_eq!(forced.ops.iter().filter(|op| op.opcode == Opcode::Vload).count(), VLEN + 1);
        assert_eq!(offered.ops.len() - forced.ops.len(), VLEN);
        for input in images() {
            let mut expected = input.clone();
            interp::run(&original, &mut expected).unwrap();
            for program in [&offered, &forced] {
                let mut actual = input.clone();
                interp::run(program, &mut actual).unwrap();
                assert_eq!(actual, expected);
            }
        }
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn original_forced_and_open_schedule_and_replay() {
        use crate::cpsat_scheduler::{
            ConstChoiceMode, CpsatObjective, CpsatStatus, CpsatTuning, SelectChoiceMode, SymmetryRows,
        };
        use crate::kernel_builder::config::TransformKind;
        use crate::kernel_builder::pipeline::{CpSatPipelineConfig, PipelineConfig, PipelineContext};
        use crate::kernel_builder::transform::tests_lowered_fixture::replay_lowered_fixture;

        let original = fixture(1, false, false);
        for (rule, select_choice_mode) in [
            (None, SelectChoiceMode::Optimize),
            (Some(TransformKind::CollectedFieldSelectFma), SelectChoiceMode::Optimize),
            (Some(TransformKind::CollectedFieldSelectDelta), SelectChoiceMode::Optimize),
            (Some(TransformKind::CollectedFieldSelectDelta), SelectChoiceMode::ForceFma),
        ] {
            let mut config = PipelineConfig::default();
            config.compiler.enable_valu_shift = false;
            config.compiler.transform_batch_size = Some(BATCH);
            config.compiler.transform_n_nodes = Some(NODES);
            config.compiler.transforms = rule.into_iter().collect();
            config.cpsat = Some(CpSatPipelineConfig {
                const_choice_mode: ConstChoiceMode::ForceLoad,
                select_choice_mode,
                force_zero_gap: true,
                deterministic_time_limit: Some(1.0),
                tuning: CpsatTuning {
                    workers: 1,
                    random_seed: Some(0),
                    objective: CpsatObjective::Makespan,
                    greedy_alap_slack: None,
                    symmetry_rows: SymmetryRows::None,
                    ..Default::default()
                },
                ..Default::default()
            });
            let mut ctx = PipelineContext::new(clone_program(&original), config);
            ctx.run_cpsat_pipeline(true).unwrap();
            if let Some(rule) = rule {
                assert!(ctx.transform_sites.iter().any(|(name, count)| name == rule.as_str() && *count == 1));
            }
            let diagnostics = ctx.cpsat_extra.as_ref().unwrap();
            let (stats, status) = diagnostics.solve.as_ref().unwrap();
            assert_eq!(*status, CpsatStatus::Optimal);
            let makespan = ctx.final_metrics.cycles;
            assert_eq!(diagnostics.lb_cycles, Some(makespan));
            let lowered = ctx.lowered_ops.as_ref().unwrap();
            let mut slots = std::collections::BTreeMap::new();
            for op in lowered {
                let count = slots.entry((op.cycle, op.engine as u8)).or_insert(0);
                *count += 1;
                assert!(*count <= op.engine.slot_limit());
            }
            for input in images() {
                let mut expected = input.clone();
                interp::run(&original, &mut expected).unwrap();
                let mut actual = input;
                replay_lowered_fixture(lowered, &mut actual);
                assert_eq!(actual, expected);
            }
            let copies = lowered.iter().filter(|op| op.engine == Engine::Alu).count();
            eprintln!(
                "collected field arm={rule:?} select={select_choice_mode:?} cycles={makespan} alu={copies} dtime={:.9}",
                stats.deterministic_time
            );
        }
    }

    #[test]
    fn refuses_a_false_constant_alternative_in_the_predicate() {
        use crate::types::ConstEncoding;

        let mut original = fixture(1, false, false);
        let mask = original.ops.iter_mut().find(|op| op.produces_constant == Some(1)).unwrap();
        mask.const_alternatives = Some(vec![
            ConstEncoding::Load,
            ConstEncoding::AddImm { value: 1 },
            ConstEncoding::Add { a_value: 8, b_value: 8 },
        ]);
        let layout = MemoryLayout::problem_with_tree(NODES, BATCH);
        let (_, report) = apply_collected_field_select(original, layout, false).unwrap();
        assert_eq!(report.refused.as_deref(), Some("collected-field select requires proved constant encodings"));
    }

    #[test]
    fn refuses_mixed_displacements_nonboolean_predicate_or_effectful_zero_copy() {
        let layout = MemoryLayout::problem_with_tree(NODES, BATCH);
        for original in [fixture(1, true, false), fixture(3, false, false), fixture(1, false, true)] {
            let before = original.ops.len();
            let (after, report) = apply_collected_field_select(original, layout, true).unwrap();
            assert_eq!(report.n_sites(), 0);
            assert_eq!(after.ops.len(), before);
        }
    }
}
