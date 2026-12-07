//! Optional SSA implementation of a Boolean late-bit affine join.

use std::collections::{HashMap, HashSet};

use crate::cpsat_scheduler::alt_groups::{resolve, AltGroup, AltImpl, AltResolution, Expansion};
use crate::kernel_builder::emit_ssa::compute_ssa_dependencies;
use crate::kernel_builder::pipeline::{PipelineConfig, PipelineContext};
use crate::kernel_builder::SsaProgram;
use crate::types::{Engine, Opcode, Operand, SsaOp, VReg};

use super::constant_proofs::authentic_constant_words;
use super::graph::SsaGraph;
use super::report::{dce_counts, RuleReport};
use super::surgery::Surgery;
use super::values::ValueFacts;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
struct Affine {
    base: Option<VReg>,
    coefficient: u32,
    offset: u32,
}

impl Affine {
    fn atom(v: VReg) -> Self {
        Self { base: Some(v), coefficient: 1, offset: 0 }
    }
    fn constant(v: u32) -> Self {
        Self { base: None, coefficient: 0, offset: v }
    }
    fn add(self, other: Self, subtract: bool) -> Option<Self> {
        if self.base.is_some() && other.base.is_some() && self.base != other.base {
            return None;
        }
        let sign = if subtract { u32::MAX } else { 1 };
        let coefficient = self.coefficient.wrapping_add(other.coefficient.wrapping_mul(sign));
        Some(Self {
            base: if coefficient == 0 { None } else { self.base.or(other.base) },
            coefficient,
            offset: self.offset.wrapping_add(other.offset.wrapping_mul(sign)),
        })
    }
}

fn plain(op: &SsaOp) -> bool {
    op.trace_id.is_none()
        && op.keep_live.is_none()
        && op.delta_vreg.is_none()
        && op.sub_temp_vreg.is_none()
        && op.select_choice_parent.is_none()
        && op.symmetry_hint.is_none()
        && op.vector_const_alternatives.is_none()
        && op.const_alternatives.is_none()
        && op.produces_constant.is_none()
        && op.mem_loc.is_none()
        && op.mem_deps.is_empty()
        && !op.packet_address_alternative
        && op.vselect_only_deps.is_empty()
        && op.fma_only_deps.is_empty()
        && !op.live_out
        && op.earliest_issue.is_none()
}

fn ancestors(
    ops: &[SsaOp],
    graph: &SsaGraph<'_>,
    by_id: &HashMap<usize, usize>,
    root: usize,
    unconditional: bool,
) -> HashSet<usize> {
    let mut seen = HashSet::new();
    let mut stack = vec![root];
    while let Some(i) = stack.pop() {
        if !seen.insert(i) {
            continue;
        }
        let op = &ops[i];
        if unconditional {
            stack.extend(op.hard_deps().filter_map(|id| by_id.get(&id).copied()));
        } else {
            stack.extend(graph.producers(i));
            stack.extend(
                op.dep_ids
                    .iter()
                    .chain(&op.vselect_only_deps)
                    .chain(&op.fma_only_deps)
                    .filter_map(|id| by_id.get(id).copied()),
            );
            stack.extend(op.mem_deps.iter().filter_map(|(id, _)| by_id.get(id).copied()));
        }
    }
    seen
}

/// Keep every original choice, and add alternatives only when the two shifted
/// palette vectors already dominate the output and the late bit is proved 0/1.
pub(crate) fn offer(ctx: &mut PipelineContext, first_vreg: u32) -> Result<usize, String> {
    if !ctx.alt_groups.is_empty() {
        return Err("affine bit join cannot yet mix with other alternative groups".into());
    }
    if ctx.ops.iter().any(|op| matches!(op.opcode, Opcode::Jump | Opcode::CondJump | Opcode::Halt)) {
        return Ok(0);
    }
    let graph = SsaGraph::new(&ctx.ops, &ctx.vector_group_lanes);
    if !graph.redefined().is_empty() {
        return Ok(0);
    }
    if ctx.zero_vreg.is_some_and(|z| {
        !z.is_scalar()
            || graph.def_index(z).is_some()
            || ctx.vector_group_lanes.iter().any(|(v, lanes)| *v == z || lanes.contains(&z))
    }) {
        return Ok(0);
    }
    if !authentic_constant_words(&graph, ctx.zero_vreg) {
        return Ok(0);
    }
    let facts = ValueFacts::uniform_words(&graph, ctx.zero_vreg);
    let known = |v| facts.value(&graph, v).filter(|_| !facts.relies_on_assumption(&graph, v)).map(|v| v as u32);
    let mut scalar: HashMap<VReg, Affine> = HashMap::new();
    let mut vectors: HashMap<Affine, VReg> = HashMap::new();
    let mut groups = Vec::new();
    let mut next_reg = ctx.vreg_count.max(first_vreg);
    let max_op = ctx.ops.iter().map(|op| op.id).max();
    let mut next_op = match max_op {
        Some(id) => id.checked_add(1).ok_or("alternative op id overflow")?,
        None => 0,
    };
    let maximum_new = ctx.ops.len().checked_mul(3).ok_or("alternative count overflow")?;
    next_op.checked_add(maximum_new).ok_or("alternative op id overflow")?;
    next_reg
        .checked_add(u32::try_from(maximum_new).map_err(|_| "alternative VReg count overflow")?)
        .ok_or("alternative VReg id overflow")?;
    let mut defs = ctx.vreg_def.clone();
    let mut used_inline = HashSet::new();
    let mut fixed_order_sources = HashSet::new();
    let mut hidden_reads = HashSet::new();
    let mut has_ordering_inputs = HashSet::new();
    for (i, op) in ctx.ops.iter().enumerate() {
        let value_deps: HashSet<_> = graph.producers(i).into_iter().map(|p| ctx.ops[p].id).collect();
        if op.dep_ids.iter().any(|id| !value_deps.contains(id)) {
            has_ordering_inputs.insert(op.id);
        }
        fixed_order_sources.extend(op.dep_ids.iter().copied().filter(|id| !value_deps.contains(id)));
        fixed_order_sources.extend(op.vselect_only_deps.iter().chain(&op.fma_only_deps).copied());
        fixed_order_sources.extend(op.mem_deps.iter().map(|(id, _)| *id));
        hidden_reads.extend(op.delta_vreg);
        hidden_reads.extend(op.keep_live.iter().flatten().copied());
    }
    let id_to_index: HashMap<usize, usize> = ctx.ops.iter().enumerate().map(|(i, op)| (op.id, i)).collect();
    // The alternate no longer reads the original weight. Even when that
    // producer remains live for another consumer, dropping its ordering path
    // is only valid when its entire ancestry is effect- and order-free.
    let safe_weight = |weight: VReg| {
        let Some(root) = graph.def_index(weight) else { return false };
        let mut stack = vec![root];
        let mut seen = HashSet::new();
        while let Some(i) = stack.pop() {
            if !seen.insert(i) {
                continue;
            }
            let op = &ctx.ops[i];
            if op.is_memory_op()
                || matches!(op.opcode, Opcode::Div | Opcode::Mod | Opcode::Cdiv)
                || op.trace_id.is_some()
                || op.keep_live.is_some()
                || op.delta_vreg.is_some()
                || op.sub_temp_vreg.is_some()
                || op.select_choice_parent.is_some()
                || op.symmetry_hint.is_some()
                || op.earliest_issue.is_some()
                || op.live_out
                || op.vector_const_alternatives.is_some()
                || op.packet_address_alternative
                || !op.mem_deps.is_empty()
                || !op.vselect_only_deps.is_empty()
                || !op.fma_only_deps.is_empty()
                || fixed_order_sources.contains(&op.id)
                || has_ordering_inputs.contains(&op.id)
            {
                return false;
            }
            stack.extend(graph.producers(i));
        }
        true
    };
    for (index, op) in ctx.ops.iter().enumerate() {
        let Some(dest) = op.dest else { continue };
        if dest.is_scalar() {
            let form = |v| scalar.get(&v).copied().unwrap_or_else(|| Affine::atom(v));
            let expression = known(dest)
                .map(Affine::constant)
                .or_else(|| {
                    let [Operand::VReg(a), Operand::VReg(b)] = op.srcs.as_slice() else { return None };
                    if op.engine != Engine::Alu || !a.is_scalar() || !b.is_scalar() {
                        return None;
                    }
                    match op.opcode {
                        Opcode::Add => form(*a).add(form(*b), false),
                        Opcode::Sub => form(*a).add(form(*b), true),
                        _ => None,
                    }
                })
                .unwrap_or_else(|| Affine::atom(dest));
            scalar.insert(dest, expression);
            continue;
        }
        if let (Engine::Valu, Opcode::Vbroadcast, [Operand::VReg(src)]) = (op.engine, op.opcode, op.srcs.as_slice()) {
            if let Some(value) = scalar.get(src) {
                vectors.entry(*value).or_insert(dest);
            }
        }
        if op.engine != Engine::Valu
            || op.opcode != Opcode::MultiplyAdd
            || !plain(op)
            || fixed_order_sources.contains(&op.id)
            || has_ordering_inputs.contains(&op.id)
            || hidden_reads.contains(&dest)
            || graph.group_lanes(dest).is_some_and(|lanes| lanes.iter().any(|v| hidden_reads.contains(v)))
            || ctx.greedy_decisions.shifted_ops.contains(&op.id)
            || used_inline.contains(&op.id)
        {
            continue;
        }
        let [Operand::VReg(late), Operand::VReg(weight), Operand::VReg(tmp)] = op.srcs.as_slice() else { continue };
        if !dest.is_vector() || !late.is_vector() || !weight.is_vector() || !tmp.is_vector() {
            continue;
        }
        let Some(late_op) = graph.def_op(*late) else { continue };
        let [Operand::VReg(l0), Operand::VReg(l1)] = late_op.srcs.as_slice() else { continue };
        if late_op.engine != Engine::Valu
            || late_op.opcode != Opcode::And
            || !l0.is_vector()
            || !l1.is_vector()
            || !(known(*l0) == Some(1) || known(*l1) == Some(1))
        {
            continue;
        }
        let Some(w) = known(*weight) else { continue };
        if !safe_weight(*weight) {
            continue;
        }
        let Some(inner_index) = graph.def_index(*tmp) else { continue };
        let inner = &ctx.ops[inner_index];
        if inner.engine != Engine::Valu
            || inner.opcode != Opcode::MultiplyAdd
            || !plain(inner)
            || fixed_order_sources.contains(&inner.id)
            || has_ordering_inputs.contains(&inner.id)
            || hidden_reads.contains(tmp)
            || graph.readers(inner_index) != [index]
            || ctx.vector_group_lanes.contains_key(tmp)
            || ctx.vector_group_lanes.values().any(|lanes| lanes.contains(tmp))
            || ctx.greedy_decisions.shifted_ops.contains(&inner.id)
            || used_inline.contains(&inner.id)
        {
            continue;
        }
        let [Operand::VReg(a), Operand::VReg(m), Operand::VReg(bias)] = inner.srcs.as_slice() else { continue };
        if !a.is_vector() || !m.is_vector() || !bias.is_vector() {
            continue;
        }
        let Some(select) = graph.def_op(*bias) else { continue };
        if select.engine != Engine::Flow || select.opcode != Opcode::Vselect || !plain(select) {
            continue;
        }
        let [Operand::VReg(early), Operand::VReg(yes), Operand::VReg(no)] = select.srcs.as_slice() else { continue };
        if !early.is_vector() || !yes.is_vector() || !no.is_vector() {
            continue;
        }
        let arm = |v: VReg| -> Option<Affine> {
            let source = graph.def_op(v)?;
            let [Operand::VReg(s)] = source.srcs.as_slice() else { return None };
            if source.engine != Engine::Valu || source.opcode != Opcode::Vbroadcast {
                return None;
            }
            scalar.get(s).copied()
        };
        let Some(shifted_yes) =
            arm(*yes).and_then(|v| v.add(Affine::constant(w), false)).and_then(|v| vectors.get(&v).copied())
        else {
            continue;
        };
        let Some(shifted_no) =
            arm(*no).and_then(|v| v.add(Affine::constant(w), false)).and_then(|v| vectors.get(&v).copied())
        else {
            continue;
        };
        // Never activate a previously dead producer cone (which could contain
        // an observable fault); these palette values must already be live.
        if [shifted_yes, shifted_no].iter().any(|v| !graph.def_index(*v).is_some_and(|i| graph.is_live(i))) {
            continue;
        }
        let original_ancestors = ancestors(&ctx.ops, &graph, &id_to_index, index, true);
        let palette_safe = [shifted_yes, shifted_no].iter().all(|v| {
            let Some(root) = graph.def_index(*v) else { return false };
            ancestors(&ctx.ops, &graph, &id_to_index, root, false).into_iter().all(|i| {
                let source = &ctx.ops[i];
                let sensitive = source.is_memory_op()
                    || matches!(source.opcode, Opcode::Div | Opcode::Mod | Opcode::Cdiv)
                    || source.trace_id.is_some()
                    || source.keep_live.is_some()
                    || source.delta_vreg.is_some()
                    || source.sub_temp_vreg.is_some()
                    || source.select_choice_parent.is_some()
                    || source.symmetry_hint.is_some()
                    || source.earliest_issue.is_some()
                    || source.live_out
                    || source.vector_const_alternatives.is_some()
                    || source.packet_address_alternative
                    || !source.mem_deps.is_empty()
                    || !source.vselect_only_deps.is_empty()
                    || !source.fma_only_deps.is_empty()
                    || fixed_order_sources.contains(&source.id)
                    || has_ordering_inputs.contains(&source.id);
                !sensitive || original_ancestors.contains(&i)
            })
        });
        if !palette_safe {
            continue;
        }
        let mut make = |engine, opcode, srcs: &[VReg]| {
            let reg = VReg::vector(next_reg);
            let mut new =
                SsaOp::new(next_op, engine, opcode, Some(reg), srcs.iter().copied().map(Operand::VReg).collect());
            new.source = op.source;
            new.source_info = op.source_info.clone();
            new.region = op.region;
            new.var_type = op.var_type;
            defs.insert(reg, next_op);
            next_reg += 1;
            next_op += 1;
            (reg, new)
        };
        let (shifted, s1) = make(Engine::Flow, Opcode::Vselect, &[*early, shifted_yes, shifted_no]);
        let (joined, s2) = make(Engine::Flow, Opcode::Vselect, &[*late, shifted, *bias]);
        let (result, fma) = make(Engine::Valu, Opcode::MultiplyAdd, &[*a, *m, joined]);
        groups.push(AltGroup {
            inline_ops: vec![inner.id, op.id],
            outputs: vec![dest],
            conditional_scratch_input: None,
            address_bindings: Vec::new(),
            implementations: vec![
                AltImpl { name: "two-fma".into(), ops: Vec::new(), outputs: vec![dest] },
                AltImpl { name: "affine-bit-join".into(), ops: vec![s1, s2, fma], outputs: vec![result] },
            ],
        });
        used_inline.insert(inner.id);
        used_inline.insert(op.id);
    }
    if groups.is_empty() {
        return Ok(0);
    }
    let mut templates: Vec<_> = groups.iter_mut().flat_map(|g| g.implementations[1].ops.drain(..)).collect();
    compute_ssa_dependencies(&mut templates, &defs, ctx.zero_vreg, Some(&ctx.vector_group_lanes));
    for (group, chunk) in groups.iter_mut().zip(templates.chunks_exact(3)) {
        group.implementations[1].ops.extend_from_slice(chunk);
    }
    let mut all = ctx.alt_groups.clone();
    all.extend(groups.iter().cloned());
    // Match the exact roots used by the scheduler and materializer.
    let roots = |op: &SsaOp| op.engine == Engine::Store || op.trace_id.is_some();
    let baseline = Expansion::build(&ctx.ops, &ctx.alt_groups, &roots, Some(&ctx.vector_group_lanes))?;
    let expansion = Expansion::build(&ctx.ops, &all, &roots, Some(&ctx.vector_group_lanes))?;
    if ctx.config.compiler.enable_valu_shift
        && ctx.ops.iter().enumerate().any(|(i, op)| {
            baseline.optional[i].is_none()
                && expansion.optional[i].is_some()
                && op.engine == Engine::Valu
                && op.opcode.can_shift_to_alu()
        })
    {
        return Err("affine bit join would remove original VALU shift choices".into());
    }
    if expansion.optional.iter().zip(&expansion.ops).any(|(presence, op)| {
        presence.is_some()
            && (op.is_memory_op()
                || matches!(op.opcode, Opcode::Div | Opcode::Mod | Opcode::Cdiv)
                || ctx.greedy_decisions.shifted_ops.contains(&op.id)
                || op.live_out
                || op.earliest_issue.is_some()
                || op.symmetry_hint.is_some()
                || op.keep_live.is_some()
                || op.delta_vreg.is_some()
                || op.sub_temp_vreg.is_some()
                || op.select_choice_parent.is_some()
                || op.vector_const_alternatives.is_some()
                || op.produces_constant.is_some()
                || op.packet_address_alternative
                || !op.mem_deps.is_empty()
                || !op.vselect_only_deps.is_empty()
                || !op.fma_only_deps.is_empty()
                || fixed_order_sources.contains(&op.id)
                || has_ordering_inputs.contains(&op.id))
    }) {
        return Err("affine bit join would make an effect or shifted hint optional".into());
    }
    ctx.vreg_def = defs;
    ctx.vreg_count = next_reg;
    let count = groups.len();
    ctx.alt_groups.extend(groups);
    Ok(count)
}

/// Select the same proved replacement used by the optional CP-SAT group.
pub(crate) fn force(program: SsaProgram) -> Result<(SsaProgram, RuleReport), String> {
    let mut report = RuleReport { rule: "affine-bit-join", ..Default::default() };
    if program.ops.iter().any(|op| op.cycle >= 0 || !op.vselect_only_deps.is_empty() || !op.fma_only_deps.is_empty()) {
        report.refused = Some("requires an unplaced graph without explicit conditional dependencies".into());
        return Ok((program, report));
    }
    if let Err(reason) = Surgery::check(&program) {
        report.refused = Some(reason);
        return Ok((program, report));
    }
    let mut config = PipelineConfig::default();
    // Only the removed original operations lose their shift choices.
    config.compiler.enable_valu_shift = false;
    let mut ctx = PipelineContext::new(program.clone(), config);
    compute_ssa_dependencies(&mut ctx.ops, &ctx.vreg_def, ctx.zero_vreg, Some(&ctx.vector_group_lanes));
    let sites = offer(&mut ctx, 0)?;
    if sites == 0 {
        return Ok((program, report));
    }

    let roots = |op: &SsaOp| op.engine == Engine::Store || op.trace_id.is_some();
    let expansion = Expansion::build(&ctx.ops, &ctx.alt_groups, &roots, Some(&ctx.vector_group_lanes))?;
    let selection = AltResolution { chosen: vec![1; sites], ..Default::default() };
    let mut ops = resolve(&expansion, &[], &selection)?;
    let ids: HashMap<_, _> = ops.iter().enumerate().map(|(index, op)| (op.id, index)).collect();
    let mut vreg_def = HashMap::new();
    for (index, op) in ops.iter_mut().enumerate() {
        if let Some(parent) = op.select_choice_parent {
            let Some(&new_parent) = ids.get(&parent) else {
                report.refused = Some("select metadata references a removed operation".into());
                return Ok((program, report));
            };
            op.select_choice_parent = Some(new_parent);
        }
        op.id = index;
        // These edges were generated above for matching. The normal pipeline
        // recomputes them after this rewrite using the surviving operands.
        op.dep_ids.clear();
        op.vselect_only_deps.clear();
        op.fma_only_deps.clear();
        if let Some(dest) = op.dest {
            vreg_def.insert(dest, index);
        }
    }
    let rewritten = SsaProgram {
        ops,
        vreg_def,
        vreg_count: ctx.vreg_count,
        const_alternatives: ctx.const_alternatives,
        zero_vreg: ctx.zero_vreg,
        vector_group_lanes: ctx.vector_group_lanes,
    };
    if let Err(reason) = Surgery::check(&rewritten) {
        report.refused = Some(reason);
        return Ok((program, report));
    }
    report.sites.insert("late-bit affine join", sites);
    match dce_counts(&program).and_then(|before| Ok((before, dce_counts(&rewritten)?))) {
        Ok((before, after)) => report.close(&before, &after),
        Err(reason) => report.cost_error = Some(reason),
    }
    Ok((rewritten, report))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::kernel_builder::SsaEmitContext;

    fn fixture(mask: i64, palettes: bool, shared: bool, separate_weight: bool) -> PipelineContext {
        let mut e = SsaEmitContext::new();
        let zero = e.reserve_zero_vreg();
        let base = e.emit_load(zero);
        let input = e.emit_vload(zero);
        let mask = e.emit_const_choice(mask);
        let mask = e.emit_vbroadcast(mask);
        let late = e.emit_valu(Opcode::And, input, mask);
        let early = e.emit_valu(Opcode::Shr, input, mask);
        let c3 = e.emit_const_choice(3);
        let c5 = e.emit_const_choice(5);
        let c7 = e.emit_const_choice(7);
        let c9 = e.emit_const_choice(9);
        let c4 = e.emit_const_choice(4);
        let a3 = e.emit_alu(Opcode::Add, base, c3);
        let a5 = e.emit_alu(Opcode::Add, base, c5);
        let a7 = e.emit_alu(Opcode::Add, base, c7);
        let a9 = e.emit_alu(Opcode::Add, base, c9);
        let yes = e.emit_vbroadcast(a3);
        let no = e.emit_vbroadcast(a5);
        if palettes {
            let sy = e.emit_vbroadcast(a7);
            let sn = e.emit_vbroadcast(a9);
            let out = e.emit_const_choice(8);
            e.emit_vstore(out, sy);
            let out = e.emit_const_choice(16);
            e.emit_vstore(out, sn);
        }
        let bias = e.emit_vselect(early, yes, no);
        let weight = e.emit_vbroadcast(c4);
        let inner_weight = if separate_weight { e.emit_vbroadcast(c3) } else { weight };
        let inner = e.emit_fma(input, inner_weight, bias);
        let result = e.emit_fma(late, weight, inner);
        let out = e.emit_const_choice(24);
        e.emit_vstore(out, result);
        if shared {
            let out = e.emit_const_choice(32);
            e.emit_vstore(out, inner);
        }
        compute_ssa_dependencies(&mut e.ops, &e.vreg_def, e.zero_vreg, Some(&e.vector_group_lanes));
        let mut config = PipelineConfig::default();
        config.compiler.enable_valu_shift = false;
        PipelineContext::new(
            SsaProgram {
                ops: e.ops,
                vreg_def: e.vreg_def,
                vreg_count: e.next_vreg_id,
                const_alternatives: e.const_alternatives,
                zero_vreg: e.zero_vreg,
                vector_group_lanes: e.vector_group_lanes,
            },
            config,
        )
    }

    fn unplaced_fixture(palette: bool, shared: bool) -> SsaProgram {
        let mut ctx = fixture(1, palette, shared, false);
        for op in &mut ctx.ops {
            op.dep_ids.clear();
        }
        SsaProgram {
            ops: ctx.ops,
            vreg_def: ctx.vreg_def,
            vreg_count: ctx.vreg_count,
            const_alternatives: ctx.const_alternatives,
            zero_vreg: ctx.zero_vreg,
            vector_group_lanes: ctx.vector_group_lanes,
        }
    }

    #[test]
    fn forced_template_matches_the_open_replacement() {
        let (rewritten, report) = force(unplaced_fixture(true, false)).unwrap();
        assert_eq!(report.n_sites(), 1);
        assert_eq!(rewritten.ops.iter().filter(|op| op.opcode == Opcode::MultiplyAdd).count(), 1);
        assert_eq!(rewritten.ops.iter().filter(|op| op.opcode == Opcode::Vselect).count(), 3);
        Surgery::check(&rewritten).unwrap();
    }

    #[test]
    fn forced_miss_returns_unchanged_source() {
        for (palette, shared) in [(false, false), (true, true)] {
            let original = unplaced_fixture(palette, shared);
            let source = format!("{:?}", original.ops);
            let definitions = original.vreg_def.clone();
            let (unchanged, report) = force(original).unwrap();
            assert_eq!(report.n_sites(), 0);
            assert_eq!(format!("{:?}", unchanged.ops), source);
            assert_eq!(unchanged.vreg_def, definitions);
        }
    }

    #[test]
    fn invalid_named_constant_encoding_declines_both_modes() {
        let mut original = unplaced_fixture(true, false);
        let weight = original.ops.iter_mut().find(|op| op.produces_constant == Some(4)).unwrap();
        weight.const_alternatives.as_mut().unwrap().push(crate::types::ConstEncoding::Add { a_value: 3, b_value: 7 });
        let mut open = PipelineContext::new(original.clone(), PipelineConfig::default());
        compute_ssa_dependencies(&mut open.ops, &open.vreg_def, open.zero_vreg, Some(&open.vector_group_lanes));
        assert_eq!(offer(&mut open, 0).unwrap(), 0);
        let source = format!("{:?}", original.ops);
        let (unchanged, report) = force(original).unwrap();
        assert_eq!(report.n_sites(), 0);
        assert_eq!(format!("{:?}", unchanged.ops), source);
    }

    #[test]
    fn forced_refusal_keeps_unrelated_conditional_edges() {
        for palette in [false, true] {
            for fma in [false, true] {
                let mut original = unplaced_fixture(palette, false);
                let predecessor = original.ops[0].id;
                let user = original.ops.last_mut().unwrap();
                if fma {
                    user.fma_only_deps.insert(predecessor);
                } else {
                    user.vselect_only_deps.insert(predecessor);
                }
                let source = format!("{:?}", original.ops);
                let (unchanged, report) = force(original).unwrap();
                assert_eq!(report.n_sites(), 0);
                assert!(report.refused.is_some());
                assert_eq!(format!("{:?}", unchanged.ops), source);
            }
        }
    }

    #[test]
    fn offers_only_proved_private_boolean_join_with_existing_palette() {
        let mut ctx = fixture(1, true, false, false);
        assert_eq!(offer(&mut ctx, 0).unwrap(), 1);
        assert_eq!(ctx.alt_groups.len(), 1);
        assert_eq!(ctx.alt_groups[0].inline_ops.len(), 2);
        let alt = &ctx.alt_groups[0].implementations[1].ops;
        assert_eq!(
            alt.iter().map(|op| op.opcode).collect::<Vec<_>>(),
            [Opcode::Vselect, Opcode::Vselect, Opcode::MultiplyAdd]
        );
        for (mask, palette, shared) in [(3, true, false), (1, false, false), (1, true, true)] {
            assert_eq!(offer(&mut fixture(mask, palette, shared, false), 0).unwrap(), 0);
        }
    }

    #[test]
    fn both_implementations_preserve_full_memory() {
        use crate::kernel_builder::transform::interp;

        let mut ctx = fixture(1, true, false, false);
        assert_eq!(offer(&mut ctx, 0).unwrap(), 1);
        let roots = |op: &SsaOp| op.engine == Engine::Store || op.trace_id.is_some() || op.live_out;
        let expansion = Expansion::build(&ctx.ops, &ctx.alt_groups, &roots, Some(&ctx.vector_group_lanes)).unwrap();
        let cycles = vec![0; expansion.ops.len()];
        let program = |chosen| SsaProgram {
            ops: resolve(&expansion, &cycles, &AltResolution { chosen: vec![chosen], ..Default::default() }).unwrap(),
            vreg_def: HashMap::new(),
            vreg_count: ctx.vreg_count,
            const_alternatives: Vec::new(),
            zero_vreg: ctx.zero_vreg,
            vector_group_lanes: ctx.vector_group_lanes.clone(),
        };
        let (a, b) = (program(0), program(1));
        for seed in [0u32, 1, u32::MAX, 0x87345abc] {
            let mut left: Vec<_> = (0..64).map(|i| seed.wrapping_add(i * 7919)).collect();
            let mut right = left.clone();
            // The first scalar input also serves as an address; keep it valid.
            left[0] = seed % 32;
            right[0] = left[0];
            interp::run(&a, &mut left).unwrap();
            interp::run(&b, &mut right).unwrap();
            assert_eq!(left, right);
        }
    }

    #[test]
    fn refuses_nonvalue_ordering_edges() {
        let mut ctx = fixture(1, true, false, false);
        let store_id = ctx.ops.iter().find(|op| op.opcode == Opcode::Vstore).unwrap().id;
        let outer = ctx.ops.iter_mut().rev().find(|op| op.opcode == Opcode::MultiplyAdd).unwrap();
        outer.dep_ids.insert(store_id);
        assert_eq!(offer(&mut ctx, 0).unwrap(), 0);

        let mut ctx = fixture(1, true, false, false);
        let inner_id = ctx.ops.iter().find(|op| op.opcode == Opcode::MultiplyAdd).unwrap().id;
        ctx.ops.iter_mut().rev().find(|op| op.opcode == Opcode::Vstore).unwrap().dep_ids.insert(inner_id);
        assert_eq!(offer(&mut ctx, 0).unwrap(), 0);
    }

    #[test]
    fn refuses_to_remove_original_shift_choices() {
        let mut admitted = fixture(1, true, false, false);
        admitted.config.compiler.enable_valu_shift = true;
        assert_eq!(offer(&mut admitted, 0).unwrap(), 1);

        let mut ctx = fixture(1, true, false, true);
        let outer = ctx.ops.iter().rposition(|op| op.opcode == Opcode::MultiplyAdd).unwrap();
        let inner = ctx.ops.iter().position(|op| op.opcode == Opcode::MultiplyAdd).unwrap();
        let late = ctx.ops[outer].srcs[0].as_vreg().unwrap();
        let one = ctx.ops.iter().find(|op| op.dest == Some(late)).unwrap().srcs[1].as_vreg().unwrap();
        let three = ctx.ops[inner].srcs[1].as_vreg().unwrap();
        let derived = VReg::vector(ctx.vreg_count);
        ctx.vreg_count += 1;
        let id = ctx.ops.iter().map(|op| op.id).max().unwrap() + 1;
        let add =
            SsaOp::new(id, Engine::Valu, Opcode::Add, Some(derived), vec![Operand::VReg(one), Operand::VReg(three)]);
        ctx.vreg_def.insert(derived, id);
        ctx.ops.insert(outer, add);
        ctx.ops[outer + 1].srcs[1] = Operand::VReg(derived);
        compute_ssa_dependencies(&mut ctx.ops, &ctx.vreg_def, ctx.zero_vreg, Some(&ctx.vector_group_lanes));
        ctx.config.compiler.enable_valu_shift = true;
        assert!(offer(&mut ctx, 0).unwrap_err().contains("shift choices"));
        assert!(ctx.alt_groups.is_empty());
        ctx.config.compiler.enable_valu_shift = false;
        assert_eq!(offer(&mut ctx, 0).unwrap(), 1);
    }

    #[test]
    fn refuses_to_activate_dead_palette_cones() {
        let mut ctx = fixture(1, true, false, false);
        let final_store = ctx.ops.iter().rev().find(|op| op.opcode == Opcode::Vstore).unwrap().id;
        ctx.ops.retain(|op| op.opcode != Opcode::Vstore || op.id == final_store);
        assert_eq!(offer(&mut ctx, 0).unwrap(), 0);
    }

    #[test]
    fn refuses_new_ordered_palette_ancestor() {
        let mut ctx = fixture(1, true, false, false);
        let shifted = ctx
            .ops
            .iter_mut()
            .filter(|op| op.opcode == Opcode::Vbroadcast && op.produces_constant.is_none())
            .nth(2)
            .unwrap();
        shifted.earliest_issue = Some(1);
        assert_eq!(offer(&mut ctx, 0).unwrap(), 0);
    }

    #[test]
    fn refuses_new_faulting_palette_ancestor() {
        let mut ctx = fixture(1, true, false, false);
        let zero = ctx.zero_vreg.unwrap();
        let id = ctx.ops.iter().map(|op| op.id).max().unwrap() + 1;
        let value = VReg::scalar(ctx.vreg_count);
        ctx.vreg_count += 1;
        ctx.vreg_def.insert(value, id);
        ctx.ops.insert(2, SsaOp::new(id, Engine::Load, Opcode::Load, Some(value), vec![Operand::VReg(zero)]));
        ctx.ops.push(SsaOp::new(
            id + 1,
            Engine::Store,
            Opcode::Store,
            None,
            vec![Operand::VReg(zero), Operand::VReg(value)],
        ));
        compute_ssa_dependencies(&mut ctx.ops, &ctx.vreg_def, ctx.zero_vreg, Some(&ctx.vector_group_lanes));
        let shifted = ctx
            .ops
            .iter_mut()
            .filter(|op| op.opcode == Opcode::Vbroadcast && op.produces_constant.is_none())
            .nth(2)
            .unwrap();
        shifted.dep_ids.insert(id);
        assert_eq!(offer(&mut ctx, 0).unwrap(), 0);
    }

    #[test]
    fn conditional_predecessor_does_not_prove_unconditional_order() {
        let mut ctx = fixture(1, true, false, false);
        let zero = ctx.zero_vreg.unwrap();
        let id = ctx.ops.iter().map(|op| op.id).max().unwrap() + 1;
        let value = VReg::scalar(ctx.vreg_count);
        ctx.vreg_count += 1;
        ctx.vreg_def.insert(value, id);
        ctx.ops.insert(2, SsaOp::new(id, Engine::Load, Opcode::Load, Some(value), vec![Operand::VReg(zero)]));
        let select = ctx.ops.iter_mut().find(|op| op.opcode == Opcode::Vselect).unwrap();
        select.opcode = Opcode::SelectChoice;
        select.dep_ids.insert(id);
        select.vselect_only_deps.insert(id);
        let root = ctx.ops.iter().rposition(|op| op.opcode == Opcode::MultiplyAdd).unwrap();
        let by_id: HashMap<_, _> = ctx.ops.iter().enumerate().map(|(i, op)| (op.id, i)).collect();
        let graph = SsaGraph::new(&ctx.ops, &ctx.vector_group_lanes);
        assert!(ancestors(&ctx.ops, &graph, &by_id, root, false).contains(&by_id[&id]));
        assert!(!ancestors(&ctx.ops, &graph, &by_id, root, true).contains(&by_id[&id]));
    }

    #[test]
    fn refuses_optional_weight_with_observable_or_ordering_metadata() {
        for kind in 0..3 {
            let mut ctx = fixture(1, true, false, true);
            let store_id = ctx.ops.iter().find(|op| op.opcode == Opcode::Vstore).unwrap().id;
            let weight =
                ctx.ops.iter().rev().find(|op| op.opcode == Opcode::MultiplyAdd).unwrap().srcs[1].as_vreg().unwrap();
            let producer = ctx.ops.iter_mut().find(|op| op.dest == Some(weight)).unwrap();
            producer.produces_constant = None; // Isolate the metadata under test.
            match kind {
                0 => producer.live_out = true,
                1 => producer.earliest_issue = Some(1),
                _ => {
                    producer.dep_ids.insert(store_id);
                }
            }
            assert_eq!(offer(&mut ctx, 0).unwrap(), 0);
            assert!(ctx.alt_groups.is_empty());
        }
    }

    #[test]
    fn refuses_ordered_weight_even_if_another_store_retains_it() {
        for kind in 0..3 {
            let mut ctx = fixture(1, true, false, true);
            let prior = ctx.ops.iter().find(|op| op.opcode == Opcode::Vstore).unwrap().id;
            let weight =
                ctx.ops.iter().rev().find(|op| op.opcode == Opcode::MultiplyAdd).unwrap().srcs[1].as_vreg().unwrap();
            let mut keeper = ctx.ops.iter().rev().find(|op| op.opcode == Opcode::Vstore).unwrap().clone();
            keeper.id = ctx.ops.iter().map(|op| op.id).max().unwrap() + 1;
            keeper.srcs[1] = Operand::VReg(weight);
            ctx.ops.push(keeper);
            compute_ssa_dependencies(&mut ctx.ops, &ctx.vreg_def, ctx.zero_vreg, Some(&ctx.vector_group_lanes));
            let scalar = ctx.ops.iter().find(|op| op.dest == Some(weight)).unwrap().srcs[0].as_vreg().unwrap();
            let target = if kind == 2 { scalar } else { weight };
            let producer = ctx.ops.iter_mut().find(|op| op.dest == Some(target)).unwrap();
            if kind == 0 {
                producer.dep_ids.insert(prior);
            } else {
                producer.earliest_issue = Some(1);
            }
            assert_eq!(offer(&mut ctx, 0).unwrap(), 0);
        }
    }

    #[test]
    fn refuses_coexistence_with_existing_alternatives() {
        let mut ctx = fixture(1, true, false, false);
        let source = ctx
            .ops
            .iter()
            .find(|op| op.opcode == Opcode::Vbroadcast && op.produces_constant.is_none())
            .unwrap()
            .clone();
        let original = source.dest.unwrap();
        let mut alternate = source.clone();
        alternate.id = ctx.ops.iter().map(|op| op.id).max().unwrap() + 1;
        alternate.dest = Some(VReg::vector(ctx.vreg_count + 10));
        let reserved_reg = alternate.dest.unwrap();
        ctx.alt_groups.push(AltGroup {
            inline_ops: vec![source.id],
            outputs: vec![original],
            conditional_scratch_input: None,
            address_bindings: Vec::new(),
            implementations: vec![
                AltImpl { name: "original".into(), ops: Vec::new(), outputs: vec![original] },
                AltImpl { name: "same".into(), ops: vec![alternate], outputs: vec![reserved_reg] },
            ],
        });
        assert!(offer(&mut ctx, 0).unwrap_err().contains("cannot yet mix"));
        assert_eq!(ctx.alt_groups.len(), 1);
    }
}
