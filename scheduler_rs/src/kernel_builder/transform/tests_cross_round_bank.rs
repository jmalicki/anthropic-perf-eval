//! Fully paid scalar-store bank fixture. The descriptor data is the common input;
//! the experiment compares two complete ways of routing it into R7 and R9.

use crate::kernel_builder::pipeline::{PipelineConfig, PipelineContext};
use crate::kernel_builder::{SsaEmitContext, SsaProgram};
use crate::types::{Engine, MemLocation, MemOffset, MemRegion, Opcode, VReg, VLEN};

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

fn route() -> (PipelineContext, PipelineContext) {
    fn build(bank: bool) -> PipelineContext {
        let mut e = SsaEmitContext::new();
        e.reserve_zero_vreg();
        let tree = header(&mut e, 4);
        let indices = header(&mut e, 5);
        let values = header(&mut e, 6);
        let seed = load(&mut e, values, MemRegion::Values, 0);
        let payload6 = load(&mut e, tree, MemRegion::Tree, 0);
        e.set_next_mem_loc(MemLocation::block(MemRegion::Indices, 0, 8));
        e.emit_vstore(indices, payload6);
        let node6 = load(&mut e, indices, MemRegion::Indices, 0);
        let one = e.emit_const_choice(1);
        let one = e.emit_vbroadcast(one);
        let early = e.emit_valu(Opcode::And, seed, one);
        let late = e.emit_valu(Opcode::And, node6, one);
        let records: Vec<_> = (0..VLEN)
            .map(|lane| {
                let offset = 32 + 8 * lane as i64;
                let address = e.emit_add_imm(tree, offset);
                let vec = load(&mut e, address, MemRegion::Tree, offset);
                e.decompose_vector(vec)
            })
            .collect();
        let pointer7 = if bank {
            let (dest, dest_lanes) = e.fresh_vector_group();
            let (sink, sink_lanes) = e.fresh_vector_group();
            for lane in 0..VLEN {
                let off = e.emit_const_choice(lane as i64);
                let sink_off = e.emit_const_choice((VLEN + lane) as i64);
                e.emit_alu_into(Opcode::Add, indices, off, dest_lanes[lane]);
                e.emit_alu_into(Opcode::Add, indices, sink_off, sink_lanes[lane]);
            }
            let early_dest = e.emit_vselect(early, dest, sink);
            let late_dest = e.emit_vselect(late, dest, sink);
            let both_dest = e.emit_vselect(early, late_dest, sink);
            for (field, addresses) in [
                (5, dest_lanes),
                (6, e.decompose_vector(early_dest)),
                (3, e.decompose_vector(late_dest)),
                (4, e.decompose_vector(both_dest)),
            ] {
                for lane in 0..VLEN {
                    let first = lane as i64;
                    e.set_next_mem_loc(if field == 5 {
                        MemLocation::word(MemRegion::Indices, first)
                    } else {
                        MemLocation {
                            region: MemRegion::Indices,
                            offset: MemOffset::Pair { first, second: first + 8 },
                            width: 1,
                        }
                    });
                    e.emit_store(addresses[lane], records[lane][field]);
                }
            }
            load(&mut e, indices, MemRegion::Indices, 0)
        } else {
            let early = e.decompose_vector(early);
            let late = e.decompose_vector(late);
            let selected = (0..VLEN)
                .map(|lane| {
                    let low = e.emit_select(early[lane], records[lane][6], records[lane][5]);
                    let high = e.emit_select(early[lane], records[lane][4], records[lane][3]);
                    e.emit_select(late[lane], high, low)
                })
                .collect();
            vector(&mut e, selected)
        };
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
        let out = e.emit_add_imm(values, 8);
        e.set_next_mem_loc(MemLocation::block(MemRegion::Values, 8, 8));
        e.emit_vstore(out, payload9);
        context(e)
    }
    (build(false), build(true))
}

#[test]
fn stored_index_bank_materializes_the_same_pointer_for_both_consumers() {
    let (register, bank) = route();
    for (name, mut ctx) in [("register", register), ("bank", bank)] {
        ctx.run_greedy_pipeline(true).unwrap();
        let lowered = ctx.lowered_ops.as_ref().unwrap();
        for tree in [7, 8] {
            let indices = tree + 448;
            let values = indices + 32;
            for salt in [0u32, 1, 0x8000_0002] {
                let mut memory: Vec<_> =
                    (0..values + 16).map(|i| (i as u32).wrapping_mul(0x9e3779b1).wrapping_add(salt)).collect();
                memory[4] = tree as u32;
                memory[5] = indices as u32;
                memory[6] = values as u32;
                for item in 0..8 {
                    memory[values + item] = (memory[values + item] & !1) | ((item >> 1) as u32 & 1);
                    for (ordinal, field) in [5, 3, 6, 4].into_iter().enumerate() {
                        let row = (item * 5 + ordinal * 3) % 8;
                        memory[tree + 32 + 8 * item + field] = (tree + 228 - 4 * row) as u32;
                    }
                }
                let mut expected = memory.clone();
                for item in 0..8 {
                    let selector = ((memory[values + item] & 1) * 2 + (memory[tree + item] & 1)) as usize;
                    let field = [5, 3, 6, 4][selector];
                    let addr = memory[tree + 32 + 8 * item + field] as usize;
                    let node = memory[addr];
                    expected[values + item] = node;
                    expected[values + 8 + item] = memory[2 * tree + 528 + (node & 1) as usize - addr];
                }
                replay_lowered_fixture(lowered, &mut memory);
                assert_eq!(&memory[..indices], &expected[..indices]);
                assert_eq!(&memory[values..], &expected[values..]);
            }
        }
        let count = |engine| lowered.iter().filter(|op| op.engine == engine).count();
        eprintln!(
            "bank mode={name} cycles={} LOAD={} STORE={} FLOW={} VALU={} ALU={} peak={}",
            ctx.final_metrics.cycles,
            count(Engine::Load),
            count(Engine::Store),
            count(Engine::Flow),
            count(Engine::Valu),
            count(Engine::Alu),
            ctx.final_metrics.peak_live
        );
    }
}
