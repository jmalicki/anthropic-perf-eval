//! Offer a one-issue affine FMA for a Boolean select of scalar broadcasts.

use std::collections::{HashMap, HashSet};

use crate::cpsat_scheduler::alt_groups::{AltGroup, AltImpl};
use crate::kernel_builder::emit_ssa::compute_ssa_dependencies;
use crate::kernel_builder::pipeline::PipelineContext;
use crate::types::{Engine, Opcode, Operand, SsaOp, VReg};

use super::graph::SsaGraph;
use super::values::{MemoryLayout, ValueFacts};

/// Scalar expression with at most one shared base, modulo 2^32.
#[derive(Clone, Copy)]
struct Affine {
    base: Option<VReg>,
    offset: u32,
}

fn scalar_affine(op: &SsaOp, dest: VReg, form: impl Fn(VReg) -> Affine) -> Affine {
    let default = Affine { base: Some(dest), offset: 0 };
    let [Operand::VReg(a), Operand::VReg(b)] = op.srcs.as_slice() else { return default };
    if op.engine != Engine::Alu || !a.is_scalar() || !b.is_scalar() {
        return default;
    }
    let (a, b) = (form(*a), form(*b));
    match op.opcode {
        Opcode::Add if a.base.is_none() || b.base.is_none() => {
            Affine { base: a.base.or(b.base), offset: a.offset.wrapping_add(b.offset) }
        }
        Opcode::Sub if b.base.is_none() => Affine { base: a.base, offset: a.offset.wrapping_sub(b.offset) },
        _ => default,
    }
}

fn boolean_definition(op: &SsaOp, is_bit: impl Fn(VReg) -> bool) -> bool {
    match (op.engine, op.opcode, op.srcs.as_slice()) {
        (
            Engine::Alu | Engine::Valu,
            Opcode::Eq | Opcode::Ne | Opcode::Lt | Opcode::Le | Opcode::Gt | Opcode::Ge,
            [_, _],
        ) => true,
        (Engine::Alu | Engine::Valu, Opcode::And, [Operand::VReg(a), Operand::VReg(b)]) => is_bit(*a) || is_bit(*b),
        (Engine::Alu | Engine::Valu, Opcode::Or | Opcode::Xor, [Operand::VReg(a), Operand::VReg(b)]) => {
            is_bit(*a) && is_bit(*b)
        }
        (Engine::Valu, Opcode::Vbroadcast, [Operand::VReg(v)]) => is_bit(*v),
        _ => false,
    }
}

/// The inline program and its greedy schedule are already complete. Keep its
/// VSELECTs as the baseline. New setup producers are read only by alternative
/// FMAs, so the model charges their issues and lifetimes only when needed.
pub(crate) fn offer_boolean_select_fma(ctx: &mut PipelineContext, first_vreg: u32) -> Result<usize, String> {
    if ctx.ops.iter().any(|op| matches!(op.opcode, Opcode::Jump | Opcode::CondJump | Opcode::Halt)) {
        return Ok(0);
    }
    let graph = SsaGraph::new(&ctx.ops, &ctx.vector_group_lanes);
    if !graph.redefined().is_empty() {
        return Ok(0);
    }
    let facts = ValueFacts::compute(&graph, ctx.zero_vreg, &MemoryLayout::problem(0), &[]);
    let aliases: HashSet<VReg> =
        ctx.vector_group_lanes.iter().flat_map(|(&v, lanes)| std::iter::once(v).chain(lanes.iter().copied())).collect();
    let keep_readers: HashSet<VReg> =
        ctx.ops.iter().flat_map(|op| op.keep_live.iter().flatten().copied().chain(op.delta_vreg)).collect();
    let mut bits = HashSet::new();
    let mut affine: HashMap<VReg, Affine> = HashMap::new();
    let mut broadcasts: HashMap<VReg, VReg> = HashMap::new();
    let mut known_scalar = HashMap::new();
    let mut known_vector = HashMap::new();
    let mut groups = Vec::new();
    let mut setup_ops = Vec::new();
    let mut next_reg = ctx.vreg_count.max(first_vreg);
    let mut next_op = ctx.ops.iter().map(|op| op.id).max().map_or(0, |id| id + 1);
    let mut make_op = |engine, opcode, operands: Vec<Operand>| {
        let reg = if engine == Engine::Valu { VReg::vector(next_reg) } else { VReg::scalar(next_reg) };
        let op = SsaOp::new(next_op, engine, opcode, Some(reg), operands);
        next_reg += 1;
        next_op += 1;
        (reg, op)
    };
    let known = |v| facts.value(&graph, v).map(|word| word as u32);
    for op in &ctx.ops {
        let Some(dest) = op.dest else { continue };
        if let Some(word) = known(dest) {
            if dest.is_scalar() {
                known_scalar.entry(word).or_insert(dest);
            } else {
                known_vector.entry(word).or_insert(dest);
            }
        }
        if boolean_definition(op, |v| bits.contains(&v)) || known(dest).is_some_and(|v| v <= 1) {
            bits.insert(dest);
        }
        if dest.is_scalar() {
            let form = |v| affine.get(&v).copied().unwrap_or(Affine { base: Some(v), offset: 0 });
            let expr =
                known(dest).map_or_else(|| scalar_affine(op, dest, form), |offset| Affine { base: None, offset });
            affine.insert(dest, expr);
            continue;
        }
        if let (Engine::Valu, Opcode::Vbroadcast, [Operand::VReg(src)]) = (op.engine, op.opcode, op.srcs.as_slice()) {
            broadcasts.insert(dest, *src);
            continue;
        }
        let (Engine::Flow, Opcode::Vselect, [Operand::VReg(pred), Operand::VReg(yes), Operand::VReg(no)]) =
            (op.engine, op.opcode, op.srcs.as_slice())
        else {
            continue;
        };
        if !pred.is_vector()
            || !(bits.contains(pred) || known(*pred).is_some_and(|v| v <= 1))
            || aliases.contains(&dest)
            || keep_readers.contains(&dest)
            || op.trace_id.is_some()
            || op.keep_live.is_some()
            || op.live_out
            || op.earliest_issue.is_some()
        {
            continue;
        }
        let (Some(a), Some(b)) =
            (broadcasts.get(yes).and_then(|v| affine.get(v)), broadcasts.get(no).and_then(|v| affine.get(v)))
        else {
            continue;
        };
        if a.base != b.base || a.offset == b.offset {
            continue;
        }
        let delta = a.offset.wrapping_sub(b.offset);
        let delta_vec = *known_vector.entry(delta).or_insert_with(|| {
            let scalar = known_scalar.get(&delta).copied().unwrap_or_else(|| {
                let (reg, compute) =
                    if let Some((zero, inverse)) = ctx.zero_vreg.zip(known_scalar.get(&delta.wrapping_neg())) {
                        make_op(Engine::Alu, Opcode::Sub, vec![Operand::VReg(zero), Operand::VReg(*inverse)])
                    } else {
                        make_op(Engine::Load, Opcode::Const, vec![Operand::Imm(i64::from(delta))])
                    };
                setup_ops.push(compute);
                reg
            });
            let (reg, broadcast) = make_op(Engine::Valu, Opcode::Vbroadcast, vec![Operand::VReg(scalar)]);
            setup_ops.push(broadcast);
            reg
        });
        let (out, mut fma) = make_op(
            Engine::Valu,
            Opcode::MultiplyAdd,
            [*pred, delta_vec, *no].into_iter().map(Operand::VReg).collect(),
        );
        fma.source = op.source;
        fma.source_info = op.source_info.clone();
        fma.region = op.region;
        fma.var_type = op.var_type;
        groups.push(AltGroup {
            inline_ops: vec![op.id],
            outputs: vec![dest],
            implementations: vec![
                AltImpl { name: "vselect".into(), ops: Vec::new(), outputs: vec![dest] },
                AltImpl { name: "affine-fma".into(), ops: vec![fma], outputs: vec![out] },
            ],
        });
    }
    if groups.is_empty() {
        return Ok(0);
    }

    let mut defs = ctx.vreg_def.clone();
    for op in &setup_ops {
        defs.insert(op.dest.expect("affine setup defines a value"), op.id);
    }
    let resolve =
        |ops: &mut [SsaOp]| compute_ssa_dependencies(ops, &defs, ctx.zero_vreg, Some(&ctx.vector_group_lanes));
    resolve(&mut setup_ops);
    let mut templates: Vec<_> = groups.iter_mut().flat_map(|g| g.implementations[1].ops.drain(..)).collect();
    resolve(&mut templates);
    for (group, fma) in groups.iter_mut().zip(templates) {
        group.implementations[1].ops.push(fma);
    }

    let start = ctx.ops.len();
    ctx.ops.extend(setup_ops);
    let roots = |op: &SsaOp| op.engine == Engine::Store || op.trace_id.is_some();
    let expansion =
        crate::cpsat_scheduler::alt_groups::Expansion::build(&ctx.ops, &groups, &roots, Some(&ctx.vector_group_lanes));
    let preserves_shifted_hint = expansion.as_ref().is_ok_and(|exp| {
        exp.optional
            .iter()
            .zip(&exp.ops)
            .all(|(presence, op)| presence.is_none() || !ctx.greedy_decisions.shifted_ops.contains(&op.id))
    });
    if !preserves_shifted_hint {
        ctx.ops.truncate(start);
        return Err(expansion
            .err()
            .unwrap_or_else(|| "Boolean select FMA offers would lose a shifted producer in the baseline hint".into()));
    }
    ctx.vreg_def = defs;
    ctx.vreg_count = next_reg;
    let count = groups.len();
    ctx.alt_groups.extend(groups);
    Ok(count)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::cpsat_scheduler::alt_groups::{Expansion, Optional};
    use crate::kernel_builder::pipeline::PipelineConfig;
    use crate::kernel_builder::{SsaEmitContext, SsaProgram};

    fn fixture(mask: u32, selects: i64, shared_selects: i64) -> PipelineContext {
        let mut emit = SsaEmitContext::new();
        let zero = emit.reserve_zero_vreg();
        let input = emit.emit_load(zero);
        let raw_pred = emit.emit_vload(zero);
        let mask = emit.emit_const_choice(i64::from(mask));
        let mask = emit.emit_vbroadcast(mask);
        let pred = emit.emit_valu(Opcode::And, raw_pred, mask);
        let six = emit.emit_const_choice(6);
        let minus_six = emit.emit_alu(Opcode::Sub, input, six);
        let yes = emit.emit_vbroadcast(minus_six);
        let no = emit.emit_vbroadcast(input);
        for address in (1..=selects).map(|block| block * 8) {
            let chosen = emit.emit_vselect(pred, yes, no);
            let address = emit.emit_const_choice(address);
            emit.emit_vstore(address, chosen);
        }
        for block in selects + 1..=selects + shared_selects {
            let chosen = emit.emit_select_choice(pred, yes, no);
            let address = emit.emit_const_choice(block * 8);
            emit.emit_vstore(address, chosen);
        }
        compute_ssa_dependencies(&mut emit.ops, &emit.vreg_def, emit.zero_vreg, Some(&emit.vector_group_lanes));
        let program = SsaProgram {
            ops: emit.ops,
            vreg_def: emit.vreg_def,
            vreg_count: emit.next_vreg_id,
            const_alternatives: emit.const_alternatives,
            zero_vreg: emit.zero_vreg,
            vector_group_lanes: emit.vector_group_lanes,
        };
        PipelineContext::new(program, PipelineConfig::default())
    }

    #[test]
    fn two_boolean_selects_share_their_conditional_delta_setup() {
        let mut ctx = fixture(1, 2, 0);
        let inline = ctx.ops.len();
        assert_eq!(offer_boolean_select_fma(&mut ctx, 0).unwrap(), 2);
        assert_eq!(ctx.ops.len(), inline + 2);
        assert_eq!(ctx.ops[inline].opcode, Opcode::Sub);
        assert_eq!(ctx.ops[inline + 1].opcode, Opcode::Vbroadcast);
        for group in &ctx.alt_groups {
            let original = ctx.ops.iter().find(|op| group.inline_ops.contains(&op.id)).unwrap();
            assert_eq!(original.opcode, Opcode::Vselect);
            let [fma] = group.implementations[1].ops.as_slice() else { panic!("expected one alternate FMA") };
            assert_eq!(fma.opcode, Opcode::MultiplyAdd);
            assert_eq!(fma.srcs[0], original.srcs[0]);
            assert_eq!(fma.srcs[1].as_vreg(), ctx.ops[inline + 1].dest);
            assert_eq!(fma.srcs[2], original.srcs[2]);
        }
        let expansion = Expansion::build(&ctx.ops, &ctx.alt_groups, &|op| op.engine == Engine::Store, None).unwrap();
        assert!(matches!(&expansion.optional[inline], Some(Optional::Producer { readers }) if readers.len() == 1));
        assert!(matches!(&expansion.optional[inline + 1], Some(Optional::Producer { readers }) if readers.len() == 2));
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn native_affine_and_shared_sub_lower_and_replay_together() {
        use crate::cpsat_scheduler::alt_groups::apply_resolution;
        use crate::cpsat_scheduler::{
            build_cse_groups, schedule_ssa_cpsat, ConstChoiceMode, CpsatObjective, CpsatTuning, SelectChoiceMode,
            SsaCpsatConfig, SsaCpsatHints,
        };
        use crate::kernel_builder::pipeline::passes::{AssignAddressesPass, FilterDeadStoresPass, LowerToOpsPass};
        use crate::kernel_builder::pipeline::SchedulingDecisions;
        use crate::kernel_builder::transform::interp;

        let mut ctx = fixture(1, 10, 2);
        let baseline = ctx.ops.clone();
        let mut cse_groups = build_cse_groups(&ctx.ops);
        assert_eq!(cse_groups.len(), 1);
        let synthetic = cse_groups[0].sub_temp_vreg;
        let old_consumers = cse_groups[0].consumer_indices.clone();
        let consumer_ids: Vec<_> = old_consumers.iter().map(|&i| ctx.ops[i].id).collect();
        let true_id = ctx.ops[cse_groups[0].producer_true_idx.unwrap()].id;
        let false_id = ctx.ops[cse_groups[0].producer_false_idx.unwrap()].id;
        assert_eq!(offer_boolean_select_fma(&mut ctx, synthetic.id + 1).unwrap(), 10);

        let mut result = schedule_ssa_cpsat(
            &ctx.ops,
            SsaCpsatConfig {
                const_choice_mode: ConstChoiceMode::ForceLoad,
                select_choice_mode: SelectChoiceMode::ForceFma,
                enable_valu_shift: false,
                deterministic_time_limit: Some(1.0),
                tuning: CpsatTuning {
                    workers: 1,
                    random_seed: Some(0),
                    objective: CpsatObjective::Makespan,
                    ..Default::default()
                },
                ..Default::default()
            },
            SsaCpsatHints {
                alt_groups: Some(&ctx.alt_groups),
                cse_groups: Some(&cse_groups),
                zero_reserved: true,
                ..Default::default()
            },
            None,
        )
        .unwrap()
        .unwrap();
        let resolution = result.alt_resolution.as_ref().unwrap();
        assert!(resolution.chosen.contains(&1));
        assert!(result.cse_group_results[0].sub_active);
        apply_resolution(
            &mut ctx.ops,
            &mut ctx.vreg_def,
            &ctx.alt_groups,
            None,
            &result.cycle_assignments,
            Some(resolution),
            &mut result.schedule_constraints,
            &mut cse_groups,
        )
        .unwrap();
        let group = &cse_groups[0];
        assert_ne!(group.consumer_indices, old_consumers);
        assert_eq!(group.consumer_indices.iter().map(|&i| ctx.ops[i].id).collect::<Vec<_>>(), consumer_ids);
        assert_eq!(ctx.ops[group.producer_true_idx.unwrap()].id, true_id);
        assert_eq!(ctx.ops[group.producer_false_idx.unwrap()].id, false_id);
        assert_eq!(group.sub_temp_vreg, synthetic);

        ctx.final_decisions = SchedulingDecisions {
            const_choice_encoding: result.const_choice_encoding,
            select_choice_encoding: result.select_choice_encoding,
            cse_groups,
            cse_group_results: result.cse_group_results,
            ..Default::default()
        };
        ctx.final_metrics.cycles = result.makespan;
        ctx.run_pass(&FilterDeadStoresPass).unwrap();
        ctx.run_pass(&AssignAddressesPass).unwrap();
        ctx.run_pass(&LowerToOpsPass).unwrap();

        let lowered = ctx.lowered_ops.as_ref().unwrap();
        assert_eq!(
            lowered
                .iter()
                .filter(|op| op.engine == Engine::Valu && op.slot[0] == crate::types::SlotVal::Str("-".into()))
                .count(),
            1,
            "exactly one shared vector subtraction is lowered",
        );
        let program = SsaProgram {
            ops: baseline,
            vreg_def: HashMap::new(),
            vreg_count: ctx.vreg_count,
            const_alternatives: Vec::new(),
            zero_vreg: ctx.zero_vreg,
            vector_group_lanes: ctx.vector_group_lanes,
        };
        let mut expected: Vec<u32> = (0..112).map(|x: u32| x.wrapping_add(u32::MAX - 2)).collect();
        let mut actual = expected.clone();
        interp::run(&program, &mut expected).unwrap();
        replay_lowered_fixture(lowered, &mut actual);
        assert_eq!(actual, expected);
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn affine_ssa_fixed_instructions_and_open_offers_are_rescheduled_exactly() {
        use crate::cpsat_scheduler::{ConstChoiceMode, CpsatObjective, CpsatStatus, CpsatTuning, SymmetryRows};
        use crate::kernel_builder::pipeline::passes::{
            AssignAddressesPass, ComputeBoundsPass, CpSatSchedulePass, FilterDeadStoresPass, GreedySchedulePass,
            LowerToOpsPass,
        };
        use crate::kernel_builder::pipeline::CpSatPipelineConfig;
        use crate::types::VLEN;

        const OUTPUTS: usize = 10;
        let solve = |open: bool| {
            let mut ctx = fixture(1, OUTPUTS as i64, 0);
            ctx.config.compiler.enable_valu_shift = false;
            ctx.config.cpsat = Some(CpSatPipelineConfig {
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
                    ..Default::default()
                },
                ..Default::default()
            });
            ctx.run_pass(&ComputeBoundsPass).unwrap();
            ctx.run_pass(&GreedySchedulePass).unwrap();
            let hint: Vec<_> = ctx.ops.iter().map(|op| op.cycle).collect();
            assert!(hint.iter().all(|&cycle| cycle >= 0));
            if open {
                assert_eq!(offer_boolean_select_fma(&mut ctx, 0).unwrap(), OUTPUTS);
            }
            ctx.run_pass(&CpSatSchedulePass).unwrap();
            let makespan = ctx.final_metrics.cycles;
            let diagnostics = ctx.cpsat_extra.as_ref().unwrap();
            let (stats, status) = diagnostics.solve.as_ref().unwrap();
            assert_eq!(*status, CpsatStatus::Optimal);
            assert_eq!(diagnostics.lb_cycles, Some(makespan));
            let scratch = diagnostics.cpsat_scratch_budget.unwrap();
            assert!(scratch > 0);
            let deterministic_time = stats.deterministic_time;
            let alternatives = ctx.ops.iter().filter(|op| op.opcode == Opcode::MultiplyAdd).count();
            ctx.run_pass(&FilterDeadStoresPass).unwrap();
            ctx.compute_accounting();
            ctx.run_pass(&AssignAddressesPass).unwrap();
            ctx.run_pass(&LowerToOpsPass).unwrap();
            let lowered = ctx.lowered_ops.as_ref().unwrap();
            assert_eq!(lowered.iter().map(|op| op.cycle).max().unwrap() as usize + 1, makespan);
            let mut slots = HashMap::new();
            for op in lowered {
                let count = slots.entry((op.cycle, op.engine)).or_insert(0);
                *count += 1;
                assert!(*count <= op.engine.slot_limit());
            }

            for seed in [0u32, 17, 5, u32::MAX - 2] {
                let mut actual: Vec<u32> =
                    (0..(OUTPUTS + 2) * VLEN).map(|i| seed.wrapping_add((i as u32).wrapping_mul(0x9e3779b9))).collect();
                let mut expected = actual.clone();
                let base = actual[0];
                let expected_lanes: Vec<_> = actual[..VLEN]
                    .iter()
                    .map(|&word| if word & 1 == 1 { base.wrapping_sub(6) } else { base })
                    .collect();
                for record in expected[VLEN..(OUTPUTS + 1) * VLEN].chunks_exact_mut(VLEN) {
                    record.copy_from_slice(&expected_lanes);
                }
                replay_lowered_fixture(lowered, &mut actual);
                assert_eq!(actual, expected, "full-memory semantics at seed {seed}, offers={open}");
            }
            eprintln!(
                "affine SSA offers={open} chosen={alternatives} makespan={makespan} scratch={scratch} det_time={deterministic_time:.9}"
            );
            (makespan, hint, scratch)
        };

        let (fixed, fixed_hint, fixed_scratch) = solve(false);
        let (open, open_hint, open_scratch) = solve(true);
        assert_eq!(fixed_hint, open_hint);
        assert_eq!(fixed_scratch, open_scratch);
        assert!(open <= fixed, "the original fixed-instruction optimum remains available");
    }

    #[cfg(feature = "cpsat")]
    fn replay_lowered_fixture(ops: &[crate::types::Op], memory: &mut [u32]) {
        use crate::types::{SlotVal, VLEN};
        use std::collections::BTreeMap;

        let mut bundles = BTreeMap::<_, Vec<_>>::new();
        for op in ops {
            bundles.entry(op.cycle).or_default().push(op);
        }
        let mut scratch = vec![0u32; crate::kernel_builder::config::SCRATCH_SIZE];
        for bundle in bundles.values() {
            let input = scratch.clone();
            for op in bundle {
                let SlotVal::Str(name) = &op.slot[0] else { panic!("missing opcode") };
                let arg = |i| match op.slot[i] {
                    SlotVal::Int(x) => x as usize,
                    _ => panic!("expected operand"),
                };
                let d = arg(1);
                let lanes = if matches!(op.engine, Engine::Valu | Engine::Store)
                    || matches!(name.as_str(), "vload" | "vselect")
                {
                    VLEN
                } else {
                    1
                };
                for lane in 0..lanes {
                    let value = match name.as_str() {
                        "const" => arg(2) as u32,
                        "load" | "vload" => memory[input[arg(2)] as usize + lane],
                        "vbroadcast" => input[arg(2)],
                        "-" => input[arg(2) + lane].wrapping_sub(input[arg(3) + lane]),
                        "&" => input[arg(2) + lane] & input[arg(3) + lane],
                        "multiply_add" => {
                            input[arg(2) + lane].wrapping_mul(input[arg(3) + lane]).wrapping_add(input[arg(4) + lane])
                        }
                        "vselect" => {
                            let src = if input[arg(2) + lane] != 0 { arg(3) } else { arg(4) };
                            input[src + lane]
                        }
                        "vstore" => {
                            memory[input[d] as usize + lane] = input[arg(2) + lane];
                            continue;
                        }
                        _ => panic!("unexpected lowered fixture instruction {name}"),
                    };
                    scratch[d + lane] = value;
                }
            }
        }
    }

    #[test]
    fn wider_predicate_is_not_proved_boolean() {
        let mut ctx = fixture(3, 2, 0);
        assert_eq!(offer_boolean_select_fma(&mut ctx, 0).unwrap(), 0);
        assert!(ctx.alt_groups.is_empty());
    }
}
