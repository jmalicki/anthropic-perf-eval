//! Offer affine FMAs for Boolean selectors over shared scalar-broadcast arms.

use std::collections::{HashMap, HashSet};

use crate::cpsat_scheduler::alt_groups::{AltGroup, AltImpl};
use crate::cpsat_scheduler::CseGroup;
use crate::kernel_builder::emit_ssa::compute_ssa_dependencies;
use crate::kernel_builder::pipeline::PipelineContext;
use crate::types::{Engine, Opcode, Operand, RegionKind, SsaOp, VReg};

use super::address_bounds::valid_operand_kinds;
use super::collected_field_select::{displacement, plain_parallel_word, plain_vector_constant};
use super::graph::SsaGraph;
use super::pure_cse;
use super::values::{reserved_zero_vector_equality, safe_literals, MemoryLayout, ValueFacts};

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

pub(super) fn boolean_definition(op: &SsaOp, is_bit: impl Fn(VReg) -> bool) -> bool {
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
    cse_groups: &[CseGroup],
) -> Result<usize, String> {
    offer(ctx, first_vreg, individual, factored_shallow, cse_groups, None)
}

/// The final warm start can contain shifts introduced by section repair.
#[cfg(feature = "cpsat")]
pub(crate) fn offer_tagged_boolean_select_fma(
    ctx: &mut PipelineContext,
    first_vreg: u32,
    cse_groups: &[CseGroup],
    shift_hints: Option<&HashSet<usize>>,
) -> Result<usize, String> {
    let factored = ctx.config.cpsat.as_ref().is_some_and(|cfg| cfg.tuning.factored_shallow_addresses);
    offer(ctx, first_vreg, true, factored, cse_groups, shift_hints)
}

fn offer(
    ctx: &mut PipelineContext,
    first_vreg: u32,
    individual: bool,
    factored_shallow: bool,
    cse_groups: &[CseGroup],
    shift_hints: Option<&HashSet<usize>>,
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
    // Shared SUB timing and scratch use the original operand definitions.
    // Leave those selects mandatory while still offering independent selects.
    let keep_readers: HashSet<VReg> = ctx
        .ops
        .iter()
        .flat_map(|op| op.keep_live.iter().flatten().copied().chain(op.delta_vreg))
        .chain(cse_groups.iter().flat_map(|group| [group.true_val, group.false_val]))
        .collect();
    // The factored arm drops one path through each inner select. Distinguish
    // explicit ordering from ordinary value edges, even when the ordered op
    // remains live for a different consumer.
    let mut ordered = HashSet::new();
    if factored_shallow {
        for (index, op) in ctx.ops.iter().enumerate() {
            let data: HashSet<_> = graph.producers(index).into_iter().map(|p| ctx.ops[p].id).collect();
            for id in op
                .dep_ids
                .iter()
                .filter(|id| !data.contains(id))
                .chain(op.vselect_only_deps.iter())
                .chain(op.fma_only_deps.iter())
                .chain(op.mem_deps.iter().map(|(id, _)| id))
            {
                ordered.extend([op.id, *id]);
            }
        }
    }
    let reserved_zero =
        ctx.zero_vreg.filter(|v| v.is_scalar() && graph.def_index(*v).is_none() && !aliases.contains(v));
    let (safe_words, named_suppliers) =
        if factored_shallow { safe_literals(&graph, reserved_zero.is_some(), &ordered) } else { Default::default() };
    let certified_only = factored_shallow;
    let factored_shallow = factored_shallow
        && !ctx.ops.iter().any(|op| {
            op.opcode == Opcode::Pause || !(valid_operand_kinds(op) || reserved_zero_vector_equality(op, reserved_zero))
        });
    let mut factored_bits = HashSet::new();
    let mut factored_deltas = HashMap::new();
    let mut bits = HashSet::new();
    let mut affine: HashMap<VReg, Affine> = HashMap::new();
    let mut broadcasts: HashMap<VReg, VReg> = HashMap::new();
    let mut known_scalar = HashMap::new();
    let mut known_vector = HashMap::new();
    let mut groups = Vec::new();
    let mut setup_ops = Vec::new();
    // A prior group can own an exclusive literal and its broadcast together.
    // Only its declared outputs may be read by new delta producers.
    let occupied: HashSet<_> = ctx.alt_groups.iter().flat_map(|g| g.inline_ops.iter().copied()).collect();
    let outputs: HashSet<_> = ctx.alt_groups.iter().flat_map(|g| g.outputs.iter().copied()).collect();
    let reserved = cse_groups.iter().map(|g| g.sub_temp_vreg.id + 1).max().unwrap_or(0);
    let mut next_reg = ctx.vreg_count.max(first_vreg).max(reserved);
    let mut next_op = ctx
        .ops
        .iter()
        .chain(ctx.alt_groups.iter().flat_map(|g| g.implementations.iter().flat_map(|arm| &arm.ops)))
        .map(|op| op.id)
        .max()
        .map_or(0, |id| id + 1);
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
        !occupied.contains(&op.id)
            && !aliases.contains(&dest)
            && !keep_readers.contains(&dest)
            && op.trace_id.is_none()
            && op.keep_live.is_none()
            && !op.live_out
            && op.earliest_issue.is_none()
    };
    for (index, op) in ctx.ops.iter().enumerate() {
        let Some(dest) = op.dest else { continue };
        if let Some(word) = known(dest).filter(|_| !occupied.contains(&op.id) || outputs.contains(&dest)) {
            if dest.is_scalar() {
                known_scalar.entry(word).or_insert(dest);
            } else {
                known_vector.entry(word).or_insert(dest);
            }
        }
        if boolean_definition(op, |v| bits.contains(&v)) || known(dest).is_some_and(|v| v <= 1) {
            bits.insert(dest);
        }
        if factored_shallow
            && plain_vector_constant(op)
            && ((valid_operand_kinds(op) && boolean_definition(op, |v| factored_bits.contains(&v)))
                || reserved_zero_vector_equality(op, reserved_zero)
                || safe_words.get(&dest).is_some_and(|word| *word <= 1))
        {
            factored_bits.insert(dest);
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
        if !pred.is_vector() || !(is_bit(*pred) || factored_bits.contains(pred)) || !may_replace(op, dest) {
            continue;
        }
        let form = |v| broadcasts.get(&v).and_then(|source| affine.get(source));
        let difference = |a, b| {
            let (a, b) = (form(a)?, form(b)?);
            (a.base == b.base && a.offset != b.offset).then_some(a.offset.wrapping_sub(b.offset))
        };
        let safely_dropped = |op: &SsaOp, value: VReg| {
            plain_parallel_word(op)
                && may_replace(op, value)
                && !ordered.contains(&op.id)
                && valid_operand_kinds(op)
                && (pure_cse::supported(op, value) || safe_words.contains_key(&value))
        };
        // Every effect or independently ordered definition must still
        // precede the result via an operand kept in the factored arm.
        let ancestors = |operands: &[VReg]| {
            let mut seen = HashSet::new();
            let mut pending: Vec<_> = operands.iter().filter_map(|v| graph.def_index(*v)).collect();
            while let Some(i) = pending.pop() {
                if seen.insert(i) {
                    pending.extend(graph.producers(i));
                }
            }
            seen
        };
        let pure_difference = |removed: &[VReg], retained: &[VReg]| {
            let retained = ancestors(retained);
            ancestors(removed).difference(&retained).all(|&i| {
                let dropped = &ctx.ops[i];
                dropped.dest.is_some_and(|value| safely_dropped(dropped, value))
            })
        };
        let single_delta = || {
            if !individual {
                return None;
            }
            if !certified_only {
                return is_bit(*pred).then(|| difference(*yes, *no)).flatten();
            }
            if !factored_shallow || !factored_bits.contains(pred) || !safely_dropped(op, dest) {
                return None;
            }
            let delta = displacement(&graph, &safe_words, *yes, *no, 8)?;
            (delta != 0 && pure_difference(&[*yes], &[*pred, *no])).then_some(delta)
        };
        let nested = || {
            if !factored_shallow
                || !factored_bits.contains(pred)
                || !pure_cse::supported(op, dest)
                || !op.region.is_some_and(|region| {
                    matches!(region.kind, RegionKind::TreeAccess(_)) && matches!(region.round, Some(3 | 14))
                })
            {
                return None;
            }
            if !safely_dropped(op, dest) {
                return None;
            }
            let inner = |value| {
                let def = graph.def_index(value)?;
                let producer = &ctx.ops[def];
                if producer.engine != Engine::Flow
                    || producer.opcode != Opcode::Vselect
                    || !safely_dropped(producer, value)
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
            if high == low || first_bit != second_bit || !factored_bits.contains(&first_bit) {
                return None;
            }
            let delta = displacement(&graph, &safe_words, high_yes, high_no, 8)?;
            if delta == 0 || displacement(&graph, &safe_words, low_yes, low_no, 8)? != delta {
                return None;
            }
            if !pure_difference(&[high_yes, low_yes], &[*pred, first_bit, high_no, low_no]) {
                return None;
            }
            Some((high, low, first_bit, high_no, low_no, delta))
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
        } else if let Some(delta) = single_delta() {
            (*pred, *no, delta, "affine-fma")
        } else {
            continue;
        };
        let delta_vec = if certified_only {
            *factored_deltas.entry(delta).or_insert_with(|| {
                let (literal, constant) = make_op(Engine::Load, Opcode::Const, vec![Operand::Imm(i64::from(delta))]);
                let (vector, broadcast) = make_op(Engine::Valu, Opcode::Vbroadcast, vec![Operand::VReg(literal)]);
                setup_ops.extend([constant, broadcast]);
                vector
            })
        } else {
            *known_vector.entry(delta).or_insert_with(|| {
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
            })
        };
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
            conditional_scratch_input: None,
            address_bindings: Vec::new(),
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
    let count = groups.len();
    let mut combined = ctx.alt_groups.clone();
    combined.extend_from_slice(&groups);
    let expansion = crate::cpsat_scheduler::alt_groups::Expansion::build(
        &ctx.ops,
        &combined,
        &roots,
        Some(&ctx.vector_group_lanes),
    )
    .and_then(|exp| {
        #[cfg(feature = "cpsat")]
        exp.check_shared_subtractions(cse_groups, Some(&ctx.vector_group_lanes))?;
        Ok(exp)
    });
    let preserves_shifted_hint = expansion.as_ref().is_ok_and(|exp| {
        exp.optional.iter().zip(&exp.ops).all(|(presence, op)| {
            presence.is_none()
                || (!ctx.greedy_decisions.shifted_ops.contains(&op.id)
                    && !shift_hints.is_some_and(|ids| ids.contains(&op.id))
                    && (!factored_shallow || !named_suppliers.contains(&op.id)))
        })
    });
    if !preserves_shifted_hint {
        ctx.ops.truncate(start);
        if factored_shallow || (shift_hints.is_some() && expansion.is_ok()) {
            return Ok(0);
        }
        return Err(expansion
            .err()
            .unwrap_or_else(|| "Boolean select FMA offers would lose a shifted producer in the baseline hint".into()));
    }
    ctx.vreg_def = defs;
    ctx.vreg_count = next_reg;
    ctx.alt_groups = combined;
    Ok(count)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::cpsat_scheduler::alt_groups::{Expansion, Optional};
    use crate::kernel_builder::pipeline::PipelineConfig;
    #[cfg(feature = "cpsat")]
    use crate::kernel_builder::transform::tests_lowered_fixture::replay_lowered_fixture;
    use crate::kernel_builder::{SsaEmitContext, SsaProgram};

    fn fixture(mask: u32, selects: i64, shared_selects: i64) -> PipelineContext {
        context(emit_fixture(mask, selects, shared_selects))
    }

    fn emit_fixture(mask: u32, selects: i64, shared_selects: i64) -> SsaEmitContext {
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
        emit
    }

    fn context(mut emit: SsaEmitContext) -> PipelineContext {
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

    /// Words with pseudo-random contents (a fixed LCG), so the test is deterministic.
    fn memories(count: usize, len: usize) -> Vec<Vec<u32>> {
        let mut state = 0x2545_f491_u64;
        (0..count)
            .map(|_| {
                (0..len)
                    .map(|_| {
                        state = state.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
                        (state >> 33) as u32
                    })
                    .collect()
            })
            .collect()
    }

    #[test]
    fn greedy_resolution_to_the_fma_keeps_memory() {
        // #948 review (a), #949 review (d): each group's FMA resolved in turn, interpreted.
        use crate::kernel_builder::pipeline::passes::resolve_alt_groups::assert_each_implementation_preserves_memory;
        let covered = assert_each_implementation_preserves_memory(|| fixture(1, 2, 0), &memories(16, 64));
        assert_eq!(covered.into_iter().collect::<Vec<_>>(), ["affine-fma"]);
    }

    #[test]
    fn two_boolean_selects_share_their_conditional_delta_setup() {
        let mut ctx = fixture(1, 2, 0);
        let inline = ctx.ops.len();
        assert_eq!(offer_boolean_select_fma(&mut ctx, 0, true, false, &[]).unwrap(), 2);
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
    fn tagging_keeps_both_shared_sub_inputs_and_offers_an_independent_select() {
        let mut emit = emit_fixture(1, 3, 0);
        let mut selects = emit.ops.iter().filter(|op| op.opcode == Opcode::Vselect);
        let first = selects.next().unwrap();
        let pred = first.srcs[0].as_vreg().unwrap();
        let yes = first.dest.unwrap();
        let no = selects.next().unwrap().dest.unwrap();
        let independent = selects.next().unwrap().dest.unwrap();
        for address in [32, 40] {
            let value = emit.emit_select_choice(pred, yes, no);
            let dst = emit.emit_const_choice(address);
            emit.emit_vstore(dst, value);
        }
        let mut ctx = context(emit);
        let cse = crate::cpsat_scheduler::build_cse_groups(&ctx.ops);
        assert_eq!(cse.len(), 1);
        assert_eq!(offer_tagged_boolean_select_fma(&mut ctx, 0, &cse, None).unwrap(), 1);
        assert_eq!(ctx.alt_groups[0].outputs, [independent]);
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn tagged_constants_selects_and_unit_fma_preserve_the_warm_start() {
        use crate::cpsat_scheduler::alt_groups::{present_ops, unplaced_resolution};
        use crate::cpsat_scheduler::build_cse_groups;
        use crate::kernel_builder::transform::{constant_materialization, unit_fma};
        use crate::types::VLEN;

        let mut emit = emit_fixture(1, 2, 2);
        let x = emit.emit_vload(emit.zero_vreg.unwrap());
        let one = emit.emit_valu(Opcode::Eq, x, x);
        let doubled = emit.emit_fma(x, one, x);
        let a = emit.emit_const_choice(6);
        let b = emit.emit_const_choice(35);
        let address = emit.emit_alu(Opcode::Add, a, b);
        emit.emit_vstore(address, doubled);
        let mut ctx = context(emit);
        ctx.config.compiler.enable_valu_shift = true;
        let original = ctx.ops.len();
        let cse = build_cse_groups(&ctx.ops);
        assert_eq!(cse.len(), 1);
        let constants =
            constant_materialization::offer_shared(&mut ctx, &[None; VLEN], MemoryLayout::problem(0), &cse, None, None)
                .unwrap();
        assert!(constants > 0);
        let setup = ctx.ops.len();
        assert_eq!(offer_tagged_boolean_select_fma(&mut ctx, 0, &cse, None).unwrap(), 2);
        assert_eq!(ctx.ops.len(), setup + 2);
        // A scalarized equality in the repaired hint cannot become an optional
        // VALU issue. Refusing the unit arm must leave all earlier tags intact.
        let shifted = HashSet::from([ctx.vreg_def[&one]]);
        assert_eq!(unit_fma::offer_tagged_unit_fma(&mut ctx, 0, &cse, Some(&shifted)).unwrap(), 0);
        assert_eq!(ctx.alt_groups.len(), constants + 2);
        assert_eq!(unit_fma::offer_tagged_unit_fma(&mut ctx, 0, &cse, None).unwrap(), 1);
        let exp = Expansion::build(
            &ctx.ops,
            &ctx.alt_groups,
            &|op| op.engine == Engine::Store,
            Some(&ctx.vector_group_lanes),
        )
        .unwrap();
        exp.check_shared_subtractions(&cse, Some(&ctx.vector_group_lanes)).unwrap();
        let mut chosen = vec![0; exp.groups.len()];
        let present = |choices: &[usize]| present_ops(&exp, &unplaced_resolution(&exp, choices).unwrap());
        let inline = present(&chosen);
        assert!(inline[..original].iter().all(|&on| on));
        assert!(inline[original..].iter().all(|&on| !on));
        // A single shared subtraction and broadcast survive either FMA.
        for (left, right) in [(1, 0), (0, 1), (1, 1)] {
            chosen[constants..].copy_from_slice(&[left, right, 1]);
            let selected = present(&chosen);
            assert!(selected[setup] && selected[setup + 1]);
            assert!(!selected[ctx.ops.iter().position(|op| op.dest == Some(one)).unwrap()]);
        }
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
        assert_eq!(offer_boolean_select_fma(&mut ctx, synthetic.id + 1, true, false, &[]).unwrap(), 10);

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
        let solve = |open: bool, windows: bool| {
            let mut ctx = fixture(1, OUTPUTS as i64, 0);
            ctx.config.compiler.enable_valu_shift = false;
            ctx.config.cpsat = Some(CpSatPipelineConfig {
                const_choice_mode: ConstChoiceMode::ForceLoad,
                force_zero_gap: true,
                deterministic_time_limit: Some(1.0),
                verbose: false,
                tuning: CpsatTuning {
                    workers: 1,
                    debug_ablations: crate::debug_ablations::CpsatDebugAblations {
                        bounds: crate::debug_ablations::BoundAblations {
                            disable_pooled_issue: !windows,
                            ..Default::default()
                        },
                        ..Default::default()
                    },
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
                use crate::kernel_builder::pipeline::passes::resolve_alt_groups::GreedyAltPolicy;
                ctx.config.compiler.greedy_alt_policy = GreedyAltPolicy::Tag;
            }
            assert!(ctx.alt_groups.is_empty());
            ctx.run_pass(&CpSatSchedulePass).unwrap();
            assert!(ctx.alt_groups.is_empty());
            if open {
                let sites: HashMap<_, _> = ctx.transform_sites.iter().map(|(k, v)| (k.as_str(), *v)).collect();
                assert_eq!(sites["tag-select-offers"], OUTPUTS);
                assert!(sites["tag-select-taken"] > 0);
                assert!(sites["tag-shared-producers"] > 0);
                assert!(sites["tag-optional-broadcasts"] > 0);
                assert_eq!(sites["tag-broadcasts-retired"], usize::from(sites["tag-select-taken"] == OUTPUTS));
            }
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

        let (fixed, fixed_hint, fixed_scratch) = solve(false, false);
        let (open, open_hint, open_scratch) = solve(true, false);
        let (with_windows, window_hint, window_scratch) = solve(true, true);
        assert_eq!((with_windows, window_hint, window_scratch), (open, open_hint.clone(), open_scratch));
        assert_eq!(fixed_hint, open_hint);
        assert_eq!(fixed_scratch, open_scratch);
        assert_eq!((fixed, open), (15, 9));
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
        assert_eq!(offer_boolean_select_fma(&mut ctx, 0, false, true, &[]).unwrap(), 1);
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

    #[test]
    fn rejects_unauthenticated_shallow_displacement_and_lost_ordering() {
        use crate::types::{ConstEncoding, VecConstEncoding};

        let (mut false_constant, _) = shallow_fixture(1);
        let wrong = false_constant.ops.iter_mut().find(|op| op.produces_constant == Some(6)).unwrap();
        wrong.const_alternatives = Some(vec![ConstEncoding::Load, ConstEncoding::AddImm { value: 7 }]);
        assert_eq!(offer_boolean_select_fma(&mut false_constant, 0, false, true, &[]).unwrap(), 0);
        assert_eq!(offer_boolean_select_fma(&mut false_constant, 0, true, true, &[]).unwrap(), 0);
        assert!(false_constant.alt_groups.is_empty());

        let (mut false_vector, [p0, _, _, _]) = shallow_fixture(1);
        let predicate = false_vector.ops.iter().find(|op| op.dest == Some(p0)).unwrap();
        let mask = predicate.srcs[1].as_vreg().unwrap();
        let mask = false_vector.ops.iter_mut().find(|op| op.dest == Some(mask)).unwrap();
        mask.vector_const_alternatives = Some(vec![
            VecConstEncoding::Broadcast,
            VecConstEncoding::Derive { opcode: Opcode::Add, operands: vec![1, 1] },
        ]);
        assert_eq!(offer_boolean_select_fma(&mut false_vector, 0, false, true, &[]).unwrap(), 0);

        let (mut ordered, _) = shallow_fixture(1);
        let original_only = ordered.ops.iter().find(|op| op.opcode == Opcode::Sub).unwrap().id;
        let store = ordered.ops.iter_mut().find(|op| op.opcode == Opcode::Vstore).unwrap();
        store.dep_ids.insert(original_only);
        assert_eq!(offer_boolean_select_fma(&mut ordered, 0, false, true, &[]).unwrap(), 0);

        let (mut untyped, [_, _, base, _]) = shallow_fixture(1);
        let broadcast = untyped.ops.iter_mut().find(|op| op.dest == Some(base)).unwrap();
        broadcast.srcs = vec![Operand::Imm(0)];
        assert_eq!(offer_boolean_select_fma(&mut untyped, 0, false, true, &[]).unwrap(), 0);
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
        assert_eq!(offer_boolean_select_fma(&mut ctx, 0, false, true, &[]).unwrap(), 12);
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
        assert_eq!(offer_boolean_select_fma(&mut ctx, 0, true, false, &[]).unwrap(), 0);
        assert!(ctx.alt_groups.is_empty());
    }
}
