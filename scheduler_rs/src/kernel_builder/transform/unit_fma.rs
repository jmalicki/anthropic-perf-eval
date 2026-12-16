//! Offer a vector add or subtraction for a multiply-add by a proved unit coefficient.
//!
//! Both implementations produce the same words modulo 2^32. The inline FMA
//! remains available and supplies the original greedy hint.

use std::collections::{HashMap, HashSet};

#[cfg(feature = "cpsat")]
use crate::cpsat_scheduler::alt_groups::{AltGroup, AltImpl, Expansion};
#[cfg(feature = "cpsat")]
use crate::cpsat_scheduler::{CseGroup, ValuShiftMode};
#[cfg(feature = "cpsat")]
use crate::kernel_builder::pipeline::PipelineContext;
use crate::kernel_builder::round_budget::ScratchAliases;
use crate::kernel_builder::SsaProgram;
use crate::types::{Engine, Opcode, Operand, SsaOp, VReg, VLEN};

use super::graph::SsaGraph;
use super::pure_cse::supported;
use super::report::{dce_counts, RuleReport};
use super::surgery::{Finished, Stamp, Surgery};
use super::values::{safe_literals, shadowed_named_suppliers};

fn unit_coefficient(
    graph: &SsaGraph,
    vector: VReg,
    index: usize,
    retained: [VReg; 2],
    zero: Option<VReg>,
    literals: &HashMap<VReg, u32>,
    unavailable: &HashSet<usize>,
) -> Option<(Opcode, usize)> {
    let def = graph.def_index(vector).filter(|&def| def < index)?;
    let op = &graph.ops[def];
    if !vector.is_vector()
        || unavailable.contains(&op.id)
        || graph.is_kept_live(vector)
        || op.live_out
        || op.trace_id.is_some()
        || op.keep_live.is_some()
        || op.earliest_issue.is_some()
        || op.symmetry_hint.is_some()
        || op.const_alternatives.is_some()
        || op.vector_const_alternatives.is_some()
        || op.delta_vreg.is_some()
        || op.sub_temp_vreg.is_some()
        || op.select_choice_parent.is_some()
        || op.mem_loc.is_some()
        || !op.mem_deps.is_empty()
        || !op.fma_only_deps.is_empty()
        || !op.vselect_only_deps.is_empty()
        || graph.group_lanes(vector).is_some_and(|lanes| {
            lanes.len() != VLEN || lanes.iter().any(|v| !v.is_scalar() || graph.def_index(*v).is_some())
        })
    {
        return None;
    }

    let opcode = match (op.engine, op.opcode, op.srcs.as_slice()) {
        (Engine::Valu, Opcode::Vbroadcast, [Operand::VReg(scalar)]) if scalar.is_scalar() => {
            let literal = graph.def_index(*scalar).filter(|&literal| literal < def)?;
            let literal = &graph.ops[literal];
            if unavailable.contains(&literal.id)
                || !matches!(literal.srcs.as_slice(), [Operand::Imm(_)])
                || !literal.dep_ids.is_empty()
                || !literal.fma_only_deps.is_empty()
                || !literal.vselect_only_deps.is_empty()
                || op.dep_ids.iter().any(|&id| id != literal.id)
            {
                return None;
            }
            match literals.get(scalar)? {
                1 => Opcode::Add,
                &u32::MAX => Opcode::Sub,
                _ => return None,
            }
        }
        (Engine::Valu, Opcode::Eq, [Operand::VReg(a), Operand::VReg(b)]) if a == b => {
            if Some(*a) == zero {
                // Equal reads of the reserved scratch span produce a full vector of ones.
                if !op.dep_ids.is_empty() {
                    return None;
                }
            } else {
                // The alternate still reads the same full input. In particular, no LOAD or
                // other potentially faulting prefix may disappear along with this equality.
                let input = graph.def_index(*a).filter(|&input| input < def)?;
                if !a.is_vector() || !retained.contains(a) || op.dep_ids.iter().any(|&id| id != graph.ops[input].id) {
                    return None;
                }
            }
            Opcode::Add
        }
        _ => return None,
    };
    let value = if opcode == Opcode::Add { 1 } else { u32::MAX };
    if op.produces_constant.is_some_and(|tag| tag as u32 != value) {
        return None;
    }
    Some((opcode, op.id))
}

fn straight_line(ops: &[SsaOp], graph: &SsaGraph, zero: Option<VReg>) -> bool {
    !ops.iter()
        .any(|op| op.live_out || matches!(op.opcode, Opcode::Jump | Opcode::CondJump | Opcode::Halt | Opcode::Pause))
        && graph.redefined().is_empty()
        && zero.is_none_or(|zero| {
            zero.is_scalar()
                && graph.def_index(zero).is_none()
                && graph.element_of(zero).is_none()
                && graph.group_lanes(zero).is_none()
        })
}

fn ordered_producers<'a>(
    graph: &SsaGraph<'_>,
    aliases: &ScratchAliases,
    readers: impl Iterator<Item = &'a SsaOp>,
) -> HashSet<usize> {
    let mut ordered = HashSet::new();
    for reader in readers {
        let value_defs: HashSet<_> = reader
            .reads()
            .flat_map(|v| aliases.resolve_owned(v))
            .filter_map(|owner| graph.def_op(owner).map(|producer| producer.id))
            .collect();
        let independent = reader.dep_ids.iter().filter(|id| !value_defs.contains(id));
        if independent.clone().next().is_some()
            || !reader.mem_deps.is_empty()
            || !reader.fma_only_deps.is_empty()
            || !reader.vselect_only_deps.is_empty()
        {
            ordered.insert(reader.id);
        }
        ordered.extend(independent.copied());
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
    ordered
}

fn replacements(
    graph: &SsaGraph,
    zero: Option<VReg>,
    literals: &HashMap<VReg, u32>,
    ordered: &HashSet<usize>,
) -> Vec<(usize, usize, SsaOp)> {
    let live = graph.live();
    let mut changes = Vec::new();
    for (index, op) in graph.ops.iter().enumerate() {
        let Some(dest) = op.dest else { continue };
        let (Engine::Valu, Opcode::MultiplyAdd, [Operand::VReg(a), Operand::VReg(b), Operand::VReg(c)]) =
            (op.engine, op.opcode, op.srcs.as_slice())
        else {
            continue;
        };
        if !live[index]
            || !supported(op, dest)
            || ordered.contains(&op.id)
            || graph.is_kept_live(dest)
            || op.earliest_issue.is_some()
            || op.produces_constant.is_some()
            || op.vector_const_alternatives.is_some()
            || op.packet_address_alternative
        {
            continue;
        }
        let Some((x, multiplier, opcode, definer)) = [(*a, *b), (*b, *a)].into_iter().find_map(|(x, multiplier)| {
            unit_coefficient(graph, multiplier, index, [x, *c], zero, literals, ordered)
                .map(|(opcode, definer)| (x, multiplier, opcode, definer))
        }) else {
            continue;
        };
        let mut arithmetic = op.clone();
        arithmetic.opcode = opcode;
        arithmetic.srcs = vec![Operand::VReg(*c), Operand::VReg(x)];
        if multiplier != x && multiplier != *c {
            arithmetic.dep_ids.remove(&definer);
        }
        changes.push((index, definer, arithmetic));
    }
    changes
}

pub(crate) fn lower(program: SsaProgram) -> Result<(SsaProgram, RuleReport), String> {
    let mut report = RuleReport { rule: "unit-scale-fma", ..Default::default() };
    // Surgery compacts op IDs. A conditional or parent ID on even an
    // unrelated surviving op cannot safely pass through that compaction.
    if program
        .ops
        .iter()
        .any(|op| op.select_choice_parent.is_some() || !op.vselect_only_deps.is_empty() || !op.fma_only_deps.is_empty())
    {
        report.refused = Some("unit-scale-fma cannot compact pre-existing conditional operation IDs".into());
        return Ok((program, report));
    }
    if let Err(reason) = Surgery::check(&program) {
        report.refused = Some(reason);
        return Ok((program, report));
    }
    let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
    if !straight_line(&program.ops, &graph, program.zero_vreg) {
        report.refused = Some("unit-scale-fma needs straight-line SSA and an immutable reserved zero".into());
        return Ok((program, report));
    }
    let aliases = ScratchAliases::new(&program.vector_group_lanes, |v| graph.def_index(*v).is_some());
    let ordered = ordered_producers(&graph, &aliases, program.ops.iter());
    let (literals, named) = safe_literals(&graph, program.zero_vreg.is_some(), &ordered);
    let changes = replacements(&graph, program.zero_vreg, &literals, &ordered);
    if changes.is_empty() {
        return Ok((program, report));
    }
    // A removed first tagged supplier must not expose a different supplier for
    // an unrelated retained scalar encoding.
    let protected = shadowed_named_suppliers(&program.ops, &named);
    let before = dce_counts(&program);
    let count = changes.len();
    let mut surgery = Surgery::new(program)?;
    for (index, _, op) in changes {
        let stamp = Stamp::of(&op);
        surgery.insert_before(index, op, &stamp);
        surgery.remove(index);
    }
    match surgery.finish_protecting(|op| {
        protected.contains(&op.id)
            || matches!(
                op.opcode,
                Opcode::Load
                    | Opcode::Vload
                    | Opcode::LoadOffset
                    | Opcode::Store
                    | Opcode::Vstore
                    | Opcode::Div
                    | Opcode::Mod
                    | Opcode::Cdiv
            )
    })? {
        Finished::Refused(program, reason) => {
            report.refused = Some(reason);
            Ok((program, report))
        }
        Finished::Done(program, edits) => {
            report.sites.insert("unit-multipliers", count);
            report.surgery = edits;
            match before.and_then(|before| Ok((before, dce_counts(&program)?))) {
                Ok((before, after)) => report.close(&before, &after),
                Err(reason) => report.cost_error = Some(reason),
            }
            Ok((program, report))
        }
    }
}

#[cfg(feature = "cpsat")]
fn root(op: &SsaOp) -> bool {
    op.engine == Engine::Store || op.trace_id.is_some()
}

#[cfg(feature = "cpsat")]
pub(crate) fn offer_unit_fma(ctx: &mut PipelineContext, first_vreg: u32) -> Result<usize, String> {
    offer_tagged_unit_fma(ctx, first_vreg, &[], None)
}

#[cfg(feature = "cpsat")]
pub(crate) fn offer_tagged_unit_fma(
    ctx: &mut PipelineContext,
    first_vreg: u32,
    cse_groups: &[CseGroup],
    shift_hints: Option<&HashSet<usize>>,
) -> Result<usize, String> {
    // Alternative implementations issue as VALU. Honor an explicit ALU-only
    // policy for all operations that can be scalarized.
    if ctx.config.compiler.enable_valu_shift
        && ctx.config.cpsat.as_ref().is_some_and(|c| c.valu_shift_mode == ValuShiftMode::ForceAlu)
    {
        return Ok(0);
    }

    let graph = SsaGraph::new(&ctx.ops, &ctx.vector_group_lanes);
    if !straight_line(&ctx.ops, &graph, ctx.zero_vreg) || ctx.ops.iter().any(|op| op.opcode == Opcode::Barrier) {
        return Ok(0);
    }
    // Alternative groups remap reads of a declared output, including decomposed
    // lanes. Independent order edges cannot follow that substitution.
    let aliases = ScratchAliases::new(&ctx.vector_group_lanes, |v| graph.def_index(*v).is_some());
    let templates = || ctx.alt_groups.iter().flat_map(|g| g.implementations.iter().flat_map(|imp| &imp.ops));
    let mut ordered = ordered_producers(&graph, &aliases, ctx.ops.iter().chain(templates()));
    ordered.extend(ctx.alt_groups.iter().flat_map(|g| g.inline_ops.iter().copied()));
    let (literals, named) = safe_literals(&graph, ctx.zero_vreg.is_some(), &ordered);
    let next_op = ctx.ops.iter().chain(templates()).map(|op| op.id).max().map_or(0, |id| id + 1);
    let reserved = cse_groups.iter().map(|g| g.sub_temp_vreg.id + 1).max().unwrap_or(0);
    let next_vreg = first_vreg.max(ctx.vreg_count).max(reserved);
    let mut groups = Vec::new();
    for (index, definer, mut arithmetic) in replacements(&graph, ctx.zero_vreg, &literals, &ordered) {
        let op = &ctx.ops[index];
        if !op.dep_ids.contains(&definer) {
            continue;
        }
        let dest = op.dest.expect("matched FMA has a destination");
        let alt = VReg::vector(next_vreg + groups.len() as u32);
        arithmetic.id = next_op + groups.len();
        arithmetic.dest = Some(alt);
        let opcode = arithmetic.opcode;
        groups.push(AltGroup {
            inline_ops: vec![op.id],
            outputs: vec![dest],
            conditional_scratch_input: None,
            address_bindings: Vec::new(),
            implementations: vec![
                AltImpl { name: "multiply-add".into(), ops: Vec::new(), outputs: vec![dest] },
                AltImpl {
                    name: if opcode == Opcode::Add { "addition" } else { "subtraction" }.into(),
                    ops: vec![arithmetic],
                    outputs: vec![alt],
                },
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
    if expansion.check_shared_subtractions(cse_groups, Some(&ctx.vector_group_lanes)).is_err()
        || expansion.optional.iter().zip(&expansion.ops).any(|(presence, op)| {
            presence.is_some()
                && (ctx.greedy_decisions.shifted_ops.contains(&op.id)
                    || shift_hints.is_some_and(|ids| ids.contains(&op.id))
                    || named.contains(&op.id))
        })
    {
        return Ok(0);
    }
    ctx.vreg_count = next_vreg + count as u32;
    ctx.alt_groups = combined;
    Ok(count)
}

#[cfg(all(test, feature = "cpsat"))]
mod tests {
    use super::*;
    use crate::cpsat_scheduler::alt_groups::apply_resolution;
    use crate::cpsat_scheduler::{schedule_ssa_cpsat, SsaCpsatHints};
    use crate::cpsat_scheduler::{ConstChoiceMode, CpsatObjective, CpsatStatus, CpsatTuning, SymmetryRows};
    use crate::kernel_builder::emit_ssa::compute_ssa_dependencies;
    use crate::kernel_builder::pipeline::passes::{AssignAddressesPass, LowerToOpsPass};
    use crate::kernel_builder::pipeline::{CpSatPipelineConfig, PipelineConfig};
    use crate::kernel_builder::transform::tests_lowered_fixture::replay_lowered_fixture;
    use crate::kernel_builder::{SsaEmitContext, SsaProgram};
    use crate::types::{ConstEncoding, MemLocation, MemRegion, VecConstEncoding};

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

    fn one_from_equality(ctx: &mut PipelineContext, retain_input: bool) {
        let source = if retain_input { ctx.ops[0].dest.unwrap() } else { ctx.zero_vreg.unwrap() };
        let producer = ctx.ops[0].id;
        let op = ctx.ops.iter_mut().find(|op| op.opcode == Opcode::Vbroadcast).unwrap();
        op.opcode = Opcode::Eq;
        op.srcs = vec![Operand::VReg(source); 2];
        op.dep_ids.clear();
        if retain_input {
            op.dep_ids.insert(producer);
        }
    }

    #[test]
    fn refuses_forged_coefficients_and_an_unretained_equality_operand() {
        let mut forged = fixture(1, false, true);
        let literal = forged.ops.iter_mut().find(|op| op.produces_constant == Some(1)).unwrap();
        literal.const_alternatives.as_mut().unwrap().push(ConstEncoding::Add { a_value: 0, b_value: 0 });
        assert_eq!(offer_unit_fma(&mut forged, 0).unwrap(), 0);

        let mut menu = fixture(-1, false, true);
        let broadcast = menu.ops.iter_mut().find(|op| op.opcode == Opcode::Vbroadcast).unwrap();
        broadcast.vector_const_alternatives = Some(vec![VecConstEncoding::Broadcast, VecConstEncoding::Ones]);
        assert_eq!(offer_unit_fma(&mut menu, 0).unwrap(), 0);

        let mut compare = fixture(1, false, true);
        one_from_equality(&mut compare, false);
        let reserved = compare.zero_vreg.unwrap();
        let index = compare.ops.iter().position(|op| op.opcode == Opcode::Eq).unwrap();
        let unused_input = VReg::vector(compare.vreg_count);
        compare.vreg_count += 1;
        let id = compare.ops.iter().map(|op| op.id).max().unwrap() + 1;
        let extra_read = SsaOp::new(id, Engine::Load, Opcode::Vload, Some(unused_input), vec![Operand::VReg(reserved)]);
        compare.ops[index].srcs = vec![Operand::VReg(unused_input); 2];
        compare.ops[index].dep_ids.insert(id);
        compare.ops.insert(index, extra_read);
        assert_eq!(offer_unit_fma(&mut compare, 0).unwrap(), 0);

        let mut changed_zero = fixture(1, false, true);
        one_from_equality(&mut changed_zero, false);
        let reserved = changed_zero.zero_vreg.unwrap();
        let constant = changed_zero.ops.iter_mut().find(|op| op.produces_constant == Some(1)).unwrap();
        constant.dest = Some(reserved);
        assert_eq!(offer_unit_fma(&mut changed_zero, 0).unwrap(), 0);
    }

    #[test]
    fn matched_addition_arms_and_full_memory() {
        for (source, equality) in
            [("broadcast", None), ("reserved-zero-eq", Some(false)), ("live-input-eq", Some(true))]
        {
            let mut scores = Vec::new();
            for (name, fixed, offer) in [("original", None, false), ("forced", Some(1), true), ("open", None, true)] {
                let mut ctx = fixture(1, true, false);
                if let Some(retain_input) = equality {
                    one_from_equality(&mut ctx, retain_input);
                }
                ctx.run_unplaced_pipeline(true).unwrap();
                if offer {
                    assert_eq!(offer_unit_fma(&mut ctx, 0).unwrap(), 1);
                    assert_eq!(ctx.alt_groups[0].implementations[1].ops[0].opcode, Opcode::Add);
                }
                let mut result = schedule_ssa_cpsat(
                    &ctx.ops,
                    ctx.config.cpsat.as_ref().unwrap().to_full_kernel_config(63),
                    SsaCpsatHints {
                        vector_group_lanes: Some(&ctx.vector_group_lanes),
                        zero_reserved: true,
                        alt_groups: (!ctx.alt_groups.is_empty()).then_some(&ctx.alt_groups),
                        fixed_alt_choices: fixed.as_ref().map(std::slice::from_ref),
                        ..Default::default()
                    },
                    None,
                )
                .unwrap()
                .unwrap();
                assert_eq!(result.status, CpsatStatus::Optimal);
                assert_eq!(result.lb_cycles, Some(result.makespan));
                let chosen = result.alt_resolution.as_ref().map(|result| result.chosen[0]);
                if let Some(fixed) = fixed {
                    assert_eq!(chosen, Some(fixed));
                }
                eprintln!(
                    "{source} {name} {chosen:?} objective={} bound={:?} dt={}",
                    result.makespan,
                    result.lb_cycles,
                    result.solve_stats.as_ref().unwrap().deterministic_time
                );
                if offer {
                    apply_resolution(
                        &mut ctx.ops,
                        &mut ctx.vreg_def,
                        &ctx.alt_groups,
                        Some(&ctx.vector_group_lanes),
                        &result.cycle_assignments,
                        result.alt_resolution.as_ref(),
                        &mut result.schedule_constraints,
                        &mut Vec::new(),
                    )
                    .unwrap();
                } else {
                    for (op, &cycle) in ctx.ops.iter_mut().zip(&result.cycle_assignments) {
                        op.cycle = cycle;
                    }
                }
                ctx.final_metrics.cycles = result.makespan;
                ctx.final_decisions.const_choice_encoding = result.const_choice_encoding;
                ctx.compute_accounting();
                ctx.run_pass(&AssignAddressesPass).unwrap();
                ctx.run_pass(&LowerToOpsPass).unwrap();
                let lowered = ctx.lowered_ops.as_ref().unwrap();
                for header in [7, 8] {
                    for value in [17, 0, u32::MAX] {
                        let mut actual = vec![0u32; 32];
                        actual[4..7].copy_from_slice(&[header, header + 7, header + 15]);
                        actual[0] = 1;
                        actual[1] = value;
                        let mut expected = actual.clone();
                        expected[24] = value;
                        replay_lowered_fixture(lowered, &mut actual);
                        assert_eq!(actual, expected);
                    }
                }
                scores.push(result.makespan);
            }
            assert!(scores[2] <= scores[0].min(scores[1]), "{source} {scores:?}");
            if equality == Some(true) {
                assert!(scores[2] < scores[0], "{source} {scores:?}");
            }
        }
    }

    #[test]
    fn eager_lowering_keeps_the_output_and_releases_the_multiplier() {
        for coefficient in [1, -1] {
            let mut ctx = fixture(coefficient, false, false);
            let old = ctx.ops.iter().find(|op| op.opcode == Opcode::MultiplyAdd).unwrap();
            let dest = old.dest.unwrap();
            let multiplier = old.srcs[1].as_vreg().unwrap();
            for op in &mut ctx.ops {
                op.dep_ids.clear();
            }
            let program = SsaProgram {
                ops: ctx.ops,
                vreg_def: ctx.vreg_def,
                vreg_count: ctx.vreg_count,
                const_alternatives: ctx.const_alternatives,
                zero_vreg: ctx.zero_vreg,
                vector_group_lanes: ctx.vector_group_lanes,
            };
            let (new, report) = lower(program).unwrap();
            assert_eq!(report.n_sites(), 1, "{:?}", report.refused);
            assert!(new.ops.iter().all(|op| op.dest != Some(multiplier)));
            assert!(new.ops.iter().all(|op| op.produces_constant != Some(coefficient)));
            let replacement = new.ops.iter().find(|op| op.dest == Some(dest)).unwrap();
            let expected = if coefficient == 1 { Opcode::Add } else { Opcode::Sub };
            assert_eq!(replacement.opcode, expected);
            assert!(replacement.opcode.can_shift_to_alu());
        }
    }

    #[test]
    fn eager_compaction_refuses_unrelated_conditional_ids() {
        for parent in [false, true] {
            let mut ctx = fixture(1, false, false);
            for op in &mut ctx.ops {
                op.dep_ids.clear();
            }
            let x = ctx.ops[0].dest.unwrap();
            let zero = ctx.ops[3].dest.unwrap();
            let selected = VReg::vector(ctx.vreg_count);
            let choice_id = ctx.ops.len();
            let mut choice = SsaOp::new(
                choice_id,
                Engine::Flow,
                Opcode::SelectChoice,
                Some(selected),
                vec![Operand::VReg(zero), Operand::VReg(x), Operand::VReg(zero)],
            );
            choice.delta_vreg = Some(x);
            let out = ctx.ops.last().unwrap().srcs[0].clone();
            ctx.ops.push(choice);
            ctx.ops.push(SsaOp::new(
                choice_id + 1,
                Engine::Store,
                Opcode::Vstore,
                None,
                vec![out, Operand::VReg(selected)],
            ));
            ctx.vreg_def.insert(selected, choice_id);
            let program = SsaProgram {
                ops: ctx.ops,
                vreg_def: ctx.vreg_def,
                vreg_count: ctx.vreg_count + 1,
                const_alternatives: ctx.const_alternatives,
                zero_vreg: ctx.zero_vreg,
                vector_group_lanes: ctx.vector_group_lanes,
            };
            let (control, report) = lower(program.clone()).unwrap();
            assert_eq!(report.n_sites(), 1);
            assert!(control.ops.iter().find(|op| op.opcode == Opcode::SelectChoice).unwrap().id < choice_id);
            let mut program = program;
            let unrelated = program.ops.iter_mut().find(|op| op.id == choice_id).unwrap();
            if parent {
                unrelated.select_choice_parent = Some(8);
            } else {
                unrelated.vselect_only_deps.insert(3);
            }
            let (same, report) = lower(program).unwrap();
            assert!(report.refused.unwrap().contains("conditional operation IDs"));
            let unchanged = same.ops.iter().find(|op| op.id == choice_id).unwrap();
            assert_eq!(unchanged.select_choice_parent, parent.then_some(8));
            assert_eq!(unchanged.vselect_only_deps.contains(&3), !parent);
            assert!(same.ops.iter().any(|op| op.opcode == Opcode::MultiplyAdd));
        }
    }

    #[test]
    fn refuses_an_explicit_alu_only_policy() {
        let mut ctx = fixture(1, false, true);
        ctx.config.compiler.enable_valu_shift = true;
        ctx.config.cpsat.as_mut().unwrap().valu_shift_mode = ValuShiftMode::ForceAlu;
        assert_eq!(offer_unit_fma(&mut ctx, 0).unwrap(), 0);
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
