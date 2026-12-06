//! Offer an exact FLOW select when both arms of a Boolean FMA are already supplied.

use std::collections::{HashMap, HashSet};

use crate::cpsat_scheduler::alt_groups::{AltGroup, AltImpl, Expansion};
use crate::cpsat_scheduler::CseGroup;
use crate::kernel_builder::pipeline::PipelineContext;
use crate::kernel_builder::round_budget::ScratchAliases;
use crate::types::{Engine, Opcode, Operand, SsaOp, VReg, VLEN};

use super::address_bounds::{valid_operand_kinds, AddressBounds, ExactWord};
use super::boolean_select_fma::boolean_definition;
use super::graph::SsaGraph;
use super::pure_cse::supported;
use super::values::{MemoryLayout, ValueFacts};

#[derive(Clone, Copy, PartialEq, Eq, Hash)]
struct AffineWord {
    base: Option<VReg>,
    offset: u32,
}

impl AffineWord {
    fn plus(self, offset: u32) -> Self {
        Self { offset: self.offset.wrapping_add(offset), ..self }
    }
}

struct Site {
    index: usize,
    bit: VReg,
    base: VReg,
    offset: Option<u32>,
    supplier: Option<VReg>,
}

pub(crate) fn offer(
    ctx: &mut PipelineContext,
    cse_groups: &[CseGroup],
    shift_hints: Option<&HashSet<usize>>,
) -> Result<usize, String> {
    offer_mode(ctx, cse_groups, shift_hints, false)
}

pub(crate) fn offer_cursor_masks(
    ctx: &mut PipelineContext,
    cse_groups: &[CseGroup],
    shift_hints: Option<&HashSet<usize>>,
) -> Result<usize, String> {
    offer_mode(ctx, cse_groups, shift_hints, true)
}

fn offer_mode(
    ctx: &mut PipelineContext,
    cse_groups: &[CseGroup],
    shift_hints: Option<&HashSet<usize>>,
    cursor_masks: bool,
) -> Result<usize, String> {
    if ctx.ops.iter().any(|op| {
        op.live_out
            || matches!(op.opcode, Opcode::Jump | Opcode::CondJump | Opcode::Halt | Opcode::Barrier)
            || !valid_operand_kinds(op)
    }) {
        return Ok(0);
    }
    let graph = SsaGraph::new(&ctx.ops, &ctx.vector_group_lanes);
    if !graph.redefined().is_empty()
        || ctx.zero_vreg.is_some_and(|z| graph.def_index(z).is_some() || graph.element_of(z).is_some())
    {
        return Ok(0);
    }
    let hinted_shift = |id| shift_hints.is_some_and(|ids| ids.contains(&id));
    let compiler = &ctx.config.compiler;
    let layout = compiler
        .transform_n_nodes
        .zip(compiler.transform_batch_size)
        .map(|(nodes, batch)| MemoryLayout::problem_with_tree(nodes, batch));
    let constants_layout = MemoryLayout::problem(0);
    let facts = ValueFacts::compute(&graph, ctx.zero_vreg, layout.as_ref().unwrap_or(&constants_layout), &[]);
    let known = |v| facts.value(&graph, v).map(|value| value as u32);

    let templates = || ctx.alt_groups.iter().flat_map(|g| g.implementations.iter().flat_map(|imp| &imp.ops));
    let reserved: HashSet<_> = ctx.alt_groups.iter().flat_map(|g| g.inline_ops.iter().copied()).collect();
    let root = |op: &SsaOp| op.engine == Engine::Store || op.trace_id.is_some();
    let baseline = Expansion::build(&ctx.ops, &ctx.alt_groups, &root, Some(&ctx.vector_group_lanes))?;
    let supplied = |index: usize| baseline.optional[index].is_none() && graph.is_live(index);
    let aliases = ScratchAliases::new(&ctx.vector_group_lanes, |v| graph.def_index(*v).is_some());
    let producers = |regs: &[Operand]| {
        regs.iter()
            .filter_map(Operand::as_vreg)
            .flat_map(|v| aliases.resolve_owned(v))
            .filter_map(|v| graph.def_op(v))
            .map(|source| source.id)
            .collect::<HashSet<_>>()
    };
    let mut ordered = HashSet::new();
    let mut order_readers = HashSet::new();
    let mut hidden = HashSet::new();
    for op in ctx.ops.iter().chain(templates()) {
        let data = producers(&op.srcs);
        let independent = op.dep_ids.iter().filter(|id| !data.contains(id));
        if independent.clone().next().is_some() {
            order_readers.insert(op.id);
            ordered.extend(independent.copied());
        }
        ordered.extend(op.mem_deps.iter().map(|&(id, _)| id));
        ordered.extend(op.fma_only_deps.iter().chain(&op.vselect_only_deps).copied());
        hidden.extend(op.delta_vreg);
        hidden.extend(op.keep_live.iter().flatten().copied());
    }
    let eligible = |index: usize, op: &SsaOp, dest: VReg| {
        graph.is_live(index)
            && !reserved.contains(&op.id)
            && !ordered.contains(&op.id)
            && !order_readers.contains(&op.id)
            && !hidden.contains(&dest)
            && graph.group_lanes(dest).is_none_or(|lanes| lanes.iter().all(|lane| !hidden.contains(lane)))
            && !hinted_shift(op.id)
            && supported(op, dest)
            && op.earliest_issue.is_none()
            && op.produces_constant.is_none()
            && op.vector_const_alternatives.is_none()
            && !op.packet_address_alternative
            && op.mem_deps.is_empty()
            && op.fma_only_deps.is_empty()
            && op.vselect_only_deps.is_empty()
    };
    let mut bits = HashSet::new();
    let mut forms = HashMap::<VReg, AffineWord>::new();
    let mut vectors = HashMap::new();
    let mut sums = HashMap::new();
    let sum_key = |a: VReg, b: VReg| (a.min(b), a.max(b));
    let mut sites = Vec::new();
    let affine_ops = if cursor_masks { &[][..] } else { ctx.ops.as_slice() };
    for (index, op) in affine_ops.iter().enumerate() {
        let Some(dest) = op.dest else { continue };
        if boolean_definition(op, |v| bits.contains(&v)) || known(dest).is_some_and(|v| v <= 1) {
            bits.insert(dest);
        }
        let form = |v| forms.get(&v).copied().unwrap_or(AffineWord { base: Some(v), offset: 0 });
        if let (Engine::Valu, Opcode::MultiplyAdd, [Operand::VReg(a), Operand::VReg(b), Operand::VReg(base)]) =
            (op.engine, op.opcode, op.srcs.as_slice())
        {
            if eligible(index, op, dest) {
                for (bit, delta) in [(*a, *b), (*b, *a)] {
                    if !bits.contains(&bit) {
                        continue;
                    }
                    let offset = known(delta);
                    let supplier = sums
                        .get(&sum_key(*base, delta))
                        .copied()
                        .or_else(|| offset.and_then(|d| vectors.get(&form(*base).plus(d)).copied()));
                    if supplier.is_some() || offset.is_some() {
                        sites.push(Site { index, bit, base: *base, offset, supplier });
                        break;
                    }
                }
            }
        }
        let value = known(dest).map(|offset| AffineWord { base: None, offset }).or_else(|| {
            match (op.opcode, op.srcs.as_slice()) {
                (Opcode::Vbroadcast, [Operand::VReg(v)]) => Some(form(*v)),
                (Opcode::AddImm, [Operand::VReg(v), Operand::Imm(delta)]) => Some(form(*v).plus(*delta as u32)),
                (Opcode::Add, [Operand::VReg(a), Operand::VReg(b)]) => {
                    known(*b).map(|d| form(*a).plus(d)).or_else(|| known(*a).map(|d| form(*b).plus(d)))
                }
                (Opcode::Sub, [Operand::VReg(a), Operand::VReg(b)]) => {
                    known(*b).map(|d| form(*a).plus(d.wrapping_neg()))
                }
                _ => None,
            }
        });
        if let Some(value) = value {
            forms.insert(dest, value);
            if dest.is_vector() && supplied(index) {
                vectors.insert(value, dest);
            }
        }
        if let (Engine::Valu, Opcode::Add, [Operand::VReg(a), Operand::VReg(b)]) =
            (op.engine, op.opcode, op.srcs.as_slice())
        {
            if supplied(index) {
                sums.insert(sum_key(*a, *b), dest);
            }
        }
    }

    // Only build memory provenance if the cheap affine proof left work.
    if sites.iter().any(|site| site.supplier.is_none() && site.offset.is_some()) {
        if let Some(layout) = &layout {
            let bounds = AddressBounds::compute(&graph, &facts, layout);
            let mut needed =
                sites.iter_mut().filter(|site| site.supplier.is_none() && site.offset.is_some()).peekable();
            let mut loaded_words = HashMap::<[ExactWord; VLEN], VReg>::new();
            for (index, op) in ctx.ops.iter().enumerate() {
                let Some(site) = needed.peek_mut() else { break };
                if index == site.index {
                    let offset = site.offset.expect("unmatched constant offset");
                    site.supplier = bounds
                        .exact_vector_words(site.base)
                        .and_then(|base| loaded_words.get(&base.map(|word| word.plus(offset))).copied());
                    needed.next();
                }
                if let Some(dest) = op.dest.filter(|v| v.is_vector()) {
                    if supplied(index) && matches!(op.opcode, Opcode::Vload | Opcode::Vbroadcast) {
                        if let Some(words) = bounds.exact_vector_words(dest) {
                            loaded_words.insert(words, dest);
                        }
                    }
                }
            }
        }
    }

    let mut groups = ctx.alt_groups.clone();
    let original_groups = groups.len();
    let mut next_op = ctx.ops.iter().chain(templates()).map(|op| op.id).max().unwrap_or(0) + 1;
    let first_free_cse_reg = cse_groups.iter().map(|group| group.sub_temp_vreg.id + 1).max().unwrap_or(0);
    let mut next_reg = first_free_cse_reg.max(ctx.vreg_count);
    if cursor_masks {
        super::cursor_mask::append(
            &graph,
            ctx.zero_vreg,
            &producers,
            &eligible,
            &supplied,
            &mut groups,
            &mut next_op,
            &mut next_reg,
        );
    }
    for site in sites {
        let Some(supplier) = site.supplier else { continue };
        let op = &ctx.ops[site.index];
        let dest = op.dest.expect("FMA defines a vector");
        let output = VReg::vector(next_reg);
        let mut select = SsaOp::new(
            next_op,
            Engine::Flow,
            Opcode::Vselect,
            Some(output),
            [site.bit, supplier, site.base].into_iter().map(Operand::VReg).collect(),
        );
        select.source = op.source;
        select.source_info = op.source_info.clone();
        select.region = op.region;
        select.var_type = op.var_type;
        select.dep_ids = producers(&select.srcs).into_iter().collect();
        groups.push(AltGroup {
            inline_ops: vec![op.id],
            outputs: vec![dest],
            address_bindings: Vec::new(),
            implementations: vec![
                AltImpl { name: "multiply-add".into(), ops: Vec::new(), outputs: vec![dest] },
                AltImpl { name: "supplied-vselect".into(), ops: vec![select], outputs: vec![output] },
            ],
        });
        next_op += 1;
        next_reg += 1;
    }
    let count = groups.len() - original_groups;
    if count == 0 {
        return Ok(0);
    }
    let Ok(expansion) = Expansion::build(&ctx.ops, &groups, &root, Some(&ctx.vector_group_lanes)) else {
        return Ok(0);
    };
    // Shared subtraction keeps its operands and consumers mandatory. Validate
    // the complete expansion because even an upstream producer can become optional.
    #[cfg(feature = "cpsat")]
    if !cse_groups.is_empty() && expansion.check_shared_subtractions(cse_groups, Some(&ctx.vector_group_lanes)).is_err()
    {
        return Ok(0);
    }
    // Optional producers have no shift literals. Preserve both the greedy
    // hint and encoding requirements that the greedy schedule may have missed.
    #[cfg(feature = "cpsat")]
    let requires_shift = |op: &SsaOp| {
        use crate::cpsat_scheduler::ValuShiftMode;
        compiler.enable_valu_shift
            && op.engine == Engine::Valu
            && op.opcode.can_shift_to_alu()
            && ctx.config.cpsat.as_ref().is_some_and(|config| match config.valu_shift_mode {
                ValuShiftMode::ForceAlu => true,
                ValuShiftMode::Optimize => config.forced_shifts.as_ref().is_some_and(|ids| ids.contains(&op.id)),
                ValuShiftMode::ForceValu => false,
            })
    };
    #[cfg(not(feature = "cpsat"))]
    let requires_shift = |_: &SsaOp| false;
    // Do not drop a newly optional effect or an independent ordering edge.
    for (index, op) in ctx.ops.iter().enumerate() {
        if expansion.optional[index].is_some()
            && baseline.optional[index].is_none()
            && (hinted_shift(op.id)
                || requires_shift(op)
                || ordered.contains(&op.id)
                || order_readers.contains(&op.id)
                || op.is_memory_op()
                || op.earliest_issue.is_some()
                || !op.mem_deps.is_empty()
                || !op.fma_only_deps.is_empty()
                || !op.vselect_only_deps.is_empty()
                || (op.opcode != Opcode::Const && op.dest.is_none_or(|dest| !supported(op, dest))))
        {
            return Ok(0);
        }
    }
    ctx.vreg_count = next_reg;
    ctx.alt_groups = groups;
    Ok(count)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::kernel_builder::emit_ssa::compute_ssa_dependencies;
    use crate::kernel_builder::pipeline::PipelineConfig;
    use crate::kernel_builder::{SsaEmitContext, SsaProgram};
    use crate::types::{MemLocation, MemRegion};

    const NODES: usize = 127;
    const BATCH: usize = 64;

    fn address(emit: &mut SsaEmitContext, base: VReg, offset: i64) -> VReg {
        emit.emit_add_imm(base, offset)
    }

    fn store_vector(emit: &mut SsaEmitContext, base: VReg, region: MemRegion, offset: i64, value: VReg) {
        let place = address(emit, base, offset);
        emit.set_next_mem_loc(MemLocation::block(region, offset, VLEN as u32));
        emit.emit_vstore(place, value);
    }

    fn load_vector(emit: &mut SsaEmitContext, base: VReg, region: MemRegion, offset: i64) -> VReg {
        let place = address(emit, base, offset);
        emit.set_next_mem_loc(MemLocation::block(region, offset, VLEN as u32));
        emit.emit_vload(place)
    }

    fn header(emit: &mut SsaEmitContext, word: i64) -> VReg {
        let addr = emit.emit_const_choice(word);
        emit.set_next_mem_loc(MemLocation::word(MemRegion::Header, word));
        emit.emit_load(addr)
    }

    fn fixture(loaded: bool, wrong_lane: bool, mask: i64, unordered: bool, count: usize) -> PipelineContext {
        let mut emit = SsaEmitContext::new();
        emit.reserve_zero_vreg();
        let tree = header(&mut emit, 4);
        let indices = header(&mut emit, 5);
        let values = header(&mut emit, 6);
        let salt = load_vector(&mut emit, tree, MemRegion::Tree, 0);
        let mask = emit.emit_const_choice(mask);
        let mask = emit.emit_vbroadcast(mask);
        let bit = emit.emit_valu(Opcode::And, salt, mask);
        let delta = emit.emit_const_choice(-8);
        let delta = emit.emit_vbroadcast(delta);
        let (base, supplied) = if loaded {
            for lane in 0..VLEN as i64 {
                let a = address(&mut emit, tree, lane * 3);
                let b = address(&mut emit, tree, lane * 3 - 8 + i64::from(wrong_lane && lane == 7));
                for (offset, word) in [(lane, a), (lane + VLEN as i64, b)] {
                    let dst = address(&mut emit, indices, offset);
                    if unordered && offset == 15 {
                        emit.set_next_mem_loc(MemLocation::word(MemRegion::Tree, offset));
                    } else {
                        emit.set_next_mem_loc(MemLocation::word(MemRegion::Indices, offset));
                    }
                    emit.emit_store(dst, word);
                }
            }
            let a = load_vector(&mut emit, indices, MemRegion::Indices, 0);
            let b = load_vector(&mut emit, indices, MemRegion::Indices, VLEN as i64);
            (a, b)
        } else {
            let a = emit.emit_vbroadcast(tree);
            let scalar = address(&mut emit, tree, -8);
            let b = emit.emit_vbroadcast(scalar);
            (a, b)
        };
        store_vector(&mut emit, values, MemRegion::Values, 0, supplied);
        let mut results = Vec::new();
        for step in 0..count {
            let cmp = emit.emit_const_choice(step as i64);
            let cmp = emit.emit_vbroadcast(cmp);
            let p = emit.emit_valu(Opcode::Eq, salt, cmp);
            let p = emit.emit_valu(Opcode::Xor, bit, p);
            let mut result = emit.emit_fma(delta, p, base);
            if !loaded {
                for operation in [Opcode::Add, Opcode::Mul, Opcode::Xor].into_iter().cycle().take(15) {
                    result = emit.emit_valu(operation, result, salt);
                }
            }
            results.push(result);
        }
        while results.len() > 1 {
            results = results
                .chunks(2)
                .map(|inputs| match inputs {
                    [a, b] => emit.emit_valu(Opcode::Add, *a, *b),
                    [a] => *a,
                    _ => unreachable!(),
                })
                .collect();
        }
        store_vector(&mut emit, values, MemRegion::Values, VLEN as i64, results[0]);
        context(emit)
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
        let mut config = PipelineConfig::default();
        config.compiler.transform_n_nodes = Some(NODES);
        config.compiler.transform_batch_size = Some(BATCH);
        PipelineContext::new(program, config)
    }

    fn cursor_fixture(second: i64, hot: bool) -> PipelineContext {
        cursor_observers_fixture(second, hot, false, false)
    }

    fn cursor_observers_fixture(second: i64, hot: bool, observe_operands: bool, grouped: bool) -> PipelineContext {
        let mut e = SsaEmitContext::new();
        e.reserve_zero_vreg();
        let tree = header(&mut e, 4);
        let values = header(&mut e, 6);
        let input = load_vector(&mut e, tree, MemRegion::Tree, 0);
        let mut constant = |k| {
            let lit = e.emit_const_choice(k);
            e.emit_vbroadcast(lit)
        };
        let (first, second) = (constant(2051), constant(second));
        let (page, yes, no, one) = (constant(-16), constant(139), constant(143), constant(1));
        let (m1, m0) = (constant(136), constant(140));
        if hot {
            store_vector(&mut e, values, MemRegion::Values, 8, m1);
            store_vector(&mut e, values, MemRegion::Values, 16, m0);
        }
        let bit = e.emit_valu(Opcode::And, input, one);
        let parent = e.emit_vselect(input, first, second);
        store_vector(&mut e, values, MemRegion::Values, 24, parent);
        let aligned = e.emit_valu(Opcode::And, parent, page);
        let predicate = if grouped {
            let (group, lanes) = e.fresh_vector_group();
            for (i, lane) in lanes.into_iter().enumerate() {
                let offset = VLEN as i64 + i as i64;
                let where_ = address(&mut e, tree, offset);
                e.set_next_mem_loc(MemLocation::word(MemRegion::Tree, offset));
                e.emit_load_into(where_, lane);
            }
            store_vector(&mut e, values, MemRegion::Values, 48, group);
            group
        } else {
            bit
        };
        let bias = e.emit_vselect(predicate, yes, no);
        let out = e.emit_valu(Opcode::Add, aligned, bias);
        store_vector(&mut e, values, MemRegion::Values, 0, out);
        // Independent users keep both original arithmetic operands alive. Each
        // output also reads a different literal, competing for shared LOAD issue.
        if observe_operands {
            let literal = e.emit_const_choice(37);
            let v = e.emit_vbroadcast(literal);
            let observed = e.emit_vselect(input, aligned, bias);
            let observed = e.emit_valu(Opcode::Xor, observed, v);
            store_vector(&mut e, values, MemRegion::Values, 32, observed);
        }
        context(e)
    }

    #[test]
    fn cursor_masks_check_all_rows_and_charge_suppliers() {
        for (second, hot, expected) in [(2067, false, 1), (2067, true, 1), (2071, true, 0)] {
            let mut ctx = cursor_fixture(second, hot);
            assert_eq!(offer_cursor_masks(&mut ctx, &[], None).unwrap(), expected);
            if expected == 1 {
                let group = &ctx.alt_groups[0];
                assert_eq!(group.implementations[0].name, "paged-add");
                let ops = &group.implementations[1].ops;
                assert_eq!(ops.len(), if hot { 2 } else { 6 });
                assert_eq!(ops.last().unwrap().opcode, Opcode::Or);
            }
        }
    }

    #[test]
    fn cursor_mask_rejects_a_nominal_constant_with_a_conflicting_physical_encoding() {
        use crate::types::ConstEncoding;
        let mut ctx = cursor_fixture(2067, true);
        let bias = ctx
            .ops
            .iter_mut()
            .find(|op| op.opcode == Opcode::ConstChoice && op.produces_constant == Some(139))
            .unwrap();
        // Both operand constants have valid suppliers in this fixture.
        bias.const_alternatives.as_mut().unwrap().push(ConstEncoding::Sub { a_value: 2067, b_value: 2051 });
        assert_eq!(offer_cursor_masks(&mut ctx, &[], None).unwrap(), 0);
    }

    #[test]
    fn cursor_mask_rejects_derived_bias_when_a_foreign_declaration_shadows_its_scalar_source() {
        use crate::types::ConstEncoding;
        for (shadow, expected) in [(None, 1), (Some(Engine::Load), 0), (Some(Engine::Store), 0)] {
            let mut ctx = cursor_fixture(2067, true);
            // Keep both cursor rows unchanged. Give bias 139 a valid derive
            // alternative referencing two earlier constants by value.
            let next = ctx.ops.iter().map(|op| op.id).max().unwrap() + 1;
            let value = VReg::scalar(ctx.vreg_count);
            ctx.vreg_count += 1;
            let mut lit = SsaOp::new(next, Engine::Load, Opcode::Const, Some(value), vec![Operand::Imm(1912)]);
            lit.produces_constant = Some(1912);
            ctx.ops.insert(0, lit);
            if let Some(engine) = shadow {
                let i = ctx.ops.iter().position(|op| op.opcode == Opcode::Vload).unwrap();
                if engine == Engine::Load {
                    ctx.ops[i].produces_constant = Some(2051);
                } else {
                    let zero = ctx.zero_vreg.unwrap();
                    let mut extra =
                        SsaOp::new(next + 1, Engine::Store, Opcode::Store, None, vec![Operand::VReg(zero); 2]);
                    extra.produces_constant = Some(2051);
                    ctx.ops.insert(i, extra);
                }
            }
            let bias = ctx
                .ops
                .iter_mut()
                .find(|op| op.opcode == Opcode::ConstChoice && op.produces_constant == Some(139))
                .unwrap();
            bias.const_alternatives.as_mut().unwrap().push(ConstEncoding::Sub { a_value: 2051, b_value: 1912 });
            assert_eq!(offer_cursor_masks(&mut ctx, &[], None).unwrap(), expected);
        }
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn cursor_mask_grouped_predicate_keeps_all_eight_physical_raw_edges() {
        let mut ctx = cursor_observers_fixture(2067, true, false, true);
        ctx.run_unplaced_pipeline(true).unwrap();
        assert_eq!(offer_cursor_masks(&mut ctx, &[], None).unwrap(), 1);
        let select = ctx.alt_groups[0].implementations[1].ops.iter().find(|op| op.opcode == Opcode::Vselect).unwrap();
        let group = select.srcs[0].as_vreg().unwrap();
        let lanes = &ctx.vector_group_lanes[&group];
        assert_eq!(lanes.len(), VLEN);
        for lane in lanes {
            let producer = ctx.ops.iter().find(|op| op.dest == Some(*lane)).unwrap();
            assert_eq!(producer.opcode, Opcode::Load);
            assert!(select.dep_ids.contains(&producer.id));
        }
        let measurement = measure_choice(cursor_observers_fixture(2067, true, false, true), 1, Some(1), 1.0, true);
        assert_eq!(measurement.selected, 1);
    }

    fn signed_cursor_fixture() -> PipelineContext {
        signed_cursor_tail(false)
    }

    fn signed_cursor_tail(multiply: bool) -> PipelineContext {
        let mut e = SsaEmitContext::new();
        e.reserve_zero_vreg();
        let tree = header(&mut e, 4);
        let values = header(&mut e, 6);
        let input = load_vector(&mut e, tree, MemRegion::Tree, 0);
        let mut constant = |k| {
            let literal = e.emit_const_choice(k);
            e.emit_vbroadcast(literal)
        };
        let (b0, b1, step0, step1, digit, page, bias0, bias1, four, two, eight) = (
            constant(2054),
            constant(2118),
            constant(-26),
            constant(-5),
            constant(-2),
            constant(-16),
            constant(139),
            constant(143),
            constant(4),
            constant(2),
            constant(8),
        );
        let p1 = e.emit_valu(Opcode::And, input, four);
        let p2 = e.emit_valu(Opcode::And, input, two);
        let base = e.emit_vselect(p1, b0, b1);
        let step = e.emit_vselect(p2, step0, step1);
        let digit = e.emit_valu(Opcode::Or, input, digit);
        let parent = e.emit_fma(step, digit, base);
        store_vector(&mut e, values, MemRegion::Values, 24, parent);
        let aligned = e.emit_valu(Opcode::And, parent, page);
        let choice = e.emit_valu(Opcode::And, input, eight);
        let low = e.emit_vselect(choice, bias0, bias1);
        let mut output = e.emit_valu(Opcode::Add, aligned, low);
        if multiply {
            output = e.emit_valu(Opcode::Mul, output, input);
        }
        store_vector(&mut e, values, MemRegion::Values, 0, output);
        context(e)
    }

    #[test]
    fn cursor_mask_recovers_modular_signed_product_rows_from_producers() {
        let mut ctx = signed_cursor_fixture();
        assert_eq!(offer_cursor_masks(&mut ctx, &[], None).unwrap(), 1);
        let ops = &ctx.alt_groups[0].implementations[1].ops;
        assert_eq!(ops.last().unwrap().opcode, Opcode::Or);
        // All eight rows, including combinations of correlated flags that might be unreachable,
        // must agree. The original selected bias already is the full selected mask.
        assert_eq!(ops.len(), 1);
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn cursor_mask_pipeline_schedules_and_replays() {
        use crate::cpsat_scheduler::{ConstChoiceMode, CpsatObjective, CpsatTuning};
        use crate::kernel_builder::pipeline::CpSatPipelineConfig;
        use crate::kernel_builder::transform::tests_lowered_fixture::replay_lowered_fixture;
        for (signed, enabled) in [(false, false), (false, true), (true, false), (true, true)] {
            let mut ctx = if signed { signed_cursor_fixture() } else { cursor_fixture(2067, true) };
            ctx.config.cpsat = Some(CpSatPipelineConfig {
                deterministic_time_limit: Some(1.0),
                force_zero_gap: true,
                const_choice_mode: ConstChoiceMode::ForceLoad,
                tuning: CpsatTuning {
                    workers: 1,
                    objective: CpsatObjective::Makespan,
                    cursor_mask_choice: enabled,
                    ..Default::default()
                },
                ..Default::default()
            });
            ctx.run_cpsat_pipeline(true).unwrap();
            assert_eq!(
                ctx.transform_sites.iter().find(|(k, _)| k == "cursor-mask-choice").map(|p| p.1),
                enabled.then_some(1)
            );
            for h in [7usize, 8] {
                let vals = h + NODES + BATCH;
                let mut memory = vec![17; vals + BATCH];
                memory[4..7].copy_from_slice(&[h as u32, (h + NODES) as u32, vals as u32]);
                for choice in [0, 8] {
                    let inputs = std::array::from_fn::<_, VLEN, _>(|i| i as u32 | choice);
                    memory[h..h + VLEN].copy_from_slice(&inputs);
                    let mut expected = memory.clone();
                    for (i, x) in inputs.into_iter().enumerate() {
                        let parent = if signed {
                            let base: u32 = if x & 4 != 0 { 2054 } else { 2118 };
                            let step = if x & 2 != 0 { -26i32 } else { -5 };
                            base.wrapping_add((step as u32).wrapping_mul(x | !1))
                        } else if x != 0 {
                            2051
                        } else {
                            2067
                        };
                        let flag = if signed { 8 } else { 1 };
                        expected[vals + i] = (parent & !15) + if x & flag != 0 { 139 } else { 143 };
                        expected[vals + 24 + i] = parent;
                        if !signed {
                            expected[vals + 8 + i] = 136;
                            expected[vals + 16 + i] = 140;
                        }
                    }
                    replay_lowered_fixture(ctx.lowered_ops.as_ref().unwrap(), &mut memory);
                    assert_eq!(memory, expected);
                }
            }
            eprintln!(
                "cursor-mask signed={signed} enabled={enabled} cycles={} or_count={}",
                ctx.final_metrics.cycles,
                ctx.ops.iter().filter(|op| op.opcode == Opcode::Or).count()
            );
        }
    }

    #[test]
    fn each_loaded_lane_and_its_order_must_prove_the_true_arm() {
        for (wrong_lane, mask, unordered, expected) in
            [(false, 1, false, 2), (true, 1, false, 0), (false, 3, false, 0), (false, 1, true, 0)]
        {
            let mut ctx = fixture(true, wrong_lane, mask, unordered, 2);
            let inline = ctx.ops.len();
            assert_eq!(offer(&mut ctx, &[], None).unwrap(), expected);
            assert_eq!(ctx.ops.len(), inline);
            for group in &ctx.alt_groups {
                let [select] = group.implementations[1].ops.as_slice() else { panic!("one vselect template") };
                let supplier = ctx.ops.iter().find(|op| op.dest == select.srcs[1].as_vreg()).unwrap();
                assert_eq!(supplier.opcode, Opcode::Vload);
                assert!(select.dep_ids.contains(&supplier.id));
            }
        }
    }

    #[test]
    fn existing_vector_add_proves_a_nonconstant_delta() {
        let mut emit = SsaEmitContext::new();
        emit.reserve_zero_vreg();
        let tree = header(&mut emit, 4);
        let values = header(&mut emit, 6);
        let base = load_vector(&mut emit, tree, MemRegion::Tree, 0);
        let delta = load_vector(&mut emit, tree, MemRegion::Tree, 8);
        let bit = emit.emit_valu(Opcode::Lt, base, delta);
        let supplied = emit.emit_valu(Opcode::Add, base, delta);
        let result = emit.emit_fma(bit, delta, base);
        store_vector(&mut emit, values, MemRegion::Values, 0, supplied);
        store_vector(&mut emit, values, MemRegion::Values, 8, result);
        let mut ctx = context(emit);
        assert_eq!(offer(&mut ctx, &[], None).unwrap(), 1);
        assert_eq!(ctx.alt_groups[0].implementations[1].ops[0].srcs[1], Operand::VReg(supplied));
    }

    #[test]
    fn malformed_arithmetic_operand_does_not_supply_a_constant_delta() {
        let mut emit = SsaEmitContext::new();
        let zero = emit.reserve_zero_vreg();
        let tree = header(&mut emit, 4);
        let values = header(&mut emit, 6);
        let salt = load_vector(&mut emit, tree, MemRegion::Tree, 0);
        let one = emit.emit_const_choice(1);
        let bitmask = emit.emit_vbroadcast(one);
        let bit = emit.emit_valu(Opcode::And, salt, bitmask);
        let base = emit.emit_vbroadcast(tree);
        let target = address(&mut emit, tree, 1);
        let target = emit.emit_vbroadcast(target);
        let scalar_delta = emit.emit_alu(Opcode::Add, zero, one);
        let delta = emit.emit_vbroadcast(scalar_delta);
        let chosen = emit.emit_fma(bit, delta, base);
        store_vector(&mut emit, values, MemRegion::Values, 0, target);
        store_vector(&mut emit, values, MemRegion::Values, 8, chosen);
        let mut valid = context(emit);
        let mut malformed = PipelineContext::new(
            SsaProgram {
                ops: valid.ops.clone(),
                vreg_def: valid.vreg_def.clone(),
                vreg_count: valid.vreg_count,
                const_alternatives: valid.const_alternatives.clone(),
                zero_vreg: valid.zero_vreg,
                vector_group_lanes: valid.vector_group_lanes.clone(),
            },
            valid.config.clone(),
        );
        assert_eq!(offer(&mut valid, &[], None).unwrap(), 1);
        let op = malformed.ops.iter_mut().find(|op| op.dest == Some(scalar_delta)).unwrap();
        op.srcs = vec![Operand::Imm(0), Operand::Imm(1)];
        assert_eq!(offer(&mut malformed, &[], None).unwrap(), 0);
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn default_shared_subtraction_preserves_its_fma_operand() {
        use crate::cpsat_scheduler::{build_cse_groups, CpsatTuning};
        use crate::kernel_builder::pipeline::CpSatPipelineConfig;

        let program = || {
            let mut emit = SsaEmitContext::new();
            emit.reserve_zero_vreg();
            let tree = header(&mut emit, 4);
            let values = header(&mut emit, 6);
            let base = load_vector(&mut emit, tree, MemRegion::Tree, 0);
            let delta = load_vector(&mut emit, tree, MemRegion::Tree, 8);
            let bit = emit.emit_valu(Opcode::Lt, base, delta);
            let supplied = emit.emit_valu(Opcode::Add, base, delta);
            let fma = emit.emit_fma(bit, delta, base);
            let choice = emit.emit_select_choice(bit, fma, base);
            store_vector(&mut emit, values, MemRegion::Values, 0, supplied);
            store_vector(&mut emit, values, MemRegion::Values, 8, choice);
            context(emit)
        };

        let mut without_cse = program();
        assert_eq!(offer(&mut without_cse, &[], None).unwrap(), 1);

        let mut with_cse = program();
        let shared = build_cse_groups(&with_cse.ops);
        assert_eq!(shared.len(), 1);
        assert_eq!(with_cse.ops[shared[0].producer_true_idx.unwrap()].opcode, Opcode::MultiplyAdd);
        let config = CpSatPipelineConfig {
            deterministic_time_limit: Some(0.5),
            tuning: CpsatTuning {
                supplied_affine_select: true,
                workers: 1,
                random_seed: Some(0),
                ..Default::default()
            },
            ..Default::default()
        };
        assert!(config.enable_cse_groups);
        with_cse.config.cpsat = Some(config);
        with_cse.run_cpsat_pipeline(true).unwrap();
        assert!(with_cse.transform_sites.iter().any(|(rule, count)| rule == "supplied-affine-select" && *count == 0));
        assert!(with_cse.ops.iter().any(|op| op.opcode == Opcode::MultiplyAdd));
    }

    #[cfg(feature = "cpsat")]
    fn cold_fixture(compute_delta: bool) -> PipelineContext {
        let mut emit = SsaEmitContext::new();
        emit.reserve_zero_vreg();
        let tree = header(&mut emit, 4);
        let indices = header(&mut emit, 5);
        let values = header(&mut emit, 6);
        let salt = load_vector(&mut emit, tree, MemRegion::Tree, 0);
        let single = emit.emit_const_choice(1);
        let bitmask = emit.emit_vbroadcast(single);
        let bit = emit.emit_valu(Opcode::And, salt, bitmask);
        let base = emit.emit_vbroadcast(tree);
        let delta = if compute_delta {
            let a = emit.emit_const_choice(-3);
            let b = emit.emit_const_choice(-5);
            let a = emit.emit_vbroadcast(a);
            let b = emit.emit_vbroadcast(b);
            emit.emit_valu(Opcode::Add, a, b)
        } else {
            let delta = emit.emit_const_choice(-8);
            emit.emit_vbroadcast(delta)
        };
        let mut payload = tree;
        for _ in 0..8 {
            payload = emit.emit_add_imm(payload, -1);
        }
        emit.set_next_mem_loc(MemLocation::word(MemRegion::Indices, 0));
        emit.emit_store(indices, payload);
        emit.set_next_mem_loc(MemLocation::word(MemRegion::Indices, 0));
        let supplied = emit.emit_load(indices);
        let supplied = emit.emit_vbroadcast(supplied);
        store_vector(&mut emit, values, MemRegion::Values, 0, supplied);
        let mut result = emit.emit_fma(bit, delta, base);
        for op in [Opcode::Add, Opcode::Mul, Opcode::Xor].into_iter().cycle().take(15) {
            result = emit.emit_valu(op, result, salt);
        }
        store_vector(&mut emit, values, MemRegion::Values, 8, result);
        context(emit)
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn optional_delta_keeps_forced_alu_encoding() {
        use crate::cpsat_scheduler::ValuShiftMode;
        use crate::kernel_builder::pipeline::CpSatPipelineConfig;

        for (mode, forced, expected) in [
            (ValuShiftMode::Optimize, false, 1),
            (ValuShiftMode::ForceAlu, false, 0),
            (ValuShiftMode::Optimize, true, 0),
        ] {
            let mut ctx = cold_fixture(true);
            let delta = ctx.ops.iter().find(|op| op.opcode == Opcode::Add && op.engine == Engine::Valu).unwrap().id;
            assert!(ctx.greedy_decisions.shifted_ops.is_empty());
            ctx.config.compiler.enable_valu_shift = true;
            ctx.config.cpsat = Some(CpSatPipelineConfig {
                valu_shift_mode: mode,
                forced_shifts: forced.then(|| [delta].into_iter().collect()),
                ..Default::default()
            });
            assert_eq!(offer(&mut ctx, &[], None).unwrap(), expected);
        }
    }

    #[cfg(feature = "cpsat")]
    struct ChoiceMeasurement {
        cycles: usize,
        selected: usize,
        status: crate::cpsat_scheduler::CpsatStatus,
        bound: Option<usize>,
        dtime: f64,
        peak: usize,
    }

    #[cfg(feature = "cpsat")]
    fn measure_choice(
        mut ctx: PipelineContext,
        count: usize,
        fixed: Option<usize>,
        cap: f64,
        cursor: bool,
    ) -> ChoiceMeasurement {
        use crate::cpsat_scheduler::alt_groups::apply_resolution;
        use crate::cpsat_scheduler::{
            schedule_ssa_cpsat, ConstChoiceMode, CpsatObjective, CpsatTuning, SsaCpsatHints, SymmetryRows,
        };
        use crate::kernel_builder::pipeline::passes::{AssignAddressesPass, LowerToOpsPass};
        use crate::kernel_builder::pipeline::CpSatPipelineConfig;
        use crate::kernel_builder::transform::{interp, tests_lowered_fixture::replay_lowered_fixture};

        ctx.config.compiler.enable_valu_shift = false;
        ctx.config.cpsat = Some(CpSatPipelineConfig {
            const_choice_mode: ConstChoiceMode::ForceLoad,
            force_zero_gap: true,
            deterministic_time_limit: Some(cap),
            verbose: false,
            tuning: CpsatTuning {
                workers: 1,
                random_seed: Some(0),
                objective: CpsatObjective::Makespan,
                symmetry_rows: SymmetryRows::None,
                ..Default::default()
            },
            ..Default::default()
        });
        ctx.run_unplaced_pipeline(true).unwrap();
        let original = SsaProgram {
            ops: ctx.ops.clone(),
            vreg_def: ctx.vreg_def.clone(),
            vreg_count: ctx.vreg_count,
            const_alternatives: ctx.const_alternatives.clone(),
            zero_vreg: ctx.zero_vreg,
            vector_group_lanes: ctx.vector_group_lanes.clone(),
        };
        assert_eq!(
            if cursor { offer_cursor_masks(&mut ctx, &[], None) } else { offer(&mut ctx, &[], None) }.unwrap(),
            count
        );
        let budget = ctx.cpsat_scratch_budget();
        let choices = fixed.map(|choice| vec![choice; count]);
        let mut solve = schedule_ssa_cpsat(
            &ctx.ops,
            ctx.config.cpsat.as_ref().unwrap().to_full_kernel_config(budget),
            SsaCpsatHints {
                alt_groups: Some(&ctx.alt_groups),
                fixed_alt_choices: choices.as_deref(),
                zero_reserved: ctx.zero_vreg.is_some(),
                vector_group_lanes: Some(&ctx.vector_group_lanes),
                ..Default::default()
            },
            None,
        )
        .unwrap()
        .unwrap();
        let resolution = solve.alt_resolution.as_ref().unwrap();
        let selected = resolution.chosen.iter().filter(|&&implementation| implementation == 1).count();
        if let Some(choice) = fixed {
            assert_eq!(selected, choice * count);
        }
        apply_resolution(
            &mut ctx.ops,
            &mut ctx.vreg_def,
            &ctx.alt_groups,
            Some(&ctx.vector_group_lanes),
            &solve.cycle_assignments,
            Some(resolution),
            &mut solve.schedule_constraints,
            &mut Vec::new(),
        )
        .unwrap();
        ctx.final_metrics.cycles = solve.makespan;
        ctx.final_decisions.const_choice_encoding = solve.const_choice_encoding;
        ctx.run_pass(&AssignAddressesPass).unwrap();
        ctx.run_pass(&LowerToOpsPass).unwrap();
        for header in [7, 8] {
            let indices = header + NODES;
            let values = indices + BATCH;
            let mut memory: Vec<u32> = (0..values + BATCH).map(|i| (i as u32).wrapping_mul(37)).collect();
            memory[4..=6].copy_from_slice(&[header as u32, indices as u32, values as u32]);
            let mut expected = memory.clone();
            interp::run(&original, &mut expected).unwrap();
            replay_lowered_fixture(ctx.lowered_ops.as_ref().unwrap(), &mut memory);
            assert_eq!(memory, expected, "header words {header}, fixed {fixed:?}");
        }
        ChoiceMeasurement {
            cycles: solve.makespan,
            selected,
            status: solve.status,
            bound: solve.lb_cycles,
            dtime: solve.solve_stats.unwrap().deterministic_time,
            peak: ctx.final_metrics.peak_live,
        }
    }

    #[cfg(feature = "cpsat")]
    #[test]
    #[cfg_attr(not(feature = "deep-tests"), ignore = "matched deterministic schedule experiment")]
    fn matched_fixed_and_open_schedules_allocate_and_replay() {
        use crate::cpsat_scheduler::CpsatStatus;
        const CAP: f64 = 3.0;
        for (loaded, count) in [(true, 1), (false, 10)] {
            let mut measures = Vec::new();
            for fixed in [Some(0), Some(1), None] {
                let ctx = if loaded { cold_fixture(false) } else { fixture(false, false, 1, false, count) };
                let ChoiceMeasurement { cycles, selected, status, bound, dtime, .. } =
                    measure_choice(ctx, count, fixed, CAP, false);
                eprintln!("loaded={loaded} fixed={fixed:?} selected={selected}/{count} status={status:?} cycles={cycles} bound={bound:?} dtime={dtime:.9}");
                if loaded {
                    assert_eq!(status, CpsatStatus::Optimal);
                } else {
                    assert!(matches!(status, CpsatStatus::Feasible | CpsatStatus::Optimal));
                }
                measures.push((cycles, selected));
            }
            if loaded {
                assert!(measures[0].0 < measures[1].0, "{measures:?}");
                assert_eq!(measures[2], measures[0]);
            } else {
                assert!(measures[2].0 < measures[0].0 && measures[2].1 > 0, "{measures:?}");
            }
        }
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn matched_cursor_mask_decisions_allocate_and_replay() {
        use crate::cpsat_scheduler::CpsatStatus;
        for kind in ["signed", "hot", "cold", "observed", "multiply"] {
            let mut scores = Vec::new();
            for fixed in [Some(0), Some(1), None] {
                let ctx = if kind == "observed" {
                    cursor_observers_fixture(2067, false, true, false)
                } else if kind == "multiply" {
                    signed_cursor_tail(true)
                } else if kind == "signed" {
                    signed_cursor_fixture()
                } else {
                    cursor_fixture(2067, kind == "hot")
                };
                let ChoiceMeasurement { cycles, selected, status, bound, dtime, peak } =
                    measure_choice(ctx, 1, fixed, 1.0, true);
                assert_eq!(status, CpsatStatus::Optimal);
                assert_eq!(bound, Some(cycles));
                scores.push((cycles, selected));
                eprintln!("cursor={kind} fixed={fixed:?} selected={selected} status={status:?} cycles={cycles} bound={bound:?} dtime={dtime:.9} peak={peak}");
            }
            if kind == "multiply" {
                assert!(scores[1].0 < scores[0].0);
                assert_eq!(scores[2], scores[1]);
            }
            if kind == "observed" {
                assert!(scores[0].0 < scores[1].0);
                assert_eq!(scores[2], scores[0]);
            }
        }
    }

    #[test]
    fn reuses_a_broadcast_of_a_symbolic_pointer_with_an_immediate_offset() {
        let mut ctx = fixture(false, false, 1, false, 2);
        assert_eq!(offer(&mut ctx, &[], None).unwrap(), 2);
        assert!(ctx.alt_groups.iter().all(|g| g.implementations[1].ops[0].opcode == Opcode::Vselect));
    }
}
