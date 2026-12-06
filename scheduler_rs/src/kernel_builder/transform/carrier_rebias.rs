//! Absorb a uniform gather translation in the select palette of an affine carrier.

use std::collections::{HashMap, HashSet};

use crate::cpsat_scheduler::alt_groups::{AltGroup, AltImpl, Expansion};
use crate::cpsat_scheduler::{CseGroup, ValuShiftMode};
use crate::kernel_builder::pipeline::PipelineContext;
use crate::kernel_builder::round_budget::ScratchAliases;
use crate::types::{ConstEncoding, Engine, Opcode, Operand, SsaOp, VReg, VLEN};

use super::address_bounds::valid_operand_kinds;
use super::graph::SsaGraph;
use super::pure_cse::supported;

struct Correction {
    fma: usize,
    select: usize,
    operand: usize,
    bias: u32,
}

struct Site {
    translation: usize,
    chain: Vec<usize>,
    root: usize,
    bias: u32,
    corrections: Vec<Correction>,
}

impl Site {
    fn inline(&self) -> impl Iterator<Item = usize> + '_ {
        [self.translation, self.root]
            .into_iter()
            .chain(self.chain.iter().copied())
            .chain(self.corrections.iter().flat_map(|correction| [correction.fma, correction.select]))
    }
}

/// Match the model's first tagged producer, then prove every physical way of
/// producing each literal. A tag on arbitrary arithmetic or a load cannot
/// establish a literal or hide an effect path behind a named ALU operand.
fn safe_literals(
    graph: &SsaGraph<'_>,
    zero_reserved: bool,
    independently_ordered: &HashSet<usize>,
) -> (HashMap<VReg, u32>, HashSet<usize>) {
    let mut first_by_tag = HashMap::new();
    for (index, op) in graph.ops.iter().enumerate() {
        if let Some(value) = op.produces_constant {
            first_by_tag.entry(value).or_insert(index);
        }
    }
    let named = graph
        .ops
        .iter()
        .flat_map(|op| op.const_alternatives.iter().flatten())
        .flat_map(ConstEncoding::dependencies)
        .filter_map(|value| first_by_tag.get(&value).map(|&index| graph.ops[index].id))
        .collect();
    let mut known = HashMap::new();
    for op in graph.ops {
        let Some(dest) = op.dest.filter(|dest| dest.is_scalar()) else { continue };
        let Some(value) = graph.const_value(dest) else { continue };
        if op.engine != Engine::Load
            || op.mem_loc.is_some()
            || op.trace_id.is_some()
            || op.keep_live.is_some()
            || op.delta_vreg.is_some()
            || op.sub_temp_vreg.is_some()
            || op.select_choice_parent.is_some()
            || op.live_out
            || op.earliest_issue.is_some()
            || !op.mem_deps.is_empty()
            || independently_ordered.contains(&op.id)
        {
            continue;
        }
        let value = value as u32;
        let supplier = |tag| {
            if let Some(&index) = first_by_tag.get(&tag) {
                graph.ops[index].dest.and_then(|reg| known.get(&reg).copied())
            } else {
                (tag == 0 && zero_reserved).then_some(0)
            }
        };
        let valid = match (op.opcode, op.const_alternatives.as_deref()) {
            (Opcode::Const, None) => true,
            (
                Opcode::ConstChoice,
                Some([ConstEncoding::Load, ConstEncoding::AddImm { value: immediate }, alu @ ..]),
            ) => {
                zero_reserved
                    && *immediate as u32 == value
                    && alu.iter().all(|encoding| {
                        let operands = encoding.dependencies();
                        let [a, b] = operands.as_slice() else { return false };
                        let (Some(a), Some(b)) = (supplier(*a), supplier(*b)) else { return false };
                        let actual = match encoding {
                            ConstEncoding::Add { .. } => Some(u32::wrapping_add(a, b)),
                            ConstEncoding::Sub { .. } => Some(u32::wrapping_sub(a, b)),
                            ConstEncoding::Mul { .. } => Some(u32::wrapping_mul(a, b)),
                            ConstEncoding::Shift { .. } => u32::checked_shl(a, b),
                            _ => None,
                        };
                        actual == Some(value)
                    })
            }
            _ => false,
        };
        if valid {
            known.insert(dest, value);
        }
    }
    (known, named)
}

struct MatchGraph<'a> {
    graph: SsaGraph<'a>,
    aliases: ScratchAliases,
    readers: HashMap<VReg, Vec<usize>>,
    unavailable: HashSet<usize>,
    hidden: HashSet<VReg>,
    literals: HashMap<VReg, u32>,
    named_suppliers: HashSet<usize>,
}

impl<'a> MatchGraph<'a> {
    fn new(ctx: &'a PipelineContext) -> Self {
        let graph = SsaGraph::new(&ctx.ops, &ctx.vector_group_lanes);
        let aliases = ScratchAliases::new(&ctx.vector_group_lanes, |v| graph.def_index(*v).is_some());
        let mut readers: HashMap<VReg, Vec<usize>> = HashMap::new();
        let mut unavailable = HashSet::new();
        let mut hidden = HashSet::new();
        for (index, op) in ctx.ops.iter().enumerate() {
            for value in aliases.reads(op) {
                let users = readers.entry(value).or_default();
                if users.last() != Some(&index) {
                    users.push(index);
                }
            }
            hidden.extend(op.delta_vreg.iter().chain(op.keep_live.iter().flatten()).flat_map(|v| aliases.resolve(v)));
            let data: HashSet<_> = op
                .srcs
                .iter()
                .filter_map(Operand::as_vreg)
                .flat_map(|v| aliases.resolve_owned(v))
                .filter_map(|v| graph.def_op(v).map(|source| source.id))
                .collect();
            for target in op.dep_ids.iter().filter(|id| !data.contains(id)) {
                unavailable.extend([op.id, *target]);
            }
            unavailable.extend(op.mem_deps.iter().map(|(id, _)| *id));
            unavailable.extend(op.vselect_only_deps.iter().chain(&op.fma_only_deps));
        }
        let zero_reserved = ctx.zero_vreg.is_some_and(|zero| {
            zero.is_scalar()
                && graph.def_index(zero).is_none()
                && !ctx.vector_group_lanes.iter().any(|(group, lanes)| *group == zero || lanes.contains(&zero))
        });
        let (literals, named_suppliers) = safe_literals(&graph, zero_reserved, &unavailable);
        Self { graph, aliases, readers, unavailable, hidden, literals, named_suppliers }
    }

    fn users(&self, value: VReg) -> &[usize] {
        self.readers.get(&value).map(Vec::as_slice).unwrap_or_default()
    }

    fn plain(&self, i: usize) -> Option<VReg> {
        let op = &self.graph.ops[i];
        let dest = op.dest?;
        (dest.is_vector()
            && supported(op, dest)
            && !op.live_out
            && op.earliest_issue.is_none()
            && (op.produces_constant.is_none() || op.opcode == Opcode::Vbroadcast)
            && op.vector_const_alternatives.is_none()
            && !op.packet_address_alternative
            && op.mem_deps.is_empty()
            && op.vselect_only_deps.is_empty()
            && op.fma_only_deps.is_empty()
            && !self.unavailable.contains(&op.id)
            && !self.hidden.contains(&dest))
        .then_some(dest)
    }

    fn select(&self, i: usize) -> Option<[VReg; 3]> {
        self.plain(i)?;
        let op = &self.graph.ops[i];
        let [Operand::VReg(condition), Operand::VReg(yes), Operand::VReg(no)] = op.srcs.as_slice() else {
            return None;
        };
        if op.opcode != Opcode::Vselect {
            return None;
        }
        for arm in [*yes, *no] {
            let producer = self.graph.def_index(arm)?;
            self.plain(producer)?;
            if !self.graph.broadcast_source(arm)?.is_scalar() {
                return None;
            }
        }
        Some([*condition, *yes, *no])
    }

    fn literal_vector(&self, value: VReg) -> Option<u32> {
        let scalar = self.graph.broadcast_source(value)?;
        self.plain(self.graph.def_index(value)?)?;
        self.literals.get(&scalar).copied()
    }

    fn correction(&self, i: usize, carrier: VReg, bias: u32) -> Option<Correction> {
        self.plain(i)?;
        let op = &self.graph.ops[i];
        let [Operand::VReg(a), Operand::VReg(b), Operand::VReg(addend)] = op.srcs.as_slice() else { return None };
        if op.opcode != Opcode::MultiplyAdd {
            return None;
        }
        let (operand, scale) = match (*a == carrier, *b == carrier) {
            (true, false) => (0, *b),
            (false, true) => (1, *a),
            _ => return None,
        };
        let select = self.graph.def_index(*addend)?;
        self.select(select)?;
        if self.users(*addend) != [i] {
            return None;
        }
        Some(Correction {
            fma: i,
            select,
            operand,
            bias: self.literal_vector(scale)?.wrapping_mul(bias).wrapping_neg(),
        })
    }

    fn site(&self, translation: usize) -> Option<Site> {
        let translated = self.plain(translation)?;
        let op = &self.graph.ops[translation];
        let [Operand::VReg(a), Operand::VReg(b)] = op.srcs.as_slice() else { return None };
        let (carrier, bias) = match op.opcode {
            Opcode::Add => {
                if let Some(bias) = self.literal_vector(*b) {
                    (*a, bias)
                } else {
                    (*b, self.literal_vector(*a)?)
                }
            }
            Opcode::Sub => (*a, self.literal_vector(*b)?.wrapping_neg()),
            _ => return None,
        };
        if bias == 0 || self.users(translated).is_empty() {
            return None;
        }
        for &user in self.users(translated) {
            let op = &self.graph.ops[user];
            if !matches!((op.engine, op.opcode), (Engine::Load, Opcode::Load | Opcode::Vload))
                || !matches!(op.srcs.as_slice(), [Operand::VReg(address)] if address.is_scalar() && self.aliases.resolve(address) == [translated])
            {
                return None;
            }
        }
        let mut corrections = Vec::new();
        for &user in self.users(carrier) {
            if user != translation {
                corrections.push(self.correction(user, carrier, bias)?);
            }
        }
        if corrections.is_empty() {
            return None;
        }
        let mut chain = Vec::new();
        let mut value = carrier;
        let mut reader = translation;
        let root = loop {
            let i = self.graph.def_index(value)?;
            self.plain(i)?;
            if i >= reader || (value != carrier && self.users(value) != [reader]) {
                return None;
            }
            let op = &self.graph.ops[i];
            if op.opcode == Opcode::Vselect {
                self.select(i)?;
                break i;
            }
            if op.opcode != Opcode::MultiplyAdd {
                return None;
            }
            chain.push(i);
            value = op.srcs[2].as_vreg()?;
            reader = i;
        };
        if chain.is_empty() {
            return None;
        }
        chain.reverse();
        Some(Site { translation, chain, root, bias, corrections })
    }
}

struct Templates<'a> {
    matched: &'a MatchGraph<'a>,
    next_op: usize,
    next_reg: u32,
    defs: HashMap<VReg, usize>,
    palettes: HashMap<(VReg, u32), VReg>,
    ops: Vec<SsaOp>,
}

impl Templates<'_> {
    fn push(&mut self, like: &SsaOp, engine: Engine, opcode: Opcode, vector: bool, srcs: Vec<Operand>) -> VReg {
        let output = if vector { VReg::vector(self.next_reg) } else { VReg::scalar(self.next_reg) };
        let mut op = SsaOp::new(self.next_op, engine, opcode, Some(output), srcs);
        op.source = like.source;
        op.source_info = like.source_info.clone();
        op.var_type = like.var_type;
        op.region = like.region;
        op.dep_ids.extend(
            op.srcs
                .iter()
                .filter_map(Operand::as_vreg)
                .flat_map(|v| self.matched.aliases.resolve_owned(v))
                .filter_map(|v| self.defs.get(&v).copied()),
        );
        self.defs.insert(output, self.next_op);
        self.next_op += 1;
        self.next_reg += 1;
        self.ops.push(op);
        output
    }

    fn shifted_palette(&mut self, source: VReg, bias: u32) -> VReg {
        if bias == 0 {
            return source;
        }
        let graph = &self.matched.graph;
        let scalar = graph.broadcast_source(source).expect("matched scalar broadcast");
        if let Some(&found) = self.palettes.get(&(scalar, bias)) {
            return found;
        }
        let palette = graph.def_op(source).expect("matched broadcast");
        let shifted = self.push(
            palette,
            Engine::Flow,
            Opcode::AddImm,
            false,
            vec![Operand::VReg(scalar), Operand::Imm(i64::from(bias as i32))],
        );
        let output = self.push(palette, Engine::Valu, Opcode::Vbroadcast, true, vec![Operand::VReg(shifted)]);
        self.palettes.insert((scalar, bias), output);
        output
    }

    fn select(&mut self, index: usize, bias: u32) -> VReg {
        let [condition, yes, no] = self.matched.select(index).expect("matched select");
        let yes = self.shifted_palette(yes, bias);
        let no = self.shifted_palette(no, bias);
        self.push(
            &self.matched.graph.ops[index],
            Engine::Flow,
            Opcode::Vselect,
            true,
            [condition, yes, no].into_iter().map(Operand::VReg).collect(),
        )
    }

    fn fma(&mut self, index: usize, addend: VReg, carrier: Option<(usize, VReg)>) -> VReg {
        let op = &self.matched.graph.ops[index];
        let mut inputs = op.srcs.clone();
        inputs[2] = Operand::VReg(addend);
        if let Some((position, value)) = carrier {
            inputs[position] = Operand::VReg(value);
        }
        self.push(op, Engine::Valu, Opcode::MultiplyAdd, true, inputs)
    }
}

pub(crate) fn offer(
    ctx: &mut PipelineContext,
    cse_groups: &[CseGroup],
    shift_hints: Option<&HashSet<usize>>,
) -> Result<usize, String> {
    if !ctx.alt_groups.is_empty()
        || ctx.ops.iter().any(|op| {
            op.live_out
                || matches!(op.opcode, Opcode::Jump | Opcode::CondJump | Opcode::Halt)
                || !valid_operand_kinds(op)
        })
    {
        return Ok(0);
    }
    let matched = MatchGraph::new(ctx);
    let mut decomposed = HashSet::new();
    let ambiguous_lanes = ctx.vector_group_lanes.iter().any(|(&owner, lanes)| {
        !owner.is_vector()
            || lanes.len() != VLEN
            || lanes.iter().any(|lane| !lane.is_scalar())
            || (matched.graph.def_index(owner).is_some()
                && lanes.iter().any(|&lane| matched.graph.def_index(lane).is_some() || !decomposed.insert(lane)))
    });
    if ambiguous_lanes || !matched.graph.redefined().is_empty() {
        return Ok(0);
    }
    let mut sites = Vec::new();
    let mut inline = HashSet::new();
    for index in 0..ctx.ops.len() {
        let Some(site) = matched.site(index) else { continue };
        let members: HashSet<_> = site.inline().collect();
        if members.len() != site.inline().count() || !members.is_disjoint(&inline) {
            continue;
        }
        inline.extend(members);
        sites.push(site);
    }
    if sites.is_empty() {
        return Ok(0);
    }
    let original_outputs: Vec<VReg> = sites
        .iter()
        .flat_map(|site| std::iter::once(site.translation).chain(site.corrections.iter().map(|c| c.fma)))
        .map(|i| ctx.ops[i].dest.expect("matched output"))
        .collect();
    // Any additional cross-site use would be a reference to an inline value
    // from the alternate. Keep this offer independent of other matched outputs.
    let own_outputs: HashSet<_> = original_outputs.iter().copied().collect();
    if inline.iter().any(|&i| matched.aliases.reads(&ctx.ops[i]).any(|v| own_outputs.contains(&v))) {
        return Ok(0);
    }
    let next_op = ctx.ops.iter().map(|op| op.id).max().unwrap_or(0).checked_add(1).ok_or("op id overflow")?;
    let first_vreg = cse_groups.iter().map(|group| group.sub_temp_vreg.id + 1).max().unwrap_or(0);
    let next_reg = ctx.vreg_count.max(first_vreg);
    let maximum_new = inline.len().checked_mul(5).ok_or("template count overflow")?;
    next_op.checked_add(maximum_new).ok_or("op id overflow")?;
    next_reg.checked_add(u32::try_from(maximum_new).map_err(|_| "VReg count overflow")?).ok_or("VReg id overflow")?;
    let mut templates = Templates {
        matched: &matched,
        next_op,
        next_reg,
        defs: ctx.vreg_def.clone(),
        palettes: HashMap::new(),
        ops: Vec::new(),
    };
    let mut outputs = Vec::new();
    for site in &sites {
        let mut carrier = templates.select(site.root, site.bias);
        for &member in &site.chain {
            carrier = templates.fma(member, carrier, None);
        }
        outputs.push(carrier);
        for correction in &site.corrections {
            let bias = templates.select(correction.select, correction.bias);
            outputs.push(templates.fma(correction.fma, bias, Some((correction.operand, carrier))));
        }
    }
    let next_reg = templates.next_reg;
    let mut inline_ops: Vec<_> = inline.into_iter().map(|i| ctx.ops[i].id).collect();
    inline_ops.sort_unstable();
    let group = AltGroup {
        inline_ops,
        outputs: original_outputs.clone(),
        implementations: vec![
            AltImpl { name: "original".into(), ops: Vec::new(), outputs: original_outputs },
            AltImpl { name: "rebias".into(), ops: templates.ops, outputs },
        ],
        address_bindings: Vec::new(),
    };
    let roots = |op: &SsaOp| op.engine == Engine::Store || op.trace_id.is_some();
    let Ok(expansion) = Expansion::build(&ctx.ops, std::slice::from_ref(&group), &roots, Some(&ctx.vector_group_lanes))
    else {
        return Ok(0);
    };
    if expansion.check_shared_subtractions(cse_groups, Some(&ctx.vector_group_lanes)).is_err() {
        return Ok(0);
    }
    let forced_shift = |op: &SsaOp| {
        ctx.config.compiler.enable_valu_shift
            && op.engine == Engine::Valu
            && op.opcode.can_shift_to_alu()
            && ctx.config.cpsat.as_ref().is_some_and(|config| match config.valu_shift_mode {
                ValuShiftMode::ForceAlu => true,
                ValuShiftMode::Optimize => config.forced_shifts.as_ref().is_some_and(|ids| ids.contains(&op.id)),
                ValuShiftMode::ForceValu => false,
            })
    };
    for (op, optional) in ctx.ops.iter().zip(&expansion.optional) {
        if optional.is_some()
            && (shift_hints.is_some_and(|hints| hints.contains(&op.id))
                || forced_shift(op)
                || matched.unavailable.contains(&op.id)
                || matched.named_suppliers.contains(&op.id)
                || op.live_out
                || op.earliest_issue.is_some()
                || !op.mem_deps.is_empty()
                || !(op.opcode == Opcode::Const || op.dest.is_some_and(|dest| supported(op, dest))))
        {
            return Ok(0);
        }
    }
    ctx.vreg_count = next_reg;
    ctx.alt_groups.push(group);
    Ok(sites.len())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::cpsat_scheduler::alt_groups::{apply_resolution, AltResolution};
    use crate::kernel_builder::emit_ssa::compute_ssa_dependencies;
    use crate::kernel_builder::pipeline::{CpSatPipelineConfig, PipelineConfig};
    use crate::kernel_builder::transform::tests_lowered_fixture::replay_lowered_fixture;
    use crate::kernel_builder::{SsaEmitContext, SsaProgram};
    use crate::types::{MemLocation, MemRegion, VLEN};

    fn header(emit: &mut SsaEmitContext, offset: i64) -> VReg {
        let address = emit.emit_const_choice(offset);
        emit.set_next_mem_loc(MemLocation::word(MemRegion::Header, offset));
        emit.emit_load(address)
    }

    fn splat(emit: &mut SsaEmitContext, value: i64) -> VReg {
        let scalar = emit.emit_const_choice(value);
        emit.emit_vbroadcast(scalar)
    }

    fn store(emit: &mut SsaEmitContext, values: VReg, offset: i64, payload: VReg) {
        let address = emit.emit_add_imm(values, offset);
        emit.set_next_mem_loc(MemLocation::block(MemRegion::Values, offset, VLEN as u32));
        emit.emit_vstore(address, payload);
    }

    fn fixture(
        sites: usize,
        displacement: i64,
        scale: i64,
        observes_untranslated: bool,
        condition_steps: usize,
    ) -> PipelineContext {
        let mut emit = SsaEmitContext::new();
        emit.reserve_zero_vreg();
        let tree = header(&mut emit, 4);
        let values = header(&mut emit, 6);
        emit.set_next_mem_loc(MemLocation::block(MemRegion::Tree, 0, VLEN as u32));
        let mut condition = emit.emit_vload(tree);
        let one = splat(&mut emit, 1);
        for _ in 0..condition_steps {
            condition = emit.emit_valu(Opcode::Xor, condition, one);
        }
        let two = splat(&mut emit, 2);
        let first = emit.emit_valu(Opcode::And, condition, one);
        let second = emit.emit_valu(Opcode::And, condition, two);
        let low = emit.emit_add_imm(tree, 32);
        let high = emit.emit_add_imm(tree, 48);
        let low = emit.emit_vbroadcast(low);
        let high = emit.emit_vbroadcast(high);
        let runtime = emit.emit_vbroadcast(values);
        let wrapped = splat(&mut emit, -5);
        let multiplier = splat(&mut emit, scale);
        let delta = splat(&mut emit, displacement.abs());
        let translate = if displacement < 0 { Opcode::Sub } else { Opcode::Add };
        for group in 0..sites {
            let offset = (2 * group * VLEN) as i64;
            let palette = emit.emit_vselect(condition, low, high);
            let head = emit.emit_fma(first, two, palette);
            let carrier = emit.emit_fma(second, two, head);
            let translation = emit.emit_valu(translate, carrier, delta);
            let addresses = emit.decompose_vector(translation);
            let (loaded, words) = emit.fresh_vector_group();
            for (address, dest) in addresses.into_iter().zip(words) {
                emit.set_next_mem_loc(MemLocation::word_in(MemRegion::Tree, 24, 63));
                emit.emit_load_into(address, dest);
            }
            let addend = emit.emit_vselect(first, runtime, wrapped);
            let corrected = if group % 2 == 0 {
                emit.emit_fma(carrier, multiplier, addend)
            } else {
                emit.emit_fma(multiplier, carrier, addend)
            };
            store(&mut emit, values, offset, loaded);
            store(&mut emit, values, offset + VLEN as i64, corrected);
            if observes_untranslated {
                let lane = emit.decompose_vector(carrier)[0];
                let address = emit.emit_add_imm(values, offset + 2 * VLEN as i64);
                emit.set_next_mem_loc(MemLocation::word(MemRegion::Values, offset + 2 * VLEN as i64));
                emit.emit_store(address, lane);
            }
        }
        compute_ssa_dependencies(&mut emit.ops, &emit.vreg_def, emit.zero_vreg, Some(&emit.vector_group_lanes));
        let mut config = PipelineConfig::default();
        config.compiler.enable_valu_shift = false;
        PipelineContext::new(
            SsaProgram {
                ops: emit.ops,
                vreg_def: emit.vreg_def,
                vreg_count: emit.next_vreg_id,
                const_alternatives: emit.const_alternatives,
                zero_vreg: emit.zero_vreg,
                vector_group_lanes: emit.vector_group_lanes,
            },
            config,
        )
    }

    fn memory(header_size: usize, salt: u32) -> Vec<u32> {
        let mut memory: Vec<_> =
            (0..header_size + 128).map(|i| (i as u32).wrapping_mul(0x92ca2f0e).wrapping_add(salt)).collect();
        memory[4] = header_size as u32;
        memory[5] = (header_size + 64) as u32;
        memory[6] = (header_size + 80) as u32;
        memory[header_size..header_size + VLEN].copy_from_slice(&[0, 1, 2, 3, u32::MAX, salt, 2, 0]);
        memory
    }

    fn replays(ctx: &PipelineContext, sites: usize, displacement: i64, scale: i64) {
        let lowered = ctx.lowered_ops.as_ref().unwrap();
        for header_size in [7, 8] {
            for salt in [2, 3, 0x8000_0000] {
                let mut memory = memory(header_size, salt);
                let mut expected = memory.clone();
                let values = memory[6] as usize;
                for lane in 0..VLEN {
                    let condition = memory[header_size + lane];
                    let first = condition & 1;
                    let second = condition & 2;
                    let palette = if condition != 0 { 32 } else { 48 };
                    let carrier = header_size as u32 + palette + first * 2 + second * 2;
                    let translated = carrier.wrapping_add(displacement as u32);
                    let correction = if first != 0 { values as u32 } else { (-5i32) as u32 };
                    let corrected = carrier.wrapping_mul(scale as u32).wrapping_add(correction);
                    for group in 0..sites {
                        let destination = values + 2 * group * VLEN;
                        expected[destination + lane] = memory[translated as usize];
                        expected[destination + VLEN + lane] = corrected;
                    }
                }
                replay_lowered_fixture(lowered, &mut memory);
                assert_eq!(memory, expected);
            }
        }
    }

    #[test]
    fn original_and_rebased_arms_lower_and_preserve_all_words() {
        for (sites, displacement, scale) in [(1, 4, -7), (2, -8, 2_863_311_532)] {
            let mut original = fixture(sites, displacement, scale, false, 0);
            let mut rebased = fixture(sites, displacement, scale, false, 0);
            assert_eq!(offer(&mut rebased, &[], None).unwrap(), sites);
            let group = &rebased.alt_groups[0];
            assert_eq!(group.implementations[1].ops.iter().filter(|op| op.opcode == Opcode::AddImm).count(), 4);
            assert_eq!(group.outputs.len(), 2 * sites);
            assert!(group.implementations[1].ops.iter().all(|op| !op.is_memory_op()));
            apply_resolution(
                &mut rebased.ops,
                &mut rebased.vreg_def,
                &rebased.alt_groups,
                Some(&rebased.vector_group_lanes),
                &[],
                Some(&AltResolution { chosen: vec![1], ..Default::default() }),
                &mut Vec::new(),
                &mut Vec::new(),
            )
            .unwrap();
            rebased.alt_groups.clear();
            for ctx in [&mut original, &mut rebased] {
                ctx.run_greedy_pipeline(true).unwrap();
                replays(ctx, sites, displacement, scale);
            }
            eprintln!(
                "sites={sites}, native greedy original={} rebased={}",
                original.final_metrics.cycles, rebased.final_metrics.cycles
            );
        }
    }

    #[test]
    fn native_pipeline_offers_the_group_and_physically_lowers_the_selected_arm() {
        use crate::cpsat_scheduler::CpsatObjective;

        let mut cycles = Vec::new();
        for open in [false, true] {
            let mut ctx = fixture(2, -8, 2_863_311_532, false, 16);
            let mut cfg =
                CpSatPipelineConfig { deterministic_time_limit: Some(2.0), force_zero_gap: true, ..Default::default() };
            cfg.tuning.carrier_rebias = open;
            cfg.tuning.workers = 1;
            cfg.tuning.random_seed = Some(0);
            cfg.tuning.objective = CpsatObjective::Makespan;
            ctx.config.cpsat = Some(cfg);
            ctx.run_cpsat_pipeline(true).unwrap();
            assert_eq!(
                ctx.transform_sites.iter().find(|(rule, _)| rule == "carrier-rebias").map(|(_, count)| *count),
                open.then_some(2)
            );
            replays(&ctx, 2, -8, 2_863_311_532);
            let cycles_found = ctx.final_metrics.cycles;
            let metrics = ctx.cpsat_extra.as_ref().unwrap();
            let (stats, status) = metrics.solve.as_ref().unwrap();
            assert_eq!(*status, crate::cpsat_scheduler::CpsatStatus::Optimal);
            assert_eq!(metrics.lb_cycles, Some(cycles_found));
            eprintln!("carrier rebias open={open}, cycles={cycles_found}, deterministic={}", stats.deterministic_time);
            cycles.push(cycles_found);
        }
        assert!(cycles[1] < cycles[0], "{cycles:?}");
    }

    fn with_derived_displacement(rhs: i64, faulting_first_supplier: bool) -> PipelineContext {
        let mut ctx = fixture(1, -8, -7, false, 0);
        let index =
            ctx.ops.iter().position(|op| op.opcode == Opcode::ConstChoice && op.produces_constant == Some(8)).unwrap();
        let tree = ctx
            .ops
            .iter()
            .find(|op| op.mem_loc == Some(MemLocation::word(MemRegion::Header, 4)))
            .unwrap()
            .dest
            .unwrap();
        let values = ctx
            .ops
            .iter()
            .find(|op| op.mem_loc == Some(MemLocation::word(MemRegion::Header, 6)))
            .unwrap()
            .dest
            .unwrap();
        let one = ctx.ops.iter().find(|op| op.produces_constant == Some(1)).unwrap().dest.unwrap();
        let mut new = Vec::new();
        let mut next_id = ctx.ops.iter().map(|op| op.id).max().unwrap() + 1;
        let mut make = |engine, opcode, srcs, tag| {
            let dest = VReg::scalar(ctx.vreg_count);
            ctx.vreg_count += 1;
            let mut op = SsaOp::new(next_id, engine, opcode, Some(dest), srcs);
            op.produces_constant = tag;
            new.push(op);
            ctx.vreg_def.insert(dest, next_id);
            next_id += 1;
            dest
        };
        let three = make(Engine::Load, Opcode::Const, vec![Operand::Imm(3)], (!faulting_first_supplier).then_some(3));
        let tagged_three = if faulting_first_supplier {
            let denom = make(Engine::Alu, Opcode::And, vec![Operand::VReg(tree), Operand::VReg(one)], None);
            // This really equals three on the odd ABI pointer, but traps on
            // the even pointer. Its constant tag is not a pure literal proof.
            make(Engine::Alu, Opcode::Div, vec![Operand::VReg(three), Operand::VReg(denom)], Some(3))
        } else {
            three
        };
        make(Engine::Load, Opcode::Const, vec![Operand::Imm(5)], Some(5));
        ctx.ops[index].const_alternatives.as_mut().unwrap().push(ConstEncoding::Add { a_value: 3, b_value: rhs });
        ctx.ops.splice(index..index, new);
        if faulting_first_supplier {
            let mut observable = SsaOp::new(
                next_id,
                Engine::Store,
                Opcode::Store,
                None,
                vec![Operand::VReg(values), Operand::VReg(tagged_three)],
            );
            observable.mem_loc = Some(MemLocation::word(MemRegion::Values, 0));
            ctx.ops.push(observable);
        }
        compute_ssa_dependencies(&mut ctx.ops, &ctx.vreg_def, ctx.zero_vreg, Some(&ctx.vector_group_lanes));
        ctx
    }

    #[test]
    fn selectable_literal_encodings_must_all_produce_the_same_word() {
        let mut equivalent = with_derived_displacement(5, false);
        assert_eq!(offer(&mut equivalent, &[], None).unwrap(), 1);
        let mut incorrect = with_derived_displacement(2, false);
        assert_eq!(offer(&mut incorrect, &[], None).unwrap(), 0);
    }

    #[test]
    fn nominally_constant_first_supplier_cannot_hide_a_trap() {
        let mut faulting = with_derived_displacement(5, true);
        assert_eq!(offer(&mut faulting, &[], None).unwrap(), 0);
    }

    #[test]
    fn scalar_escape_and_external_ordering_prevent_rebasing() {
        let mut escapes = fixture(1, -8, 3, true, 0);
        assert_eq!(offer(&mut escapes, &[], None).unwrap(), 0);
        let mut ordered = fixture(1, -8, 3, false, 0);
        let first_fma = ordered.ops.iter().find(|op| op.opcode == Opcode::MultiplyAdd).unwrap().id;
        let store = ordered.ops.iter_mut().find(|op| op.opcode == Opcode::Vstore).unwrap();
        store.dep_ids.insert(first_fma);
        assert_eq!(offer(&mut ordered, &[], None).unwrap(), 0);
    }
}
