//! Preserve a full-width store while dropping independent producers of unobservable words.

use std::collections::{BTreeSet, HashMap, HashSet};
use std::rc::Rc;

use crate::kernel_builder::memory_contract::{benchmark, FinalRule, MemoryContract};
use crate::kernel_builder::packet_select::PacketSelect;
use crate::kernel_builder::SsaProgram;
use crate::types::{Engine, Opcode, Operand, SsaOp, VReg, VLEN};

use super::address_bounds::{valid_operand_kinds, AddressBounds, Bound};
use super::graph::{op_reads, SsaGraph};
use super::report::{counts_of, dce_counts, RuleReport};
use super::surgery::{Finished, Surgery};
use super::values::{reserved_zero_vector_equality, safe_literals, MemoryLayout, ValueFacts};

const ALL_LANES: u8 = u8::MAX;

/// Track actual value observations. Every memory address remains demanded even when
/// the operation's returned value is unused.
fn load_demand(graph: &SsaGraph) -> Vec<u8> {
    let mut need = HashMap::<VReg, u8>::new();
    let mut loads = vec![0; graph.ops.len()];
    for (index, op) in graph.ops.iter().enumerate().rev() {
        let lanes = op.dest.and_then(|v| need.get(&v).copied()).unwrap_or(0);
        let mut demand = |v: VReg, lanes: u8| {
            let lanes = if v.is_scalar() { u8::from(lanes != 0) } else { lanes };
            if let Some((owner, lane)) = graph.element_of(v).filter(|_| graph.def_index(v).is_none()) {
                if lanes != 0 {
                    *need.entry(owner).or_default() |= 1 << lane;
                }
            } else if let Some(group) = graph.group_lanes(v).filter(|_| graph.def_index(v).is_none()) {
                for (lane, &scalar) in group.iter().enumerate() {
                    if lanes & (1 << lane) != 0 {
                        *need.entry(scalar).or_default() |= 1;
                    }
                }
            } else {
                *need.entry(v).or_default() |= lanes;
            }
        };
        if op.is_memory_op() {
            if let Some(address) = op.srcs.first().and_then(Operand::as_vreg) {
                let selected = match op.srcs.as_slice() {
                    [_, Operand::Imm(lane)] if op.opcode == Opcode::LoadOffset => 1 << (*lane as u32),
                    _ => 1,
                };
                demand(address, selected);
            }
            if op.reads_memory() {
                loads[index] = lanes;
            } else if let Some(value) = op.srcs.get(1).and_then(Operand::as_vreg) {
                demand(value, ALL_LANES);
            }
        } else if op.opcode == Opcode::DemandedPacketSelect {
            let select = PacketSelect::parse(op).expect("validated packet select");
            let mask = (0..VLEN)
                .filter(|lane| lane % 2 == select.parity)
                .filter(|lane| lanes & (1 << lane) != 0)
                .fold(0, |mask, lane| mask | (1 << lane));
            demand(select.predicate, mask);
            for (i, packet) in select.packets.into_iter().enumerate() {
                if mask & (1 << (2 * i + select.parity)) != 0 {
                    demand(packet, if select.tail { 0b1100_0000 } else { 0b11 });
                }
            }
        } else if op.dest.is_some() {
            for v in op_reads(op) {
                demand(v, lanes);
            }
        }
        for &v in op.keep_live.iter().flatten() {
            demand(v, ALL_LANES);
        }
    }
    loads
}

fn observed_at_exit(word: i64, nodes: i64, batch: i64, contract: &MemoryContract) -> bool {
    let region = if word < -nodes {
        return true; // Header assumptions must remain valid even in a graded program.
    } else if word < 0 {
        benchmark::TREE
    } else if word < batch {
        benchmark::INDICES
    } else if word < 2 * batch {
        benchmark::VALUES
    } else {
        return true;
    };
    !contract.rule(region).is_some_and(|rule| rule.final_rule == FinalRule::MayOverwrite)
}

fn access_width(op: &SsaOp) -> usize {
    if matches!(op.opcode, Opcode::Vload | Opcode::Vstore) {
        VLEN
    } else {
        1
    }
}

fn address(op: &SsaOp, bounds: &AddressBounds) -> Option<Bound> {
    bounds.reg(op.srcs.first()?.as_vreg()?)
}

/// Bound a finite address slice when the affine hull loses holes between
/// possible starts. The fallback never assumes anything about input payload.
const WORD_LIMIT: usize = 512;

type Words = Rc<BTreeSet<u32>>;

struct FiniteWords<'a, 'b> {
    graph: &'b SsaGraph<'a>,
    bounds: &'b AddressBounds<'a>,
    layout: &'a MemoryLayout,
    header: i64,
    stores: Option<HashMap<u32, Vec<(usize, VReg, usize)>>>,
    cache: HashMap<(VReg, usize), Option<Words>>,
}

impl<'a, 'b> FiniteWords<'a, 'b> {
    fn new(graph: &'b SsaGraph<'a>, bounds: &'b AddressBounds<'a>, layout: &'a MemoryLayout, header: i64) -> Self {
        let stores = (|| {
            let mut stores = HashMap::<u32, Vec<_>>::new();
            for (i, op) in graph.ops.iter().enumerate().filter(|(_, op)| op.writes_memory()) {
                let width = if op.opcode == Opcode::Vstore { VLEN } else { 1 };
                let span = address(op, bounds)?.physical_access(layout, width as i64, &[header])?;
                if span.end - span.start != width as i64 {
                    return None;
                }
                let base = u32::try_from(span.start + header + layout.n_nodes?).ok()?;
                let source = op.srcs.get(1)?.as_vreg()?;
                for lane in 0..width {
                    stores.entry(base + lane as u32).or_default().push((i, source, lane));
                }
            }
            Some(stores)
        })();
        Self { graph, bounds, layout, header, stores, cache: HashMap::new() }
    }

    fn value(&mut self, v: VReg, lane: usize) -> Option<Words> {
        if let Some(known) = self.cache.get(&(v, lane)) {
            return known.clone();
        }
        // Unknown while on the recursion stack.
        self.cache.insert((v, lane), None);
        let computed = self.compute(v, lane).map(Rc::new);
        self.cache.insert((v, lane), computed.clone());
        computed
    }

    fn compute(&mut self, v: VReg, lane: usize) -> Option<BTreeSet<u32>> {
        if let Some(known) =
            self.bounds.reg(v).and_then(|bound| bound.machine_words(self.layout, self.header, WORD_LIMIT))
        {
            return Some(known.into_iter().collect());
        }
        if let Some(index) = self.graph.def_index(v) {
            let op = &self.graph.ops[index];
            let choice_arms_valid = op.opcode != Opcode::SelectChoice || self.bounds.select_choice_arms_valid(op);
            let mut input = |i: usize| {
                let arg = op.srcs.get(i)?.as_vreg()?;
                self.value(arg, if arg.is_vector() { lane } else { 0 })
            };
            return match op.opcode {
                Opcode::Load | Opcode::Vload => self.read(index, lane),
                Opcode::Select | Opcode::Vselect | Opcode::SelectChoice => {
                    if op.opcode == Opcode::SelectChoice
                        && (!choice_arms_valid || input(0)?.iter().any(|&word| word > 1))
                    {
                        return None;
                    }
                    finite_union(input(1)?.as_ref(), input(2)?.as_ref())
                }
                Opcode::Or => {
                    // A mask with the sign bit set provides a finite signed range
                    // even when nothing is known about the other argument.
                    let mask = (0..2)
                        .filter_map(|i| {
                            let words = input(i)?;
                            (words.len() == 1).then(|| *words.first().unwrap() as i32)
                        })
                        .filter(|&mask| mask < 0)
                        .max()?;
                    (i64::from(mask) >= -(WORD_LIMIT as i64)).then(|| (mask..=-1).map(|word| word as u32).collect())
                }
                Opcode::Add | Opcode::Sub | Opcode::Mul => {
                    let combine = match op.opcode {
                        Opcode::Add => u32::wrapping_add,
                        Opcode::Sub => u32::wrapping_sub,
                        _ => u32::wrapping_mul,
                    };
                    finite_combine(input(0)?.as_ref(), input(1)?.as_ref(), combine)
                }
                Opcode::MultiplyAdd => {
                    let product = finite_combine(input(0)?.as_ref(), input(1)?.as_ref(), u32::wrapping_mul)?;
                    finite_combine(&product, input(2)?.as_ref(), u32::wrapping_add)
                }
                Opcode::Vbroadcast => Some((*input(0)?).clone()),
                _ => None,
            };
        }
        if let Some((v, lane)) = self.graph.element_of(v) {
            return Some((*self.value(v, lane)?).clone());
        }
        let scalar = *self.graph.group_lanes(v)?.get(lane)?;
        Some((*self.value(scalar, 0)?).clone())
    }

    fn read(&mut self, index: usize, lane: usize) -> Option<BTreeSet<u32>> {
        let load = &self.graph.ops[index];
        let starts = self.value(load.srcs[0].as_vreg()?, 0)?;
        let mut out = BTreeSet::new();
        for start in starts.iter() {
            let word = start.checked_add(lane as u32)?;
            let stores = self.stores.as_ref()?.get(&word)?.clone();
            let mut prior = false;
            for (i, v, lane) in stores {
                // Even a later writer must be ordered against this read. Union
                // all earlier values so no assumption about their WAW order is needed.
                if !load.mem_loc?.may_alias(&self.graph.ops[i].mem_loc?) {
                    return None;
                }
                if i < index {
                    prior = true;
                    out.extend(self.value(v, lane)?.iter().copied());
                    if out.len() > WORD_LIMIT {
                        return None;
                    }
                }
            }
            if !prior {
                return None;
            }
        }
        Some(out)
    }

    fn demanded_words(&mut self, op: &SsaOp, lanes: u8) -> Option<BTreeSet<i64>> {
        let (base, scratch_lane) = match op.srcs.as_slice() {
            [Operand::VReg(base), Operand::Imm(lane)] if op.opcode == Opcode::LoadOffset => (*base, *lane as usize),
            [Operand::VReg(base), ..] => (*base, 0),
            _ => return None,
        };
        let starts = self.value(base, scratch_lane)?;
        let index = self.header + self.layout.n_nodes?;
        let width = access_width(op);
        let end = index + 2 * self.layout.batch_size;
        let mut out = BTreeSet::new();
        for start in starts.iter().map(|&word| i64::from(word)) {
            if start + width as i64 > end {
                return None;
            }
            for lane in 0..width {
                if lanes & (1 << lane) != 0 || op.opcode == Opcode::LoadOffset {
                    out.insert(start + lane as i64 - index);
                }
            }
        }
        Some(out)
    }
}

fn finite_union(a: &BTreeSet<u32>, b: &BTreeSet<u32>) -> Option<BTreeSet<u32>> {
    let words = a.union(b).copied().take(WORD_LIMIT + 1).collect::<BTreeSet<_>>();
    (words.len() <= WORD_LIMIT).then_some(words)
}

fn finite_combine(a: &BTreeSet<u32>, b: &BTreeSet<u32>, combine: fn(u32, u32) -> u32) -> Option<BTreeSet<u32>> {
    if a.len() * b.len() > WORD_LIMIT * 8 {
        return None;
    }
    let mut words = BTreeSet::new();
    for &a in a {
        for &b in b {
            words.insert(combine(a, b));
            if words.len() > WORD_LIMIT {
                return None;
            }
        }
    }
    Some(words)
}

fn alternatives_cannot_use(op: &SsaOp) -> bool {
    op.produces_constant.is_none()
        && op.trace_id.is_none()
        && !op.live_out
        && op.keep_live.is_none()
        && op.delta_vreg.is_none()
        && !op.packet_address_alternative
}

pub(crate) fn apply_dead_vstore_padding(
    mut program: SsaProgram,
    layout: MemoryLayout,
    contract: &MemoryContract,
) -> Result<(SsaProgram, RuleReport), String> {
    let mut report = RuleReport { rule: "dead-vstore-padding", ..Default::default() };
    if contract.problem != benchmark::PROBLEM || layout.n_nodes.is_none() {
        report.refused = Some("requires known benchmark layout and memory contract".into());
        return Ok((program, report));
    }
    if let Some(op) = program.ops.iter().find(|op| {
        matches!(op.opcode, Opcode::Halt | Opcode::Jump | Opcode::CondJump | Opcode::Pause | Opcode::DebugPrint)
            || op.live_out
            || op.earliest_issue.is_some()
            || op.trace_id.is_some()
            || op.vstore_padding != 0
            || (op.is_memory_op() && op.mem_loc.is_none())
            || if op.opcode == Opcode::DemandedPacketSelect {
                PacketSelect::parse(op).is_err()
            } else {
                !valid_operand_kinds(op) && !reserved_zero_vector_equality(op, program.zero_vreg)
            }
    }) {
        report.refused = Some(format!(
            "requires a closed, straight-line, unplaced benchmark program (op {}: {:?} {:?})",
            op.id, op.opcode, op.srcs
        ));
        return Ok((program, report));
    }
    if let Err(reason) = Surgery::check(&program) {
        report.refused = Some(reason);
        return Ok((program, report));
    }
    if let Err(reason) = crate::kernel_builder::packet_select::scratch_edges(&program.ops, &program.vector_group_lanes)
    {
        report.refused = Some(reason);
        return Ok((program, report));
    }

    if let Some(op) = program.ops.iter().find(|op| matches!(op.opcode, Opcode::Div | Opcode::Mod | Opcode::Cdiv)) {
        report.refused = Some(format!("cannot rule out an arithmetic fault at op {} ({:?})", op.id, op.opcode));
        return Ok((program, report));
    }
    let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
    let (literals, _) = safe_literals(&graph, program.zero_vreg.is_some(), &HashSet::new());
    if program.ops.iter().any(|op| {
        op.vector_const_alternatives.is_some()
            || (matches!(op.opcode, Opcode::Const | Opcode::ConstChoice)
                && op.dest.is_none_or(|dest| !literals.contains_key(&dest)))
    }) {
        report.refused = Some("cannot prove that all literal encodings produce the declared values".into());
        return Ok((program, report));
    }
    // A dead lane can remove the first instruction supplying a tagged constant.
    // Later duplicate tags can then feed existing or recomputed ALU recipes.
    // The scheduler binds the producer's first word, including word zero of
    // a tagged vector. Require a known word across its lanes.
    let uniform = ValueFacts::uniform_words(&graph, program.zero_vreg);
    if let Some(op) = program.ops.iter().find(|op| {
        op.dest.is_some_and(|dest| Some(dest) == program.zero_vreg)
            || op.produces_constant.is_some_and(|tag| {
                let actual = op.dest.and_then(|dest| uniform.value(&graph, dest));
                actual.map(|value| value as u32) != Some(tag as u32)
            })
    }) {
        report.refused = Some(format!("cannot authenticate constant supplier at op {}", op.id));
        return Ok((program, report));
    }
    let facts = ValueFacts::compute(&graph, program.zero_vreg, &layout, &[]);
    let bounds = AddressBounds::compute(&graph, &facts, &layout);
    let demand = load_demand(&graph);
    let addresses: Vec<_> =
        program.ops.iter().map(|op| op.is_memory_op().then(|| address(op, &bounds)).flatten()).collect();
    // The final-frame contract applies to normal return. A trap can expose an
    // earlier committed store even when none of the program's own loads reads it.
    // Require successful execution to be provable before changing any store data.
    let mut finite = [Vec::new(), Vec::new()];
    for (header, alternatives) in [7, 8].into_iter().zip(finite.iter_mut()) {
        let mut evaluator = FiniteWords::new(&graph, &bounds, &layout, header);
        for (i, op) in program.ops.iter().enumerate() {
            let mut words = None;
            if op.is_memory_op()
                && addresses[i]
                    .and_then(|address| address.physical_access(&layout, access_width(op) as i64, &[header]))
                    .is_none()
            {
                words = evaluator.demanded_words(op, demand[i]);
                if words.is_none() {
                    report.refused = Some(format!(
                        "cannot rule out a memory fault at op {} ({:?}) on header ABI {header}",
                        op.id, op.opcode
                    ));
                    return Ok((program, report));
                }
            }
            alternatives.push(words);
        }
    }
    let mut edits = Vec::new();
    let nodes = layout.n_nodes.unwrap();
    let batch = layout.batch_size;
    for (index, store) in program.ops.iter().enumerate().filter(|(_, op)| op.opcode == Opcode::Vstore) {
        let Some(base) = addresses[index] else { continue };
        let Some(value) = store.srcs.get(1).and_then(Operand::as_vreg) else { continue };
        let Some(lanes) = graph.group_lanes(value) else { continue };
        if graph.def_index(value).is_some() || lanes.len() != VLEN {
            continue;
        }
        let fixed: Option<Vec<_>> = [7, 8]
            .iter()
            .map(|&h| {
                base.physical_access(&layout, VLEN as i64, &[h])
                    .filter(|span| span.end - span.start == VLEN as i64)
                    .map(|span| (h, span.start))
            })
            .collect();
        let Some(fixed) = fixed else { continue };
        for (lane, &v) in lanes.iter().enumerate() {
            let Some(producer) = graph.def_index(v) else { continue };
            let op = &program.ops[producer];
            if op.engine != Engine::Alu
                || !matches!(op.opcode, Opcode::Add | Opcode::Sub | Opcode::Xor | Opcode::And | Opcode::Or)
                || !alternatives_cannot_use(op)
                || graph.readers(producer) != [index]
                || lanes.iter().filter(|&&other| other == v).count() != 1
                || graph.is_kept_live(value)
            {
                continue;
            }
            let safe = fixed.iter().all(|&(h, start)| {
                let word = start + lane as i64;
                if observed_at_exit(word, nodes, batch, contract) {
                    return false;
                }
                program.ops.iter().enumerate().all(|(j, read)| {
                    if demand[j] == 0 {
                        return true;
                    }
                    let may = if let Some(words) = &finite[(h - 7) as usize][j] {
                        words.contains(&word)
                    } else {
                        addresses[j].is_none_or(|addr| {
                            (0..VLEN as i64).any(|k| {
                                demand[j] & (1 << k) != 0
                                    && addr.may_read_word(
                                        &layout,
                                        h,
                                        if read.opcode == Opcode::LoadOffset { 0 } else { k },
                                        word,
                                    )
                            })
                        })
                    };
                    !may || (j < index && store.mem_loc.unwrap().may_alias(&read.mem_loc.unwrap()))
                })
            });
            if safe {
                edits.push((index, lane, producer));
            }
        }
    }

    if edits.is_empty() {
        return Ok((program, report));
    }
    let before = dce_counts(&program);
    let site_delta = counts_of(std::iter::once(&program.ops[edits[0].2]))?.map(|count| -count);
    for &(index, lane, _) in &edits {
        program.ops[index].vstore_padding |= 1 << lane;
    }
    let mut edit = Surgery::new(program)?;
    for &(_, _, producer) in &edits {
        edit.remove(producer);
    }
    match edit.finish_preserving_faults()? {
        Finished::Done(program, surgery) => {
            report.surgery = surgery;
            let kind = "dead store lanes";
            report.sites.insert(kind, edits.len());
            match (before, dce_counts(&program)) {
                (Ok(before), Ok(after)) => {
                    report.site_classes.insert((kind, site_delta), edits.len());
                    report.close(&before, &after);
                }
                (Err(error), _) | (_, Err(error)) => report.cost_error = Some(error),
            }
            Ok((program, report))
        }
        Finished::Refused(mut program, reason) => {
            for &(index, lane, _) in &edits {
                program.ops[index].vstore_padding &= !(1 << lane);
            }
            report.refused = Some(reason);
            Ok((program, report))
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::kernel_builder::pipeline::{PipelineConfig, PipelineContext};
    use crate::kernel_builder::transform::tests_lowered_fixture::replay_lowered_fixture;
    use crate::kernel_builder::SsaEmitContext;
    use crate::types::{MemLocation, MemRegion};

    const NODES: usize = 31;
    const BATCH: usize = 16;

    fn fixture(observed: usize) -> SsaProgram {
        fixture_with_late_fault(observed, false)
    }

    fn fixture_with_late_fault(observed: usize, late_fault: bool) -> SsaProgram {
        let mut e = SsaEmitContext::new();
        let zero = e.reserve_zero_vreg();
        let tree_header_word = e.emit_const_choice(4);
        e.set_next_mem_loc(MemLocation::word(MemRegion::Header, 4));
        let tree = e.emit_load(tree_header_word);
        let (vec, words) = e.fresh_vector_group();
        for (i, word) in words.into_iter().enumerate() {
            let value = e.emit_const_choice((i + 2) as i64);
            e.emit_alu_into(Opcode::Xor, value, zero, word);
        }
        let tree_location = MemLocation::block(MemRegion::Tree, 0, VLEN as u32);
        e.set_next_mem_loc(tree_location);
        e.emit_vstore(tree, vec);
        if observed != 0 {
            let values_header_word = e.emit_const_choice(6);
            e.set_next_mem_loc(MemLocation::word(MemRegion::Header, 6));
            let values = e.emit_load(values_header_word);
            e.set_next_mem_loc(tree_location);
            let loaded = e.emit_vload(tree);
            for (lane, value) in e.decompose_vector(loaded).into_iter().enumerate().take(observed) {
                let pointer = e.emit_add_imm(values, lane as i64);
                e.set_next_mem_loc(MemLocation::word(MemRegion::Values, lane as i64));
                e.emit_store(pointer, value);
            }
        }
        if late_fault {
            // Keep the out-of-bounds load live and behind the committed Tree store.
            e.emit_barrier();
            let bad_address = e.emit_const_choice(1 << 30);
            e.set_next_mem_loc(MemLocation::word(MemRegion::ExtraRoom, 0));
            let loaded = e.emit_load(bad_address);
            let values_header_word = e.emit_const_choice(6);
            e.set_next_mem_loc(MemLocation::word(MemRegion::Header, 6));
            let values = e.emit_load(values_header_word);
            e.set_next_mem_loc(MemLocation::word(MemRegion::Values, 0));
            e.emit_store(values, loaded);
        }
        SsaProgram {
            ops: e.ops,
            vreg_def: e.vreg_def,
            vreg_count: e.next_vreg_id,
            const_alternatives: e.const_alternatives,
            zero_vreg: e.zero_vreg,
            vector_group_lanes: e.vector_group_lanes,
        }
    }

    #[test]
    fn dead_vstore_padding_removes_a_word_read_only_by_dead_vload_lanes() {
        for &use_cpsat in if cfg!(feature = "cpsat") { &[false, true][..] } else { &[false][..] } {
            let program = fixture(7);
            let origin = program.ops.iter().find(|op| op.opcode == Opcode::Vstore).unwrap().mem_loc;
            let (after, report) =
                apply_dead_vstore_padding(program, MemoryLayout::problem_with_tree(NODES, BATCH), &benchmark::graded())
                    .unwrap();
            assert_eq!(report.n_sites(), 1, "{}", report.summary());
            assert_eq!(after.ops.iter().filter(|op| op.opcode == Opcode::Xor).count(), 7);
            let store = after.ops.iter().find(|op| op.opcode == Opcode::Vstore).unwrap();
            assert_eq!(store.vstore_padding, 128);
            assert_eq!(store.mem_loc, origin);
            let mut ctx = PipelineContext::new(after, PipelineConfig::default());
            if use_cpsat {
                #[cfg(feature = "cpsat")]
                {
                    let mut config = crate::kernel_builder::pipeline::CpSatPipelineConfig {
                        deterministic_time_limit: Some(1.0),
                        force_zero_gap: true,
                        ..Default::default()
                    };
                    config.tuning.workers = 1;
                    config.tuning.random_seed = Some(0);
                    ctx.config.cpsat = Some(config);
                    ctx.run_cpsat_pipeline(false).unwrap();
                }
            } else {
                ctx.run_greedy_pipeline(false).unwrap();
            }
            let concrete = ctx.lowered_ops.unwrap();
            for h in [7, 8] {
                let values = h + NODES + BATCH;
                let mut memory = vec![0; values + BATCH];
                memory[4] = h as u32;
                memory[6] = values as u32;
                replay_lowered_fixture(&concrete, &mut memory);
                assert_eq!(&memory[values..values + 7], &[2, 3, 4, 5, 6, 7, 8]);
            }
        }
    }

    #[test]
    fn dead_vstore_padding_keeps_physical_width_with_no_demanded_lanes() {
        let (after, report) =
            apply_dead_vstore_padding(fixture(0), MemoryLayout::problem_with_tree(NODES, BATCH), &benchmark::graded())
                .unwrap();
        assert_eq!(report.n_sites(), VLEN, "{}", report.summary());
        let store = after.ops.iter().find(|op| op.opcode == Opcode::Vstore).unwrap();
        assert_eq!(store.vstore_padding, u8::MAX);
        let mut ctx = PipelineContext::new(after, PipelineConfig::default());
        ctx.run_greedy_pipeline(false).unwrap();
        let concrete = ctx.lowered_ops.unwrap();
        for h in [7, 8] {
            let mut memory = vec![0; h + NODES + 2 * BATCH];
            memory[4] = h as u32;
            replay_lowered_fixture(&concrete, &mut memory);
        }
    }

    fn duplicate_tag_fixture(valid: bool) -> (SsaProgram, VReg) {
        use crate::types::ConstEncoding;

        let mut e = SsaEmitContext::new();
        let zero = e.reserve_zero_vreg();
        let header = [4, 6].map(|word| {
            let address = e.emit_const_choice(word);
            e.set_next_mem_loc(MemLocation::word(MemRegion::Header, word));
            e.emit_load(address)
        });
        let nine = e.emit_const_choice(9);
        let (vec, words) = e.fresh_vector_group();
        for word in words {
            e.emit_alu_into(Opcode::Xor, nine, zero, word);
        }
        e.set_next_mem_loc(MemLocation::block(MemRegion::Tree, 0, VLEN as u32));
        e.emit_vstore(header[0], vec);

        // The first 9 has no ordinary readers once the padding copies are
        // removed. The next tagged 9 remains live independently of the menu.
        let operands = if valid { [e.emit_const_choice(4), e.emit_const_choice(5)] } else { [zero; 2] };
        let duplicate = e.emit_alu(Opcode::Add, operands[0], operands[1]);
        e.ops.last_mut().unwrap().produces_constant = Some(9);
        let last_nine = e.emit_const_force(9);
        let eighteen = e.emit_const_choice(18);
        e.ops.last_mut().unwrap().const_alternatives = Some(vec![
            ConstEncoding::Load,
            ConstEncoding::AddImm { value: 18 },
            ConstEncoding::Add { a_value: 9, b_value: 9 },
        ]);
        let address = e.emit_alu(Opcode::Add, header[0], eighteen);
        e.set_next_mem_loc(MemLocation::word(MemRegion::Tree, 18));
        let loaded = e.emit_load(address);
        let broadcast_nine = e.emit_vbroadcast(last_nine);
        let broadcast_lane = e.decompose_vector(broadcast_nine)[0];
        for (lane, value) in [duplicate, broadcast_lane, loaded].into_iter().enumerate() {
            let address = e.emit_add_imm(header[1], lane as i64);
            e.set_next_mem_loc(MemLocation::word(MemRegion::Values, lane as i64));
            e.emit_store(address, value);
        }
        (
            SsaProgram {
                ops: e.ops,
                vreg_def: e.vreg_def,
                vreg_count: e.next_vreg_id,
                const_alternatives: e.const_alternatives,
                zero_vreg: e.zero_vreg,
                vector_group_lanes: e.vector_group_lanes,
            },
            nine,
        )
    }

    #[test]
    fn dead_vstore_padding_checks_all_duplicate_literal_suppliers() {
        let layout = MemoryLayout::problem_with_tree(NODES, BATCH);
        let (input, first_nine) = duplicate_tag_fixture(false);
        let (untouched, report) = apply_dead_vstore_padding(input, layout, &benchmark::graded()).unwrap();
        assert!(report.refused.unwrap().contains("cannot authenticate constant supplier"));
        assert!(untouched.ops.iter().any(|op| op.dest == Some(first_nine)));
        assert!(untouched.ops.iter().all(|op| op.vstore_padding == 0));

        let (input, first_nine) = duplicate_tag_fixture(true);
        let (after, report) = apply_dead_vstore_padding(input, layout, &benchmark::graded()).unwrap();
        assert_eq!(report.n_sites(), VLEN, "{}", report.summary());
        assert!(after.ops.iter().all(|op| op.dest != Some(first_nine)));
        let mut ctx = PipelineContext::new(after, PipelineConfig::default());
        ctx.run_greedy_pipeline(false).unwrap();
        for h in [7, 8] {
            let values = h + NODES + BATCH;
            let mut memory = vec![0; values + BATCH];
            memory[4] = h as u32;
            memory[6] = values as u32;
            memory[h + 18] = 195;
            replay_lowered_fixture(ctx.lowered_ops.as_ref().unwrap(), &mut memory);
            assert_eq!(&memory[values..values + 3], &[9, 9, 195]);
        }
    }

    #[test]
    fn dead_vstore_padding_preserves_commits_visible_at_a_later_fault() {
        let input = fixture_with_late_fault(0, true);
        let (after, report) =
            apply_dead_vstore_padding(input, MemoryLayout::problem_with_tree(NODES, BATCH), &benchmark::graded())
                .unwrap();
        assert_eq!(report.n_sites(), 0);
        assert!(report.refused.unwrap().contains("cannot rule out a memory fault"));
        assert_eq!(after.ops.iter().filter(|op| op.opcode == Opcode::Xor).count(), VLEN);
        assert!(after.ops.iter().all(|op| op.vstore_padding == 0));
    }

    #[test]
    fn dead_vstore_padding_preserves_visible_payload_and_protected_memory() {
        let layout = MemoryLayout::problem_with_tree(NODES, BATCH);
        for (observed, contract) in [(8, benchmark::graded()), (7, benchmark::frame_preserving())] {
            let (after, report) = apply_dead_vstore_padding(fixture(observed), layout, &contract).unwrap();
            assert_eq!(report.n_sites(), 0, "{}", report.summary());
            assert_eq!(after.ops.iter().filter(|op| op.opcode == Opcode::Xor).count(), 8);
        }
    }
}
