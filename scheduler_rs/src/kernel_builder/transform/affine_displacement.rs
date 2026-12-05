//! Absorb a lane-uniform input displacement into the intercepts of an affine FMA.
//!
//! In the machine's wrapping word arithmetic, `(x + d) * k + b` equals
//! `x * k + (b + d * k)`. A select with both arms shifted by the same
//! amount has its result shifted by that amount, for any predicate.

use std::collections::HashMap;
#[cfg(feature = "cpsat")]
use std::collections::HashSet;

use crate::kernel_builder::SsaProgram;
use crate::types::{Engine, Opcode, Operand, SsaOp, VReg};

use super::graph::SsaGraph;
use super::values::{MemoryLayout, ValueFacts};
use super::{RuleReport, Stamp, Surgery};

#[derive(Clone, Copy)]
enum Bias {
    Literal(u32),
    /// Shift one operand of an add/subtract, broadcast, or FMA addend.
    Operand {
        slot: usize,
        negate: bool,
    },
    /// Shift the true and false arms, retaining the original predicate.
    Select,
}

struct Site {
    index: usize,
    input_slot: usize,
    base: VReg,
    bias: VReg,
    correction: u32,
}

struct Discovery {
    sites: Vec<Site>,
    bias: HashMap<VReg, (usize, Bias)>,
    literals: HashMap<u32, (usize, VReg)>,
}

fn reg_args<const N: usize>(op: &SsaOp, vector: bool) -> Option<[VReg; N]> {
    let args: &[Operand; N] = op.srcs.as_slice().try_into().ok()?;
    let mut out = [VReg::scalar(0); N];
    for (dst, arg) in out.iter_mut().zip(args) {
        *dst = arg.as_vreg().filter(|v| v.is_vector() == vector)?;
    }
    Some(out)
}

fn has_observation(op: &SsaOp) -> bool {
    op.live_out || op.trace_id.is_some() || op.keep_live.is_some() || op.earliest_issue.is_some()
}

fn preserve_operation(op: &SsaOp) -> bool {
    has_observation(op) || op.is_memory_op() || matches!(op.opcode, Opcode::Div | Opcode::Mod | Opcode::Cdiv)
}

impl Discovery {
    fn new(ops: &[SsaOp], lanes: &HashMap<VReg, Vec<VReg>>, zero: Option<VReg>) -> Self {
        let mut out = Self { sites: Vec::new(), bias: HashMap::new(), literals: HashMap::new() };
        let graph = SsaGraph::new(ops, lanes);
        if !graph.redefined().is_empty()
            || zero.is_some_and(|v| graph.def_index(v).is_some())
            || ops.iter().any(|op| matches!(op.opcode, Opcode::Jump | Opcode::CondJump | Opcode::Halt))
        {
            return out;
        }
        let facts = ValueFacts::compute(&graph, zero, &MemoryLayout::problem(0), &[]);
        let word = |v| facts.value(&graph, v).map(|k| k as u32);
        let mut translations = HashMap::new();
        let mut pure_words: HashMap<VReg, u32> = zero.into_iter().map(|reg| (reg, 0)).collect();
        for (index, op) in ops.iter().enumerate() {
            let Some(dest) = op.dest else { continue };
            if preserve_operation(op) || !op.mem_deps.is_empty() || op.packet_address_alternative {
                continue;
            }
            if !op.dep_ids.is_empty() {
                let producers = graph.producers(index);
                if op.dep_ids.iter().any(|id| !producers.iter().any(|&i| ops[i].id == *id)) {
                    continue;
                }
            }
            let literal = match (op.engine, op.opcode, op.srcs.as_slice()) {
                (Engine::Load, Opcode::Const, [Operand::Imm(value)])
                    if dest.is_scalar() && op.produces_constant.is_none_or(|known| known == *value) =>
                {
                    Some(*value as u32)
                }
                (Engine::Load, Opcode::ConstChoice, [Operand::Imm(_)]) if dest.is_scalar() => word(dest),
                _ => None,
            };
            // The displacement is bypassed completely. Prove its constant
            // from effect-free inputs even when general constant propagation
            // would also infer it from an absorbing zero and an unknown input.
            let pure_word = literal.or_else(|| {
                if matches!(op.engine, Engine::Alu | Engine::Valu) && op.reads().all(|v| pure_words.contains_key(&v)) {
                    word(dest)
                } else {
                    None
                }
            });
            if let Some(k) = pure_word {
                pure_words.insert(dest, k);
            }
            let shape = match (op.engine, op.opcode, dest.is_vector()) {
                (Engine::Load, Opcode::Const | Opcode::ConstChoice, false) => literal.map(|k| {
                    out.literals.entry(k).or_insert((index, dest));
                    Bias::Literal(k)
                }),
                (Engine::Alu, Opcode::Add | Opcode::Sub, false) => {
                    reg_args::<2>(op, false).and_then(|args| {
                        // Prefer a literal when present. This retains the widest possible
                        // portion of the original shared expression.
                        let slot = args
                            .iter()
                            .position(|arg| matches!(out.bias.get(arg), Some((_, Bias::Literal(_)))))
                            .or_else(|| args.iter().position(|arg| out.bias.contains_key(arg)))?;
                        Some(Bias::Operand { slot, negate: slot == 1 && op.opcode == Opcode::Sub })
                    })
                }
                (Engine::Valu, Opcode::Vbroadcast, true) => reg_args::<1>(op, false)
                    .filter(|[scalar]| out.bias.contains_key(scalar))
                    .map(|_| Bias::Operand { slot: 0, negate: false }),
                (Engine::Valu, Opcode::MultiplyAdd, true) => reg_args::<3>(op, true)
                    .filter(|[_, _, addend]| out.bias.contains_key(addend))
                    .map(|_| Bias::Operand { slot: 2, negate: false }),
                (Engine::Flow, Opcode::Vselect, true) => reg_args::<3>(op, true)
                    .filter(|[_, yes, no]| out.bias.contains_key(yes) && out.bias.contains_key(no))
                    .map(|_| Bias::Select),
                _ => None,
            };
            if let Some(shape) = shape {
                out.bias.insert(dest, (index, shape));
            }
            if op.engine != Engine::Valu || !dest.is_vector() {
                continue;
            }
            match op.opcode {
                Opcode::Add | Opcode::Sub => {
                    let Some([a, b]) = reg_args(op, true) else { continue };
                    let translation = match (pure_words.get(&a).copied(), pure_words.get(&b).copied(), op.opcode) {
                        (None, Some(k), Opcode::Add) => (a, k),
                        (Some(k), None, Opcode::Add) => (b, k),
                        (None, Some(k), Opcode::Sub) => (a, k.wrapping_neg()),
                        _ => continue,
                    };
                    translations.insert(dest, translation);
                }
                Opcode::MultiplyAdd => {
                    let Some([a, b, bias]) = reg_args(op, true) else { continue };
                    if !graph.is_live(index) || !out.bias.contains_key(&bias) {
                        continue;
                    }
                    let Some((input_slot, base, correction)) =
                        [(a, b), (b, a)].into_iter().enumerate().find_map(|(slot, (input, factor))| {
                            let &(base, shift) = translations.get(&input)?;
                            let factor = pure_words.get(&factor).copied().or_else(|| word(factor))?;
                            Some((slot, base, shift.wrapping_mul(factor)))
                        })
                    else {
                        continue;
                    };
                    out.sites.push(Site { index, input_slot, base, bias, correction });
                }
                _ => {}
            }
        }
        out
    }
}

struct Builder<'a> {
    ops: &'a [SsaOp],
    discovery: &'a Discovery,
    zero: Option<VReg>,
    next_op: usize,
    next_reg: u32,
    /// Shared scalar and broadcast recipes. Lane-varying biases stay in the group.
    shared: HashMap<(VReg, u32), VReg>,
    words: HashMap<u32, VReg>,
}

impl Builder<'_> {
    fn fresh(&mut self, mut op: SsaOp, vector: bool) -> SsaOp {
        op.id = self.next_op;
        op.dest = Some(if vector { VReg::vector(self.next_reg) } else { VReg::scalar(self.next_reg) });
        self.next_op += 1;
        self.next_reg += 1;
        op
    }

    fn shift(
        &mut self,
        value: VReg,
        delta: u32,
        before: usize,
        setup: &mut Vec<SsaOp>,
        local: &mut Vec<SsaOp>,
        local_values: &mut HashMap<(VReg, u32), VReg>,
    ) -> VReg {
        if delta == 0 {
            return value;
        }
        let key = (value, delta);
        if let Some(&v) = self.shared.get(&key).or_else(|| local_values.get(&key)) {
            return v;
        }
        let (index, shape) = self.discovery.bias[&value];
        let original = &self.ops[index];
        let mut op = SsaOp::new(0, original.engine, original.opcode, None, original.srcs.clone());
        let result = match shape {
            Bias::Literal(k) => {
                let word = k.wrapping_add(delta);
                if let Some(v) = self.zero.filter(|_| word == 0) {
                    v
                } else if let Some(&(_, v)) = self.discovery.literals.get(&word).filter(|(i, _)| *i < before) {
                    v
                } else if let Some(&v) = self.words.get(&word) {
                    v
                } else {
                    op.opcode = Opcode::Const;
                    op.srcs = vec![Operand::Imm(i64::from(word))];
                    let op = self.fresh(op, false);
                    let v = op.dest.unwrap();
                    self.words.insert(word, v);
                    setup.push(op);
                    v
                }
            }
            Bias::Operand { slot, negate } => {
                let delta = if negate { delta.wrapping_neg() } else { delta };
                let src = op.srcs[slot].as_vreg().unwrap();
                op.srcs[slot] = Operand::VReg(self.shift(src, delta, before, setup, local, local_values));
                let op = self.fresh(op, value.is_vector());
                let v = op.dest.unwrap();
                if op.opcode == Opcode::MultiplyAdd {
                    local_values.insert(key, v);
                    local.push(op);
                    return v;
                }
                setup.push(op);
                v
            }
            Bias::Select => {
                for slot in [1, 2] {
                    let src = op.srcs[slot].as_vreg().unwrap();
                    op.srcs[slot] = Operand::VReg(self.shift(src, delta, before, setup, local, local_values));
                }
                let op = self.fresh(op, true);
                let v = op.dest.unwrap();
                local_values.insert(key, v);
                local.push(op);
                return v;
            }
        };
        self.shared.insert(key, result);
        result
    }

    fn build(&mut self, site: &Site, setup: &mut Vec<SsaOp>) -> Vec<SsaOp> {
        let mut local = Vec::new();
        let bias = self.shift(site.bias, site.correction, site.index, setup, &mut local, &mut HashMap::new());
        let mut fma = self.ops[site.index].clone();
        fma.srcs[site.input_slot] = Operand::VReg(site.base);
        fma.srcs[2] = Operand::VReg(bias);
        local.push(self.fresh(fma, true));
        local
    }
}

pub(crate) fn apply(program: SsaProgram) -> Result<(SsaProgram, RuleReport), String> {
    let mut report = RuleReport { rule: "affine-displacement", ..Default::default() };
    let discovery = Discovery::new(&program.ops, &program.vector_group_lanes, program.zero_vreg);
    if discovery.sites.is_empty() {
        return Ok((program, report));
    }
    if let Err(reason) = Surgery::check(&program) {
        report.refused = Some(reason);
        return Ok((program, report));
    }
    let mut builder = Builder {
        ops: &program.ops,
        discovery: &discovery,
        zero: program.zero_vreg,
        next_op: 0,
        next_reg: program.vreg_count,
        shared: HashMap::new(),
        words: HashMap::new(),
    };
    let mut edits = Vec::new();
    for site in &discovery.sites {
        let mut setup = Vec::new();
        let mut replacement = builder.build(site, &mut setup);
        // The original result name also keeps its decomposed lane aliases.
        replacement.last_mut().unwrap().dest = program.ops[site.index].dest;
        setup.extend(replacement);
        edits.push((site.index, setup));
    }
    let extra_regs = builder.next_reg - program.vreg_count;
    let before = super::report::dce_counts(&program);
    let mut surgery = Surgery::new(program)?;
    surgery.reserve_vregs(extra_regs);
    for (index, ops) in edits {
        surgery.remove(index);
        for op in ops {
            let stamp = Stamp::of(&op);
            surgery.insert_before(index, op, &stamp);
        }
    }
    match surgery.finish_protecting(preserve_operation)? {
        super::surgery::Finished::Refused(program, reason) => {
            report.refused = Some(reason);
            Ok((program, report))
        }
        super::surgery::Finished::Done(program, edits) => {
            report.surgery = edits;
            report.sites.insert("affine successor", discovery.sites.len());
            match before.and_then(|before| Ok((before, super::report::dce_counts(&program)?))) {
                Ok((before, after)) => report.close(&before, &after),
                Err(reason) => report.cost_error = Some(reason),
            }
            Ok((program, report))
        }
    }
}

#[cfg(feature = "cpsat")]
pub(crate) fn offer(
    ctx: &mut crate::kernel_builder::pipeline::PipelineContext,
    first_vreg: u32,
) -> Result<usize, String> {
    use crate::cpsat_scheduler::alt_groups::{AltGroup, AltImpl, Expansion};
    use crate::kernel_builder::emit_ssa::compute_ssa_dependencies;

    let discovery = Discovery::new(&ctx.ops, &ctx.vector_group_lanes, ctx.zero_vreg);
    let mut builder = Builder {
        ops: &ctx.ops,
        discovery: &discovery,
        zero: ctx.zero_vreg,
        next_op: ctx
            .ops
            .iter()
            .chain(ctx.alt_groups.iter().flat_map(|g| &g.implementations).flat_map(|imp| &imp.ops))
            .map(|op| op.id)
            .max()
            .map_or(0, |id| id + 1),
        next_reg: ctx.vreg_count.max(first_vreg),
        shared: HashMap::new(),
        words: HashMap::new(),
    };
    let mut setup = Vec::new();
    let mut groups = Vec::new();
    for site in &discovery.sites {
        let op = &ctx.ops[site.index];
        let dest = op.dest.unwrap();
        if ctx.alt_groups.iter().any(|group| group.inline_ops.contains(&op.id)) {
            continue;
        }
        let replacement = builder.build(site, &mut setup);
        let new_dest = replacement.last().unwrap().dest.unwrap();
        groups.push(AltGroup {
            inline_ops: vec![op.id],
            outputs: vec![dest],
            address_bindings: Vec::new(),
            implementations: vec![
                AltImpl { name: "original".into(), ops: Vec::new(), outputs: vec![dest] },
                AltImpl { name: "folded-displacement".into(), ops: replacement, outputs: vec![new_dest] },
            ],
        });
    }
    let count = groups.len();
    if count == 0 {
        return Ok(0);
    }
    let next_reg = builder.next_reg;
    let mut defs = ctx.vreg_def.clone();
    for op in setup.iter().chain(groups.iter().flat_map(|g| &g.implementations[1].ops)) {
        defs.insert(op.dest.unwrap(), op.id);
    }
    let dependencies = |ops: &mut [SsaOp]| {
        compute_ssa_dependencies(ops, &defs, ctx.zero_vreg, Some(&ctx.vector_group_lanes));
    };
    dependencies(&mut setup);
    for group in &mut groups {
        dependencies(&mut group.implementations[1].ops);
    }
    let old_ops = ctx.ops.len();
    let old_groups = ctx.alt_groups.len();
    let roots = |op: &SsaOp| op.engine == Engine::Store || op.trace_id.is_some();
    let previously_optional: HashSet<usize> = if old_groups == 0 {
        HashSet::new()
    } else {
        let baseline = Expansion::build(&ctx.ops, &ctx.alt_groups, &roots, Some(&ctx.vector_group_lanes))?;
        baseline.optional[..old_ops]
            .iter()
            .zip(&ctx.ops)
            .filter_map(|(presence, op)| presence.as_ref().map(|_| op.id))
            .collect()
    };
    ctx.ops.extend(setup);
    ctx.alt_groups.extend(groups);
    let expansion = Expansion::build(&ctx.ops, &ctx.alt_groups, &roots, Some(&ctx.vector_group_lanes));
    // The generic model makes pure ancestry optional. Preserve an original
    // operation that could fault or has an external observation, and preserve
    // shift and constant encodings where the scheduler requires an unconditional producer.
    let safe = expansion.is_ok_and(|exp| {
        let originals = &ctx.ops[..old_ops];
        let optional_ids: HashSet<_> = exp.optional[..old_ops]
            .iter()
            .zip(originals)
            .filter_map(|(presence, op)| (presence.is_some() && !previously_optional.contains(&op.id)).then_some(op.id))
            .collect();
        let first_literal_producers =
            originals.iter().filter_map(|op| Some((op.produces_constant?, op.id))).rev().collect::<HashMap<_, _>>();
        let graph = SsaGraph::new(originals, &ctx.vector_group_lanes);
        originals.iter().enumerate().all(|(index, op)| {
            let optional = optional_ids.contains(&op.id);
            if optional
                && (preserve_operation(op)
                    || ctx.greedy_decisions.shifted_ops.contains(&op.id)
                    || (ctx.config.compiler.enable_valu_shift
                        && op.engine == Engine::Valu
                        && op.opcode.can_shift_to_alu())
                    || op.vector_const_alternatives.is_some()
                    || op.symmetry_hint.is_some()
                    || op.packet_address_alternative)
            {
                return false;
            }
            if op
                .const_alternatives
                .iter()
                .flatten()
                .flat_map(|encoding| encoding.dependencies())
                .any(|word| first_literal_producers.get(&word).is_some_and(|id| optional_ids.contains(id)))
            {
                return false;
            }
            if op.mem_deps.iter().any(|(dep, _)| optional || optional_ids.contains(dep)) {
                return false;
            }
            // Ordinary register edges follow replacement outputs automatically.
            // Keep independently declared issue-order edges fixed.
            let mut order_deps = op.dep_ids.iter().filter(|dep| optional || optional_ids.contains(dep));
            let Some(first) = order_deps.next() else { return true };
            let producers = graph.producers(index);
            std::iter::once(first).chain(order_deps).all(|dep| producers.iter().any(|&i| originals[i].id == *dep))
        })
    });
    if !safe {
        ctx.ops.truncate(old_ops);
        ctx.alt_groups.truncate(old_groups);
        return Ok(0);
    }
    // Template defs are private to the expansion. Expose only shared setup to
    // the surrounding pipeline until the solver picks an implementation.
    for op in &ctx.ops[old_ops..] {
        ctx.vreg_def.insert(op.dest.unwrap(), op.id);
    }
    ctx.vreg_count = next_reg;
    Ok(count)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::kernel_builder::transform::interp;
    use crate::kernel_builder::SsaEmitContext;
    use crate::types::{MemLocation, MemRegion, VLEN};

    const GROUPS: usize = 6;
    const STRIDE: usize = 2 * VLEN;
    const OUTPUT: usize = VLEN + GROUPS * STRIDE;
    const WORDS: usize = OUTPUT + GROUPS * VLEN + 2;

    fn literal(emit: &mut SsaEmitContext, word: i64) -> VReg {
        let reg = emit.emit_const_choice(word);
        let op = &mut emit.ops[emit.vreg_def[&reg]];
        op.opcode = Opcode::Const;
        op.const_alternatives = None;
        reg
    }

    fn input(emit: &mut SsaEmitContext, region: MemRegion, offset: usize, vector: bool) -> VReg {
        let address = literal(emit, offset as i64);
        let location = if vector {
            MemLocation::block(region, offset as i64, VLEN as u32)
        } else {
            MemLocation::word(region, offset as i64)
        };
        emit.set_next_mem_loc(location);
        if vector {
            emit.emit_vload(address)
        } else {
            emit.emit_load(address)
        }
    }

    fn fixture(dynamic_factor: bool, independent_readers: bool, coordinate_tail: usize) -> SsaProgram {
        let mut emit = SsaEmitContext::new();
        emit.reserve_zero_vreg();
        let origin = input(&mut emit, MemRegion::Tree, 2, false);
        let base = input(&mut emit, MemRegion::Tree, 3, false);
        let mut intercept = |k, reverse| {
            let literal = literal(&mut emit, k);
            let add = emit.emit_alu(Opcode::Add, origin, literal);
            let sub =
                if reverse { emit.emit_alu(Opcode::Sub, base, add) } else { emit.emit_alu(Opcode::Sub, add, base) };
            emit.emit_vbroadcast(sub)
        };
        let yes = intercept(i64::from(u32::MAX) - 2, false);
        let no = intercept(-19, true);
        let displacement = literal(&mut emit, 27);
        let displacement = emit.emit_vbroadcast(displacement);
        let scale = literal(&mut emit, -11);
        let scale = emit.emit_vbroadcast(scale);
        for group in 0..GROUPS {
            let offset = VLEN + STRIDE * group;
            let mut value = input(&mut emit, MemRegion::Tree, offset, true);
            for _ in 0..coordinate_tail {
                value = emit.emit_fma(value, scale, scale);
            }
            let pred = input(&mut emit, MemRegion::Tree, offset + VLEN, true);
            let bias = emit.emit_vselect(pred, yes, no);
            let translated = if group % 2 == 0 {
                emit.emit_valu(Opcode::Sub, value, displacement)
            } else {
                emit.emit_valu(Opcode::Add, displacement, value)
            };
            let inner = emit.emit_fma(pred, scale, bias);
            let factor = if dynamic_factor { pred } else { scale };
            let result = if group % 2 == 0 {
                emit.emit_fma(factor, translated, inner)
            } else {
                emit.emit_fma(translated, factor, inner)
            };
            let address = literal(&mut emit, (OUTPUT + group * VLEN) as i64);
            emit.set_next_mem_loc(MemLocation::block(MemRegion::Values, (group * VLEN) as i64, VLEN as u32));
            emit.emit_vstore(address, result);
            if independent_readers && group == 0 {
                let lane = emit.decompose_vector(result)[0];
                let x = emit.decompose_vector(translated)[0];
                let retained = emit.emit_alu(Opcode::Add, lane, x);
                let address = literal(&mut emit, (WORDS - 2) as i64);
                emit.set_next_mem_loc(MemLocation::word(MemRegion::Values, (GROUPS * VLEN) as i64));
                emit.emit_store(address, retained);
                let lane = emit.decompose_vector(bias)[0];
                let address = literal(&mut emit, (WORDS - 1) as i64);
                emit.set_next_mem_loc(MemLocation::word(MemRegion::Values, (GROUPS * VLEN + 1) as i64));
                emit.emit_store(address, lane);
            }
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

    fn memories() -> impl Iterator<Item = Vec<u32>> {
        [0, 0x80aa_8fff, u32::MAX].into_iter().map(|seed| {
            let mut memory: Vec<u32> =
                (0..WORDS).map(|i| seed.wrapping_add((i as u32).wrapping_mul(0x9021_9a13))).collect();
            for group in 0..GROUPS {
                let start = (group + 1) * STRIDE;
                memory[start] = 0;
                memory[start + 1] = 2;
                memory[start + 2] = u32::MAX;
            }
            memory
        })
    }

    #[test]
    fn signed_displacements_fold_through_nested_biases_and_preserve_other_readers() {
        use crate::kernel_builder::transform::tests::clone_program;

        let original = fixture(false, true, 0);
        let (rewritten, report) = apply(clone_program(&original)).unwrap();
        assert_eq!(report.n_sites(), GROUPS);
        assert_eq!(rewritten.ops.iter().filter(|op| op.engine == Engine::Valu && op.opcode == Opcode::Sub).count(), 1);
        assert_eq!(rewritten.ops.iter().filter(|op| op.engine == Engine::Valu && op.opcode == Opcode::Add).count(), 0);
        for mut input in memories() {
            let mut expected = input.clone();
            interp::run(&original, &mut expected).unwrap();
            interp::run(&rewritten, &mut input).unwrap();
            assert_eq!(input, expected);
        }
    }

    #[test]
    fn does_not_fold_a_runtime_scale() {
        let original = fixture(true, false, 0);
        let n_ops = original.ops.len();
        let (unchanged, report) = apply(original).unwrap();
        assert_eq!(report.n_sites(), 0);
        assert_eq!(unchanged.ops.len(), n_ops);
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn only_unordered_displacements_share_conditional_setup() {
        use crate::cpsat_scheduler::alt_groups::{Expansion, Optional};
        use crate::kernel_builder::pipeline::{PipelineConfig, PipelineContext};

        let mut cfg = PipelineConfig::default();
        cfg.compiler.enable_valu_shift = false;
        let mut ctx = PipelineContext::new(fixture(false, true, 0), cfg);
        ctx.run_unplaced_pipeline(true).unwrap();
        let ordered = ctx.ops.iter().position(|op| op.engine == Engine::Valu && op.opcode == Opcode::Sub).unwrap();
        let order_source = ctx.ops.iter().find(|op| op.opcode == Opcode::Load).unwrap().id;
        ctx.ops[ordered].dep_ids.insert(order_source);
        let n = ctx.ops.len();
        assert_eq!(offer(&mut ctx, 0).unwrap(), GROUPS - 1);
        let roots = |op: &SsaOp| op.engine == Engine::Store;
        let expansion = Expansion::build(&ctx.ops, &ctx.alt_groups, &roots, Some(&ctx.vector_group_lanes)).unwrap();
        assert_eq!(ctx.ops[n..].iter().filter(|op| op.opcode == Opcode::Const).count(), 4);
        assert!(expansion.optional[n..ctx.ops.len()]
            .iter()
            .all(|presence| matches!(presence, Some(Optional::Producer { .. }))));
        assert!(expansion.optional[ordered].is_none());
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn original_forced_and_open_schedule_and_physically_replay() {
        use crate::cpsat_scheduler::{ConstChoiceMode, CpsatObjective, CpsatTuning};
        use crate::kernel_builder::config::TransformKind;
        use crate::kernel_builder::pipeline::{CpSatPipelineConfig, PipelineConfig, PipelineContext};
        use crate::kernel_builder::transform::tests_lowered_fixture::replay_lowered_fixture;

        for (dynamic_factor, coordinate_tail) in [(false, 0), (false, 8), (true, 0)] {
            for (mode, forced, open) in [("original", false, false), ("forced", true, false), ("open", false, true)] {
                let mut cfg = PipelineConfig::default();
                cfg.compiler.enable_valu_shift = false;
                if forced {
                    cfg.compiler.transforms.push(TransformKind::AffineDisplacement);
                }
                cfg.cpsat = Some(CpSatPipelineConfig {
                    const_choice_mode: ConstChoiceMode::ForceLoad,
                    deterministic_time_limit: Some(0.5),
                    force_zero_gap: true,
                    verbose: false,
                    tuning: CpsatTuning {
                        affine_displacement_choice: open,
                        workers: 1,
                        random_seed: Some(0),
                        objective: CpsatObjective::Makespan,
                        ..Default::default()
                    },
                    ..Default::default()
                });
                let mut ctx = PipelineContext::new(fixture(dynamic_factor, true, coordinate_tail), cfg);
                ctx.run_cpsat_pipeline(true).unwrap();
                if forced || open {
                    let rule = if forced { "affine-displacement" } else { "affine-displacement-choice" };
                    let sites = if dynamic_factor { 0 } else { GROUPS };
                    assert!(ctx.transform_sites.iter().any(|(name, count)| name == rule && *count == sites));
                }
                let lowered = ctx.lowered_ops.as_ref().unwrap();
                for mut input in memories() {
                    let mut expected = input.clone();
                    interp::run(&fixture(dynamic_factor, true, coordinate_tail), &mut expected).unwrap();
                    replay_lowered_fixture(lowered, &mut input);
                    assert_eq!(
                        input, expected,
                        "{mode} with dynamic_factor={dynamic_factor}, coordinate_tail={coordinate_tail}"
                    );
                }
                let metrics = ctx.cpsat_extra.as_ref().unwrap();
                let (stats, status) = metrics.solve.as_ref().unwrap();
                eprintln!(
                    "affine displacement {mode} dynamic_factor={dynamic_factor} coordinate_tail={coordinate_tail} cycles={} bound={:?} status={status:?} deterministic_time={:.9}",
                    ctx.final_metrics.cycles, metrics.lb_cycles, stats.deterministic_time
                );
            }
        }
    }
}
