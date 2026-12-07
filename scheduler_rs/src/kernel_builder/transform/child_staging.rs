//! Compact a private row-wise spill when only the adjacent child fields survive it.

use std::collections::{BTreeMap, HashMap};

use crate::kernel_builder::memory_contract::{benchmark, FinalRule, MemoryContract};
use crate::kernel_builder::pipeline::passes::transform::TransformOutcome;
use crate::kernel_builder::SsaProgram;
use crate::types::{Engine, MemLocation, MemOffset, MemRegion, Opcode, Operand, SsaOp, VReg, VLEN};

use super::graph::{op_reads, SsaGraph};
use super::surgery::Surgery;
use super::temporary_memory::TemporaryMemory;
use super::values::{MemoryLayout, ValueFacts};

const ORIGINAL_FIELDS: usize = 3;
const CHILD_FIELDS: usize = 2;
const RULE: &str = "compact-child-staging";

struct Site {
    start: i64,
    stores: [usize; VLEN],
    loads: [usize; ORIGINAL_FIELDS],
    children: [usize; VLEN],
}

fn location(offset: i64) -> MemLocation {
    MemLocation::block(MemRegion::Indices, offset, VLEN as u32)
}

fn nominate(program: &SsaProgram, memory: &[usize]) -> Option<(i64, [usize; VLEN], [usize; ORIGINAL_FIELDS])> {
    memory.windows(VLEN + ORIGINAL_FIELDS).find_map(|window| {
        let MemOffset::Const(start) = program.ops[window[0]].mem_loc?.offset else { return None };
        // All three region widths are ISA widths, measured at word granularity.
        start.checked_add((ORIGINAL_FIELDS * VLEN + VLEN) as i64)?;
        let (stores, loads) = window.split_at(VLEN);
        let matches = |indices: &[usize], opcode, stride| {
            indices.iter().enumerate().all(|(i, &index)| {
                let op = &program.ops[index];
                op.opcode == opcode && op.mem_loc == Some(location(start + (stride * i) as i64))
            })
        };
        (matches(stores, Opcode::Vstore, ORIGINAL_FIELDS) && matches(loads, Opcode::Vload, VLEN))
            .then(|| (start, stores.try_into().unwrap(), loads.try_into().unwrap()))
    })
}

fn changed_op(op: &SsaOp) -> bool {
    op.trace_id.is_none()
        && op.keep_live.is_none()
        && !op.live_out
        && op.produces_constant.is_none()
        && op.earliest_issue.is_none()
        && op.delta_vreg.is_none()
        && !op.packet_address_alternative
        && op.select_choice_parent.is_none()
        && op.vstore_padding == 0
        && op.fma_only_deps.is_empty()
        && op.vselect_only_deps.is_empty()
}

fn check_site(
    program: &SsaProgram,
    graph: &SsaGraph,
    (start, stores, loads): (i64, [usize; VLEN], [usize; ORIGINAL_FIELDS]),
) -> Result<Site, String> {
    let mut lanes = Vec::with_capacity(VLEN * ORIGINAL_FIELDS);
    for index in loads {
        let load = &program.ops[index];
        let dest = load.dest.ok_or("reload has no result")?;
        let parts = graph.group_lanes(dest).ok_or("reload lacks certified scalar lane aliases")?;
        let valid_parts = parts
            .iter()
            .enumerate()
            .all(|(lane, &v)| graph.def_index(v).is_none() && graph.element_of(v) == Some((dest, lane)));
        if !changed_op(load) || parts.len() != VLEN || !valid_parts {
            return Err("reload is not a plain decomposed VLOAD".into());
        }
        lanes.extend_from_slice(parts);
    }

    let mut children = Vec::with_capacity(VLEN);
    for (row, index) in stores.into_iter().enumerate() {
        let store = &program.ops[index];
        let source = store.srcs.get(1).and_then(Operand::as_vreg).ok_or("stage store lacks a payload")?;
        let root = graph.group_lanes(source).and_then(|parts| parts.get(2)).ok_or("stage store lacks a root lane")?;
        let owns_root = graph.def_index(source).is_none() || graph.element_of(*root) == Some((source, 2));
        let prior_mix = owns_root
            && program.ops[..index].iter().enumerate().any(|(i, op)| {
                op.opcode == Opcode::Xor
                    && op.engine == Engine::Alu
                    && op_reads(op).any(|v| v == *root)
                    && graph.is_live(i)
            });
        if !changed_op(store) || !prior_mix {
            return Err("the same staged root must already feed a live scalar mix before its store".into());
        }

        let left = lanes[row * ORIGINAL_FIELDS];
        let right = lanes[row * ORIGINAL_FIELDS + 1];
        let first_load = loads[row * ORIGINAL_FIELDS / VLEN];
        let second_load = loads[(row * ORIGINAL_FIELDS + 1) / VLEN];
        let mut matches = graph.readers(first_load).iter().copied().filter(|&i| {
            let op = &program.ops[i];
            op.opcode == Opcode::Select
                && op.engine == Engine::Flow
                && changed_op(op)
                && op.dest.is_some_and(|v| v.is_scalar())
                && op.srcs.len() == 3
                && op.srcs[0].as_vreg().is_some_and(|v| v.is_scalar() && !lanes.contains(&v))
                && op.srcs[1] == Operand::VReg(right)
                && op.srcs[2] == Operand::VReg(left)
                && i > second_load
        });
        let select = matches.next().ok_or("the adjacent children must feed a scalar late select")?;
        if matches.next().is_some() {
            return Err("multiple child selectors require a shared output proof".into());
        }
        children.push(select);
    }
    if loads.iter().any(|&i| graph.readers(i).iter().any(|r| !children.contains(r))) {
        return Err("the staged parent, a trailing lane, or the whole reload has another reader".into());
    }
    if loads.iter().any(|&i| program.ops[i].dest.is_some_and(|v| graph.is_kept_live(v))) {
        return Err("the original reload has a keep-live reference".into());
    }
    Ok(Site { start, stores, loads, children: children.try_into().unwrap() })
}

struct Compact {
    replacements: BTreeMap<usize, Vec<SsaOp>>,
    outputs: Vec<VReg>,
    source_outputs: Vec<VReg>,
    groups: HashMap<VReg, Vec<VReg>>,
    vreg_count: u32,
}

fn compact(program: &SsaProgram, site: &Site, indices: VReg) -> Result<Compact, String> {
    let mut next_reg = program.vreg_count;
    let mut next_id = program.ops.iter().map(|op| op.id).max().unwrap_or(0).checked_add(1).ok_or("op ID overflow")?;
    next_reg.checked_add(64).ok_or("register ID overflow")?;
    next_id.checked_add(64).ok_or("op ID overflow")?;
    let mut fresh = |vector| {
        let id = next_reg;
        next_reg += 1;
        if vector {
            VReg::vector(id)
        } else {
            VReg::scalar(id)
        }
    };
    let mut instruction = |engine, opcode, dest, args| {
        let id = next_id;
        next_id += 1;
        SsaOp::new(id, engine, opcode, dest, args)
    };
    let mut replacements = BTreeMap::new();
    let mut groups = program.vector_group_lanes.clone();
    let mut stage_addresses = [indices; VLEN];
    for (row, index) in site.stores.into_iter().enumerate() {
        let offset = site.start + (CHILD_FIELDS * row) as i64;
        let original = &program.ops[index];
        let mut ops = Vec::new();
        let address = if row == 0 {
            original.srcs[0].as_vreg().ok_or("expected original row address")?
        } else {
            let addr = fresh(false);
            ops.push(instruction(
                Engine::Flow,
                Opcode::AddImm,
                Some(addr),
                vec![Operand::VReg(indices), Operand::Imm(offset)],
            ));
            addr
        };
        stage_addresses[row] = address;
        let mut store =
            instruction(Engine::Store, Opcode::Vstore, None, vec![Operand::VReg(address), original.srcs[1].clone()]);
        store.mem_loc = Some(location(offset));
        store.source_info = original.source_info.clone();
        store.region = original.region;
        ops.push(store);
        replacements.insert(index, ops);
    }
    let mut packed_lanes = Vec::with_capacity(CHILD_FIELDS * VLEN);
    for (block, index) in site.loads.into_iter().enumerate() {
        let mut ops = Vec::new();
        if block < CHILD_FIELDS {
            let dest = fresh(true);
            let lanes: Vec<_> = (0..VLEN).map(|_| fresh(false)).collect();
            packed_lanes.extend(lanes.iter().copied());
            groups.insert(dest, lanes);
            let mut load = instruction(
                Engine::Load,
                Opcode::Vload,
                Some(dest),
                vec![Operand::VReg(stage_addresses[block * VLEN / CHILD_FIELDS])],
            );
            load.mem_loc = Some(location(site.start + (block * VLEN) as i64));
            load.source_info = program.ops[index].source_info.clone();
            load.region = program.ops[index].region;
            ops.push(load);
        }
        replacements.insert(index, ops);
    }
    let mut outputs = Vec::new();
    let mut source_outputs = Vec::new();
    for (row, index) in site.children.into_iter().enumerate() {
        let select = &program.ops[index];
        let dest = fresh(false);
        source_outputs.push(select.dest.unwrap());
        outputs.push(dest);
        replacements.insert(
            index,
            vec![instruction(
                Engine::Flow,
                Opcode::Select,
                Some(dest),
                vec![
                    select.srcs[0].clone(),
                    Operand::VReg(packed_lanes[CHILD_FIELDS * row + 1]),
                    Operand::VReg(packed_lanes[CHILD_FIELDS * row]),
                ],
            )],
        );
    }
    Ok(Compact { replacements, outputs, source_outputs, groups, vreg_count: next_reg })
}

fn prove(
    program: &SsaProgram,
    n_nodes: usize,
    batch: usize,
    contract: &MemoryContract,
) -> Result<(Site, VReg), String> {
    if !contract.rule(benchmark::INDICES).is_some_and(|r| r.final_rule == FinalRule::MayOverwrite) {
        return Err("staging requires disposable Indices memory".into());
    }
    let memory: Vec<_> = program
        .ops
        .iter()
        .enumerate()
        .filter_map(|(i, op)| {
            (op.is_memory_op() && op.mem_loc.is_some_and(|loc| loc.region == MemRegion::Indices)).then_some(i)
        })
        .collect();
    let nominated = nominate(program, &memory)
        .ok_or("no ordered stride-three VSTORE stages followed by the three staged VLOADs")?;
    let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
    let site = check_site(program, &graph, nominated)?;
    if !super::constant_proofs::authentic_constant_words(&graph, program.zero_vreg) {
        return Err("staging requires authenticated positional constant encodings".into());
    }
    let lease = TemporaryMemory::analyze_bounded(program, n_nodes, batch).map_err(|e| e.0)?;
    let effects: Vec<_> = site.stores.iter().chain(&site.loads).copied().collect();
    let extent = (VLEN - 1) * ORIGINAL_FIELDS + VLEN;
    lease.exclusive_index_staging(site.start, extent, &effects).map_err(|e| e.0)?;
    let layout = MemoryLayout::problem_with_tree(n_nodes, batch);
    let facts = ValueFacts::compute(&graph, program.zero_vreg, &layout, &[]);
    let indices = program.ops[..site.stores[0]]
        .iter()
        .filter_map(|op| op.dest)
        .find(|&v| {
            v.is_scalar() && facts.address(&graph, v).is_some_and(|a| a.word == layout.indices_word && a.offset == 0)
        })
        .ok_or("staging requires an existing ABI-relative Indices base")?;
    Ok((site, indices))
}

/// Offer either checked storage layout to a joint schedule. Each alternate
/// read stays inside the private slab. The scalar selects are the only
/// escaping outputs. The alternate source is ordered before deriving memory
/// edges, so strict RAW and WAW order also holds in a reordered schedule.
#[cfg(feature = "cpsat")]
pub(crate) fn offer(ctx: &mut crate::kernel_builder::pipeline::PipelineContext) -> usize {
    use crate::cpsat_scheduler::alt_groups::{AltGroup, AltImpl, Expansion, Optional};
    use crate::kernel_builder::emit_ssa::compute_ssa_dependencies;
    use crate::kernel_builder::memory_deps::materialize_memory_dependencies;

    if !ctx.alt_groups.is_empty() {
        return 0;
    }
    let (Some(contract), Some(nodes), Some(batch)) =
        (ctx.memory_contract.as_ref(), ctx.config.compiler.transform_n_nodes, ctx.config.compiler.transform_batch_size)
    else {
        return 0;
    };
    let program = SsaProgram {
        ops: ctx.ops.clone(),
        vreg_def: ctx.vreg_def.clone(),
        vreg_count: ctx.vreg_count,
        const_alternatives: ctx.const_alternatives.clone(),
        zero_vreg: ctx.zero_vreg,
        vector_group_lanes: ctx.vector_group_lanes.clone(),
    };
    let make_group = || -> Result<_, String> {
        Surgery::check_graph(&program, true)?;
        let (site, indices) = prove(&program, nodes, batch, &contract.contract)?;
        let Compact { replacements, outputs, source_outputs, groups, vreg_count } = compact(&program, &site, indices)?;
        if replacements.values().flatten().flat_map(op_reads).any(|v| source_outputs.contains(&v)) {
            return Err("a child selector depends on another arm's result".into());
        }
        let replacements_by_value: HashMap<_, _> =
            source_outputs.iter().copied().zip(outputs.iter().copied()).collect();
        let place_value = |v: &mut VReg| {
            if let Some(&new) = replacements_by_value.get(v) {
                *v = new;
            }
        };
        let mut projected = Vec::new();
        let mut template = Vec::new();
        let mut inline_ops = Vec::new();
        for (index, op) in program.ops.iter().enumerate() {
            if let Some(fresh) = replacements.get(&index) {
                inline_ops.push(op.id);
                for new in fresh {
                    template.push(projected.len());
                    projected.push(new.clone());
                }
            } else {
                let mut op = op.clone();
                for src in &mut op.srcs {
                    if let Operand::VReg(v) = src {
                        place_value(v);
                    }
                }
                for v in op.keep_live.iter_mut().flatten().chain(op.delta_vreg.iter_mut()) {
                    place_value(v);
                }
                projected.push(op);
            }
        }
        let mut projected_groups = groups.clone();
        for index in site.loads {
            projected_groups.remove(&program.ops[index].dest.unwrap());
        }
        for lanes in projected_groups.values_mut() {
            for lane in lanes {
                place_value(lane);
            }
        }
        // The source layout has no overlapping effects outside the checked lease.
        // Recompute data predecessors (including decomposed aliases) for the
        // alternate, while leaving every original op and constraint untouched.
        let defs = projected.iter().filter_map(|op| Some((op.dest?, op.id))).collect();
        compute_ssa_dependencies(&mut projected, &defs, program.zero_vreg, Some(&projected_groups));
        for op in &mut projected {
            op.mem_deps.clear();
        }
        materialize_memory_dependencies(&mut projected)?;
        let group = AltGroup {
            conditional_scratch_input: None,
            inline_ops,
            outputs: source_outputs.clone(),
            implementations: vec![
                AltImpl { name: "original-child-staging".into(), ops: vec![], outputs: source_outputs },
                AltImpl {
                    name: "compact-child-staging".into(),
                    ops: template.into_iter().map(|i| projected[i].clone()).collect(),
                    outputs,
                },
            ],
            address_bindings: vec![],
        };
        let expanded = Expansion::build(
            &program.ops,
            std::slice::from_ref(&group),
            &|op| op.writes_memory() || op.live_out,
            Some(&groups),
        )?;
        if expanded.ops.iter().zip(&expanded.optional).any(|(op, optional)| {
            matches!(optional, Some(Optional::Producer { .. }))
                && !(changed_op(op) && op.dest.is_some_and(|v| super::pure_cse::supported(op, v)))
        }) {
            return Err("an original arm-only dependency may have a visible effect or supply a named constant".into());
        }
        let replaced: std::collections::HashSet<_> = expanded
            .ops
            .iter()
            .zip(&expanded.optional)
            .filter_map(|(op, optional)| optional.is_some().then_some(op.id))
            .collect();
        let mut source = program.ops.clone();
        compute_ssa_dependencies(&mut source, &program.vreg_def, program.zero_vreg, Some(&program.vector_group_lanes));
        for op in &mut source {
            op.mem_deps.clear();
        }
        materialize_memory_dependencies(&mut source)?;
        for (original, checked) in program.ops.iter().zip(&source) {
            let affected = |other| replaced.contains(&original.id) || replaced.contains(&other);
            if original.dep_ids.iter().any(|id| affected(*id) && !checked.dep_ids.contains(id))
                || original.mem_deps.iter().any(|edge| affected(edge.0) && !checked.mem_deps.contains(edge))
                || original.vselect_only_deps.iter().any(|id| affected(*id) && !checked.vselect_only_deps.contains(id))
                || original.fma_only_deps.iter().any(|id| affected(*id) && !checked.fma_only_deps.contains(id))
            {
                return Err("open staging would drop an external ordering constraint".into());
            }
        }
        Ok((group, groups, vreg_count))
    };
    match make_group() {
        Ok((group, groups, vreg_count)) => {
            ctx.vreg_count = vreg_count;
            ctx.vector_group_lanes = groups;
            ctx.alt_groups.push(group);
            1
        }
        Err(reason) => {
            if ctx.config.verbose {
                eprintln!("[transform] {RULE}-choice: {reason}");
            }
            0
        }
    }
}

/// Materialize the proved compact arm before dependency construction. Default
/// compilation keeps the source region and can decline every proposed site.
pub(crate) fn apply(
    mut program: SsaProgram,
    n_nodes: usize,
    batch: usize,
    contract: &MemoryContract,
) -> Result<(SsaProgram, TransformOutcome), String> {
    Surgery::check(&program)?;
    let (site, indices) = match prove(&program, n_nodes, batch, contract) {
        Ok(site) => site,
        Err(reason) => {
            return Ok((
                program,
                TransformOutcome { summary: format!("{RULE}: {reason}"), sites: 0, refused: Some(reason) },
            ))
        }
    };
    let Compact { mut replacements, outputs, source_outputs, mut groups, vreg_count } =
        compact(&program, &site, indices)?;
    for i in site.loads {
        groups.remove(&program.ops[i].dest.unwrap());
    }
    let replacement_outputs: HashMap<_, _> = outputs.into_iter().zip(source_outputs).collect();
    let mut ops = Vec::with_capacity(program.ops.len());
    for (index, op) in program.ops.into_iter().enumerate() {
        if let Some(mut replacement) = replacements.remove(&index) {
            for new in &mut replacement {
                if let Some(&dest) = new.dest.as_ref().and_then(|v| replacement_outputs.get(v)) {
                    new.dest = Some(dest);
                }
            }
            ops.extend(replacement);
        } else {
            ops.push(op);
        }
    }
    for (i, op) in ops.iter_mut().enumerate() {
        op.id = i;
    }
    program.ops = ops;
    program.vreg_count = vreg_count;
    program.vreg_def = program.ops.iter().filter_map(|op| Some((op.dest?, op.id))).collect();
    program.vector_group_lanes = groups;
    Surgery::check(&program)?;
    Ok((
        program,
        TransformOutcome {
            summary: format!("{RULE}: eight checked child records, one fewer VLOAD"),
            sites: 1,
            refused: None,
        },
    ))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::kernel_builder::config::TransformKind;
    use crate::kernel_builder::memory_contract::benchmark::BenchmarkRegions;
    use crate::kernel_builder::pipeline::{PipelineConfig, PipelineContext, StoreContract};
    use crate::kernel_builder::transform::tests_lowered_fixture::replay_lowered_fixture;
    use crate::kernel_builder::SsaEmitContext;
    use std::sync::Arc;

    const NODES: usize = 127;
    const BATCH: usize = 64;
    const BANK: i64 = 8;

    fn fixture(external_reader: bool, root_reader: bool, retain_original_addresses: bool) -> SsaProgram {
        let mut emit = SsaEmitContext::new();
        let zero = emit.reserve_zero_vreg();
        let [tree, indices, values] = [4, 5, 6].map(|word| {
            let header = emit.emit_const_choice(word);
            emit.set_next_mem_loc(MemLocation::word(MemRegion::Header, word));
            emit.emit_load(header)
        });
        let mut records = Vec::new();
        for row in 0..VLEN {
            let offset = (row * VLEN) as i64;
            let address = emit.emit_add_imm(tree, offset);
            emit.set_next_mem_loc(MemLocation::block(MemRegion::Tree, offset, VLEN as u32));
            let payload = emit.emit_vload(address);
            let lanes = emit.decompose_vector(payload);
            let address = emit.emit_add_imm(values, row as i64);
            emit.set_next_mem_loc(MemLocation::word(MemRegion::Values, row as i64));
            let input = emit.emit_load(address);
            let mixed = emit.emit_alu(Opcode::Xor, input, lanes[2]);
            records.push((payload, mixed, address));
        }
        let mut bank_address = indices;
        let mut original_addresses = Vec::new();
        for (row, &(payload, _, _)) in records.iter().enumerate() {
            let offset = BANK + (ORIGINAL_FIELDS * row) as i64;
            let address = emit.emit_add_imm(indices, offset);
            if row == 0 {
                bank_address = address;
            }
            emit.set_next_mem_loc(location(offset));
            emit.emit_vstore(address, payload);
            original_addresses.push(address);
        }
        let mut lanes = Vec::new();
        for block in 0..ORIGINAL_FIELDS {
            let offset = BANK + (VLEN * block) as i64;
            let address = if block == 0 { bank_address } else { emit.emit_add_imm(indices, offset) };
            emit.set_next_mem_loc(location(offset));
            let vector = emit.emit_vload(address);
            lanes.extend(emit.decompose_vector(vector));
        }
        if external_reader {
            let address = emit.emit_add_imm(indices, BANK + 27);
            // Inconsistent footprint must not hide a real cross-stage reader.
            emit.set_next_mem_loc(MemLocation::word(MemRegion::Tree, 1));
            let padding = emit.emit_load(address);
            let output = emit.emit_add_imm(values, VLEN as i64);
            emit.set_next_mem_loc(MemLocation::word(MemRegion::Values, VLEN as i64));
            emit.emit_store(output, padding);
        }
        let one = emit.emit_const_choice(1);
        for (row, &(_, mixed, address)) in records.iter().enumerate() {
            let bit = emit.emit_alu(Opcode::And, mixed, one);
            let left = lanes[ORIGINAL_FIELDS * row];
            let right = lanes[ORIGINAL_FIELDS * row + 1];
            let child = emit.emit_select(bit, right, left);
            let mix_input = if root_reader { lanes[ORIGINAL_FIELDS * row + 2] } else { mixed };
            let output = emit.emit_alu(Opcode::Xor, child, mix_input);
            emit.set_next_mem_loc(MemLocation::word(MemRegion::Values, row as i64));
            emit.emit_store(address, output);
        }
        if retain_original_addresses {
            for (row, original_address) in original_addresses.into_iter().enumerate() {
                let offset = (VLEN + row) as i64;
                let output_address = emit.emit_add_imm(values, offset);
                emit.set_next_mem_loc(MemLocation::word(MemRegion::Values, offset));
                emit.emit_store(output_address, original_address);
            }
        }
        assert!(emit.zero_vreg == Some(zero));
        SsaProgram {
            ops: emit.ops,
            vreg_def: emit.vreg_def,
            vreg_count: emit.next_vreg_id,
            const_alternatives: emit.const_alternatives,
            zero_vreg: emit.zero_vreg,
            vector_group_lanes: emit.vector_group_lanes,
        }
    }

    fn context(forced: bool, retain_original_addresses: bool) -> PipelineContext {
        let mut config = PipelineConfig { verbose: false, ..Default::default() };
        config.compiler.transform_n_nodes = Some(NODES);
        config.compiler.transform_batch_size = Some(BATCH);
        if forced {
            config.compiler.transforms = vec![TransformKind::CompactChildStaging];
        }
        let mut ctx = PipelineContext::new(fixture(false, false, retain_original_addresses), config);
        ctx.memory_contract = Some(StoreContract {
            contract: benchmark::frame_preserving(),
            regions: Arc::new(BenchmarkRegions { n_nodes: NODES, batch_size: BATCH }),
        });
        ctx
    }

    fn check(ctx: &PipelineContext, retain_original_addresses: bool) {
        let tape = ctx.lowered_ops.as_ref().unwrap();
        for header in [7, 8] {
            let indices = header + NODES;
            let values = indices + BATCH;
            for seed in [3u32, 31] {
                let mut memory: Vec<_> = (0..values + BATCH)
                    .map(|i| (i as u32).wrapping_mul(317).wrapping_add(seed ^ i as u32 >> 2))
                    .collect();
                memory[4] = header as u32;
                memory[5] = indices as u32;
                memory[6] = values as u32;
                let mut expected = memory.clone();
                for row in 0..VLEN {
                    let record = header + VLEN * row;
                    let mixed = memory[values + row] ^ memory[record + 2];
                    expected[values + row] = mixed ^ memory[record + (mixed & 1) as usize];
                    if retain_original_addresses {
                        expected[values + VLEN + row] = (indices + BANK as usize + ORIGINAL_FIELDS * row) as u32;
                    }
                }
                replay_lowered_fixture(tape, &mut memory);
                assert_eq!(memory[..indices], expected[..indices]);
                assert_eq!(memory[values..], expected[values..]);
                assert_eq!(memory[indices..indices + BANK as usize], expected[indices..indices + BANK as usize]);
                let end = indices + BANK as usize + (VLEN - 1) * ORIGINAL_FIELDS + VLEN;
                assert_eq!(memory[end..values], expected[end..values]);
            }
        }
    }

    #[test]
    fn greedy_pipeline_replays_each_child_on_both_headers() {
        let mut original = context(false, false);
        let mut compact = context(true, false);
        original.run_greedy_pipeline(true).unwrap();
        compact.run_greedy_pipeline(true).unwrap();
        assert_eq!(compact.transform_sites, [(RULE.into(), 1)]);
        for ctx in [&original, &compact] {
            check(ctx, false);
        }
        let reloads = |ctx: &PipelineContext| {
            ctx.ops
                .iter()
                .filter(|op| op.reads_memory() && op.mem_loc.is_some_and(|loc| loc.region == MemRegion::Indices))
                .count()
        };
        assert_eq!(reloads(&original), 3);
        assert_eq!(reloads(&compact), 2);
    }

    #[test]
    fn refuses_noncanonical_address_constant_encodings() {
        let mut program = fixture(false, false, false);
        let header_address = program.ops.iter_mut().find(|op| op.produces_constant == Some(5)).unwrap();
        header_address.const_alternatives.as_mut().unwrap().swap(0, 1);
        let contract = benchmark::frame_preserving();
        assert!(matches!(
            prove(&program, NODES, BATCH, &contract),
            Err(reason) if reason.contains("positional constant encodings")
        ));
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn offers_checked_memory_effects_and_scratch_outputs() {
        let mut ctx = context(false, false);
        ctx.config.verbose = true;
        ctx.run_unplaced_pipeline(true).unwrap();
        assert_eq!(offer(&mut ctx), 1);
        let group = &ctx.alt_groups[0];
        assert_eq!(group.implementations.len(), 2);
        assert_eq!(group.outputs.len(), VLEN);
        assert_eq!(group.implementations[1].ops.iter().filter(|op| op.reads_memory()).count(), CHILD_FIELDS);
        assert_eq!(group.implementations[1].ops.iter().filter(|op| op.writes_memory()).count(), VLEN);

        // A scalar alias only works while its arm owns the vector definition and
        // retains the same RAW precedence used for its scratch lifetime.
        let group = &mut ctx.alt_groups[0];
        let arm = &mut group.implementations[1].ops;
        let load = arm.iter().find(|op| op.opcode == Opcode::Vload).unwrap().id;
        let reader = arm.iter_mut().find(|op| op.opcode == Opcode::Select && op.dep_ids.contains(&load)).unwrap();
        reader.dep_ids.remove(&load);
        let error = crate::cpsat_scheduler::alt_groups::Expansion::build(
            &ctx.ops,
            &ctx.alt_groups,
            &|op| op.writes_memory() || op.live_out,
            Some(&ctx.vector_group_lanes),
        )
        .unwrap_err();
        assert!(error.contains("lacks the RAW edge"), "{error}");
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn native_joint_schedule_keeps_both_layouts_and_replays() {
        use crate::kernel_builder::pipeline::CpSatPipelineConfig;
        for retain_addresses in [false, true] {
            let profile = if retain_addresses { "retained" } else { "private" };
            for arm in ["original", "forced", "open"] {
                let mut ctx = context(arm == "forced", retain_addresses);
                let mut config = CpSatPipelineConfig {
                    deterministic_time_limit: Some(1.0),
                    enable_cse_groups: false,
                    ..Default::default()
                };
                config.tuning.workers = 1;
                config.tuning.compact_child_staging = arm == "open";
                ctx.config.cpsat = Some(config);
                ctx.run_cpsat_pipeline(true).unwrap();
                if arm == "open" {
                    assert!(ctx.transform_sites.contains(&("compact-child-staging-choice".into(), 1)));
                }
                check(&ctx, retain_addresses);
                let loads = ctx
                    .ops
                    .iter()
                    .filter(|op| op.reads_memory() && op.mem_loc.is_some_and(|loc| loc.region == MemRegion::Indices))
                    .count();
                let extra = ctx.cpsat_extra.as_ref().unwrap();
                eprintln!(
                    "child-staging {profile} {arm}: {} cycles, lower bound {:?}, {loads} staging VLOADs, solve {:?}",
                    ctx.final_metrics.cycles, extra.lb_cycles, extra.solve
                );
            }
        }
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn native_guarded_flow_windows_close_both_layout_choices() {
        use crate::cpsat_scheduler::CpsatStatus;
        use crate::kernel_builder::pipeline::CpSatPipelineConfig;
        for (retained, expected, loads) in [(false, 36, 2), (true, 45, 3)] {
            let mut ctx = context(false, retained);
            ctx.config.verbose = true;
            let mut config = CpSatPipelineConfig {
                deterministic_time_limit: Some(1.0),
                enable_cse_groups: false,
                ..Default::default()
            };
            config.tuning.workers = 1;
            config.tuning.compact_child_staging = true;
            config.tuning.guarded_flow_service = true;
            ctx.config.cpsat = Some(config);
            ctx.run_cpsat_pipeline(true).unwrap();
            let extra = ctx.cpsat_extra.as_ref().unwrap();
            eprintln!(
                "guarded child-staging retained={retained}: {} cycles, bound {:?}, solve {:?}",
                ctx.final_metrics.cycles, extra.lb_cycles, extra.solve
            );
            assert_eq!(extra.solve.as_ref().unwrap().1, CpsatStatus::Optimal);
            assert_eq!(ctx.final_metrics.cycles, expected);
            assert_eq!(extra.lb_cycles, Some(expected));
            assert_eq!(
                ctx.ops
                    .iter()
                    .filter(|op| op.reads_memory() && op.mem_loc.is_some_and(|loc| loc.region == MemRegion::Indices))
                    .count(),
                loads
            );
            check(&ctx, retained);
        }
    }

    #[test]
    fn rejects_an_external_alias_even_when_the_annotation_is_disjoint() {
        let program = fixture(true, false, false);
        let Err(reason) = prove(&program, NODES, BATCH, &benchmark::frame_preserving()) else {
            panic!("accepted alias")
        };
        assert!(reason.contains("may observe or change the staging lease"), "{reason}");
    }

    #[test]
    fn rejects_a_late_reader_of_the_original_staged_root() {
        let program = fixture(false, true, false);
        let Err(reason) = prove(&program, NODES, BATCH, &benchmark::frame_preserving()) else {
            panic!("accepted root reader")
        };
        assert!(reason.contains("has another reader"), "{reason}");
    }
}
