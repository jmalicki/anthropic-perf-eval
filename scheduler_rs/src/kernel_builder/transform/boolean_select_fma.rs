//! Offer affine FMAs for Boolean selectors over shared scalar-broadcast arms.

use std::collections::{HashMap, HashSet};

use crate::cpsat_scheduler::alt_groups::{AltGroup, AltImpl};
use crate::kernel_builder::emit_ssa::compute_ssa_dependencies;
use crate::kernel_builder::pipeline::PipelineContext;
use crate::types::{Engine, Opcode, Operand, RegionKind, SsaOp, VReg};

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
pub(crate) fn offer_boolean_select_fma(
    ctx: &mut PipelineContext,
    first_vreg: u32,
    individual: bool,
    factored_shallow: bool,
) -> Result<usize, String> {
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
        let reg = if engine == Engine::Valu || opcode == Opcode::Vselect {
            VReg::vector(next_reg)
        } else {
            VReg::scalar(next_reg)
        };
        let op = SsaOp::new(next_op, engine, opcode, Some(reg), operands);
        next_reg += 1;
        next_op += 1;
        (reg, op)
    };
    let known = |v| facts.value(&graph, v).map(|word| word as u32);
    let may_replace = |op: &SsaOp, dest: VReg| {
        !aliases.contains(&dest)
            && !keep_readers.contains(&dest)
            && op.trace_id.is_none()
            && op.keep_live.is_none()
            && !op.live_out
            && op.earliest_issue.is_none()
    };
    for (index, op) in ctx.ops.iter().enumerate() {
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
        let is_bit = |v: VReg| bits.contains(&v) || known(v).is_some_and(|word| word <= 1);
        if !pred.is_vector() || !is_bit(*pred) || !may_replace(op, dest) {
            continue;
        }
        let form = |v| broadcasts.get(&v).and_then(|source| affine.get(source));
        let difference = |a, b| {
            let (a, b) = (form(a)?, form(b)?);
            (a.base == b.base && a.offset != b.offset).then_some(a.offset.wrapping_sub(b.offset))
        };
        let nested = || {
            if !factored_shallow
                || !op.region.is_some_and(|region| {
                    matches!(region.kind, RegionKind::TreeAccess(_)) && matches!(region.round, Some(3 | 14))
                })
            {
                return None;
            }
            let inner = |value| {
                let def = graph.def_index(value)?;
                let producer = &ctx.ops[def];
                if producer.engine != Engine::Flow
                    || producer.opcode != Opcode::Vselect
                    || !may_replace(producer, value)
                    || graph.readers(def) != [index]
                {
                    return None;
                }
                let [Operand::VReg(pred), Operand::VReg(yes), Operand::VReg(no)] = producer.srcs.as_slice() else {
                    return None;
                };
                Some((producer.id, *pred, *yes, *no))
            };
            let (high, first_bit, high_yes, high_no) = inner(*yes)?;
            let (low, second_bit, low_yes, low_no) = inner(*no)?;
            let delta = difference(high_yes, high_no)?;
            (high != low && first_bit == second_bit && is_bit(first_bit) && difference(low_yes, low_no) == Some(delta))
                .then_some((high, low, first_bit, high_no, low_no, delta))
        };
        let mut inline_ops = vec![op.id];
        let mut alternative = Vec::new();
        let (predicate, addend, delta, name) = if let Some((high, low, bit, high_no, low_no, delta)) = nested() {
            inline_ops.extend([high, low]);
            groups.retain(|group: &AltGroup| group.inline_ops != [high] && group.inline_ops != [low]);
            let (base, mut select) = make_op(
                Engine::Flow,
                Opcode::Vselect,
                [*pred, high_no, low_no].into_iter().map(Operand::VReg).collect(),
            );
            select.source = op.source;
            select.source_info = op.source_info.clone();
            select.region = op.region;
            select.var_type = op.var_type;
            alternative.push(select);
            (bit, base, delta, "factored-affine-fma")
        } else if let Some(delta) = individual.then(|| difference(*yes, *no)).flatten() {
            (*pred, *no, delta, "affine-fma")
        } else {
            continue;
        };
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
            [predicate, delta_vec, addend].into_iter().map(Operand::VReg).collect(),
        );
        fma.source = op.source;
        fma.source_info = op.source_info.clone();
        fma.region = op.region;
        fma.var_type = op.var_type;
        alternative.push(fma);
        groups.push(AltGroup {
            inline_ops,
            outputs: vec![dest],
            implementations: vec![
                AltImpl { name: "vselect".into(), ops: Vec::new(), outputs: vec![dest] },
                AltImpl { name: name.into(), ops: alternative, outputs: vec![out] },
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
    let mut template_defs = defs.clone();
    for group in &groups {
        for op in &group.implementations[1].ops {
            template_defs.insert(op.dest.expect("affine template defines a value"), op.id);
        }
    }
    for group in &mut groups {
        compute_ssa_dependencies(
            &mut group.implementations[1].ops,
            &template_defs,
            ctx.zero_vreg,
            Some(&ctx.vector_group_lanes),
        );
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
        assert_eq!(offer_boolean_select_fma(&mut ctx, 0, true, false).unwrap(), 2);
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
        assert_eq!(offer_boolean_select_fma(&mut ctx, synthetic.id + 1, true, false).unwrap(), 10);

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

    fn shallow_fixture(groups: usize) -> (PipelineContext, [VReg; 4]) {
        use crate::kernel_builder::config::AccessEncoding;
        use crate::types::{RegionKind, RegionTag};
        let mut ctx = fixture(1, 0, 0);
        let mut emit = SsaEmitContext::new();
        let zero = emit.reserve_zero_vreg();
        let base = emit.emit_load(zero);
        let a = emit.emit_vload(zero);
        let eight = emit.emit_const_choice(8);
        let b = emit.emit_vload(eight);
        let one = emit.emit_const_choice(1);
        let one = emit.emit_vbroadcast(one);
        let p0 = emit.emit_valu(Opcode::And, a, one);
        let p1 = emit.emit_valu(Opcode::And, b, one);
        let off0 = emit.emit_vbroadcast(base);
        let mut shifted = |amount| {
            let delta = emit.emit_const_choice(amount);
            let scalar = emit.emit_alu(Opcode::Sub, base, delta);
            emit.emit_vbroadcast(scalar)
        };
        let [off1, off2, off3] = [shifted(6), shifted(12), shifted(18)];
        for g in 0..groups {
            let low = emit.emit_vselect(p1, off1, off0);
            let high = emit.emit_vselect(p1, off3, off2);
            let prefix = emit.emit_vselect(p0, high, low);
            emit.ops.last_mut().unwrap().region = Some(RegionTag {
                id: g as u32,
                kind: RegionKind::TreeAccess(AccessEncoding::Gather),
                round: Some(14),
                group: Some(g as u32),
                depth: Some(3),
            });
            let output = emit.emit_const_choice((32 + 8 * g) as i64);
            emit.emit_vstore(output, prefix);
        }
        compute_ssa_dependencies(&mut emit.ops, &emit.vreg_def, emit.zero_vreg, Some(&emit.vector_group_lanes));
        ctx.ops = emit.ops;
        ctx.vreg_def = emit.vreg_def;
        ctx.vreg_count = emit.next_vreg_id;
        (ctx, [p0, p1, off0, off2])
    }

    #[test]
    fn three_shallow_selects_offer_one_flow_and_one_fma() {
        let (mut ctx, [p0, p1, off0, off2]) = shallow_fixture(1);
        assert_eq!(offer_boolean_select_fma(&mut ctx, 0, false, true).unwrap(), 1);
        let group = &ctx.alt_groups[0];
        assert_eq!(group.inline_ops.len(), 3);
        let [select, fma] = group.implementations[1].ops.as_slice() else {
            panic!("expected a select and an FMA");
        };
        assert_eq!(select.opcode, Opcode::Vselect);
        assert_eq!(select.srcs, [p0, off2, off0].map(Operand::VReg));
        assert_eq!(fma.opcode, Opcode::MultiplyAdd);
        assert_eq!(fma.srcs[0], Operand::VReg(p1));
        assert_eq!(fma.srcs[2].as_vreg(), select.dest);
        assert!(fma.dep_ids.contains(&select.id));
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn selected_shallow_factoring_lowers_and_replays() {
        use crate::cpsat_scheduler::alt_groups::apply_resolution;
        use crate::cpsat_scheduler::{
            schedule_ssa_cpsat, ConstChoiceMode, CpsatObjective, CpsatTuning, SsaCpsatConfig, SsaCpsatHints,
        };
        use crate::kernel_builder::pipeline::passes::{AssignAddressesPass, FilterDeadStoresPass, LowerToOpsPass};
        use crate::kernel_builder::pipeline::SchedulingDecisions;
        use crate::kernel_builder::transform::interp;

        let (mut ctx, _) = shallow_fixture(12);
        let baseline = ctx.ops.clone();
        assert_eq!(offer_boolean_select_fma(&mut ctx, 0, false, true).unwrap(), 12);
        let mut result = schedule_ssa_cpsat(
            &ctx.ops,
            SsaCpsatConfig {
                const_choice_mode: ConstChoiceMode::ForceLoad,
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
            SsaCpsatHints { alt_groups: Some(&ctx.alt_groups), zero_reserved: true, ..Default::default() },
            None,
        )
        .unwrap()
        .unwrap();
        let resolution = result.alt_resolution.as_ref().unwrap();
        assert!(resolution.chosen.contains(&1));
        apply_resolution(
            &mut ctx.ops,
            &mut ctx.vreg_def,
            &ctx.alt_groups,
            None,
            &result.cycle_assignments,
            Some(resolution),
            &mut result.schedule_constraints,
            &mut Vec::new(),
        )
        .unwrap();
        ctx.final_decisions = SchedulingDecisions {
            const_choice_encoding: result.const_choice_encoding,
            select_choice_encoding: result.select_choice_encoding,
            ..Default::default()
        };
        ctx.final_metrics.cycles = result.makespan;
        ctx.run_pass(&FilterDeadStoresPass).unwrap();
        ctx.run_pass(&AssignAddressesPass).unwrap();
        ctx.run_pass(&LowerToOpsPass).unwrap();

        let program = SsaProgram {
            ops: baseline,
            vreg_def: HashMap::new(),
            vreg_count: ctx.vreg_count,
            const_alternatives: Vec::new(),
            zero_vreg: ctx.zero_vreg,
            vector_group_lanes: ctx.vector_group_lanes,
        };
        let mut expected: Vec<u32> = (0..128u32).map(|x| x.wrapping_add(u32::MAX - 2).wrapping_add(x / 8)).collect();
        let mut actual = expected.clone();
        interp::run(&program, &mut expected).unwrap();
        replay_lowered_fixture(ctx.lowered_ops.as_ref().unwrap(), &mut actual);
        assert_eq!(actual, expected);
    }

    #[test]
    fn wider_predicate_is_not_proved_boolean() {
        let mut ctx = fixture(3, 2, 0);
        assert_eq!(offer_boolean_select_fma(&mut ctx, 0, true, false).unwrap(), 0);
        assert!(ctx.alt_groups.is_empty());
    }
}
