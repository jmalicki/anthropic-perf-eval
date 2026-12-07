//! Fully paid scalar-store bank fixture. The descriptor data is the common input;
//! the experiment compares two complete ways of routing it into R7 and R9.

use crate::kernel_builder::pipeline::{PipelineConfig, PipelineContext};
use crate::kernel_builder::{SsaEmitContext, SsaProgram};
use crate::types::{Engine, MemLocation, MemRegion, Opcode, Operand, VReg, VLEN};

use super::tests_lowered_fixture::replay_lowered_fixture;

fn vector(emit: &mut SsaEmitContext, lanes: Vec<VReg>) -> VReg {
    assert_eq!(lanes.len(), VLEN);
    let value = emit.fresh_vector();
    emit.vector_group_lanes.insert(value, lanes);
    value
}

fn header(emit: &mut SsaEmitContext, field: i64) -> VReg {
    let address = emit.emit_const_choice(field);
    emit.set_next_mem_loc(MemLocation::word(MemRegion::Header, field));
    emit.emit_load(address)
}

fn load(emit: &mut SsaEmitContext, address: VReg, region: MemRegion, start: i64) -> VReg {
    emit.set_next_mem_loc(MemLocation::block(region, start, VLEN as u32));
    emit.emit_vload(address)
}

fn context(mut e: SsaEmitContext) -> PipelineContext {
    let mut config = PipelineConfig::default();
    config.compiler.enable_valu_shift = false;
    PipelineContext::new(
        SsaProgram {
            ops: std::mem::take(&mut e.ops),
            vreg_def: e.vreg_def,
            vreg_count: e.next_vreg_id,
            const_alternatives: e.const_alternatives,
            zero_vreg: e.zero_vreg,
            vector_group_lanes: e.vector_group_lanes,
        },
        config,
    )
}

const SPREAD_ROWS: usize = 96;

fn spread_rows(emit: &mut SsaEmitContext, base: VReg, seed: VReg, rows: usize) -> Vec<(i64, VReg, VReg)> {
    if rows == 0 {
        return Vec::new();
    }

    // Four interleaved cursors let both store ports issue independent rows.
    // The output contains one eight-word row per distinct increment of the input.
    let streams = 4;
    let word_step = emit.emit_const_choice((streams * VLEN) as i64);
    let row_step = emit.emit_const_choice(streams as i64);
    let row_step = emit.emit_vbroadcast(row_step);
    let mut stores = Vec::with_capacity(rows);
    for stream in 0..streams.min(rows) {
        let offset = (2 + stream) * VLEN;
        let mut address = emit.emit_add_imm(base, offset as i64);
        let mut data = seed;
        if stream != 0 {
            let delta = emit.emit_const_choice(stream as i64);
            let delta = emit.emit_vbroadcast(delta);
            data = emit.emit_valu(Opcode::Add, seed, delta);
        }
        for row in (stream..rows).step_by(streams) {
            stores.push((((2 + row) * VLEN) as i64, address, data));
            if row + streams < rows {
                address = emit.emit_alu(Opcode::Add, address, word_step);
                data = emit.emit_valu(Opcode::Add, data, row_step);
            }
        }
    }
    stores
}

fn fixture() -> PipelineContext {
    fixture_with_spread(0)
}

fn fixture_with_spread(rows: usize) -> PipelineContext {
    let mut e = SsaEmitContext::new();
    e.reserve_zero_vreg();
    let tree = header(&mut e, 4);
    let indices = header(&mut e, 5);
    let values = header(&mut e, 6);
    let seed = load(&mut e, values, MemRegion::Values, 0);
    let spread = spread_rows(&mut e, values, seed, rows);
    let payload6 = load(&mut e, tree, MemRegion::Tree, 0);
    e.set_next_mem_loc(MemLocation::block(MemRegion::Indices, 0, 8));
    e.emit_vstore(indices, payload6);
    let node6 = load(&mut e, indices, MemRegion::Indices, 0);
    let one = e.emit_const_choice(1);
    let one = e.emit_vbroadcast(one);
    let early = e.emit_valu(Opcode::And, seed, one);
    let late = e.emit_valu(Opcode::And, node6, one);
    let offset = e.emit_const_choice(8);
    let sink = e.emit_alu(Opcode::Add, indices, offset);
    let saved_sink = load(&mut e, sink, MemRegion::Indices, 8);

    let lanes = (0..VLEN).map(|lane| e.emit_add_imm(tree, 228 - 4 * lane as i64)).collect();
    let descriptor = vector(&mut e, lanes);
    let out = e.emit_add_imm(values, 8);
    let record_addresses: Vec<_> = (0..VLEN)
        .map(|lane| {
            let offset = 32 + 8 * lane as i64;
            (offset, e.emit_add_imm(tree, offset))
        })
        .collect();
    let records: Vec<_> = record_addresses
        .into_iter()
        .map(|(offset, address)| {
            e.set_next_mem_loc(MemLocation::block(MemRegion::Tree, offset, 8));
            e.emit_vstore(address, descriptor);
            let vec = load(&mut e, address, MemRegion::Tree, offset);
            e.decompose_vector(vec)
        })
        .collect();
    let early = e.decompose_vector(early);
    let late = e.decompose_vector(late);
    let selected = (0..VLEN)
        .map(|lane| {
            let low = e.emit_select(early[lane], records[lane][6], records[lane][5]);
            let high = e.emit_select(early[lane], records[lane][4], records[lane][3]);
            e.emit_select(late[lane], high, low)
        })
        .collect();
    let pointer7 = vector(&mut e, selected);
    let seeds = e.decompose_vector(pointer7);
    let (payload7, payload7_lanes) = e.fresh_vector_group();
    for (addr, lane) in seeds.into_iter().zip(payload7_lanes) {
        e.set_next_mem_loc(MemLocation::word_in(MemRegion::Tree, 200, 229));
        e.emit_load_into(addr, lane);
    }
    let suffix = e.emit_valu(Opcode::And, payload7, one);
    let twice_base = e.emit_alu(Opcode::Add, tree, tree);
    let bias = e.emit_add_imm(twice_base, 528);
    let next_bias = e.emit_add_imm(bias, 1);
    let bias = e.emit_vbroadcast(bias);
    let next_bias = e.emit_vbroadcast(next_bias);
    let bias = e.emit_vselect(suffix, next_bias, bias);
    let pointer9 = e.emit_valu(Opcode::Sub, bias, pointer7);
    let addr9 = e.decompose_vector(pointer9);
    let (payload9, payload9_lanes) = e.fresh_vector_group();
    for (addr, lane) in addr9.into_iter().zip(payload9_lanes) {
        e.set_next_mem_loc(MemLocation::word_in(MemRegion::Tree, 300, 330));
        e.emit_load_into(addr, lane);
    }
    e.set_next_mem_loc(MemLocation::block(MemRegion::Values, 0, 8));
    e.emit_vstore(values, payload7);
    e.set_next_mem_loc(MemLocation::block(MemRegion::Values, 8, 8));
    e.emit_vstore(out, payload9);
    e.set_next_mem_loc(MemLocation::block(MemRegion::Indices, 0, 8));
    e.emit_vstore(indices, payload6);
    e.set_next_mem_loc(MemLocation::block(MemRegion::Indices, 8, 8));
    e.emit_vstore(sink, saved_sink);
    for (offset, addr, data) in spread {
        e.set_next_mem_loc(MemLocation::block(MemRegion::Values, offset, VLEN as u32));
        e.emit_vstore(addr, data);
    }
    let mut ctx = context(e);
    ctx.config.compiler.transform_n_nodes = Some(448);
    ctx.config.compiler.transform_batch_size = Some(32 + rows * VLEN);
    ctx
}

fn metrics(ctx: &PipelineContext) -> String {
    let lowered = ctx.lowered_ops.as_ref().unwrap();
    let count = |engine| lowered.iter().filter(|op| op.engine == engine).count();
    format!(
        "cycles={} LOAD={} STORE={} FLOW={} VALU={} ALU={} peak={}",
        ctx.final_metrics.cycles,
        count(Engine::Load),
        count(Engine::Store),
        count(Engine::Flow),
        count(Engine::Valu),
        count(Engine::Alu),
        ctx.final_metrics.peak_live
    )
}

fn replay(ctx: &PipelineContext) {
    replay_spread(ctx, 0);
}

fn replay_spread(ctx: &PipelineContext, rows: usize) {
    let lowered = ctx.lowered_ops.as_ref().unwrap();
    for tree in [7, 8] {
        let indices = tree + 448;
        let batch = 32 + rows * VLEN;
        let values = indices + batch;
        for salt in [0u32, 1, 0x8000_0002] {
            let mut memory: Vec<_> =
                (0..values + batch).map(|i| (i as u32).wrapping_mul(0x9e3779b1).wrapping_add(salt)).collect();
            memory[4] = tree as u32;
            memory[5] = indices as u32;
            memory[6] = values as u32;
            for item in 0..8 {
                memory[values + item] = (memory[values + item] & !1) | ((item >> 1) as u32 & 1);
            }
            let mut expected = memory.clone();
            for record in 0..8 {
                for field in 0..8 {
                    expected[tree + 32 + 8 * record + field] = (tree + 228 - 4 * field) as u32;
                }
            }
            expected[indices..indices + 8].copy_from_slice(&memory[tree..tree + 8]);
            for item in 0..8 {
                let selector = ((memory[values + item] & 1) * 2 + (memory[tree + item] & 1)) as usize;
                let field = [5, 3, 6, 4][selector];
                let addr = expected[tree + 32 + 8 * item + field] as usize;
                let node = memory[addr];
                expected[values + item] = node;
                expected[values + 8 + item] = memory[2 * tree + 528 + (node & 1) as usize - addr];
            }
            for row in 0..rows {
                for lane in 0..VLEN {
                    expected[values + (row + 2) * VLEN + lane] = memory[values + lane].wrapping_add(row as u32);
                }
            }
            replay_lowered_fixture(lowered, &mut memory);
            assert_eq!(memory, expected);
        }
    }
}

fn verify_shared_reload(ctx: &PipelineContext) {
    let graph = super::graph::SsaGraph::new(&ctx.ops, &ctx.vector_group_lanes);
    let reload = ctx
        .ops
        .iter()
        .rev()
        .find_map(|op| {
            (op.engine == Engine::Load
                && op.opcode == Opcode::Vload
                && op.mem_loc == Some(MemLocation::block(MemRegion::Indices, 0, VLEN as u32)))
            .then_some(op.dest)
            .flatten()
        })
        .unwrap();
    let mut lanes = Vec::new();
    for operation in &ctx.ops {
        if (operation.engine, operation.opcode) == (Engine::Load, Opcode::Load) {
            if let Some((source, lane)) =
                operation.srcs.first().and_then(|s| s.as_vreg()).and_then(|v| graph.element_of(v))
            {
                if source == reload {
                    lanes.push(lane);
                }
            }
        }
    }
    lanes.sort_unstable();
    assert_eq!(lanes, (0..VLEN).collect::<Vec<_>>());
    assert!(ctx.ops.iter().any(|op| op.opcode == Opcode::Sub
        && op.engine == Engine::Valu
        && op.srcs.iter().any(|s| s.as_vreg() == Some(reload))));
}

#[test]
fn native_restored_scalar_bank_both_schedules_replay() {
    greedy_control(0);
}

#[test]
fn native_scalar_bank_replays_observed_store_pressure() {
    greedy_control(SPREAD_ROWS);
}

fn greedy_control(rows: usize) {
    use crate::kernel_builder::config::TransformKind;

    for bank in [false, true] {
        let mut ctx = fixture_with_spread(rows);
        if bank {
            ctx.config.compiler.transforms.push(TransformKind::PacketGrandchildBank);
        }
        ctx.run_greedy_pipeline(true).unwrap();
        assert_eq!(
            ctx.transform_sites.iter().find(|(name, _)| name == "packet-grandchild-bank").map(|entry| entry.1),
            bank.then_some(1)
        );
        if bank {
            verify_shared_reload(&ctx);
        }
        replay_spread(&ctx, rows);
        eprintln!("restored rows={rows} bank={bank} {}", metrics(&ctx));
    }
}

#[cfg(feature = "cpsat")]
#[test]
#[ignore = "matched deterministic scheduling experiment"]
fn native_restored_scalar_bank_exact_portfolio() {
    exact_portfolio(0, true);
}

#[cfg(feature = "cpsat")]
#[test]
#[ignore = "matched deterministic scheduling experiment under store pressure"]
fn native_scalar_bank_store_pressure_exact_portfolio() {
    exact_portfolio(SPREAD_ROWS, false);
}

#[cfg(feature = "cpsat")]
fn exact_portfolio(rows: usize, prefer_bank: bool) {
    use crate::cpsat_scheduler::{ConstChoiceMode, CpsatObjective, CpsatStatus, MakespanRows};
    use crate::kernel_builder::config::TransformKind;
    use crate::kernel_builder::pipeline::CpSatPipelineConfig;

    let mut selected: Option<(bool, PipelineContext)> = None;
    let mut bounds = Vec::new();
    let mut union_bound = usize::MAX;
    let mut total_deterministic = 0.0;
    for (arm, bank) in [("original", false), ("forced", true)] {
        let mut ctx = fixture_with_spread(rows);
        if bank {
            ctx.config.compiler.transforms.push(TransformKind::PacketGrandchildBank);
        }
        let mut config =
            CpSatPipelineConfig { deterministic_time_limit: Some(16.0), force_zero_gap: true, ..Default::default() };
        config.const_choice_mode = ConstChoiceMode::ForceLoad;
        config.tuning.workers = 1;
        config.tuning.interleave_search = true;
        config.tuning.makespan_rows = MakespanRows::Static;
        config.tuning.random_seed = Some(0);
        config.tuning.objective = CpsatObjective::Makespan;
        if rows != 0 {
            config.tuning.horizon_at_least_num_ops = false;
            config.tuning.horizon_at_least_max_latency_path = false;
            config.tuning.subsolvers = vec!["default_lp".into(), "reduced_costs".into()];
        }
        ctx.config.cpsat = Some(config);
        ctx.run_cpsat_pipeline(true).unwrap();
        assert_eq!(
            ctx.transform_sites.iter().find(|(name, _)| name == "packet-grandchild-bank").map(|entry| entry.1),
            bank.then_some(1)
        );
        if bank {
            verify_shared_reload(&ctx);
        }
        replay_spread(&ctx, rows);
        let extra = ctx.cpsat_extra.as_ref().unwrap();
        let (stats, status) = extra.solve.as_ref().unwrap();
        assert!(matches!(status, CpsatStatus::Optimal | CpsatStatus::Feasible));
        let bound = extra.lb_cycles.unwrap();
        union_bound = union_bound.min(bound);
        total_deterministic += stats.deterministic_time;
        eprintln!(
            "{arm}: {} bound={bound} status={status:?} deterministic={}",
            metrics(&ctx),
            stats.deterministic_time
        );
        bounds.push(bound);
        if selected.as_ref().is_none_or(|(_, prev)| ctx.final_metrics.cycles < prev.final_metrics.cycles) {
            selected = Some((bank, ctx));
        }
    }
    let (bank, selected) = selected.unwrap();
    replay_spread(&selected, rows);
    eprintln!(
        "open: {} bound={union_bound} selected_bank={bank} deterministic={total_deterministic}",
        metrics(&selected)
    );
    let other_bound = if bank { bounds[0] } else { bounds[1] };
    assert!(selected.final_metrics.cycles < other_bound);
    assert_eq!(bank, prefer_bank);
    assert_eq!(union_bound, selected.final_metrics.cycles);
}

#[test]
fn native_scalar_bank_refuses_if_sink_is_not_restored() {
    use crate::kernel_builder::config::TransformKind;

    let mut ctx = fixture();
    assert_eq!(ctx.ops.pop().unwrap().opcode, Opcode::Vstore);
    ctx.config.compiler.transforms.push(TransformKind::PacketGrandchildBank);
    ctx.run_greedy_pipeline(true).unwrap();
    assert_eq!(ctx.transform_sites.iter().find(|(name, _)| name == "packet-grandchild-bank").unwrap().1, 0);
    replay(&ctx);
}

#[test]
fn native_scalar_bank_accepts_resident_header_lanes_and_the_reserved_zero_comparison() {
    use crate::kernel_builder::config::TransformKind;

    let mut ctx = fixture();
    let zero = Operand::VReg(ctx.zero_vreg.unwrap());
    let one = ctx.ops.iter_mut().find(|op| op.opcode == Opcode::Vbroadcast).unwrap();
    one.opcode = Opcode::Eq;
    one.srcs = vec![zero.clone(), zero];
    ctx.config.compiler.transforms = vec![TransformKind::HeaderRead, TransformKind::PacketGrandchildBank];
    ctx.run_greedy_pipeline(true).unwrap();
    assert_eq!(ctx.transform_sites.iter().find(|(name, _)| name == "packet-grandchild-bank").unwrap().1, 1);
    verify_shared_reload(&ctx);
    replay(&ctx);
}

#[test]
fn scalar_bank_does_not_trust_a_counterfeit_alu_constant_encoding() {
    use crate::kernel_builder::config::TransformKind;
    use crate::types::{ConstEncoding, SsaOp};

    let mut ctx = fixture();
    assert_eq!(ctx.ops.iter().find(|op| op.produces_constant == Some(8)).unwrap().opcode, Opcode::ConstChoice,);
    for value in [2, 3] {
        let dest = VReg::scalar(ctx.vreg_count);
        ctx.vreg_count += 1;
        let mut op = SsaOp::new(ctx.ops.len(), Engine::Load, Opcode::Const, Some(dest), vec![Operand::Imm(value)]);
        op.produces_constant = Some(value);
        ctx.ops.insert(0, op);
    }
    let eight = ctx.ops.iter_mut().find(|op| op.produces_constant == Some(8)).unwrap();
    eight.const_alternatives.as_mut().unwrap().push(ConstEncoding::Add { a_value: 2, b_value: 3 });
    ctx.config.compiler.transforms.push(TransformKind::PacketGrandchildBank);
    ctx.run_greedy_pipeline(true).unwrap();
    assert_eq!(ctx.transform_sites.iter().find(|(name, _)| name == "packet-grandchild-bank").unwrap().1, 0);
    replay(&ctx);
}

#[test]
fn scalar_bank_requires_authentic_vector_constant_forms() {
    use crate::kernel_builder::config::TransformKind;
    use crate::types::VecConstEncoding;

    let mut ctx = fixture();
    let bias = ctx.ops.iter_mut().filter(|op| op.opcode == Opcode::Vbroadcast).nth(1).unwrap();
    bias.vector_const_alternatives = Some(vec![VecConstEncoding::Broadcast, VecConstEncoding::Ones]);
    ctx.config.compiler.transforms.push(TransformKind::PacketGrandchildBank);
    ctx.run_greedy_pipeline(true).unwrap();
    assert_eq!(ctx.transform_sites.iter().find(|(name, _)| name == "packet-grandchild-bank").unwrap().1, 0);
    replay(&ctx);
}

#[test]
fn scalar_bank_rejects_a_counterfeit_tag_named_only_by_the_rewrite() {
    use crate::kernel_builder::config::TransformKind;
    use crate::types::SsaOp;

    let mut ctx = fixture();
    assert!(ctx.ops.iter().all(|op| op.produces_constant != Some(2)));
    let dest = VReg::scalar(ctx.vreg_count);
    ctx.vreg_count += 1;
    let mut op = SsaOp::new(ctx.ops.len(), Engine::Load, Opcode::Const, Some(dest), vec![Operand::Imm(7)]);
    op.produces_constant = Some(2);
    ctx.vreg_def.insert(dest, op.id);
    ctx.ops.insert(0, op);
    // A real earlier store keeps the producer present. The fixture's
    // original R6 store still supplies the same data for the first read.
    let location = MemLocation::block(MemRegion::Indices, 0, VLEN as u32);
    let overwrite = ctx.ops.iter().position(|op| op.opcode == Opcode::Vstore && op.mem_loc == Some(location)).unwrap();
    let address = ctx.ops[overwrite].srcs[0].clone();
    let mut use_tag = SsaOp::new(ctx.ops.len(), Engine::Store, Opcode::Store, None, vec![address, Operand::VReg(dest)]);
    use_tag.mem_loc = Some(MemLocation::word(MemRegion::Indices, 0));
    ctx.ops.insert(overwrite, use_tag);
    ctx.config.compiler.transforms.push(TransformKind::PacketGrandchildBank);
    ctx.run_greedy_pipeline(true).unwrap();
    assert_eq!(ctx.transform_sites.iter().find(|(name, _)| name == "packet-grandchild-bank").unwrap().1, 0);
    replay(&ctx);
}

#[test]
fn selected_payload_bank_releases_scalar_stores() {
    use crate::kernel_builder::config::TransformKind;
    for rows in [0, SPREAD_ROWS] {
        let mut counts = Vec::new();
        for (groups, register) in [(0, 0), (1, 0), (0, 1)] {
            let mut ctx = fixture_with_spread(rows);
            ctx.config.compiler.transforms.push(TransformKind::PacketGrandchildBank);
            ctx.config.compiler.packet_bank_payload_select_groups = (0..groups).collect();
            ctx.config.compiler.packet_bank_register_select_groups = (0..register).collect();
            ctx.run_greedy_pipeline(true).unwrap();
            if register == 0 {
                verify_shared_reload(&ctx);
            }
            replay_spread(&ctx, rows);
            let ops = ctx.lowered_ops.as_ref().unwrap();
            let count = |engine| ops.iter().filter(|op| op.engine == engine).count();
            counts.push((count(Engine::Store), count(Engine::Alu) + 8 * count(Engine::Valu), count(Engine::Flow)));
            eprintln!("selected payload groups={groups} register={register} rows={rows} {}", metrics(&ctx));
        }
        assert_eq!(counts[0].0, counts[1].0 + 16);
        assert_eq!(counts[0].1, counts[1].1);
        assert_eq!(counts[0].2 + 14, counts[1].2);
        assert_eq!(counts[0].0, counts[2].0 + 32);
    }
}

#[cfg(feature = "cpsat")]
#[test]
#[ignore = "matched deterministic source comparison"]
fn matched_scalar_payload_bank_routes() {
    use crate::cpsat_scheduler::{ConstChoiceMode, CpsatObjective, MakespanRows};
    use crate::kernel_builder::config::TransformKind;
    use crate::kernel_builder::pipeline::CpSatPipelineConfig;

    for rows in [0, SPREAD_ROWS] {
        for (memory, register, joint) in [(0, 0, false), (1, 0, false), (0, 1, false), (0, 0, true)] {
            let mut ctx = fixture_with_spread(rows);
            ctx.config.compiler.transforms.push(TransformKind::PacketGrandchildBank);
            ctx.config.compiler.packet_bank_payload_select_groups = (0..memory).collect();
            ctx.config.compiler.packet_bank_register_select_groups = (0..register).collect();
            let mut config = CpSatPipelineConfig {
                deterministic_time_limit: Some(2.0),
                force_zero_gap: true,
                const_choice_mode: ConstChoiceMode::ForceLoad,
                ..Default::default()
            };
            config.tuning.packet_payload_choice = joint.then_some(0);
            config.tuning.workers = 1;
            config.tuning.random_seed = Some(0);
            config.tuning.objective = CpsatObjective::Makespan;
            config.tuning.makespan_rows = if joint { MakespanRows::Floor } else { MakespanRows::Static };
            config.tuning.greedy_alap_slack = None;
            ctx.config.cpsat = Some(config);
            ctx.run_cpsat_pipeline(true).unwrap();
            replay_spread(&ctx, rows);
            let extra = ctx.cpsat_extra.as_ref().unwrap();
            let (stats, status) = extra.solve.as_ref().unwrap();
            eprintln!(
                "arm memory={memory} register={register} joint={joint} spread={rows} {} bound={:?} {status:?} dtime={}",
                metrics(&ctx),
                extra.lb_cycles,
                stats.deterministic_time
            );
        }
    }
}

#[test]
fn packet_payload_route_refuses_unavailable_and_overlapping_ordinals() {
    use crate::kernel_builder::config::TransformKind;
    for (memory, registers) in [(vec![1], vec![]), (vec![0], vec![0]), (vec![], vec![0, 0])] {
        let mut ctx = fixture_with_spread(0);
        ctx.config.compiler.transforms.push(TransformKind::PacketGrandchildBank);
        ctx.config.compiler.packet_bank_payload_select_groups = memory;
        ctx.config.compiler.packet_bank_register_select_groups = registers;
        let reason = ctx.run_greedy_pipeline(true).unwrap_err();
        assert!(reason.contains("ordinal"), "{reason}");
    }
}

#[cfg(feature = "cpsat")]
#[test]
fn packet_payload_offer_rejects_faults_added_after_the_bank_lease() {
    use crate::kernel_builder::config::TransformKind;
    use crate::types::SsaOp;

    for memory_fault in [false, true] {
        let mut ctx = fixture();
        ctx.config.compiler.transforms.push(TransformKind::PacketGrandchildBank);
        ctx.run_greedy_pipeline(true).unwrap();
        let reload = ctx.ops.iter().position(|op| op.packet_bank_predicates.is_some()).unwrap();
        let id = ctx.ops.iter().map(|op| op.id).max().unwrap() + 1;
        let dest = VReg::scalar(ctx.vreg_count);
        ctx.vreg_count += 1;
        if memory_fault {
            let mut load = SsaOp::new(
                id + 1,
                Engine::Load,
                Opcode::Load,
                Some(VReg::scalar(ctx.vreg_count)),
                vec![Operand::VReg(dest)],
            );
            ctx.vreg_count += 1;
            // A nominally disjoint footprint cannot prove the physical address.
            load.mem_loc = Some(MemLocation::word(MemRegion::Tree, 4000));
            let pointer = SsaOp::new(id, Engine::Load, Opcode::Const, Some(dest), vec![Operand::Imm(4000)]);
            ctx.ops.splice(reload + 1..reload + 1, [pointer, load]);
        } else {
            let zero = Operand::VReg(ctx.zero_vreg.unwrap());
            let div = SsaOp::new(id, Engine::Alu, Opcode::Div, Some(dest), vec![zero.clone(), zero]);
            ctx.ops.insert(reload + 1, div);
        }
        let reason = super::packet_payload_choice::offer(&mut ctx, 0, 0).unwrap_err();
        let expected =
            if memory_fault { "may access memory out of bounds" } else { "may stop before a temporary restore" };
        assert!(reason.contains(expected), "{reason}");
        assert!(ctx.alt_groups.is_empty());
    }
}

#[cfg(feature = "cpsat")]
#[test]
fn packet_payload_offer_checks_actual_observers_and_exact_restores() {
    use crate::kernel_builder::config::TransformKind;
    use crate::types::{MemOffset, SsaOp};

    for add_observer in [true, false] {
        let mut ctx = fixture();
        ctx.config.compiler.transforms.push(TransformKind::PacketGrandchildBank);
        ctx.run_greedy_pipeline(true).unwrap();
        let reload = ctx.ops.iter().position(|op| op.packet_bank_predicates.is_some()).unwrap();
        if add_observer {
            let ptr = ctx.ops[reload].srcs[0].clone();
            let id = ctx.ops.iter().map(|op| op.id).max().unwrap() + 1;
            let mut reader = SsaOp::new(id, Engine::Load, Opcode::Load, Some(VReg::scalar(ctx.vreg_count)), vec![ptr]);
            ctx.vreg_count += 1;
            // View the actual bank while disguising the metadata as disjoint.
            reader.mem_loc = Some(MemLocation::word(MemRegion::Tree, 0));
            ctx.ops.insert(reload + 1, reader);
        } else {
            let first_routed_store = &ctx.ops[reload - 3 * VLEN];
            let loc = first_routed_store.mem_loc.unwrap();
            let MemOffset::Pair { second, .. } = loc.offset else { panic!("expected routed bank STORE") };
            let sink = MemLocation::block(loc.region, second, VLEN as u32);
            let restore =
                ctx.ops.iter().rposition(|op| op.opcode == Opcode::Vstore && op.mem_loc == Some(sink)).unwrap();
            let other = ctx
                .ops
                .iter()
                .find(|op| {
                    op.opcode == Opcode::Vstore
                        && op.mem_loc == Some(MemLocation::block(MemRegion::Values, 0, VLEN as u32))
                })
                .unwrap();
            ctx.ops[restore].srcs[0] = other.srcs[0].clone();
        }
        let reason = super::packet_payload_choice::offer(&mut ctx, 0, 0).unwrap_err();
        let expected =
            if add_observer { "unauthenticated packet bank footprint" } else { "lacks a definite physical restore" };
        assert!(reason.contains(expected), "{reason}");
        assert!(ctx.alt_groups.is_empty());
    }
}

#[cfg(feature = "cpsat")]
#[test]
fn packet_payload_offer_preserves_independently_observed_reload() {
    use crate::kernel_builder::config::TransformKind;

    let mut ctx = fixture();
    ctx.config.compiler.transforms.push(TransformKind::PacketGrandchildBank);
    ctx.run_greedy_pipeline(true).unwrap();
    let reload = ctx.ops.iter_mut().find(|op| op.packet_bank_predicates.is_some()).unwrap();
    reload.trace_id = Some("the bank reload is observable".into());
    let reason = super::packet_payload_choice::offer(&mut ctx, 0, 0).unwrap_err();
    assert!(reason.contains("independent observation"), "{reason}");
    assert!(ctx.alt_groups.is_empty());
}

#[cfg(feature = "cpsat")]
#[test]
#[ignore = "matched native packed XOR choice controls"]
fn matched_packed_xor_register_choice_late_common() {
    check_packed_xor_register_choice(false);
}

#[cfg(feature = "cpsat")]
#[test]
#[ignore = "matched native packed XOR choice controls"]
fn matched_packed_xor_register_choice_late_predicate() {
    check_packed_xor_register_choice(true);
}

#[cfg(feature = "cpsat")]
fn packed_xor_register_fixture(late_predicate: bool, packet_source: bool) -> PipelineContext {
    let mut e = SsaEmitContext::new();
    e.reserve_zero_vreg();
    let input = header(&mut e, 4);
    let output = header(&mut e, 6);
    let a = load(&mut e, input, MemRegion::Tree, 0);
    let b = load(&mut e, output, MemRegion::Values, 0);
    let one = e.emit_const_choice(1);
    let one = e.emit_vbroadcast(one);
    let mut chain = b;
    for _ in 0..16 {
        chain = e.emit_valu(Opcode::Add, chain, a);
    }
    let predicate = e.emit_valu(Opcode::And, if late_predicate { chain } else { b }, one);
    let a_lanes = e.decompose_vector(a);
    let a_lanes = if packet_source {
        let packets = std::array::from_fn(|_| load(&mut e, input, MemRegion::Tree, 0));
        let views = packets.map(|v| e.decompose_vector(v));
        let observed = e.emit_demanded_packet_select(predicate, packets, 0, false);
        let kept = e.decompose_vector(observed)[0];
        e.set_next_mem_loc(MemLocation::word(MemRegion::Values, 0));
        e.emit_store(output, kept);
        let mut fields = a_lanes;
        fields[1] = views[0][0]; // A surviving field: scalar XOR can read it; scalar FLOW cannot.
        fields
    } else {
        a_lanes
    };
    let b_lanes = e.decompose_vector(b);
    let common = if late_predicate { b_lanes.clone() } else { e.decompose_vector(chain) };
    let mut arms = Vec::new();
    for fields in [&a_lanes, &b_lanes] {
        let (pack, lanes) = e.fresh_vector_group();
        for i in 0..VLEN {
            e.emit_alu_into(Opcode::Xor, common[i], fields[(i + 1) % VLEN], lanes[i]);
        }
        arms.push(pack);
    }
    let result = e.emit_select_choice(predicate, arms[0], arms[1]);
    e.set_next_mem_loc(MemLocation::block(MemRegion::Values, 0, 8));
    e.emit_vstore(output, result);
    context(e)
}

#[cfg(feature = "cpsat")]
#[test]
fn packed_xor_choice_rejects_unaligned_lanes_or_an_unproved_fma_predicate() {
    use crate::cpsat_scheduler::SelectChoiceMode;
    let offer =
        |ctx: &mut PipelineContext| super::packed_xor_choice::offer(ctx, 0, &mut vec![], SelectChoiceMode::Optimize);
    let mut control = packed_xor_register_fixture(false, false);
    offer(&mut control).unwrap();
    let mut malformed = packed_xor_register_fixture(false, false);
    let predicate = malformed.ops.iter_mut().find(|op| op.opcode == Opcode::And).unwrap();
    predicate.opcode = Opcode::Or;
    assert!(offer(&mut malformed).unwrap_err().contains("proven bit"));
    let mut misaligned = packed_xor_register_fixture(false, false);
    let select = misaligned.ops.iter().find(|op| op.opcode == Opcode::SelectChoice).unwrap();
    let upper = select.srcs[1].as_vreg().unwrap();
    misaligned.vector_group_lanes.get_mut(&upper).unwrap().swap(0, 1);
    assert!(offer(&mut misaligned).unwrap_err().contains("missing eligible"));
}

#[cfg(feature = "cpsat")]
#[test]
fn packed_xor_preserves_packet_ownership_and_conditional_order() {
    use crate::cpsat_scheduler::SelectChoiceMode;
    let offer =
        |ctx: &mut PipelineContext| super::packed_xor_choice::offer(ctx, 0, &mut vec![], SelectChoiceMode::Optimize);
    let mut packet = packed_xor_register_fixture(false, true);
    crate::kernel_builder::packet_select::scratch_edges(&packet.ops, &packet.vector_group_lanes).unwrap();
    assert!(offer(&mut packet).unwrap_err().contains("missing eligible"));

    for fault in 0..4 {
        let mut ctx = packed_xor_register_fixture(false, false);
        let site = ctx.ops.iter().position(|op| op.opcode == Opcode::SelectChoice).unwrap();
        let xor = ctx.ops.iter().position(|op| op.opcode == Opcode::Xor).unwrap();
        let xor_id = ctx.ops[xor].id;
        let upper = ctx.ops[site].srcs[1].as_vreg().unwrap();
        match fault {
            0 => ctx.ops[site].live_out = true,
            1 => {
                // Giving the assembled arm a vector definition changes the source of its words.
                let mut def = ctx.ops.iter().find(|op| op.opcode == Opcode::Vbroadcast).unwrap().clone();
                def.id = ctx.ops.iter().map(|op| op.id).max().unwrap() + 1;
                def.dest = Some(upper);
                ctx.ops.insert(xor, def);
            }
            2 => {
                ctx.ops.last_mut().unwrap().vselect_only_deps.insert(xor_id);
            }
            _ => {
                ctx.ops[xor].fma_only_deps.insert(0);
            }
        }
        assert!(offer(&mut ctx).is_err());
        assert!(ctx.alt_groups.is_empty());
    }
}

#[cfg(feature = "cpsat")]
fn check_packed_xor_register_choice(late_predicate: bool) {
    use crate::cpsat_scheduler::{ConstChoiceMode, CpsatObjective, MakespanRows};
    use crate::kernel_builder::pipeline::CpSatPipelineConfig;
    let mut ctx = packed_xor_register_fixture(late_predicate, false);
    let mut cfg = CpSatPipelineConfig {
        deterministic_time_limit: Some(2.0),
        force_zero_gap: true,
        const_choice_mode: ConstChoiceMode::ForceLoad,
        ..Default::default()
    };
    cfg.tuning.workers = 1;
    cfg.tuning.random_seed = Some(0);
    cfg.tuning.greedy_alap_slack = None;
    cfg.tuning.objective = CpsatObjective::Makespan;
    cfg.tuning.makespan_rows = MakespanRows::Floor;
    cfg.tuning.packed_xor_choice = Some(0);
    ctx.config.cpsat = Some(cfg);
    ctx.run_cpsat_pipeline(true).unwrap();
    for tree in [7usize, 8] {
        for salt in [17u32, 0x9000_0052] {
            let mut memory: Vec<_> = (0..96u32).map(|x| x.wrapping_mul(0x9e3779b1).wrapping_add(salt)).collect();
            memory[4] = tree as u32;
            memory[5] = 40;
            memory[6] = 64;
            let mut expected = memory.clone();
            for i in 0..VLEN {
                let chain = memory[64 + i].wrapping_add(memory[tree + i].wrapping_mul(16));
                let pred = if late_predicate { chain } else { memory[64 + i] };
                let common = if late_predicate { memory[64 + i] } else { chain };
                expected[64 + i] = common ^ memory[(if pred & 1 != 0 { tree } else { 64 }) + (i + 1) % VLEN];
            }
            replay_lowered_fixture(ctx.lowered_ops.as_ref().unwrap(), &mut memory);
            assert_eq!(memory, expected);
        }
    }
    eprintln!(
        "late_predicate={late_predicate} {} bound={:?}",
        metrics(&ctx),
        ctx.cpsat_extra.as_ref().unwrap().lb_cycles
    );
}
