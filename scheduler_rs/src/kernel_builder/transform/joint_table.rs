//! Offer one joint placement for a checked, linear snapshot/stage/read/restore table.

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::ops::Range;

use crate::cpsat_scheduler::alt_groups::{AltGroup, AltImpl, Expansion};
use crate::kernel_builder::emit_ssa::compute_ssa_dependencies;
use crate::kernel_builder::memory_contract::{benchmark::BenchmarkRegions, check_store_legality, MemoryContract};
use crate::kernel_builder::memory_deps::materialize_memory_dependencies;
use crate::kernel_builder::SsaProgram;
use crate::types::{ConstEncoding, Engine, MemLocation, MemOffset, MemRegion, Opcode, Operand, SsaOp, VReg, VLEN};

use super::address_bounds::{valid_operand_kinds, AddressBounds};
use super::graph::SsaGraph;
use super::supplied_affine_select::{constant_producers, valid_constant_menus};
use super::surgery::Surgery;
use super::values::{Address, MemoryLayout, ValueFacts};

/// Alternate addresses replace every word of the table together. These are
/// Tree-relative offsets, independent of the header ABI.
pub struct JointTablePlacement<'a> {
    pub span: Range<usize>,
    pub alternate: &'a [i64],
}

/// A source-order scan. Counts describe structural matches, before admission.
#[derive(Debug, Default, PartialEq, Eq)]
pub struct Discovery {
    pub tree_stores: usize,
    pub scalar_snapshot_stores: usize,
    pub vector_snapshot_stores: usize,
    pub scalar_spans: usize,
    pub no_reused_load_address: usize,
    /// Equal-displacement destinations with at least one proved address from an
    /// earlier scalar Tree load. The strongest address reuse is listed first.
    pub candidates: Vec<DiscoveredPlacement>,
}

#[derive(Debug, PartialEq, Eq)]
pub struct DiscoveredPlacement {
    pub span: Range<usize>,
    pub alternate: Vec<i64>,
    pub reused_load_addresses: usize,
}

impl DiscoveredPlacement {
    pub fn placement(&self) -> JointTablePlacement<'_> {
        JointTablePlacement { span: self.span.clone(), alternate: &self.alternate }
    }
}

fn scalar_span(ops: &[SsaOp], start: usize, n: usize) -> Option<Vec<i64>> {
    let span = ops.get(start..start.checked_add(n.checked_mul(4)?)?)?;
    let mut seen = BTreeSet::new();
    (0..n)
        .map(|i| {
            let [snapshot, stage, read, restore] = std::array::from_fn(|k| &span[k * n + i]);
            let Some(MemLocation { region: MemRegion::Tree, width: 1, offset: MemOffset::Const(offset) }) =
                snapshot.mem_loc
            else {
                return None;
            };
            (seen.insert(offset)
                && [snapshot.opcode, stage.opcode, read.opcode, restore.opcode]
                    == [Opcode::Load, Opcode::Store, Opcode::Load, Opcode::Store]
                && [stage, read, restore].iter().all(|op| op.mem_loc == snapshot.mem_loc)
                && snapshot.dest.is_some()
                && restore.srcs.get(1).and_then(|o| o.as_vreg()) == snapshot.dest)
                .then_some(offset)
        })
        .collect()
}

/// Discover possible joint placements without changing the program. Footprint
/// labels locate structural matches only. Address facts from operands determine
/// which earlier load addresses can be reused. `offer` still proves each match.
pub fn discover(program: &SsaProgram, regions: &BenchmarkRegions) -> Discovery {
    let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
    let ops = &program.ops;
    let mut report = Discovery::default();
    let mut scalar_spans = Vec::new();
    let is_scalar_tree_load =
        |op: &SsaOp| op.opcode == Opcode::Load && op.mem_loc.is_some_and(|m| m.region == MemRegion::Tree);
    let mut n = 0;
    for (start, op) in ops.iter().enumerate().rev() {
        if op.writes_memory() && op.mem_loc.is_some_and(|m| m.region == MemRegion::Tree) {
            report.tree_stores += 1;
            if let Some(source) = op.srcs.get(1).and_then(|o| o.as_vreg()).and_then(|v| graph.def_index(v)) {
                let snapshot = &ops[source];
                if source < start && snapshot.mem_loc == op.mem_loc {
                    match (snapshot.opcode, op.opcode) {
                        (Opcode::Load, Opcode::Store) => report.scalar_snapshot_stores += 1,
                        (Opcode::Vload, Opcode::Vstore) => report.vector_snapshot_stores += 1,
                        _ => {}
                    }
                }
            }
        }
        if !is_scalar_tree_load(op) {
            n = 0;
            continue;
        }
        n += 1;
        if n >= 2 {
            if let Some(offsets) = scalar_span(ops, start, n) {
                scalar_spans.push((start..start + 4 * n, offsets));
            }
        }
    }
    report.scalar_spans = scalar_spans.len();
    if scalar_spans.is_empty() {
        return report;
    }
    if 8 + regions.n_nodes as u128 + 2 * regions.batch_size as u128 > 1u128 << 32
        || !program.vector_group_lanes.is_empty()
        || program.zero_vreg.is_some_and(|zero| !zero.is_scalar() || graph.def_index(zero).is_some())
        || Surgery::check_graph(program, true).is_err()
        || program.ops.iter().any(|op| !valid_operand_kinds(op))
        || !checked_constant_menus(&graph, program.zero_vreg)
    {
        report.no_reused_load_address = scalar_spans.len();
        return report;
    }
    let layout = MemoryLayout::problem_with_tree(regions.n_nodes, regions.batch_size);
    let facts = ValueFacts::compute(&graph, program.zero_vreg, &layout, &[]);
    let bounds = AddressBounds::compute(&graph, &facts, &layout);
    let mut earliest_read = BTreeMap::new();
    for (index, op) in ops.iter().enumerate().filter(|(_, op)| op.opcode == Opcode::Load) {
        let Some(address) = op.srcs.first().and_then(|o| o.as_vreg()) else { continue };
        let Some((actual, 1)) = bounds.reg(address).and_then(|b| b.array_access(&layout, 1)) else { continue };
        if actual.word == layout.tree_word
            && op.mem_loc == layout.fixed_location(actual, 1)
            && graph.def_index(address).is_some_and(|definition| definition < index)
        {
            earliest_read.entry(actual.offset).or_insert(index);
        }
    }
    for (span, old) in scalar_spans {
        let read: BTreeSet<_> =
            earliest_read.iter().filter(|&(_, &index)| index < span.start).map(|(&offset, _)| offset).collect();
        let deltas: BTreeSet<_> =
            read.iter().flat_map(|&new| old.iter().filter_map(move |&word| new.checked_sub(word))).collect();
        let mut found = false;
        for delta in deltas {
            let Some(alternate) = old.iter().map(|&word| word.checked_add(delta)).collect::<Option<Vec<_>>>() else {
                continue;
            };
            if alternate.iter().any(|&word| word < 0 || word as usize >= regions.n_nodes || old.contains(&word)) {
                continue;
            }
            let reused_load_addresses = alternate.iter().filter(|word| read.contains(word)).count();
            found = true;
            report.candidates.push(DiscoveredPlacement { span: span.clone(), alternate, reused_load_addresses });
        }
        report.no_reused_load_address += usize::from(!found);
    }
    report.candidates.sort_by(|a, b| {
        b.reused_load_addresses
            .cmp(&a.reused_load_addresses)
            .then_with(|| a.span.start.cmp(&b.span.start))
            .then_with(|| a.alternate.cmp(&b.alternate))
    });
    report
}

fn checked_constant_menus(graph: &SsaGraph<'_>, zero: Option<VReg>) -> bool {
    let uniform = ValueFacts::uniform_words(graph, zero);
    // The native model assigns LOAD and AddImm to the first two menu slots.
    // Check every possible tagged supplier as well as the current first one.
    // This keeps the proof valid if a later DCE changes those bindings.
    let canonical = graph.ops.iter().all(|op| {
        let positional_menu = match (op.opcode, op.const_alternatives.as_deref()) {
            (Opcode::ConstChoice, Some([ConstEncoding::Load, ConstEncoding::AddImm { .. }, alu @ ..])) => {
                alu.iter().all(|entry| entry.alu_opcode().is_some())
            }
            (Opcode::ConstChoice, _) => false,
            (_, menu) => menu.is_none(),
        };
        let tagged_word = op.produces_constant.is_none_or(|tag| {
            op.dest.and_then(|dest| uniform.value(graph, dest)).map(|word| word as u32) == Some(tag as u32)
        });
        positional_menu && tagged_word
    });
    canonical && valid_constant_menus(graph, zero, &uniform, &constant_producers(graph), false)
}

/// The inline span is four consecutive phases, each in the same word order:
/// snapshot loads, payload stores, result loads, and unmodified restores.
/// Only result VRegs may leave it. Other accesses must have proved fixed
/// footprints; discovery and arbitrary/dynamic layouts belong to callers.
/// The caller supplies an otherwise unexpanded SSA program. Existing
/// dependencies must be derivable from operands or fixed footprint order.
/// Combining this offer with other memory choices requires a joint proof.
pub fn offer(
    program: &mut SsaProgram,
    placement: JointTablePlacement<'_>,
    contract: &MemoryContract,
    regions: &BenchmarkRegions,
) -> Result<AltGroup, String> {
    Surgery::check_graph(program, true)?;
    if !program.vector_group_lanes.is_empty() {
        return Err("table placement does not handle packet scratch aliases".into());
    }
    if program.zero_vreg.is_some_and(|zero| program.ops.iter().any(|op| op.dest == Some(zero))) {
        return Err("table placement requires an immutable reserved zero register".into());
    }
    let JointTablePlacement { span, alternate } = placement;
    let n = alternate.len();
    let (nodes, batch) = (regions.n_nodes, regions.batch_size);
    if n < 2
        || n.checked_mul(4) != span.end.checked_sub(span.start)
        || span.end > program.ops.len()
        || 8 + nodes as u128 + 2 * batch as u128 > 1u128 << 32
        || alternate.iter().any(|&t| t < 0 || t as usize >= nodes)
        || alternate.iter().collect::<std::collections::BTreeSet<_>>().len() != n
    {
        return Err("expected a complete table with distinct alternate tree words".into());
    }
    for op in &program.ops {
        if op.engine == Engine::Barrier || op.earliest_issue.is_some() || op.live_out {
            return Err("table placement requires a closed program without external scheduling constraints".into());
        }
        if !valid_operand_kinds(op)
            || op.trace_id.is_some()
            || op.keep_live.is_some()
            || !op.vselect_only_deps.is_empty()
            || !op.fma_only_deps.is_empty()
            || matches!(
                op.opcode,
                Opcode::Div
                    | Opcode::Mod
                    | Opcode::Cdiv
                    | Opcode::Jump
                    | Opcode::CondJump
                    | Opcode::Halt
                    | Opcode::Pause
                    | Opcode::DebugPrint
                    | Opcode::Barrier
                    | Opcode::LoadOffset
                    | Opcode::SelectChoice
                    | Opcode::DemandedPacketSelect
            )
        {
            return Err("potentially observable or trapping operation".into());
        }
    }
    let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
    if !checked_constant_menus(&graph, program.zero_vreg) {
        return Err("table placement cannot prove all constant encodings and tagged suppliers".into());
    }
    let layout = MemoryLayout::problem_with_tree(nodes, batch);
    let facts = ValueFacts::compute(&graph, program.zero_vreg, &layout, &[]);
    let bounds = AddressBounds::compute(&graph, &facts, &layout);
    let fixed = |v: VReg, width: u32| {
        let (address, span) = bounds.reg(v)?.array_access(&layout, i64::from(width))?;
        (span == i64::from(width)).then_some(address)
    };
    for op in &program.ops {
        if op.is_memory_op() {
            let addr = op.srcs[0].as_vreg().ok_or("invalid memory address operand")?;
            let width = if matches!(op.opcode, Opcode::Vload | Opcode::Vstore) { VLEN as u32 } else { 1 };
            let found = fixed(addr, width).and_then(|a| layout.fixed_location(a, width)).or_else(|| {
                let word = facts.value(&graph, addr)?;
                (op.opcode == Opcode::Load && (0..7).contains(&word))
                    .then(|| MemLocation::word(MemRegion::Header, word))
            });
            if found.is_none() || found != op.mem_loc {
                return Err("memory footprint must match a proved fixed address".into());
            }
        }
    }
    let checked = &program.ops[span.clone()];
    let original =
        scalar_span(&program.ops, span.start, n).ok_or("not a closed snapshot/stage/read/restore sequence")?;
    let mut table = Vec::with_capacity(n);
    for i in 0..n {
        let [_, stage, read, _] = std::array::from_fn(|k| &checked[k * n + i]);
        let payload = stage.srcs.get(1).and_then(|o| o.as_vreg()).ok_or("missing staged payload")?;
        let output = read.dest.ok_or("missing staged result")?;
        if !(Some(payload) == program.zero_vreg || graph.def_index(payload).is_some_and(|j| j < span.start)) {
            return Err("not a closed snapshot/stage/read/restore sequence".into());
        }
        table.push((payload, output));
    }
    if original.iter().any(|old| alternate.contains(old)) {
        return Err("the relocated table must be disjoint from the original".into());
    }
    let mut known = HashMap::new();
    for v in program.ops[..span.start].iter().filter_map(|op| op.dest).filter(|v| v.is_scalar()) {
        if let Some(Address { word, offset }) = fixed(v, 1) {
            if word == layout.tree_word {
                known.entry(offset).or_insert(v);
            }
        }
    }
    let tree = *known.get(&0).ok_or("missing tree base before the table")?;
    let mut id = program.ops.iter().map(|op| op.id).max().unwrap_or(0).checked_add(1).ok_or("op id overflow")?;
    let mut reg = program.vreg_count;
    id.checked_add(n.checked_mul(5).ok_or("op id overflow")?).ok_or("op id overflow")?;
    reg.checked_add(u32::try_from(3 * n).map_err(|_| "large table")?).ok_or("register id overflow")?;
    let mut next_reg = || {
        let v = VReg::scalar(reg);
        reg += 1;
        v
    };
    let mut template = Vec::new();
    let mut add = |engine, opcode, dest, srcs, loc| {
        let mut op = SsaOp::new(id, engine, opcode, dest, srcs);
        id += 1;
        op.mem_loc = loc;
        template.push(op);
    };
    let addr: Vec<_> = alternate
        .iter()
        .map(|&t| {
            *known.entry(t).or_insert_with(|| {
                let dest = next_reg();
                add(Engine::Flow, Opcode::AddImm, Some(dest), vec![Operand::VReg(tree), Operand::Imm(t)], None);
                dest
            })
        })
        .collect();
    let saved: Vec<_> = alternate.iter().map(|_| next_reg()).collect();
    let outputs: Vec<_> = alternate.iter().map(|_| next_reg()).collect();
    for stage in 0..4 {
        for i in 0..n {
            let loc = Some(MemLocation::word(MemRegion::Tree, alternate[i]));
            let r = Operand::VReg(addr[i]);
            match stage {
                0 => add(Engine::Load, Opcode::Load, Some(saved[i]), vec![r], loc),
                1 => add(Engine::Store, Opcode::Store, None, vec![r, Operand::VReg(table[i].0)], loc),
                2 => add(Engine::Load, Opcode::Load, Some(outputs[i]), vec![r], loc),
                _ => add(Engine::Store, Opcode::Store, None, vec![r, Operand::VReg(saved[i])], loc),
            }
        }
    }
    let original_outputs: Vec<_> = table.iter().map(|&(_, v)| v).collect();
    let mut inline = program.ops.clone();
    let defs: HashMap<_, _> = inline.iter().filter_map(|op| Some((op.dest?, op.id))).collect();
    let has_data_dependencies = inline.iter().any(|op| !op.dep_ids.is_empty());
    for op in &mut inline {
        op.dep_ids.clear();
        op.mem_deps.clear();
    }
    compute_ssa_dependencies(&mut inline, &defs, program.zero_vreg, None);
    check_store_legality(&inline, contract, regions)?;
    materialize_memory_dependencies(&mut inline)?;
    for (original, computed) in program.ops.iter().zip(&inline) {
        if (has_data_dependencies && original.dep_ids != computed.dep_ids)
            || original.mem_deps.iter().any(|edge| !computed.mem_deps.contains(edge))
        {
            return Err("table placement cannot preserve explicit dependency edges".into());
        }
    }
    let mut projected = inline[..span.start].to_vec();
    projected.extend(template);
    let suffix = projected.len();
    projected.extend_from_slice(&inline[span.end..]);
    let rewrites: HashMap<_, _> = original_outputs.iter().copied().zip(outputs.iter().copied()).collect();
    for op in &mut projected[suffix..] {
        for operand in &mut op.srcs {
            if let Operand::VReg(v) = operand {
                if let Some(&new) = rewrites.get(v) {
                    *v = new;
                }
            }
        }
    }
    // Project each arm independently. Existing memory edges touching removed
    // operations belong only to that arm.
    let indices: HashMap<_, _> = inline.iter().enumerate().map(|(i, op)| (op.id, i)).collect();
    let old = |op: usize| indices.get(&op).is_some_and(|i| span.contains(i));
    for op in &mut projected {
        op.mem_deps.retain(|(id, _)| !old(*id));
    }
    check_store_legality(&projected, contract, regions)?;
    materialize_memory_dependencies(&mut projected)?;
    let definitions: HashMap<_, _> = inline.iter().chain(&projected).filter_map(|op| Some((op.dest?, op.id))).collect();
    let mut alternate_ops = Vec::new();
    for mut op in projected {
        if let Some(&i) = indices.get(&op.id) {
            for (source, edge) in op.mem_deps {
                if indices.contains_key(&source) && !inline[i].mem_deps.contains(&(source, edge)) {
                    return Err("the placement changes a common memory dependency".into());
                }
                inline[i].mem_deps.push((source, edge));
            }
            inline[i].mem_deps.sort_unstable();
            inline[i].mem_deps.dedup();
        } else {
            op.dep_ids = op.reads().filter_map(|v| definitions.get(&v).copied()).collect();
            alternate_ops.push(op);
        }
    }
    let group = AltGroup {
        conditional_scratch_input: None,
        inline_ops: inline[span].iter().map(|op| op.id).collect(),
        outputs: original_outputs.clone(),
        implementations: vec![
            AltImpl { name: "original-table".into(), ops: vec![], outputs: original_outputs },
            AltImpl { name: "relocated-table".into(), ops: alternate_ops, outputs },
        ],
        address_bindings: vec![],
    };
    Expansion::build(
        &inline,
        std::slice::from_ref(&group),
        &|op| op.writes_memory(),
        Some(&program.vector_group_lanes),
    )?;
    program.ops = inline;
    program.vreg_def = defs;
    program.vreg_count = reg;
    Ok(group)
}

#[cfg(all(test, feature = "cpsat"))]
mod tests {
    use super::*;
    use crate::cpsat_scheduler::alt_groups::apply_resolution;
    use crate::cpsat_scheduler::{schedule_ssa_cpsat, ConstChoiceMode, CpsatObjective, CpsatTuning, SsaCpsatHints};
    use crate::kernel_builder::config::{CachedSelect, IndexForm, KernelConfig};
    use crate::kernel_builder::memory_contract::benchmark;
    use crate::kernel_builder::pipeline::passes::{AssignAddressesPass, LowerToOpsPass};
    use crate::kernel_builder::pipeline::{CpSatPipelineConfig, PipelineConfig, PipelineContext};
    use crate::kernel_builder::transform::tests_lowered_fixture::replay_lowered_fixture;
    use crate::kernel_builder::{SsaEmitContext, SsaTickTockKernelBuilder};

    const NODES: usize = 127;
    const BATCH: usize = 32;
    const OLD: [i64; 2] = [5, 13];
    const NEW: [i64; 2] = [37, 45];

    const SOURCE_OLD: [i64; 2] = [37, 38];
    const SOURCE_NEW: [i64; 2] = [7, 8];

    #[test]
    fn joint_table_discovers_only_supported_source_shapes() {
        let config = KernelConfig::default();
        let regions = BenchmarkRegions { n_nodes: config.spec.n_nodes, batch_size: config.spec.batch_size };
        let source = SsaTickTockKernelBuilder::new(config.clone()).build_checked().unwrap();
        let ordinary = discover(&source, &regions);
        assert_eq!(ordinary, Discovery::default());
        eprintln!("ordinary full source ops={} {ordinary:?}", source.ops.len());

        let mut config = KernelConfig::new(9, 1023, 256, 9);
        config.spec.index_form = IndexForm::Mirrored;
        config.spec.tree_reduce_max_depth = 2;
        config.spec.cached_select = CachedSelect::Bits;
        config.spec.packet_records = serde_json::from_str(
            r#"[
                {"depth":3,"offset":0,"fields":[2,0,1],"tree_resident":7,"tree_resident_restore":true},
                {"depth":5,"offset":384,"fields":[0,2,3],"lease_values":true,"lookbehind":true,
                    "anchor":{"field":1,"target_depth":7}},
                {"depth":7,"offset":0,"fields":[2,0,1],"lease_values":true}
            ]"#,
        )
        .unwrap();
        config.spec.packet_address_reuse_prefix = Some(vec![0, 0, 0, 0, 0, 32, 0, 32, 0]);
        config.spec.packet_strided_selects =
            [4, 6, 8].into_iter().flat_map(|r| (0..32).map(move |g| [r, g, 2])).collect();
        config.spec.check_access_plan().unwrap();
        let packet_regions = BenchmarkRegions { n_nodes: config.spec.n_nodes, batch_size: config.spec.batch_size };
        let restored = SsaTickTockKernelBuilder::new(config).build_checked().unwrap();
        let packet = discover(&restored, &packet_regions);
        assert_eq!(packet.tree_stores, 6);
        assert_eq!(packet.vector_snapshot_stores, 3);
        assert_eq!(packet.scalar_spans, 0);
        assert!(packet.candidates.is_empty());
        eprintln!("restored full source ops={} {packet:?}", restored.ops.len());

        let (mut cut, span) = source_control();
        let reduced = discover(&cut, &regions);
        assert_eq!(reduced.scalar_spans, 1);
        assert_eq!(reduced.scalar_snapshot_stores, 2);
        let target = reduced.candidates.first().expect("source-derived scalar placement");
        assert_eq!(target.span, span);
        assert_eq!(target.alternate, SOURCE_NEW);
        assert_eq!(target.reused_load_addresses, 2);
        offer(&mut cut, target.placement(), &benchmark::frame_preserving(), &regions).unwrap();
        eprintln!("source producer cut {reduced:?}");
    }

    fn source_control() -> (SsaProgram, Range<usize>) {
        let source = SsaTickTockKernelBuilder::new(KernelConfig::default()).build_checked().unwrap();
        let graph = SsaGraph::new(&source.ops, &source.vector_group_lanes);
        let last = source.ops.iter().position(|op| op.writes_memory()).unwrap();
        let prefix = &source.ops[..last];
        let first_constant = constant_producers(&graph);
        let mut needed = BTreeSet::new();
        let mut root = |region, offset| {
            let (index, op) = prefix
                .iter()
                .enumerate()
                .find(|(_, op)| op.opcode == Opcode::Load && op.mem_loc == Some(MemLocation::word(region, offset)))
                .unwrap();
            needed.insert(index);
            op.dest.unwrap()
        };
        let tree = root(MemRegion::Header, 4);
        let values = root(MemRegion::Header, 6);
        let [raw0, raw1, payload0, payload1] = [7, 8, 9, 10].map(|offset| root(MemRegion::Tree, offset));
        for index in (0..last).rev() {
            if needed.contains(&index) {
                let op = &prefix[index];
                assert!(op.dest.unwrap().is_scalar());
                assert!(matches!(
                    op.opcode,
                    Opcode::Const | Opcode::ConstChoice | Opcode::Add | Opcode::AddImm | Opcode::Load
                ));
                for reg in op.reads().filter(|&reg| Some(reg) != source.zero_vreg) {
                    let def = graph.def_index(reg).unwrap();
                    assert!(def < index);
                    needed.insert(def);
                }
                // Constant choices name their scalar producers by value instead
                // of including them in the op's ordinary SSA reads.
                for word in op.const_alternatives.iter().flatten().flat_map(ConstEncoding::dependencies) {
                    if let Some(&supplier) = first_constant.get(&word) {
                        let def = graph.def_index(supplier.dest.unwrap()).unwrap();
                        assert!(def < index);
                        needed.insert(def);
                    } else {
                        assert_eq!(word, 0);
                    }
                }
            }
        }
        let mut e = SsaEmitContext::new();
        assert_eq!(Some(e.reserve_zero_vreg()), source.zero_vreg);
        for index in needed {
            let mut op = prefix[index].clone();
            op.id = e.ops.len();
            e.vreg_def.insert(op.dest.unwrap(), op.id);
            e.next_vreg_id = e.next_vreg_id.max(op.dest.unwrap().id + 1);
            e.ops.push(op);
        }
        e.next_op_id = e.ops.len();
        let addr = SOURCE_OLD.map(|offset| e.emit_add_imm(tree, offset));
        let (span, output) = append_table(&mut e, SOURCE_OLD, addr, [payload0, payload1]);
        for (i, (output, raw)) in output.into_iter().zip([raw0, raw1]).enumerate() {
            let value = e.emit_alu(Opcode::Xor, output, raw);
            let offset = 10 + i as i64;
            let address = e.emit_add_imm(values, offset);
            e.set_next_mem_loc(MemLocation::word(MemRegion::Values, offset));
            e.emit_store(address, value);
        }
        (finish(e), span)
    }

    fn append_table(
        e: &mut SsaEmitContext,
        words: [i64; 2],
        addr: [VReg; 2],
        payload: [VReg; 2],
    ) -> (Range<usize>, [VReg; 2]) {
        let first = e.ops.len();
        let snapshot = std::array::from_fn::<_, 2, _>(|i| {
            e.set_next_mem_loc(MemLocation::word(MemRegion::Tree, words[i]));
            e.emit_load(addr[i])
        });
        for i in 0..2 {
            e.set_next_mem_loc(MemLocation::word(MemRegion::Tree, words[i]));
            e.emit_store(addr[i], payload[i]);
        }
        let output = std::array::from_fn(|i| {
            e.set_next_mem_loc(MemLocation::word(MemRegion::Tree, words[i]));
            e.emit_load(addr[i])
        });
        for i in 0..2 {
            e.set_next_mem_loc(MemLocation::word(MemRegion::Tree, words[i]));
            e.emit_store(addr[i], snapshot[i]);
        }
        (first..e.ops.len(), output)
    }

    fn finish(mut e: SsaEmitContext) -> SsaProgram {
        compute_ssa_dependencies(&mut e.ops, &e.vreg_def, e.zero_vreg, Some(&e.vector_group_lanes));
        SsaProgram {
            ops: e.ops,
            vreg_def: e.vreg_def,
            vreg_count: e.next_vreg_id,
            const_alternatives: e.const_alternatives,
            zero_vreg: e.zero_vreg,
            vector_group_lanes: e.vector_group_lanes,
        }
    }

    fn input(warm: bool) -> (SsaProgram, Range<usize>) {
        input_with_literal(warm, None)
    }

    fn input_with_literal(warm: bool, literal: Option<(i64, bool)>) -> (SsaProgram, Range<usize>) {
        let mut e = SsaEmitContext::new();
        e.reserve_zero_vreg();
        let [tree, values] = [4, 6].map(|word| {
            let root = e.emit_const_choice(word);
            e.set_next_mem_loc(MemLocation::word(MemRegion::Header, word));
            e.emit_load(root)
        });
        let raw = warm.then(|| {
            NEW.map(|offset| {
                let address = e.emit_add_imm(tree, offset);
                e.set_next_mem_loc(MemLocation::word(MemRegion::Tree, offset));
                e.emit_load(address)
            })
        });
        let payload = [0, 1].map(|i| {
            let address = e.emit_add_imm(values, i);
            e.set_next_mem_loc(MemLocation::word(MemRegion::Values, i));
            e.emit_load(address)
        });
        let cold_work = (!warm).then(|| {
            let [a, b] = [2, 3].map(|i| {
                let address = e.emit_add_imm(values, i);
                e.set_next_mem_loc(MemLocation::word(MemRegion::Values, i));
                e.emit_load(address)
            });
            e.emit_alu(Opcode::Xor, a, b)
        });
        let addr = if let Some((delta, valid)) = literal {
            let origin = usize::from(delta < 0);
            let other = 1 - origin;
            let mut addr = [tree; 2];
            addr[origin] = e.emit_add_imm(tree, OLD[origin]);
            e.emit_const_force(0);
            e.emit_const_force(delta);
            let word = e.emit_const_choice(delta);
            e.ops.last_mut().unwrap().const_alternatives = Some(vec![
                ConstEncoding::Load,
                ConstEncoding::AddImm { value: delta },
                ConstEncoding::Add { a_value: 0, b_value: if valid { delta } else { 0 } },
            ]);
            addr[other] = e.emit_alu(Opcode::Add, addr[origin], word);
            addr
        } else {
            OLD.map(|offset| e.emit_add_imm(tree, offset))
        };
        let (span, output) = append_table(&mut e, OLD, addr, payload);
        for (i, output) in output.into_iter().enumerate() {
            let value = if let Some(raw) = raw { e.emit_alu(Opcode::Xor, output, raw[i]) } else { output };
            let offset = 10 + i as i64;
            let address = e.emit_add_imm(values, offset);
            e.set_next_mem_loc(MemLocation::word(MemRegion::Values, offset));
            e.emit_store(address, value);
        }
        if let Some(work) = cold_work {
            let address = e.emit_add_imm(values, 12);
            e.set_next_mem_loc(MemLocation::word(MemRegion::Values, 12));
            e.emit_store(address, work);
        }
        (finish(e), span)
    }

    #[test]
    fn joint_table_rejects_signed_and_unsigned_nominal_addresses_that_can_alias() {
        let regions = BenchmarkRegions { n_nodes: NODES, batch_size: BATCH };
        let contract = benchmark::frame_preserving();
        for delta in [8, -8] {
            let (mut program, span) = input_with_literal(true, Some((delta, false)));
            let original_count = program.ops.len();
            assert!(discover(&program, &regions).candidates.is_empty());
            let error =
                offer(&mut program, JointTablePlacement { span, alternate: &NEW }, &contract, &regions).unwrap_err();
            assert_eq!(error, "table placement cannot prove all constant encodings and tagged suppliers");
            assert_eq!(program.ops.len(), original_count);

            let (mut program, span) = input_with_literal(true, Some((delta, true)));
            assert!(discover(&program, &regions).candidates.iter().any(|candidate| candidate.alternate == NEW));
            assert!(offer(&mut program, JointTablePlacement { span, alternate: &NEW }, &contract, &regions).is_ok());
        }
    }

    #[test]
    fn joint_table_replays_the_exact_alu_address_encoding() {
        use crate::types::{AluDeriveInfo, ConstChoiceEncoding};

        for delta in [8, -8] {
            for valid in [false, true] {
                let (mut program, _) = input_with_literal(true, Some((delta, valid)));
                let target = program
                    .ops
                    .iter()
                    .find(|op| op.opcode == Opcode::ConstChoice && op.produces_constant == Some(delta))
                    .unwrap()
                    .id;
                let supplier = |word| program.ops.iter().find(|op| op.produces_constant == Some(word)).unwrap().id;
                let encoding = ConstChoiceEncoding::AluDerive(AluDeriveInfo {
                    left_op_id: supplier(0),
                    right_op_id: supplier(if valid { delta } else { 0 }),
                    opcode: Opcode::Add,
                });
                for (cycle, op) in program.ops.iter_mut().enumerate() {
                    op.cycle = cycle as i32;
                }
                let mut ctx = PipelineContext::new(program, PipelineConfig::default());
                ctx.final_metrics.cycles = ctx.ops.len();
                ctx.final_decisions.const_choice_encoding.insert(target, encoding);
                ctx.run_pass(&AssignAddressesPass).unwrap();
                ctx.run_pass(&LowerToOpsPass).unwrap();

                for header in [7, 8] {
                    let values = header + NODES + BATCH;
                    let mut memory: Vec<_> = (0..values + BATCH).map(|word| word as u32).collect();
                    memory[4] = header as u32;
                    memory[5] = (header + NODES) as u32;
                    memory[6] = values as u32;
                    let mut expected = memory.clone();
                    // With the false encoding both logical rows use one physical
                    // word, so both reads see the second payload written there.
                    expected[values + 10] = memory[values + usize::from(!valid)] ^ memory[header + NEW[0] as usize];
                    expected[values + 11] = memory[values + 1] ^ memory[header + NEW[1] as usize];
                    replay_lowered_fixture(ctx.lowered_ops.as_ref().unwrap(), &mut memory);
                    assert_eq!(memory, expected);
                }
            }
        }
    }

    #[test]
    fn joint_table_rejects_a_wrong_word_in_the_flow_slot() {
        let regions = BenchmarkRegions { n_nodes: NODES, batch_size: BATCH };
        let contract = benchmark::frame_preserving();
        let (mut program, span) = input_with_literal(true, Some((8, true)));
        let choice = program
            .ops
            .iter_mut()
            .find(|op| op.opcode == Opcode::ConstChoice && op.produces_constant == Some(8))
            .unwrap();
        choice.const_alternatives.as_mut().unwrap()[1] = ConstEncoding::AddImm { value: 0 };
        let error =
            offer(&mut program, JointTablePlacement { span, alternate: &NEW }, &contract, &regions).unwrap_err();
        assert_eq!(error, "table placement cannot prove all constant encodings and tagged suppliers");
    }

    #[test]
    fn rejects_duplicate_placement_and_inexact_restore() {
        let (mut program, span) = input(true);
        let regions = BenchmarkRegions { n_nodes: NODES, batch_size: BATCH };
        let contract = benchmark::frame_preserving();
        assert!(offer(
            &mut program,
            JointTablePlacement { span: span.clone(), alternate: &[37, 37] },
            &contract,
            &regions,
        )
        .is_err());
        let wrong = program.ops[span.start + 1].dest.unwrap();
        program.ops[span.end - 2].srcs[1] = Operand::VReg(wrong);
        assert!(offer(&mut program, JointTablePlacement { span, alternate: &NEW }, &contract, &regions,).is_err());
    }

    #[test]
    fn refuses_an_unproved_external_ordering_edge() {
        let (mut program, span) = input(true);
        let preceding = program.ops[0].id;
        assert!(program.ops[span.start].dep_ids.insert(preceding));
        let regions = BenchmarkRegions { n_nodes: NODES, batch_size: BATCH };
        let error = offer(
            &mut program,
            JointTablePlacement { span, alternate: &NEW },
            &benchmark::frame_preserving(),
            &regions,
        )
        .unwrap_err();
        assert_eq!(error, "table placement cannot preserve explicit dependency edges");
    }

    #[test]
    fn refuses_release_constraints_and_redefined_zero() {
        let (mut program, span) = input(false);
        let regions = BenchmarkRegions { n_nodes: NODES, batch_size: BATCH };
        let contract = benchmark::frame_preserving();
        program.ops[span.start].earliest_issue = Some(7);
        let error =
            offer(&mut program, JointTablePlacement { span: span.clone(), alternate: &NEW }, &contract, &regions)
                .unwrap_err();
        assert_eq!(error, "table placement requires a closed program without external scheduling constraints");
        program.ops[span.start].earliest_issue = None;
        let id = program.ops.last().unwrap().id + 1;
        program.ops.push(SsaOp::new(id, Engine::Load, Opcode::Const, program.zero_vreg, vec![Operand::Imm(1)]));
        let error =
            offer(&mut program, JointTablePlacement { span, alternate: &NEW }, &contract, &regions).unwrap_err();
        assert_eq!(error, "table placement requires an immutable reserved zero register");
    }

    #[test]
    #[ignore = "small native CP-SAT comparison; run under the solver slot"]
    fn joint_table_original_forced_and_open() {
        let contract = benchmark::frame_preserving();
        for (fixture, warm, delta) in [
            ("synthetic-cold", false, None),
            ("synthetic-warm", true, None),
            ("synthetic-positive-literal", true, Some(8)),
            ("synthetic-negative-literal", true, Some(-8)),
            ("ordinary-source-cut", true, None),
        ] {
            let source_cut = fixture == "ordinary-source-cut";
            let (nodes, batch) = if source_cut {
                let spec = KernelConfig::default().spec;
                (spec.n_nodes, spec.batch_size)
            } else {
                (NODES, BATCH)
            };
            let regions = BenchmarkRegions { n_nodes: nodes, batch_size: batch };
            for (name, open, selected) in [
                ("original", false, None),
                ("forced-original", true, Some([0])),
                ("forced-relocated", true, Some([1])),
                ("open", true, None),
            ] {
                let (mut program, span) =
                    if source_cut { source_control() } else { input_with_literal(warm, delta.map(|n| (n, true))) };
                let group = if open {
                    let candidate;
                    let placement = if source_cut {
                        candidate = discover(&program, &regions).candidates.into_iter().next().unwrap();
                        candidate.placement()
                    } else {
                        JointTablePlacement { span, alternate: &NEW }
                    };
                    let group = offer(&mut program, placement, &contract, &regions).unwrap();
                    let ops = &group.implementations[1].ops;
                    assert_eq!(ops.iter().filter(|op| op.opcode == Opcode::AddImm).count(), if warm { 0 } else { 2 });
                    assert_eq!(ops.iter().filter(|op| op.engine == Engine::Store).count(), 4);
                    assert_eq!(ops.iter().filter(|op| op.engine == Engine::Load).count(), 4);
                    Some(group)
                } else {
                    materialize_memory_dependencies(&mut program.ops).unwrap();
                    None
                };
                let mut config = PipelineConfig::default();
                config.compiler.enable_valu_shift = false;
                config.cpsat = Some(CpSatPipelineConfig {
                    const_choice_mode: if delta.is_some() {
                        ConstChoiceMode::Optimize
                    } else {
                        ConstChoiceMode::ForceLoad
                    },
                    deterministic_time_limit: Some(0.25),
                    force_zero_gap: true,
                    tuning: CpsatTuning {
                        workers: 1,
                        random_seed: Some(0),
                        objective: CpsatObjective::Makespan,
                        ..Default::default()
                    },
                    ..Default::default()
                });
                let mut ctx = PipelineContext::new(program, config);
                ctx.alt_groups.extend(group);
                let mut solve = schedule_ssa_cpsat(
                    &ctx.ops,
                    ctx.config.cpsat.as_ref().unwrap().to_full_kernel_config(ctx.cpsat_scratch_budget()),
                    SsaCpsatHints {
                        zero_reserved: true,
                        alt_groups: (!ctx.alt_groups.is_empty()).then_some(ctx.alt_groups.as_slice()),
                        fixed_alt_choices: selected.as_ref().map(|choice| &choice[..]),
                        ..Default::default()
                    },
                    None,
                )
                .unwrap()
                .unwrap();
                let chosen = solve.alt_resolution.as_ref().map(|r| r.chosen[0]);
                if let Some([choice]) = selected {
                    assert_eq!(chosen, Some(choice));
                }
                if open {
                    apply_resolution(
                        &mut ctx.ops,
                        &mut ctx.vreg_def,
                        &ctx.alt_groups,
                        None,
                        &solve.cycle_assignments,
                        solve.alt_resolution.as_ref(),
                        &mut solve.schedule_constraints,
                        &mut Vec::new(),
                    )
                    .unwrap();
                } else {
                    for (op, &cycle) in ctx.ops.iter_mut().zip(&solve.cycle_assignments) {
                        op.cycle = cycle;
                    }
                }
                ctx.final_metrics.cycles = solve.makespan;
                ctx.final_decisions.const_choice_encoding = solve.const_choice_encoding;
                ctx.run_pass(&AssignAddressesPass).unwrap();
                ctx.run_pass(&LowerToOpsPass).unwrap();
                let tape = ctx.lowered_ops.unwrap();
                for header in [7, 8] {
                    for seed in [1u32, 123, 9241] {
                        let values = header + nodes + batch;
                        let mut memory: Vec<_> =
                            (0..values + batch).map(|i| (i as u32 + seed).wrapping_mul(0xA51233C9)).collect();
                        memory[4] = header as u32;
                        memory[5] = (header + nodes) as u32;
                        memory[6] = values as u32;
                        let mut expected = memory.clone();
                        for i in 0..2 {
                            expected[values + 10 + i] = if source_cut {
                                memory[header + 9 + i] ^ memory[header + SOURCE_NEW[i] as usize]
                            } else {
                                memory[values + i] ^ if warm { memory[header + NEW[i] as usize] } else { 0 }
                            };
                        }
                        if !warm {
                            expected[values + 12] = memory[values + 2] ^ memory[values + 3];
                        }
                        replay_lowered_fixture(&tape, &mut memory);
                        assert_eq!(memory, expected);
                    }
                }
                eprintln!(
                    "joint table fixture={fixture} arm={name} chosen={chosen:?} cycles={} bound={:?} status={:?} dtime={}",
                    solve.makespan,
                    solve.lb_cycles,
                    solve.status,
                    solve.solve_stats.unwrap().deterministic_time,
                );
            }
        }
    }
}
