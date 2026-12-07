//! Offer equivalent multiply-add and FLOW implementations using already supplied operands.

use std::collections::{HashMap, HashSet};

use crate::cpsat_scheduler::alt_groups::{AltGroup, AltImpl, Expansion};
use crate::cpsat_scheduler::CseGroup;
use crate::kernel_builder::pipeline::PipelineContext;
use crate::kernel_builder::round_budget::ScratchAliases;
use crate::types::{ConstEncoding, Engine, Opcode, Operand, SsaOp, VReg, VecConstEncoding, VLEN};

use super::address_bounds::{valid_operand_kinds, AddressBounds, ExactWord};
use super::boolean_select_fma::boolean_definition;
use super::graph::SsaGraph;
use super::pure_cse::supported;
use super::values::{reserved_zero_vector_equality, MemoryLayout, ValueFacts};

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
    delta: VReg,
    base: VReg,
    offset: Option<u32>,
    supplier: Option<VReg>,
    // For a Boolean base, base + delta selects between delta and its successor.
    consecutive: Option<(VReg, VReg)>,
}

pub(super) fn constant_producers<'a>(graph: &SsaGraph<'a>) -> HashMap<i64, &'a SsaOp> {
    let mut first = HashMap::new();
    for op in graph.ops {
        if let Some(value) = op.produces_constant {
            first.entry(value).or_insert(op);
        }
    }
    first
}

/// In a straight-line program with only total instructions and in-bounds
/// accesses, making one already-mandatory load a prerequisite cannot change
/// which stores have run when execution faults. Prove the addresses from
/// operands on both admitted ABIs, independently of region annotations.
fn total_program(graph: &SsaGraph, facts: &ValueFacts, layout: &MemoryLayout) -> bool {
    let bounds = AddressBounds::compute(graph, facts, layout);
    graph.ops.iter().all(|op| {
        if op.trace_id.is_some() || op.packet_address_alternative {
            return false;
        }
        match (op.engine, op.opcode, op.srcs.len()) {
            (Engine::Load, Opcode::Load | Opcode::Vload, 1) | (Engine::Store, Opcode::Store | Opcode::Vstore, 2) => {
                let width = if matches!(op.opcode, Opcode::Vload | Opcode::Vstore) { VLEN as i64 } else { 1 };
                op.srcs
                    .first()
                    .and_then(Operand::as_vreg)
                    .and_then(|reg| bounds.reg(reg))
                    .and_then(|addr| addr.physical_access(layout, width, &[7, 8]))
                    .is_some()
            }
            (Engine::Load, Opcode::Const | Opcode::ConstChoice, 1)
            | (Engine::Valu, Opcode::Vbroadcast, 1)
            | (Engine::Flow, Opcode::AddImm, 2)
            | (Engine::Valu, Opcode::MultiplyAdd, 3)
            | (Engine::Flow, Opcode::Vselect | Opcode::Select, 3)
            | (
                Engine::Valu | Engine::Alu,
                Opcode::Add
                | Opcode::Sub
                | Opcode::Mul
                | Opcode::And
                | Opcode::Or
                | Opcode::Xor
                | Opcode::Shl
                | Opcode::Shr
                | Opcode::Eq
                | Opcode::Lt,
                2,
            ) => true,
            _ => false,
        }
    })
}

/// The CP-SAT constant lowerer looks up the first producer tagged with a
/// numeric value. Prove each selectable scalar encoding in that name space
/// before using the nominal constants for predicates, addresses or offsets.
pub(super) fn valid_constant_menus(
    graph: &SsaGraph,
    zero: Option<VReg>,
    facts: &ValueFacts,
    first: &HashMap<i64, &SsaOp>,
    allow_uniform_vector_sources: bool,
) -> bool {
    let mut proved = HashSet::new();
    if zero.is_some() && !first.contains_key(&0) {
        proved.insert(0);
    }
    for op in graph.ops {
        if op.vector_const_alternatives.as_ref().is_some_and(|m| m.iter().any(|e| *e != VecConstEncoding::Broadcast)) {
            return false;
        }
        if op.opcode == Opcode::ConstChoice {
            let [Operand::Imm(n)] = op.srcs.as_slice() else { return false };
            let Some(menu) = &op.const_alternatives else { return false };
            if menu.is_empty()
                || op.produces_constant != Some(*n)
                || !menu.iter().all(|encoding| {
                    if !encoding.dependencies().iter().all(|operand| proved.contains(operand)) {
                        return false;
                    }
                    let word = match *encoding {
                        ConstEncoding::Load => *n as u32,
                        ConstEncoding::AddImm { value } if zero.is_some() => value as u32,
                        ConstEncoding::AddImm { .. } => return false,
                        ConstEncoding::Add { a_value, b_value } => (a_value as u32).wrapping_add(b_value as u32),
                        ConstEncoding::Sub { a_value, b_value } => (a_value as u32).wrapping_sub(b_value as u32),
                        ConstEncoding::Mul { a_value, b_value } => (a_value as u32).wrapping_mul(b_value as u32),
                        ConstEncoding::Shift { base_value, shift_amount } => {
                            (base_value as u32).checked_shl(shift_amount.into()).unwrap_or(0)
                        }
                    };
                    word == *n as u32
                })
            {
                return false;
            }
        }
        if let (Some(n), Some(dest)) = (op.produces_constant, op.dest) {
            // An ALU derive reads the supplier's base scratch word. A
            // uniform vector supplies the same word when the caller permits it.
            if (dest.is_scalar() || allow_uniform_vector_sources)
                && first.get(&n).is_some_and(|&first| std::ptr::eq(first, op))
                && facts.value(graph, dest).is_some_and(|value| value as u32 == n as u32)
            {
                proved.insert(n);
            }
        }
    }
    true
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
            || (!valid_operand_kinds(op) && !reserved_zero_vector_equality(op, ctx.zero_vreg))
    }) {
        return Ok(0);
    }
    let graph = SsaGraph::new(&ctx.ops, &ctx.vector_group_lanes);
    if !graph.redefined().is_empty()
        || ctx
            .zero_vreg
            .is_some_and(|z| !z.is_scalar() || graph.def_index(z).is_some() || graph.element_of(z).is_some())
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
    let first = constant_producers(&graph);
    if !valid_constant_menus(&graph, ctx.zero_vreg, &facts, &first, false) {
        return Ok(0);
    }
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
    // Both encodings read high, low and delta. The consecutive true arm is
    // the only added/removed input. Its extra ancestry must be pure even if
    // another store keeps a faulting ancestor mandatory elsewhere.
    let pure_successor = |upper: VReg, shared: [VReg; 3]| {
        let mut pending = vec![upper];
        let mut seen = HashSet::new();
        while let Some(reg) = pending.pop() {
            if shared.contains(&reg) || Some(reg) == ctx.zero_vreg || !seen.insert(reg) {
                continue;
            }
            let Some(op) = graph.def_op(reg) else { return false };
            let literal = graph.const_value(reg).is_some();
            if !(literal || supported(op, reg) || reserved_zero_vector_equality(op, ctx.zero_vreg))
                || op.earliest_issue.is_some()
                || op.trace_id.is_some()
                || op.keep_live.is_some()
                || op.packet_address_alternative
                || op.vector_const_alternatives.is_some()
                || !op.mem_deps.is_empty()
                || !op.vselect_only_deps.is_empty()
                || !op.fma_only_deps.is_empty()
                || reserved.contains(&op.id)
                || order_readers.contains(&op.id)
            {
                return false;
            }
            // ALU encodings of named constants read the first tagged producers
            // even though their registers are absent from the SSA operand list.
            for encoding in op.const_alternatives.iter().flatten() {
                for value in encoding.dependencies() {
                    if let Some(input) = first.get(&value).and_then(|producer| producer.dest) {
                        pending.push(input);
                    } else if value != 0 || ctx.zero_vreg.is_none() || first.contains_key(&0) {
                        return false;
                    }
                }
            }
            pending.extend(op.srcs.iter().filter_map(Operand::as_vreg));
        }
        true
    };
    let mut bits = HashSet::new();
    let mut forms = HashMap::<VReg, AffineWord>::new();
    let mut vectors = HashMap::new();
    let mut sums = HashMap::new();
    let sum_key = |a: VReg, b: VReg| (a.min(b), a.max(b));
    let mut sites = Vec::new();
    let mut select_pairs = Vec::new();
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
                    let consecutive = if bits.contains(base) {
                        vectors
                            .get(&form(delta).plus(1))
                            .copied()
                            .filter(|upper| pure_successor(*upper, [bit, delta, *base]))
                            .map(|successor| (delta, successor))
                    } else {
                        None
                    };
                    if supplier.is_some() || offset.is_some() || consecutive.is_some() {
                        sites.push(Site { index, bit, delta, base: *base, offset, supplier, consecutive });
                        break;
                    }
                }
            }
        }
        let paired_select = || {
            let (Engine::Flow, Opcode::Vselect, [Operand::VReg(high), Operand::VReg(inner), Operand::VReg(low)]) =
                (op.engine, op.opcode, op.srcs.as_slice())
            else {
                return None;
            };
            if !eligible(index, op, dest) || !bits.contains(high) || !bits.contains(low) {
                return None;
            }
            let i = graph.def_index(*inner)?;
            let source = &ctx.ops[i];
            let (Engine::Flow, Opcode::Vselect, [Operand::VReg(test), Operand::VReg(yes), Operand::VReg(no)]) =
                (source.engine, source.opcode, source.srcs.as_slice())
            else {
                return None;
            };
            (test == low
                && form(*yes) == form(*no).plus(1)
                && eligible(i, source, *inner)
                && pure_successor(*yes, [*high, *no, *low]))
            .then_some([*high, *no, *low])
        };
        if let Some(inputs) = paired_select() {
            select_pairs.push((index, inputs));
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
            &pure_successor,
            &mut groups,
            &mut next_op,
            &mut next_reg,
        );
    }
    let mut operation = |op: &SsaOp, engine, opcode, inputs: [VReg; 3]| {
        let output = VReg::vector(next_reg);
        let mut new =
            SsaOp::new(next_op, engine, opcode, Some(output), inputs.into_iter().map(Operand::VReg).collect());
        next_op += 1;
        next_reg += 1;
        new.source = op.source;
        new.source_info = op.source_info.clone();
        new.region = op.region;
        new.var_type = op.var_type;
        new.dep_ids = producers(&new.srcs).into_iter().collect();
        (output, new)
    };
    let mut append = |op: &SsaOp, inline: &str, alternate| {
        let dest = op.dest.expect("a matched calculation defines a vector");
        groups.push(AltGroup {
            conditional_scratch_input: None,
            inline_ops: vec![op.id],
            outputs: vec![dest],
            address_bindings: Vec::new(),
            implementations: vec![AltImpl { name: inline.into(), ops: Vec::new(), outputs: vec![dest] }, alternate],
        });
    };
    let mut total = None;
    for site in sites {
        let op = &ctx.ops[site.index];
        let mut select = |inputs| operation(op, Engine::Flow, Opcode::Vselect, inputs);
        let alternate = if let Some(supplier) = site.supplier {
            // A direct supplier can detach a still-live, possibly trapping weight.
            // Require a real data path or prove the discarded ancestry harmless.
            let reads_delta = graph.def_op(supplier).is_some_and(|src| {
                !reserved.contains(&src.id)
                    && src.opcode == Opcode::Add
                    && src.srcs.contains(&Operand::VReg(site.delta))
            });
            if !pure_successor(supplier, [site.bit, site.delta, site.base])
                && !*total.get_or_insert_with(|| {
                    ctx.alt_groups.is_empty() && layout.as_ref().is_some_and(|l| total_program(&graph, &facts, l))
                })
            {
                continue;
            }
            if !reads_delta && !pure_successor(site.delta, [site.bit, site.base, supplier]) {
                continue;
            }
            let (out, choose) = select([site.bit, supplier, site.base]);
            AltImpl { name: "supplied-vselect".into(), ops: vec![choose], outputs: vec![out] }
        } else if let Some((delta, successor)) = site.consecutive {
            let (high, inner) = select([site.base, successor, delta]);
            let (out, mut outer) = select([site.bit, high, site.base]);
            outer.dep_ids.insert(inner.id);
            AltImpl { name: "two-vselect".into(), ops: vec![inner, outer], outputs: vec![out] }
        } else {
            continue;
        };
        append(op, "multiply-add", alternate);
    }
    for (index, inputs) in select_pairs {
        // Only the outer select is substituted. Expansion keeps a shared inner select
        // live, and can drop one whose last reader switches to the FMA.
        let op = &ctx.ops[index];
        let (out, fma) = operation(op, Engine::Valu, Opcode::MultiplyAdd, inputs);
        append(op, "two-vselect", AltImpl { name: "multiply-add".into(), ops: vec![fma], outputs: vec![out] });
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
    fn cursor_mask_cannot_retire_a_trapping_bias_ancestor() {
        let mut ctx = cursor_fixture(2067, true);
        let index = ctx.ops.iter().rposition(|op| op.opcode == Opcode::Vselect).unwrap();
        let yes = ctx.ops[index].srcs[1].as_vreg().unwrap();
        let zero = VReg::vector(ctx.vreg_count);
        let fault = VReg::vector(ctx.vreg_count + 1);
        let absorbed = VReg::vector(ctx.vreg_count + 2);
        let equivalent = VReg::vector(ctx.vreg_count + 3);
        ctx.vreg_count += 4;
        let first = ctx.ops.iter().map(|op| op.id).max().unwrap() + 1;
        let vector = |id, opcode, dest, inputs: &[VReg]| {
            SsaOp::new(id, Engine::Valu, opcode, Some(dest), inputs.iter().copied().map(Operand::VReg).collect())
        };
        ctx.ops[index].srcs[1] = Operand::VReg(equivalent);
        ctx.ops.splice(
            index..index,
            [
                vector(first, Opcode::Vbroadcast, zero, &[ctx.zero_vreg.unwrap()]),
                vector(first + 1, Opcode::Div, fault, &[yes, zero]),
                vector(first + 2, Opcode::And, absorbed, &[fault, zero]),
                vector(first + 3, Opcode::Add, equivalent, &[yes, absorbed]),
            ],
        );
        ctx.vreg_def = ctx.ops.iter().filter_map(|op| op.dest.map(|v| (v, op.id))).collect();
        for op in &mut ctx.ops {
            op.dep_ids.clear();
        }
        compute_ssa_dependencies(&mut ctx.ops, &ctx.vreg_def, ctx.zero_vreg, Some(&ctx.vector_group_lanes));
        assert_eq!(offer_cursor_masks(&mut ctx, &[], None).unwrap(), 0);
        ctx.ops[index + 1].opcode = Opcode::Mul;
        assert_eq!(offer_cursor_masks(&mut ctx, &[], None).unwrap(), 1);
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
            // Exercise a dynamic vector weight whose successor wraps in one lane.
            memory[header + 8] = u32::MAX;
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

    fn digit_fixture(busy: bool, mask: i64, increment: i64, pair: bool) -> PipelineContext {
        let mut emit = SsaEmitContext::new();
        emit.reserve_zero_vreg();
        let tree = header(&mut emit, 4);
        let values = header(&mut emit, 6);
        let input = load_vector(&mut emit, tree, MemRegion::Tree, 0);
        let delta = load_vector(&mut emit, tree, MemRegion::Tree, 8);
        let one = emit.emit_const_choice(mask);
        let one = emit.emit_vbroadcast(one);
        let stride = emit.emit_const_choice(increment);
        let stride = emit.emit_vbroadcast(stride);
        let successor = emit.emit_valu(Opcode::Add, delta, stride);
        let mut mixed = input;
        for _ in 0..6 {
            mixed = emit.emit_fma(mixed, delta, input);
        }
        let high = emit.emit_valu(Opcode::Lt, mixed, delta);
        let low = emit.emit_valu(Opcode::And, if busy { input } else { mixed }, one);
        let result = if pair {
            let inner = emit.emit_vselect(low, successor, delta);
            emit.emit_vselect(high, inner, low)
        } else {
            emit.emit_fma(high, delta, low)
        };
        let mut leaves = vec![result, successor];
        if busy {
            for j in 0..6 {
                let literal = emit.emit_const_choice(13 + j);
                let salt = emit.emit_vbroadcast(literal);
                let first = emit.emit_fma(salt, input, high);
                leaves.push(emit.emit_fma(first, delta, salt));
            }
        }
        while leaves.len() > 1 {
            leaves = leaves.chunks_exact(2).map(|pair| emit.emit_valu(Opcode::Xor, pair[0], pair[1])).collect();
        }
        store_vector(&mut emit, values, MemRegion::Values, 0, leaves[0]);
        context(emit)
    }

    #[test]
    fn consecutive_digits_preserve_order_relative_to_a_shared_fault() {
        for pair in [false, true] {
            let mut emit = SsaEmitContext::new();
            let zero = emit.reserve_zero_vreg();
            let tree = header(&mut emit, 4);
            let values = header(&mut emit, 6);
            let input = load_vector(&mut emit, tree, MemRegion::Tree, 0);
            let zeros = emit.emit_vbroadcast(zero);
            let ones = emit.emit_valu(Opcode::Eq, zeros, zeros);
            let two = emit.emit_valu(Opcode::Add, ones, ones);
            let three = emit.emit_valu(Opcode::Add, two, ones);
            let low = emit.emit_valu(Opcode::And, input, ones);
            let high = emit.emit_valu(Opcode::Lt, two, input);
            let quotient = emit.emit_valu(Opcode::Div, ones, input);
            let masked = emit.emit_valu(Opcode::And, quotient, zeros);
            let upper = emit.emit_valu(Opcode::Add, masked, three);
            store_vector(&mut emit, values, MemRegion::Values, 0, quotient);
            store_vector(&mut emit, values, MemRegion::Values, 8, upper);
            let result = if pair {
                let inner = emit.emit_vselect(low, upper, two);
                emit.emit_vselect(high, inner, low)
            } else {
                emit.emit_fma(high, two, low)
            };
            store_vector(&mut emit, values, MemRegion::Values, 16, result);
            let mut ctx = context(emit);
            assert_eq!(offer(&mut ctx, &[], None).unwrap(), 0);
        }
    }

    #[test]
    fn direct_select_cannot_drop_a_faulting_weight() {
        let mut emit = SsaEmitContext::new();
        let zero = emit.reserve_zero_vreg();
        let tree = header(&mut emit, 4);
        let values = header(&mut emit, 6);
        let input = load_vector(&mut emit, tree, MemRegion::Tree, 0);
        let zeros = emit.emit_vbroadcast(zero);
        let one = emit.emit_valu(Opcode::Eq, zeros, zeros);
        let two = emit.emit_valu(Opcode::Add, one, one);
        let three = emit.emit_valu(Opcode::Add, two, one);
        let fault = emit.emit_valu(Opcode::Div, one, input);
        let absorbed = emit.emit_valu(Opcode::And, fault, zeros);
        let delta = emit.emit_valu(Opcode::Add, absorbed, two);
        let result = emit.emit_fma(one, delta, one);
        for (i, word) in [three, fault, result].into_iter().enumerate() {
            store_vector(&mut emit, values, MemRegion::Values, i as i64 * VLEN as i64, word);
        }
        let mut ctx = context(emit);
        assert_eq!(offer(&mut ctx, &[], None).unwrap(), 0);
    }

    #[test]
    fn direct_select_cannot_add_a_faulting_supplier() {
        let mut emit = SsaEmitContext::new();
        let zero = emit.reserve_zero_vreg();
        let tree = header(&mut emit, 4);
        let values = header(&mut emit, 6);
        let input = load_vector(&mut emit, tree, MemRegion::Tree, 0);
        let zeros = emit.emit_vbroadcast(zero);
        let one = emit.emit_valu(Opcode::Eq, zeros, zeros);
        let two = emit.emit_valu(Opcode::Add, one, one);
        let three = emit.emit_const_choice(3);
        let three = emit.emit_vbroadcast(three);
        let fault = emit.emit_valu(Opcode::Div, one, input);
        let absorbed = emit.emit_valu(Opcode::And, fault, zeros);
        let supplier = emit.emit_valu(Opcode::Add, absorbed, three);
        let result = emit.emit_fma(one, two, one);
        for (i, word) in [supplier, fault, result].into_iter().enumerate() {
            store_vector(&mut emit, values, MemRegion::Values, i as i64 * VLEN as i64, word);
        }
        let mut ctx = context(emit);
        assert_eq!(offer(&mut ctx, &[], None).unwrap(), 0);
    }

    #[test]
    fn named_constant_operand_preserves_its_fault_dependency() {
        let mut emit = SsaEmitContext::new();
        let zero = emit.reserve_zero_vreg();
        let tree = header(&mut emit, 4);
        let values = header(&mut emit, 6);
        let one = emit.emit_const_choice(1);
        let two = emit.emit_const_choice(2);
        let divisor = emit.emit_load(tree);
        let fault = emit.emit_alu(Opcode::Div, one, divisor);
        let masked = emit.emit_alu(Opcode::And, fault, zero);
        let named_two = emit.emit_alu(Opcode::Add, masked, two);
        let named_three = emit.emit_alu(Opcode::Add, named_two, one);
        let three = emit.emit_const_choice(3);
        let bit = emit.emit_vbroadcast(one);
        let upper = emit.emit_vbroadcast(three);
        let lower = emit.emit_vbroadcast(two);
        let inner = emit.emit_vselect(bit, upper, lower);
        let result = emit.emit_vselect(bit, inner, bit);
        let other = emit.emit_vbroadcast(fault);
        store_vector(&mut emit, values, MemRegion::Values, 0, other);
        store_vector(&mut emit, values, MemRegion::Values, 8, result);
        let mut ctx = context(emit);
        // ALU encoding for the literal reads the first producer tagged three:
        // its numeric value is certain, but reaching it requires the division.
        ctx.ops.iter_mut().find(|op| op.dest == Some(named_three)).unwrap().produces_constant = Some(3);
        let literal = ctx.ops.iter_mut().find(|op| op.dest == Some(three)).unwrap();
        literal.const_alternatives.as_mut().unwrap().push(ConstEncoding::Sub { a_value: 3, b_value: 0 });
        let graph = SsaGraph::new(&ctx.ops, &ctx.vector_group_lanes);
        let facts = ValueFacts::compute(&graph, ctx.zero_vreg, &MemoryLayout::problem(BATCH), &[]);
        assert!(valid_constant_menus(&graph, ctx.zero_vreg, &facts, &constant_producers(&graph), false));
        assert_eq!(offer(&mut ctx, &[], None).unwrap(), 0);
        ctx.ops.iter_mut().find(|op| op.dest == Some(three)).unwrap().const_alternatives =
            Some(vec![ConstEncoding::Load]);
        assert_eq!(offer(&mut ctx, &[], None).unwrap(), 1);
    }

    #[test]
    fn conflicting_literal_encodings_cannot_certify_a_predicate() {
        let mut ctx = digit_fixture(false, 1, 1, true);
        let one =
            ctx.ops.iter_mut().find(|op| op.opcode == Opcode::ConstChoice && op.produces_constant == Some(1)).unwrap();
        one.const_alternatives.as_mut().unwrap().push(ConstEncoding::Sub { a_value: 6, b_value: 4 });
        assert_eq!(offer(&mut ctx, &[], None).unwrap(), 0);
    }

    #[test]
    fn boolean_addend_needs_the_exact_successor() {
        for (mask, stride, expected) in [(1, 1, 1), (3, 1, 0), (1, 2, 0)] {
            let mut reverse = digit_fixture(false, mask, stride, true);
            assert_eq!(offer(&mut reverse, &[], None).unwrap(), expected);
            let mut ctx = digit_fixture(false, mask, stride, false);
            assert_eq!(offer(&mut ctx, &[], None).unwrap(), expected);
            if expected == 1 {
                let imp = &ctx.alt_groups[0].implementations[1];
                assert_eq!(imp.name, "two-vselect");
                assert_eq!(imp.ops.len(), 2);
                assert!(imp.ops[1].dep_ids.contains(&imp.ops[0].id));
            }
        }
    }

    #[cfg(feature = "cpsat")]
    #[test]
    #[cfg_attr(not(feature = "deep-tests"), ignore = "matched deterministic schedule experiment")]
    fn digit_implementations_close_both_resource_controls() {
        use crate::cpsat_scheduler::CpsatStatus;
        for (busy, pair) in [(false, false), (true, false), (false, true), (true, true)] {
            let measures = [Some(0), Some(1), None].map(|fixed| {
                let ctx = digit_fixture(busy, 1, 1, pair);
                let ChoiceMeasurement { cycles, selected, status, .. } = measure_choice(ctx, 1, fixed, 3.0, false);
                assert_eq!(status, CpsatStatus::Optimal);
                (cycles, selected)
            });
            let preferred = usize::from(busy != pair);
            assert!(measures[preferred].0 < measures[1 - preferred].0, "{measures:?}");
            assert_eq!(measures[2], measures[preferred]);
        }
    }

    #[test]
    fn reuses_a_broadcast_of_a_symbolic_pointer_with_an_immediate_offset() {
        let mut ctx = fixture(false, false, 1, false, 2);
        assert_eq!(offer(&mut ctx, &[], None).unwrap(), 2);
        assert!(ctx.alt_groups.iter().all(|g| g.implementations[1].ops[0].opcode == Opcode::Vselect));
    }
}
