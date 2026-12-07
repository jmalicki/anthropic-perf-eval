//! Whole-kernel alternatives for an authenticated, leased four-field packet bank.

use super::graph::SsaGraph;
use super::temporary_memory::TemporaryMemory;
use crate::cpsat_scheduler::alt_groups::{AltGroup, AltImpl};
use crate::kernel_builder::emit_ssa::compute_ssa_dependencies;
use crate::kernel_builder::memory_deps::surviving_bank_edges;
use crate::kernel_builder::pipeline::PipelineContext;
use crate::types::{Engine, MemLocation, MemOffset, Opcode, Operand, SsaOp, VReg, VLEN};
use std::collections::{BTreeSet, HashMap};

fn check_routing(ctx: &PipelineContext, index: usize, stores: &[SsaOp], p: VReg, q: VReg) -> Result<(), String> {
    let graph = SsaGraph::new(&ctx.ops, &ctx.vector_group_lanes);
    if !graph.redefined().is_empty() {
        return Err("packet bank choices require SSA".into());
    }
    let home = ctx.ops[index].mem_loc.ok_or("reload has no memory footprint")?;
    let MemOffset::Const(start) = home.offset else { return Err("nonconstant reload footprint".into()) };
    if home.width != VLEN as u32 {
        return Err("unexpected reload width".into());
    }
    let targets = |arm: usize| {
        stores[arm * VLEN..(arm + 1) * VLEN]
            .iter()
            .map(|s| s.srcs.first().and_then(Operand::as_vreg))
            .collect::<Option<Vec<_>>>()
            .ok_or("missing packet write address")
    };
    let mut selected = Vec::new();
    for arm in 1..4 {
        let words = targets(arm)?;
        let (v, _) = graph.element_of(words[0]).ok_or("missing routed vector")?;
        if graph.group_lanes(v) != Some(words.as_slice()) {
            return Err("bank address lanes changed order".into());
        }
        let op = graph.def_op(v).ok_or("missing routed address producer")?;
        let [Operand::VReg(cond), Operand::VReg(t), Operand::VReg(f)] = op.srcs.as_slice() else {
            return Err("invalid routed operands".into());
        };
        if op.opcode != Opcode::Vselect || op.engine != Engine::Flow {
            return Err("invalid routed address".into());
        }
        selected.push((v, *cond, *t, *f));
    }
    let (first, condition, bank, sink) = selected[0];
    if condition != p
        || selected[1].1 != q
        || selected[1].2 != bank
        || selected[1].3 != sink
        || selected[2].1 != q
        || selected[2].2 != first
        || selected[2].3 != sink
        || graph.group_lanes(bank) != Some(targets(0)?.as_slice())
    {
        return Err("four-field bank route changed".into());
    }
    let Some(MemLocation { region, offset: MemOffset::Pair { first: bank0, second: sink0 }, width: 1 }) =
        stores[VLEN].mem_loc
    else {
        return Err("missing conditional bank metadata".into());
    };
    if region != home.region || bank0 != start || home.may_alias(&MemLocation::block(region, sink0, VLEN as u32)) {
        return Err("overlapping four-field destinations".into());
    }
    let mut dirty = BTreeSet::new();
    for (i, store) in stores.iter().enumerate() {
        let lane = (i % VLEN) as i64;
        let mut loc = MemLocation::word(region, start + lane);
        if i >= VLEN {
            loc.offset = MemOffset::Pair { first: start + lane, second: sink0 + lane };
        }
        if store.mem_loc != Some(loc) {
            return Err("bank write footprint changed".into());
        }
        dirty.extend([start + lane, sink0 + lane]);
    }
    for op in &ctx.ops[index + 1..] {
        if dirty.is_empty() {
            break;
        }
        if op.opcode == Opcode::Pause {
            return Err("bank content observable at a pause".into());
        }
        if !op.is_memory_op() {
            continue;
        }
        let loc = op.mem_loc.ok_or("unknown memory observer")?;
        if op.writes_memory() {
            if loc.region == region && matches!(loc.offset, MemOffset::Const(_)) {
                let (lo, hi) = loc.word_range();
                dirty.retain(|offset| !(lo..hi).contains(offset));
            }
        } else if dirty.iter().any(|&word| loc.may_alias(&MemLocation::word(region, word))) {
            return Err("bank or sink content read before a covering overwrite".into());
        }
    }
    if !dirty.is_empty() {
        return Err("bank or sink lacks a covering overwrite".into());
    }
    Ok(())
}

fn bank_fields(stores: &[SsaOp]) -> Result<Vec<VReg>, String> {
    stores
        .iter()
        .map(|op| match op.srcs.as_slice() {
            [Operand::VReg(_), Operand::VReg(value)] if op.opcode == Opcode::Store => Ok(*value),
            _ => Err("invalid bank payload".into()),
        })
        .collect()
}

fn check_totality(ctx: &PipelineContext) -> Result<(), String> {
    let compiler = &ctx.config.compiler;
    let (n_nodes, batch_size) = compiler
        .transform_n_nodes
        .zip(compiler.transform_batch_size)
        .ok_or("packet payload choices require a complete benchmark layout")?;
    let mut next_vreg = ctx.vreg_count;
    let mut fresh = |vector| {
        let id = next_vreg;
        next_vreg += 1;
        if vector {
            VReg::vector(id)
        } else {
            VReg::scalar(id)
        }
    };
    let mut next_op = ctx.ops.iter().map(|op| op.id).max().ok_or("empty packet program")? + 1;
    let mut groups = ctx.vector_group_lanes.clone();
    let mut analysis = Vec::new();
    for (index, op) in ctx.ops.iter().enumerate() {
        analysis.push(op.clone());
        let Some((p, q)) = op.packet_bank_predicates else { continue };
        let (Opcode::Vload, Some(output)) = (op.opcode, op.dest) else {
            return Err("invalid marked packet reload".into());
        };
        let stores = &ctx.ops[index.checked_sub(4 * VLEN).ok_or("short bank writes")?..index];
        let fields = bank_fields(stores)?;
        check_routing(ctx, index, stores, p, q)?;
        // Keep the physical reload in the bounds proof, but derive its result
        // from the same lane choices as its authenticated preceding writes.
        analysis.last_mut().unwrap().dest = Some(fresh(true));
        let predicates = groups.entry(p).or_insert_with(|| (0..VLEN).map(|_| fresh(false)).collect()).clone();
        if predicates.len() != VLEN {
            return Err("invalid packet predicate width".into());
        }
        let mut emit = |opcode, output, srcs: [VReg; 3]| {
            analysis.push(SsaOp::new(
                next_op,
                Engine::Flow,
                opcode,
                Some(output),
                srcs.into_iter().map(Operand::VReg).collect(),
            ));
            next_op += 1;
        };
        let chosen: [VReg; 2] = std::array::from_fn(|half| {
            let pack = fresh(true);
            let lanes = (0..VLEN)
                .map(|lane| {
                    let dest = fresh(false);
                    emit(
                        Opcode::Select,
                        dest,
                        [predicates[lane], fields[(2 * half + 1) * VLEN + lane], fields[2 * half * VLEN + lane]],
                    );
                    dest
                })
                .collect();
            groups.insert(pack, lanes);
            pack
        });
        emit(Opcode::Vselect, output, [q, chosen[1], chosen[0]]);
    }
    TemporaryMemory::check_totality(&analysis, &groups, ctx.zero_vreg, n_nodes, batch_size)
        .map_err(|rejection| rejection.0)
}

pub(crate) fn offer(ctx: &mut PipelineContext, ordinal: usize, reserved: u32) -> Result<(), String> {
    if !ctx.alt_groups.is_empty() {
        return Err("packet payload choices require independent whole-kernel operations".into());
    }
    let index = ctx
        .ops
        .iter()
        .enumerate()
        .filter(|(_, op)| op.packet_bank_predicates.is_some())
        .nth(ordinal)
        .map(|(i, _)| i)
        .ok_or("missing eligible packet bank")?;
    let load = &ctx.ops[index];
    let (p, q) = load.packet_bank_predicates.ok_or("missing bank predicates")?;
    let output = load.dest.ok_or("missing packet bank output")?;
    let stores = &ctx.ops[index.checked_sub(4 * VLEN).ok_or("short bank writes")?..index];
    if load.opcode != Opcode::Vload
        || stores.iter().any(|op| {
            op.opcode != Opcode::Store || op.trace_id.is_some() || op.keep_live.is_some() || op.earliest_issue.is_some()
        })
    {
        return Err("bank stores are no longer contiguous plain writes".into());
    }
    check_routing(ctx, index, stores, p, q)?;
    let zero = ctx.zero_vreg.ok_or("missing packet copy zero")?;
    let fields = bank_fields(stores)?;
    check_totality(ctx)?;
    let inline_ops: Vec<_> = stores.iter().map(|op| op.id).chain([load.id]).collect();
    let mut next = ctx.vreg_count.max(reserved);
    let mut fresh = |vector: bool| {
        let id = next;
        next += 1;
        if vector {
            VReg::vector(id)
        } else {
            VReg::scalar(id)
        }
    };
    let predicates = if let Some(lanes) = ctx.vector_group_lanes.get(&p) {
        if lanes.len() != VLEN {
            return Err("invalid bank predicate lane count".into());
        }
        lanes.clone()
    } else {
        if !p.is_vector() || !ctx.ops.iter().any(|op| op.dest == Some(p)) {
            return Err("missing bank vector predicate".into());
        }
        let lanes: Vec<_> = (0..VLEN).map(|_| fresh(false)).collect();
        ctx.vector_group_lanes.insert(p, lanes.clone());
        lanes
    };
    let mut operation = ctx.ops.iter().map(|op| op.id).max().unwrap() + 1;
    let mut implementations = vec![AltImpl { name: "scalar bank".into(), ops: vec![], outputs: vec![output] }];
    let defs: HashMap<_, _> = ctx.ops.iter().filter_map(|op| Some((op.dest?, op.id))).collect();
    for copy in [false, true] {
        let mut arm = Vec::new();
        let mut emit = |engine, opcode, dest, values: Vec<VReg>| {
            let mut op =
                SsaOp::new(operation, engine, opcode, Some(dest), values.into_iter().map(Operand::VReg).collect());
            operation += 1;
            op.source = load.source.clone();
            op.region = load.region;
            arm.push(op);
        };
        let mut packs = Vec::new();
        for i in 0..if copy { 4 } else { 2 } {
            let pack = fresh(true);
            let mut lanes = Vec::new();
            for lane in 0..VLEN {
                let dest = fresh(false);
                if copy {
                    emit(Engine::Alu, Opcode::Add, dest, vec![fields[i * VLEN + lane], zero]);
                } else {
                    emit(
                        Engine::Flow,
                        Opcode::Select,
                        dest,
                        vec![predicates[lane], fields[(2 * i + 1) * VLEN + lane], fields[2 * i * VLEN + lane]],
                    );
                }
                lanes.push(dest);
            }
            ctx.vector_group_lanes.insert(pack, lanes);
            packs.push(pack);
        }
        if copy {
            let low = fresh(true);
            let high = fresh(true);
            emit(Engine::Flow, Opcode::Vselect, low, vec![p, packs[1], packs[0]]);
            emit(Engine::Flow, Opcode::Vselect, high, vec![p, packs[3], packs[2]]);
            packs = vec![low, high];
        }
        let dest = fresh(true);
        emit(Engine::Flow, Opcode::Vselect, dest, vec![q, packs[1], packs[0]]);
        let mut arm_defs = defs.clone();
        arm_defs.extend(arm.iter().filter_map(|op| Some((op.dest?, op.id))));
        compute_ssa_dependencies(&mut arm, &arm_defs, Some(zero), Some(&ctx.vector_group_lanes));
        implementations.push(AltImpl {
            name: if copy { "copied vectors" } else { "selected register groups" }.into(),
            ops: arm,
            outputs: vec![dest],
        });
    }
    ctx.vreg_count = next;
    // Rebuild every potentially aliasing pair before making the interval optional.
    // No mandatory observer may depend on a path through a now-absent bank.
    let compiler = &ctx.config.compiler;
    let shape = compiler.transform_n_nodes.zip(compiler.transform_batch_size).filter(|_| compiler.relax_dead_sink_waw);
    surviving_bank_edges(
        &mut ctx.ops,
        &inline_ops.iter().copied().collect(),
        shape,
        compiler.allow_ordered_store_ties,
    )?;
    ctx.alt_groups.push(AltGroup { inline_ops, outputs: vec![output], implementations, address_bindings: vec![] });
    Ok(())
}
