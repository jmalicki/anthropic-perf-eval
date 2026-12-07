//! Lower a Boolean selector with a proved displacement between packet columns or parallel mux arms.

use std::collections::{BTreeMap, HashMap, HashSet};

use crate::kernel_builder::SsaProgram;
use crate::types::{Engine, Opcode, Operand, SsaOp, VReg, VecConstEncoding, VLEN};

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
    bounds: Option<&AddressBounds<'_>>,
    zero: Option<VReg>,
    parallel: bool,
) -> Vec<(usize, i32)> {
    let literals =
        if parallel { super::values::safe_literals(graph, zero.is_some(), &HashSet::new()).0 } else { HashMap::new() };
    let select_opcode = if parallel { Opcode::Vselect } else { Opcode::SelectChoice };
    let mut bits = HashSet::new();
    let mut sites = Vec::new();
    for (index, op) in graph.ops.iter().enumerate() {
        let Some(dest) = op.dest else { continue };
        if (valid_operand_kinds(op) && boolean_definition(op, |v| Some(v) == zero || bits.contains(&v)))
            || reserved_zero_vector_equality(op, zero)
            || if parallel {
                literals.get(&dest).is_some_and(|v| *v <= 1)
            } else {
                facts.value(graph, dest).is_some_and(|v| (0..=1).contains(&v))
            }
        {
            bits.insert(dest);
        }
        let (Engine::Flow, opcode, [Operand::VReg(pred), Operand::VReg(yes), Operand::VReg(no)]) =
            (op.engine, op.opcode, op.srcs.as_slice())
        else {
            continue;
        };
        if opcode != select_opcode
            || op.delta_vreg.is_some()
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
        let delta = if parallel {
            parallel_delta(graph, &literals, *yes, *no)
        } else {
            bounds.and_then(|b| column_displacement(graph, zero, b, index, *yes, *no))
        };
        if let Some(delta) = delta {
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
    apply_select_delta(program, layout, force_fma, false, None)
}

pub(crate) fn apply_parallel_mux(
    program: SsaProgram,
    layout: MemoryLayout,
    force_fma: bool,
) -> Result<(SsaProgram, RuleReport), String> {
    apply_select_delta(program, layout, force_fma, true, None)
}

pub(crate) fn apply_parallel_mux_displacements(
    program: SsaProgram,
    displacements: &[i32],
    cohorts: &mut BTreeMap<i32, usize>,
) -> Result<(SsaProgram, RuleReport), String> {
    apply_select_delta(program, MemoryLayout::problem(0), true, true, Some((displacements, cohorts)))
}

pub(super) fn plain_vector_constant(op: &SsaOp) -> bool {
    op.vector_const_alternatives.as_deref().is_none_or(|menu| {
        op.opcode == Opcode::Vbroadcast && !menu.is_empty() && menu.iter().all(|e| *e == VecConstEncoding::Broadcast)
    })
}

pub(super) fn plain_parallel_word(op: &SsaOp) -> bool {
    op.trace_id.is_none()
        && op.keep_live.is_none()
        && op.mem_loc.is_none()
        && op.delta_vreg.is_none()
        && op.sub_temp_vreg.is_none()
        && !op.live_out
        && op.earliest_issue.is_none()
        && op.select_choice_parent.is_none()
        && !op.packet_address_alternative
        && op.vselect_only_deps.is_empty()
        && op.fma_only_deps.is_empty()
        && plain_vector_constant(op)
}

/// Peel one total scalar address operation with an authenticated constant.
fn scalar_offset(graph: &SsaGraph, literals: &HashMap<VReg, u32>, reg: VReg) -> Option<(VReg, u32)> {
    let op = graph.def_op(reg)?;
    if !plain_parallel_word(op) || op.produces_constant.is_some() {
        return None;
    }
    let literal = |reg| literals.get(&reg).copied();
    match (op.engine, op.opcode, op.srcs.as_slice()) {
        (Engine::Alu, Opcode::Add, [Operand::VReg(a), Operand::VReg(b)]) => {
            literal(*b).map(|c| (*a, c)).or_else(|| literal(*a).map(|c| (*b, c)))
        }
        (Engine::Alu, Opcode::Sub, [Operand::VReg(base), Operand::VReg(offset)]) => {
            literal(*offset).map(|c| (*base, c.wrapping_neg()))
        }
        (Engine::Flow, Opcode::AddImm, [Operand::VReg(base), Operand::Imm(offset)]) => Some((*base, *offset as u32)),
        _ => None,
    }
}

// Prove a uniform lane displacement for two branches. Shared arbitrary
// words cancel by register identity. Recurse through only total operations.
pub(super) fn displacement(
    graph: &SsaGraph,
    literals: &HashMap<VReg, u32>,
    a: VReg,
    b: VReg,
    depth: u8,
) -> Option<u32> {
    if a == b {
        return Some(0);
    }
    if let (Some(left), Some(right)) = (literals.get(&a), literals.get(&b)) {
        return Some(left.wrapping_sub(*right));
    }
    if depth == 0 {
        return None;
    }
    let recurse = |left, right| displacement(graph, literals, left, right, depth - 1);
    if let Some((base, offset)) = scalar_offset(graph, literals, a) {
        if let Some(delta) = recurse(base, b) {
            return Some(delta.wrapping_add(offset));
        }
    }
    if let Some((base, offset)) = scalar_offset(graph, literals, b) {
        if let Some(delta) = recurse(a, base) {
            return Some(delta.wrapping_sub(offset));
        }
    }
    let (x, y) = (graph.def_op(a)?, graph.def_op(b)?);
    if !plain_parallel_word(x) || !plain_parallel_word(y) || x.engine != y.engine || x.opcode != y.opcode {
        return None;
    }
    match (x.engine, x.opcode, x.srcs.as_slice(), y.srcs.as_slice()) {
        (Engine::Valu, Opcode::Vbroadcast, [Operand::VReg(i)], [Operand::VReg(j)]) => recurse(*i, *j),
        (
            Engine::Alu | Engine::Valu,
            Opcode::Add | Opcode::Sub,
            [Operand::VReg(i), Operand::VReg(j)],
            [Operand::VReg(k), Operand::VReg(l)],
        ) => {
            let left = recurse(*i, *k)?;
            let right = recurse(*j, *l)?;
            Some(if x.opcode == Opcode::Add { left.wrapping_add(right) } else { left.wrapping_sub(right) })
        }
        _ => None,
    }
}

fn parallel_delta(graph: &SsaGraph, literals: &HashMap<VReg, u32>, yes: VReg, no: VReg) -> Option<i32> {
    let read = |v| {
        let op = graph.def_op(v)?;
        let [Operand::VReg(p), Operand::VReg(a), Operand::VReg(b)] = op.srcs.as_slice() else { return None };
        (plain_parallel_word(op) && op.engine == Engine::Flow && op.opcode == Opcode::Vselect).then_some((*p, *a, *b))
    };
    let ((p, a, b), (q, c, d)) = (read(yes)?, read(no)?);
    if p != q {
        return None;
    }
    let delta = displacement(graph, literals, a, c, 8)?;
    (delta != 0 && displacement(graph, literals, b, d, 8)? == delta).then_some(delta as i32)
}

fn apply_select_delta(
    program: SsaProgram,
    layout: MemoryLayout,
    force_fma: bool,
    parallel: bool,
    selection: Option<(&[i32], &mut BTreeMap<i32, usize>)>,
) -> Result<(SsaProgram, RuleReport), String> {
    let rule = if parallel {
        if force_fma {
            "parallel-mux-fma"
        } else {
            "parallel-mux-delta"
        }
    } else if force_fma {
        "collected-field-select-fma"
    } else {
        "collected-field-select-delta"
    };
    let mut report = RuleReport { rule, ..Default::default() };
    if (!parallel && layout.n_nodes.is_none())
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
    let bounds = (!parallel).then(|| AddressBounds::compute(&graph, &facts, &layout));
    let mut sites: Vec<_> = candidates(&graph, &facts, bounds.as_ref(), program.zero_vreg, parallel)
        .into_iter()
        .map(|(index, delta)| (index, program.ops[index].clone(), delta))
        .collect();
    if let Some((selected, cohorts)) = selection {
        for &(_, _, displacement) in &sites {
            *cohorts.entry(displacement).or_default() += 1;
        }
        if selected.iter().any(|displacement| !cohorts.contains_key(displacement)) {
            return Err("selected parallel mux displacement has no proved cohort".into());
        }
        sites.retain(|(_, _, displacement)| selected.contains(displacement));
    }
    if sites.is_empty() {
        return Ok((program, report));
    }

    let site = if parallel { "parallel mux" } else { "collected-field select" };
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
            replacement.opcode = Opcode::SelectChoice;
            if parallel {
                replacement.parallel_mux_choice = true;
                replacement.needs_subtraction = true;
            }
            replacement.delta_vreg = Some(setup);
        }
        if let (Ok(old), Ok(new)) = (old, counts_of([&replacement])) {
            *report.site_classes.entry((site, sub(&new, &old))).or_default() += 1;
        }
        let stamp = Stamp::of(&replacement);
        edit.remove(index);
        edit.insert_before(index, replacement, &stamp);
    }
    Ok(match edit.finish_preserving_faults()? {
        Finished::Done(program, surgery) => {
            report.surgery = surgery;
            report.sites.insert(site, n_sites);
            match (before, dce_counts(&program)) {
                (Ok(before), Ok(after)) => report.close(&before, &after),
                (Err(reason), _) | (_, Err(reason)) => report.cost_error = Some(reason),
            }
            if !parallel {
                report.add_facts(&[layout.fact()]);
            }
            (program, report)
        }
        Finished::Refused(program, reason) => {
            report.refused = Some(reason);
            (program, report)
        }
    })
}

/// Split a proved delta selection into real inline and alternative ops before the
/// whole-kernel solve. Their SSA reads then guard exclusive upstream producers.
pub(crate) fn offer_groups(ctx: &mut crate::kernel_builder::pipeline::PipelineContext, reserved: u32) {
    use crate::cpsat_scheduler::alt_groups::{AltGroup, AltImpl};
    use crate::kernel_builder::emit_ssa::compute_ssa_dependencies;
    let mut next_op = ctx
        .ops
        .iter()
        .map(|op| op.id)
        .chain(ctx.alt_groups.iter().flat_map(|g| g.implementations.iter().flat_map(|a| a.ops.iter().map(|op| op.id))))
        .max()
        .unwrap_or(0)
        + 1;
    let mut next_reg = ctx.vreg_count.max(reserved);
    for op in &mut ctx.ops {
        if !op.parallel_mux_choice {
            continue;
        }
        let (Some(dest), Some(delta)) = (op.dest, op.delta_vreg) else { continue };
        let [Operand::VReg(pred), _, Operand::VReg(low)] = op.srcs.as_slice() else { continue };
        let output = VReg::vector(next_reg);
        let mut fma = SsaOp::new(
            next_op,
            Engine::Valu,
            Opcode::MultiplyAdd,
            Some(output),
            vec![Operand::VReg(*pred), Operand::VReg(delta), Operand::VReg(*low)],
        );
        next_reg += 1;
        next_op += 1;
        fma.region = op.region;
        fma.source = op.source;
        fma.source_info = op.source_info.clone();
        fma.var_type = op.var_type;
        // Both forms retain non-data ordering. Project only the independently
        // computed conditional operand edges specific to the opposite form.
        fma.dep_ids = op.dep_ids.difference(&op.vselect_only_deps).copied().collect();
        fma.dep_ids.extend(&op.fma_only_deps);
        let mut actual = fma.clone();
        compute_ssa_dependencies(
            std::slice::from_mut(&mut actual),
            &ctx.vreg_def,
            ctx.zero_vreg,
            Some(&ctx.vector_group_lanes),
        );
        fma.dep_ids.extend(actual.dep_ids);
        op.dep_ids.retain(|id| !op.fma_only_deps.contains(id));
        op.dep_ids.extend(&op.vselect_only_deps);
        op.fma_only_deps.clear();
        op.vselect_only_deps.clear();
        op.opcode = Opcode::Vselect;
        op.delta_vreg = None;
        op.needs_subtraction = false;
        if ctx.config.verbose {
            eprintln!("parallel mux group {} inline {} FMA {}", ctx.alt_groups.len(), op.id, fma.id);
        }
        ctx.alt_groups.push(AltGroup {
            conditional_scratch_input: None,
            inline_ops: vec![op.id],
            outputs: vec![dest],
            address_bindings: vec![],
            implementations: vec![
                AltImpl { name: "vselect".into(), ops: vec![], outputs: vec![dest] },
                AltImpl { name: "parallel-mux-fma".into(), ops: vec![fma], outputs: vec![output] },
            ],
        });
    }
    ctx.vreg_count = next_reg;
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

    fn parallel_fixture(unequal: bool, observe_high: bool, pressure: usize, offsets: bool) -> SsaProgram {
        let mut emit = SsaEmitContext::new();
        emit.reserve_zero_vreg();
        let header = emit.emit_const_choice(6);
        emit.set_next_mem_loc(MemLocation::word(MemRegion::Header, 6));
        let base = emit.emit_load(header);
        let load = |e: &mut SsaEmitContext, offset: i64| {
            let address = e.emit_add_imm(base, offset);
            e.set_next_mem_loc(MemLocation::block(MemRegion::Values, offset, VLEN as u32));
            e.emit_vload(address)
        };
        let x = load(&mut emit, 0);
        let y = load(&mut emit, 8);
        let mut late = x;
        for _ in 0..pressure {
            late = emit.emit_valu(Opcode::Add, late, y);
        }
        let pbit = emit.emit_valu(Opcode::Lt, late, y);
        let qbit = emit.emit_valu(Opcode::Eq, x, y);
        let [a, b, c, d] = if offsets {
            let common = emit.decompose_vector(x)[0];
            let k = emit.emit_const_choice(12);
            let high_a = emit.emit_alu(Opcode::Sub, common, k);
            let low_b = emit.emit_add_imm(common, 6);
            let high_b = emit.emit_add_imm(common, if unequal { -5 } else { -6 });
            [common, low_b, high_a, high_b].map(|v| emit.emit_vbroadcast(v))
        } else {
            [10, 8, 6, if unequal { 3 } else { 4 }].map(|k| {
                let s = emit.emit_const_choice(k);
                emit.emit_vbroadcast(s)
            })
        };
        let low = emit.emit_vselect(qbit, b, a);
        let high = emit.emit_vselect(qbit, d, c);
        let mut out = emit.emit_vselect(pbit, high, low);
        if pressure > 0 {
            let mut level = vec![out, x];
            for (op, src) in [
                (Opcode::Add, a),
                (Opcode::Xor, b),
                (Opcode::Sub, c),
                (Opcode::Add, d),
                (Opcode::Or, x),
                (Opcode::And, y),
            ] {
                level.push(emit.emit_valu(op, pbit, src));
            }
            while level.len() > 1 {
                level = level.chunks_exact(2).map(|pair| emit.emit_valu(Opcode::Xor, pair[0], pair[1])).collect();
            }
            out = level[0];
        }
        emit.set_next_mem_loc(MemLocation::block(MemRegion::Values, 0, VLEN as u32));
        emit.emit_vstore(base, out);
        if observe_high {
            let address = emit.emit_add_imm(base, 8);
            emit.set_next_mem_loc(MemLocation::block(MemRegion::Values, 8, VLEN as u32));
            emit.emit_vstore(address, high);
        }
        SsaProgram {
            ops: emit.ops,
            vreg_def: emit.vreg_def,
            vreg_count: emit.next_vreg_id,
            const_alternatives: emit.const_alternatives,
            zero_vreg: emit.zero_vreg,
            vector_group_lanes: emit.vector_group_lanes,
        }
    }

    #[test]
    fn filtered_mux_census_keeps_the_original_and_materializes_proved_displacements() {
        let original = parallel_fixture(false, false, 0, true);
        let mut cohorts = BTreeMap::new();
        let (unchanged, report) =
            apply_parallel_mux_displacements(clone_program(&original), &[], &mut cohorts).unwrap();
        assert_eq!(report.n_sites(), 0);
        assert_eq!(cohorts.values().sum::<usize>(), 1);
        let delta = *cohorts.keys().next().unwrap();
        let mut found = BTreeMap::new();
        assert!(apply_parallel_mux_displacements(clone_program(&original), &[0], &mut found).is_err());
        assert_eq!(cohorts, found);
        let (forced, report) =
            apply_parallel_mux_displacements(clone_program(&original), &[delta], &mut BTreeMap::new()).unwrap();
        assert_eq!(report.n_sites(), 1);
        for input in images() {
            let mut expected = input.clone();
            interp::run(&original, &mut expected).unwrap();
            for program in [&unchanged, &forced] {
                let mut actual = input.clone();
                interp::run(program, &mut actual).unwrap();
                assert_eq!(actual, expected);
            }
        }
    }

    #[test]
    fn parallel_mux_rejects_unequal_arm_displacements() {
        let (_, report) = apply_parallel_mux(
            parallel_fixture(true, false, 0, false),
            MemoryLayout::problem_with_tree(NODES, BATCH),
            true,
        )
        .unwrap();
        assert_eq!(report.n_sites(), 0);
    }

    #[test]
    fn parallel_mux_requires_common_inner_predicate_and_boolean_outer_predicate() {
        for change_inner in [true, false] {
            let mut program = parallel_fixture(false, false, 0, false);
            let nodes: Vec<_> =
                program.ops.iter().enumerate().filter(|(_, op)| op.opcode == Opcode::Vselect).map(|(i, _)| i).collect();
            if change_inner {
                program.ops[nodes[0]].srcs[0] = program.ops[nodes[2]].srcs[0].clone();
            } else {
                let raw = program.ops.iter().find(|op| op.opcode == Opcode::Vload).unwrap().dest.unwrap();
                program.ops[nodes[2]].srcs[0] = Operand::VReg(raw);
            }
            let (_, report) = apply_parallel_mux(program, MemoryLayout::problem_with_tree(NODES, BATCH), true).unwrap();
            assert_eq!(report.n_sites(), 0);
        }
    }

    #[test]
    fn native_mux_groups_gate_only_exclusive_pure_readers() {
        use crate::cpsat_scheduler::alt_groups::{Expansion, Optional};
        use crate::kernel_builder::emit_ssa::compute_ssa_dependencies;
        use crate::kernel_builder::pipeline::{PipelineConfig, PipelineContext};
        use crate::types::ConstEncoding;
        for (shared, named) in [(false, false), (true, false), (false, true)] {
            let mut source = parallel_fixture(false, shared, 0, false);
            for op in &mut source.ops {
                if let Some(alts) = &mut op.const_alternatives {
                    alts.truncate(2);
                }
            }
            let (mut offered, report) = apply_parallel_mux(source, MemoryLayout::problem(0), false).unwrap();
            assert_eq!(report.n_sites(), 1);
            if named {
                // An alternative of a distinct literal can read 4 by tag,
                // even though an ordinary edge between these ops is absent.
                let tagged = offered.ops.iter_mut().find(|op| op.produces_constant == Some(8)).unwrap();
                tagged.const_alternatives.as_mut().unwrap().push(ConstEncoding::Add { a_value: 4, b_value: 4 });
            }
            compute_ssa_dependencies(
                &mut offered.ops,
                &offered.vreg_def,
                offered.zero_vreg,
                Some(&offered.vector_group_lanes),
            );
            let mut ctx = PipelineContext::new(offered, PipelineConfig::default());
            let outer = ctx.ops.iter().find(|op| op.parallel_mux_choice).unwrap();
            let upper = outer.srcs[1].as_vreg().unwrap();
            let delta = outer.delta_vreg.unwrap();
            offer_groups(&mut ctx, 0);
            let exp = Expansion::build(
                &ctx.ops,
                &ctx.alt_groups,
                &|o| o.engine == Engine::Store,
                Some(&ctx.vector_group_lanes),
            )
            .unwrap();
            let presence = |v| &exp.optional[exp.ops.iter().position(|op| op.dest == Some(v)).unwrap()];
            let literal = exp.ops.iter().find(|op| op.produces_constant == Some(4)).unwrap().dest.unwrap();
            assert_eq!(presence(upper).is_none(), shared);
            assert_eq!(presence(literal).is_none(), shared || named);
            assert!(matches!(presence(delta), Some(Optional::Producer { .. })));
            assert!(exp
                .ops
                .iter()
                .zip(&exp.optional)
                .all(|(o, p)| !matches!(o.opcode, Opcode::Vload | Opcode::Load | Opcode::Vstore | Opcode::Store)
                    || p.is_none()));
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
    fn schedule_controls(
        original: SsaProgram,
        forced: crate::kernel_builder::config::TransformKind,
        offered: crate::kernel_builder::config::TransformKind,
        const_choice_mode: crate::cpsat_scheduler::ConstChoiceMode,
    ) -> Vec<usize> {
        use crate::cpsat_scheduler::{CpsatObjective, CpsatStatus, CpsatTuning, SelectChoiceMode, SymmetryRows};

        use crate::kernel_builder::pipeline::{CpSatPipelineConfig, PipelineConfig, PipelineContext};
        use crate::kernel_builder::transform::tests_lowered_fixture::replay_lowered_fixture;

        let mut cycles = Vec::new();
        for (rule, select_choice_mode) in [
            (None, SelectChoiceMode::Optimize),
            (Some(forced), SelectChoiceMode::Optimize),
            (Some(offered), SelectChoiceMode::Optimize),
            (Some(offered), SelectChoiceMode::ForceFma),
        ] {
            let mut config = PipelineConfig::default();
            config.compiler.enable_valu_shift = false;
            config.compiler.transform_batch_size = Some(BATCH);
            config.compiler.transform_n_nodes = Some(NODES);
            config.compiler.transforms = rule.into_iter().collect();
            config.cpsat = Some(CpSatPipelineConfig {
                const_choice_mode,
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
            cycles.push(makespan);
            let copies = lowered.iter().filter(|op| op.engine == Engine::Alu).count();
            eprintln!(
                "{forced:?} arm={rule:?} select={select_choice_mode:?} cycles={makespan} alu={copies} dtime={:.9}",
                stats.deterministic_time
            );
        }
        cycles
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn original_forced_and_open_schedule_and_replay() {
        use crate::kernel_builder::config::TransformKind::*;
        schedule_controls(
            fixture(1, false, false),
            CollectedFieldSelectFma,
            CollectedFieldSelectDelta,
            crate::cpsat_scheduler::ConstChoiceMode::ForceLoad,
        );
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn parallel_mux_schedule_and_replay() {
        use crate::kernel_builder::config::TransformKind::*;
        for (shared, pressure, expected) in [(false, 0, [10, 9, 9, 9]), (true, 3, [14, 15, 14, 15])] {
            assert_eq!(
                schedule_controls(
                    parallel_fixture(false, shared, pressure, false),
                    ParallelMuxFma,
                    ParallelMuxDelta,
                    crate::cpsat_scheduler::ConstChoiceMode::ForceLoad
                ),
                expected
            );
        }
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn optional_literal_engine_modes_schedule_and_replay() {
        use crate::cpsat_scheduler::ConstChoiceMode;
        use crate::kernel_builder::config::TransformKind::*;
        for mode in [ConstChoiceMode::Optimize, ConstChoiceMode::ForceAddImm] {
            let mut source = parallel_fixture(false, false, 0, false);
            for op in &mut source.ops {
                if let Some(alts) = &mut op.const_alternatives {
                    alts.truncate(2);
                }
            }
            let cycles = schedule_controls(source, ParallelMuxFma, ParallelMuxDelta, mode);
            assert!(cycles[2] <= cycles[0] && cycles[2] <= cycles[1]);
        }
    }

    #[test]
    fn parallel_mux_accepts_one_sided_offsets_and_rejects_unequal_offsets() {
        let layout = MemoryLayout::problem_with_tree(NODES, BATCH);
        let original = parallel_fixture(false, false, 0, true);
        let (forced, report) = apply_parallel_mux(clone_program(&original), layout, true).unwrap();
        assert_eq!(report.n_sites(), 1);
        for common in [0, 4, u32::MAX - 2] {
            for mut input in images() {
                let values = input[6] as usize;
                input[values] = common;
                let mut expected = input.clone();
                let mut actual = input;
                interp::run(&original, &mut expected).unwrap();
                interp::run(&forced, &mut actual).unwrap();
                assert_eq!(actual, expected);
            }
        }
        let (_, refused) = apply_parallel_mux(parallel_fixture(true, false, 0, true), layout, true).unwrap();
        assert_eq!(refused.n_sites(), 0);
        let mut input_dependent = parallel_fixture(false, false, 0, true);
        let subtraction = input_dependent.ops.iter_mut().find(|op| op.opcode == Opcode::Sub).unwrap();
        subtraction.srcs[1] = subtraction.srcs[0].clone();
        let (_, refused) = apply_parallel_mux(input_dependent, layout, true).unwrap();
        assert_eq!(refused.n_sites(), 0);

        let mut ordered = parallel_fixture(false, false, 0, true);
        ordered.ops.iter_mut().find(|op| op.opcode == Opcode::Sub).unwrap().earliest_issue = Some(4);
        let (_, refused) = apply_parallel_mux(ordered, layout, true).unwrap();
        assert_eq!(refused.n_sites(), 0);
        let mut forged = parallel_fixture(false, false, 0, true);
        let offset = forged.ops.iter_mut().find(|op| op.produces_constant == Some(12)).unwrap();
        offset.const_alternatives =
            Some(vec![crate::types::ConstEncoding::Load, crate::types::ConstEncoding::AddImm { value: 13 }]);
        let (_, refused) = apply_parallel_mux(forged, layout, true).unwrap();
        assert_eq!(refused.refused.as_deref(), Some("collected-field select requires proved constant encodings"));
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn parallel_mux_offset_schedules_and_replays() {
        use crate::cpsat_scheduler::ConstChoiceMode;
        use crate::kernel_builder::config::TransformKind::*;
        for (shared, pressure) in [(false, 0), (true, 3)] {
            let cycles = schedule_controls(
                parallel_fixture(false, shared, pressure, true),
                ParallelMuxFma,
                ParallelMuxDelta,
                ConstChoiceMode::ForceLoad,
            );
            assert!(cycles[2] <= cycles[0].min(cycles[3]));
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
