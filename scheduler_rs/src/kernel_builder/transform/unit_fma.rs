//! Offer a vector subtraction for a multiply-add by minus one.
//!
//! Both implementations produce the same words modulo 2^32. The inline FMA
//! remains available and supplies the original greedy hint.

use std::collections::HashSet;

use crate::cpsat_scheduler::alt_groups::{AltGroup, AltImpl, Expansion};
use crate::kernel_builder::pipeline::PipelineContext;
use crate::kernel_builder::round_budget::ScratchAliases;
use crate::types::{Engine, Opcode, Operand, SsaOp, VReg};

use super::graph::SsaGraph;
use super::pure_cse::supported;

fn minus_one_broadcast(graph: &SsaGraph, vector: VReg, ordered: &HashSet<usize>) -> Option<usize> {
    let broadcast = graph.def_index(vector)?;
    let op = &graph.ops[broadcast];
    let (Engine::Valu, Opcode::Vbroadcast, [Operand::VReg(scalar)]) = (op.engine, op.opcode, op.srcs.as_slice()) else {
        return None;
    };
    if !supported(op, vector)
        || !scalar.is_scalar()
        || ordered.contains(&op.id)
        || op.earliest_issue.is_some()
        || graph.is_kept_live(vector)
        || !op.fma_only_deps.is_empty()
        || !op.vselect_only_deps.is_empty()
    {
        return None;
    }
    let literal = graph.def_op(*scalar)?;
    if graph.const_value(*scalar)? as u32 != u32::MAX
        || literal.engine != Engine::Load
        || literal.srcs.len() != 1
        || literal.keep_live.is_some()
        || literal.earliest_issue.is_some()
        || literal.trace_id.is_some()
        || ordered.contains(&literal.id)
        || !literal.dep_ids.is_empty()
        || !literal.fma_only_deps.is_empty()
        || !literal.vselect_only_deps.is_empty()
        || !literal.mem_deps.is_empty()
        || !op.mem_deps.is_empty()
        || op.dep_ids.len() != 1
        || !op.dep_ids.contains(&literal.id)
    {
        return None;
    }
    Some(op.id)
}

fn root(op: &SsaOp) -> bool {
    // These are the roots in the whole-kernel model and its resolver.
    op.engine == Engine::Store || op.trace_id.is_some()
}

pub(crate) fn offer_unit_fma(ctx: &mut PipelineContext, first_vreg: u32) -> Result<usize, String> {
    // A conditional jump or barrier may name the inline op through sequencing
    // edges that are independent of data uses.
    if ctx
        .ops
        .iter()
        .any(|op| op.live_out || matches!(op.opcode, Opcode::Jump | Opcode::CondJump | Opcode::Halt | Opcode::Barrier))
    {
        return Ok(0);
    }
    let graph = SsaGraph::new(&ctx.ops, &ctx.vector_group_lanes);
    if !graph.redefined().is_empty()
        || ctx.zero_vreg.is_some_and(|zero| graph.def_index(zero).is_some() || graph.element_of(zero).is_some())
    {
        return Ok(0);
    }
    // AltGroup remaps reads of a declared output, including decomposed address
    // lanes. Independent order edges cannot follow that substitution.
    let aliases = ScratchAliases::new(&ctx.vector_group_lanes, |v| graph.def_index(*v).is_some());
    let templates = || ctx.alt_groups.iter().flat_map(|g| g.implementations.iter().flat_map(|imp| &imp.ops));
    let mut ordered = HashSet::new();
    for reader in ctx.ops.iter().chain(templates()) {
        let value_defs: HashSet<_> = reader
            .reads()
            .flat_map(|v| aliases.resolve_owned(v))
            .filter_map(|owner| graph.def_op(owner).map(|producer| producer.id))
            .collect();
        ordered.extend(reader.dep_ids.iter().filter(|id| !value_defs.contains(id)).copied());
        ordered.extend(reader.mem_deps.iter().map(|&(id, _)| id));
        ordered.extend(reader.fma_only_deps.iter().chain(&reader.vselect_only_deps).copied());
        ordered.extend(
            reader
                .delta_vreg
                .into_iter()
                .chain(reader.keep_live.iter().flatten().copied())
                .flat_map(|v| aliases.resolve_owned(v))
                .filter_map(|v| graph.def_op(v).map(|producer| producer.id)),
        );
    }
    let reserved: HashSet<_> = ctx.alt_groups.iter().flat_map(|g| g.inline_ops.iter().copied()).collect();
    let live = graph.live();
    let next_op = ctx.ops.iter().chain(templates()).map(|op| op.id).max().map_or(0, |id| id + 1);
    let next_vreg = first_vreg.max(ctx.vreg_count);
    let mut groups = Vec::new();
    for (index, op) in ctx.ops.iter().enumerate() {
        let Some(dest) = op.dest else { continue };
        let (Engine::Valu, Opcode::MultiplyAdd, [Operand::VReg(a), Operand::VReg(b), Operand::VReg(c)]) =
            (op.engine, op.opcode, op.srcs.as_slice())
        else {
            continue;
        };
        if !live[index]
            || !supported(op, dest)
            || reserved.contains(&op.id)
            || ordered.contains(&op.id)
            || graph.is_kept_live(dest)
            || op.earliest_issue.is_some()
            || !op.mem_deps.is_empty()
            || !op.fma_only_deps.is_empty()
            || !op.vselect_only_deps.is_empty()
            || op.produces_constant.is_some()
            || op.vector_const_alternatives.is_some()
            || op.packet_address_alternative
        {
            continue;
        }
        let Some((x, multiplier, definer)) = minus_one_broadcast(&graph, *b, &ordered)
            .map(|definer| (*a, *b, definer))
            .or_else(|| minus_one_broadcast(&graph, *a, &ordered).map(|definer| (*b, *a, definer)))
        else {
            continue;
        };
        if !op.dep_ids.contains(&definer) {
            continue;
        }
        let alt = VReg::vector(next_vreg + groups.len() as u32);
        let mut sub = op.clone();
        sub.id = next_op + groups.len();
        sub.dest = Some(alt);
        sub.opcode = Opcode::Sub;
        sub.srcs = vec![Operand::VReg(*c), Operand::VReg(x)];
        if multiplier != x && multiplier != *c {
            sub.dep_ids.remove(&definer);
        }
        groups.push(AltGroup {
            inline_ops: vec![op.id],
            outputs: vec![dest],
            conditional_scratch_input: None,
            address_bindings: Vec::new(),
            implementations: vec![
                AltImpl { name: "multiply-add".into(), ops: Vec::new(), outputs: vec![dest] },
                AltImpl { name: "subtraction".into(), ops: vec![sub], outputs: vec![alt] },
            ],
        });
    }
    if groups.is_empty() {
        return Ok(0);
    }
    let count = groups.len();
    let mut combined = ctx.alt_groups.clone();
    combined.extend(groups);
    let expansion = Expansion::build(&ctx.ops, &combined, &root, Some(&ctx.vector_group_lanes))?;
    if expansion
        .optional
        .iter()
        .zip(&expansion.ops)
        .any(|(presence, op)| presence.is_some() && ctx.greedy_decisions.shifted_ops.contains(&op.id))
    {
        return Ok(0);
    }
    ctx.vreg_count = next_vreg + count as u32;
    ctx.alt_groups = combined;
    Ok(count)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::cpsat_scheduler::{ConstChoiceMode, CpsatObjective, CpsatStatus, CpsatTuning, SymmetryRows};
    use crate::kernel_builder::emit_ssa::compute_ssa_dependencies;
    use crate::kernel_builder::pipeline::{CpSatPipelineConfig, PipelineConfig};
    use crate::kernel_builder::transform::tests_lowered_fixture::replay_lowered_fixture;
    use crate::kernel_builder::{SsaEmitContext, SsaProgram};
    use crate::types::{MemLocation, MemRegion, VLEN};

    fn fixture(coefficient: i64, reversed: bool, open: bool) -> PipelineContext {
        let mut emit = SsaEmitContext::new();
        let zero = emit.reserve_zero_vreg();
        emit.set_next_mem_loc(MemLocation::block(MemRegion::Header, 0, VLEN as u32));
        let x = emit.emit_vload(zero);
        let literal = emit.emit_const_choice(coefficient);
        let slope = emit.emit_vbroadcast(literal);
        let base = emit.emit_vbroadcast(zero);
        let (first, second) = if reversed { (slope, x) } else { (x, slope) };
        let address_pack = emit.emit_fma(first, second, base);
        let lane = emit.decompose_vector(address_pack)[0];
        emit.set_next_mem_loc(MemLocation::word_in(MemRegion::Header, 1, 3));
        let gathered = emit.emit_load(lane);
        let collected = emit.emit_alu(Opcode::Add, gathered, zero);
        let output = emit.emit_const_choice(24);
        emit.set_next_mem_loc(MemLocation::word(MemRegion::Header, 24));
        emit.emit_store(output, collected);
        compute_ssa_dependencies(&mut emit.ops, &emit.vreg_def, emit.zero_vreg, Some(&emit.vector_group_lanes));
        let program = SsaProgram {
            ops: emit.ops,
            vreg_def: emit.vreg_def,
            vreg_count: emit.next_vreg_id,
            const_alternatives: emit.const_alternatives,
            zero_vreg: emit.zero_vreg,
            vector_group_lanes: emit.vector_group_lanes,
        };
        let mut config = PipelineConfig::default();
        config.compiler.enable_valu_shift = false;
        config.cpsat = Some(CpSatPipelineConfig {
            const_choice_mode: ConstChoiceMode::ForceLoad,
            force_zero_gap: true,
            deterministic_time_limit: Some(1.0),
            verbose: false,
            tuning: CpsatTuning {
                workers: 1,
                random_seed: Some(0),
                objective: CpsatObjective::Makespan,
                greedy_alap_slack: None,
                symmetry_rows: SymmetryRows::None,
                unit_fma_choice: open,
                ..Default::default()
            },
            ..Default::default()
        });
        PipelineContext::new(program, config)
    }

    #[test]
    fn a_nonunit_literal_is_not_an_identity() {
        let mut ctx = fixture(-2, false, true);
        assert_eq!(offer_unit_fma(&mut ctx, 0).unwrap(), 0);
        assert!(ctx.alt_groups.is_empty());
    }

    #[test]
    fn refuses_mismatched_constants_and_independent_order() {
        let mut mismatched = fixture(-1, false, true);
        mismatched.ops.iter_mut().find(|op| op.produces_constant == Some(-1)).unwrap().produces_constant = Some(2);
        assert_eq!(offer_unit_fma(&mut mismatched, 0).unwrap(), 0);

        let mut late = fixture(-1, false, true);
        late.ops.iter_mut().find(|op| op.opcode == Opcode::Vbroadcast).unwrap().earliest_issue = Some(4);
        assert_eq!(offer_unit_fma(&mut late, 0).unwrap(), 0);

        let mut awaited = fixture(-1, false, true);
        let fma = awaited.ops.iter().find(|op| op.opcode == Opcode::MultiplyAdd).unwrap().id;
        awaited.ops.iter_mut().find(|op| op.opcode == Opcode::Store).unwrap().dep_ids.insert(fma);
        assert_eq!(offer_unit_fma(&mut awaited, 0).unwrap(), 0);

        let mut observed = fixture(-1, false, true);
        observed.ops.iter_mut().find(|op| op.opcode == Opcode::Vbroadcast).unwrap().live_out = true;
        assert_eq!(offer_unit_fma(&mut observed, 0).unwrap(), 0);
    }

    #[test]
    fn respects_independent_order_from_an_existing_alternative() {
        let mut ctx = fixture(-1, false, true);
        let fma = ctx.ops.iter().find(|op| op.opcode == Opcode::MultiplyAdd).unwrap().id;
        let inline = ctx.ops.iter().find(|op| op.opcode == Opcode::Add).unwrap();
        let dest = inline.dest.unwrap();
        let alternate = VReg::scalar(ctx.vreg_count);
        let mut template = inline.clone();
        template.id = ctx.ops.iter().map(|op| op.id).max().unwrap() + 1;
        template.dest = Some(alternate);
        template.dep_ids.insert(fma);
        ctx.vreg_count += 1;
        ctx.alt_groups.push(AltGroup {
            inline_ops: vec![inline.id],
            outputs: vec![dest],
            conditional_scratch_input: None,
            address_bindings: Vec::new(),
            implementations: vec![
                AltImpl { name: "inline".into(), ops: Vec::new(), outputs: vec![dest] },
                AltImpl { name: "ordered".into(), ops: vec![template], outputs: vec![alternate] },
            ],
        });
        assert_eq!(offer_unit_fma(&mut ctx, 0).unwrap(), 0);
        assert_eq!(ctx.alt_groups.len(), 1);
    }

    #[test]
    fn affine_join_guard_sees_the_unit_fma_offer() {
        let mut ctx = fixture(-1, false, true);
        assert_eq!(offer_unit_fma(&mut ctx, 0).unwrap(), 1);
        assert!(super::super::affine_bit_join::offer(&mut ctx, 0).unwrap_err().contains("cannot yet mix"));
        assert_eq!(ctx.alt_groups.len(), 1);
    }

    #[test]
    fn both_orders_offer_a_subtraction_without_changing_the_inline_program() {
        for reversed in [false, true] {
            let mut ctx = fixture(-1, reversed, true);
            let original_len = ctx.ops.len();
            assert_eq!(offer_unit_fma(&mut ctx, 0).unwrap(), 1);
            let group = &ctx.alt_groups[0];
            let baseline = ctx.ops.iter().find(|op| group.inline_ops.contains(&op.id)).unwrap();
            let sub = &group.implementations[1].ops[0];
            assert_eq!(ctx.ops.len(), original_len);
            assert_eq!(baseline.opcode, Opcode::MultiplyAdd);
            assert_eq!(sub.opcode, Opcode::Sub);
            assert_eq!(sub.srcs, [baseline.srcs[2].clone(), baseline.srcs[usize::from(reversed)].clone()]);
            let expansion = Expansion::build(&ctx.ops, &ctx.alt_groups, &root, Some(&ctx.vector_group_lanes)).unwrap();
            let reader = expansion.ops.iter().find(|op| op.opcode == Opcode::Load).unwrap();
            assert!(reader.dep_ids.contains(&baseline.id));
            assert!(reader.dep_ids.contains(&sub.id));
        }
    }

    #[test]
    fn whole_kernel_choice_reschedules_and_replays_a_scalar_address_lane() {
        let mut scores = Vec::new();
        for open in [false, true] {
            let mut ctx = fixture(-1, false, open);
            let lane_reader = ctx.ops.iter().find(|op| op.opcode == Opcode::Load).unwrap().clone();
            ctx.run_cpsat_pipeline(true).unwrap();
            let metrics = ctx.cpsat_extra.as_ref().unwrap();
            let (stats, status) = metrics.solve.as_ref().unwrap();
            assert_eq!(*status, CpsatStatus::Optimal);
            let cycles = ctx.final_metrics.cycles;
            assert_eq!(metrics.lb_cycles, Some(cycles));
            assert_eq!(
                ctx.transform_sites.iter().find(|(rule, _)| rule == "unit-fma-choice").map(|(_, n)| *n),
                open.then_some(1)
            );
            let gather = ctx.ops.iter().find(|op| op.id == lane_reader.id).unwrap();
            assert_eq!(gather.srcs, lane_reader.srcs);
            assert_eq!(gather.mem_loc, lane_reader.mem_loc);
            let lowered = ctx.lowered_ops.as_ref().unwrap();
            for value in [17u32, 0, u32::MAX] {
                let mut memory = vec![0u32; 32];
                memory[0] = u32::MAX;
                memory[1] = value;
                let mut expected = memory.clone();
                expected[24] = value;
                replay_lowered_fixture(lowered, &mut memory);
                assert_eq!(memory, expected);
            }
            scores.push(cycles);
            eprintln!("unit FMA offers={open}, cycles={cycles}, deterministic={}", stats.deterministic_time);
        }
        assert!(scores[1] < scores[0], "{scores:?}");
    }
}
