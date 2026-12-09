//! Experimental full-width vector materialization in a saved and restored Tree block.
//!
//! The archive fixture chooses the block and broadcast. Every original overlapping
//! access is ordered around the temporary lease. The rest of the model sees real
//! LOAD, STORE and scratch intervals, including the preserved eight input words.
//! This is a single-lease experiment. Offering overlapping leases together would
//! require ordering their optional effects against one another.

use super::super::SsaProgram;
use super::graph::SsaGraph;
use super::surgery::Surgery;
use super::temporary_memory::TemporaryMemory;
use super::values::{Address, MemoryLayout, ValueFacts};
use crate::cpsat_scheduler::alt_groups::{AltGroup, AltImpl};
use crate::types::{Engine, MemLocation, MemRegion, Opcode, Operand, SsaOp, VReg, VLEN};

pub(super) fn offer(
    program: &mut SsaProgram,
    shape: (usize, usize),
    site: usize,
    offset: i64,
) -> Result<AltGroup, String> {
    Surgery::check_graph(program, true)?;
    let width = VLEN as i64;
    let nodes = i64::try_from(shape.0).map_err(|_| "Tree length exceeds address space")?;
    if offset < 0 || !offset.checked_add(width).is_some_and(|end| end <= nodes) {
        return Err("uniform bank must be fully within Tree on both layouts".into());
    }
    let op = program.ops.get(site).ok_or("missing broadcast")?;
    let [Operand::VReg(source)] = op.srcs.as_slice() else {
        return Err("uniform bank requires a plain broadcast".into());
    };
    let output = op.dest.filter(|dest| dest.is_vector()).ok_or("broadcast must define a vector")?;
    if op.engine != Engine::Valu
        || op.opcode != Opcode::Vbroadcast
        || !source.is_scalar()
        || op.keep_live.is_some()
        || op.live_out
        || !op.fma_only_deps.is_empty()
        || !op.mem_deps.is_empty()
        || !op.vselect_only_deps.is_empty()
        || program.ops.iter().any(|op| op.trace_id.is_some() || op.opcode == Opcode::DebugPrint)
    {
        return Err("unsupported or observed broadcast".into());
    }
    let inline = op.id;
    let input_dependencies = op.dep_ids.clone();
    let minimum_issue = op.earliest_issue;
    if program.ops.iter().any(|op| {
        op.keep_live.as_ref().is_some_and(|regs| regs.contains(&output))
            || op.delta_vreg == Some(output)
            || op.fma_only_deps.contains(&inline)
            || op.vselect_only_deps.contains(&inline)
            || op.mem_deps.iter().any(|&(id, _)| id == inline)
    }) {
        return Err("unsupported external use of broadcast".into());
    }
    let proof = TemporaryMemory::analyze_bounded(program, shape.0, shape.1).map_err(|error| error.0)?;
    let (earlier, later) = proof.reversible_tree(offset, site)?;
    let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
    let layout = MemoryLayout::problem_with_tree(shape.0, shape.1);
    let facts = ValueFacts::compute(&graph, program.zero_vreg, &layout, &[]);
    let (base, base_def) = program.ops[..site]
        .iter()
        .find_map(|op| {
            let dest = op.dest.filter(|dest| dest.is_scalar())?;
            (facts.address(&graph, dest) == Some(Address { word: layout.tree_word, offset: 0 }))
                .then_some((dest, op.id))
        })
        .ok_or("no existing Tree pointer")?;
    let mut next_id = program.ops.iter().map(|op| op.id).max().unwrap_or(0).checked_add(1).ok_or("op IDs overflow")?;
    next_id.checked_add(2 * VLEN + 3).ok_or("op IDs overflow")?;
    let mut next_reg = program.vreg_count;
    next_reg.checked_add((VLEN + 2) as u32).ok_or("VReg IDs overflow")?;
    let mut template = Vec::new();
    let mut build = |engine, opcode, dest, srcs, location, dependencies: &[usize]| {
        let mut new = SsaOp::new(next_id, engine, opcode, dest, srcs);
        new.mem_loc = location;
        new.dep_ids.extend(dependencies);
        next_id += 1;
        template.push(new);
        next_id - 1
    };
    let fresh = |vec, next_reg: &mut u32| {
        let id = *next_reg;
        *next_reg += 1;
        if vec {
            VReg::vector(id)
        } else {
            VReg::scalar(id)
        }
    };
    let make_footprint = |word, width| MemLocation::block(MemRegion::Tree, word, width);
    let bank: Vec<_> = (offset..offset + width)
        .map(|word| {
            if word == 0 {
                return (base, base_def);
            }
            let reg = fresh(false, &mut next_reg);
            let def = build(
                Engine::Flow,
                Opcode::AddImm,
                Some(reg),
                vec![Operand::VReg(base), Operand::Imm(word)],
                None,
                &[base_def],
            );
            (reg, def)
        })
        .collect();
    let [base, ..] = bank.as_slice() else { unreachable!() };
    let backup = fresh(true, &mut next_reg);
    let backup_dependencies: Vec<_> =
        std::iter::once(base.1).chain(earlier.into_iter().map(|index| program.ops[index].id)).collect();
    let bank_footprint = Some(make_footprint(offset, VLEN as u32));
    let save = build(
        Engine::Load,
        Opcode::Vload,
        Some(backup),
        vec![Operand::VReg(base.0)],
        bank_footprint,
        &backup_dependencies,
    );
    let clones: Vec<_> = bank
        .iter()
        .enumerate()
        .map(|(lane, &(addr, def))| {
            let dependencies: Vec<_> = [def, save].into_iter().chain(input_dependencies.iter().copied()).collect();
            build(
                Engine::Store,
                Opcode::Store,
                None,
                vec![Operand::VReg(addr), Operand::VReg(*source)],
                Some(make_footprint(offset + lane as i64, 1)),
                &dependencies,
            )
        })
        .collect();
    let result = fresh(true, &mut next_reg);
    let reload = build(Engine::Load, Opcode::Vload, Some(result), vec![Operand::VReg(base.0)], bank_footprint, &clones);
    // A strict edge simplifies the order proof; machine WAR could use the same tick.
    let restore = build(
        Engine::Store,
        Opcode::Vstore,
        None,
        vec![Operand::VReg(base.0), Operand::VReg(backup)],
        bank_footprint,
        &[reload],
    );
    template.iter_mut().find(|op| op.id == reload).unwrap().earliest_issue = minimum_issue;
    // Expansion follows ordinary value uses automatically. Explicit ordering
    // users without a value operand also need the chosen materialization.
    for consumer in &mut program.ops {
        if consumer.dep_ids.contains(&inline) {
            consumer.dep_ids.insert(reload);
        }
    }
    for index in later {
        program.ops[index].dep_ids.insert(restore);
    }
    program.vreg_count = next_reg;
    Ok(AltGroup {
        inline_ops: vec![inline],
        outputs: vec![output],
        implementations: vec![
            AltImpl { name: "vbroadcast".into(), ops: vec![], outputs: vec![output] },
            AltImpl { name: "reversible-tree-bank".into(), ops: template, outputs: vec![result] },
        ],
        address_bindings: vec![],
        conditional_scratch_input: None,
    })
}

mod tests {
    use super::*;
    use crate::address_assign::{assign_addresses, lower_ssa_ops, verify_no_address_conflicts, AddressAssignConfig};
    use crate::cpsat_scheduler::alt_groups::apply_resolution;
    use crate::cpsat_scheduler::{
        schedule_ssa_cpsat, CpsatObjective, CpsatStatus, CpsatTuning, SsaCpsatConfig, SsaCpsatHints,
    };
    use crate::kernel_builder::emit_ssa::compute_ssa_dependencies;
    use crate::kernel_builder::memory_contract::{
        benchmark::{self, BenchmarkRegions},
        check_store_legality,
    };
    use crate::kernel_builder::memory_deps::materialize_memory_dependencies;
    use crate::kernel_builder::transform::{
        interp, tests::clone_program, tests_lowered_fixture::replay_lowered_fixture,
    };
    use crate::kernel_builder::SsaEmitContext;

    const NODES: usize = 63;
    const BATCH: usize = 16;
    const SHAPE: (usize, usize) = (NODES, BATCH);
    const BANK: i64 = 0;

    fn fixture(pressure: bool, observe: bool, may_trap: bool) -> (SsaProgram, usize) {
        let mut emit = SsaEmitContext::new();
        let tree_header = emit.emit_const_force(4);
        emit.set_next_mem_loc(MemLocation::word(MemRegion::Header, 4));
        let tree = emit.emit_load(tree_header);
        let data_addr = emit.emit_add_imm(tree, 16);
        emit.set_next_mem_loc(MemLocation::block(MemRegion::Tree, 16, VLEN as u32));
        let packet = emit.emit_vload(data_addr);
        let (alias, lanes) = emit.fresh_vector_group();
        emit.vector_group_lanes.remove(&alias);
        emit.vector_group_lanes.insert(packet, lanes.clone());
        let site = emit.ops.len();
        let uniform = emit.emit_vbroadcast(lanes[0]);
        let header_addr = emit.emit_const_force(6);
        emit.set_next_mem_loc(MemLocation::word(MemRegion::Header, 6));
        let values_out = emit.emit_load(header_addr);
        let output = if pressure {
            let tails: Vec<_> = [Opcode::Add, Opcode::Sub, Opcode::Mul, Opcode::Xor, Opcode::And, Opcode::Or]
                .into_iter()
                .map(|opcode| {
                    let mut stage = packet;
                    for _ in 0..12 {
                        stage = emit.emit_valu(opcode, stage, packet);
                    }
                    emit.emit_valu(Opcode::Add, stage, uniform)
                })
                .collect();
            let left = emit.emit_fma(tails[0], tails[1], tails[2]);
            let right = emit.emit_fma(tails[3], tails[4], tails[5]);
            emit.emit_valu(Opcode::Xor, left, right)
        } else {
            uniform
        };
        emit.set_next_mem_loc(MemLocation::block(MemRegion::Values, 0, VLEN as u32));
        emit.emit_vstore(values_out, output);

        if observe {
            emit.set_next_mem_loc(MemLocation::block(MemRegion::Tree, BANK, VLEN as u32));
            let reloaded = emit.emit_vload(tree);
            let next_output = emit.emit_add_imm(values_out, VLEN as i64);
            emit.set_next_mem_loc(MemLocation::block(MemRegion::Values, VLEN as i64, VLEN as u32));
            emit.emit_vstore(next_output, reloaded);
        }
        if may_trap {
            emit.emit_alu(Opcode::Div, header_addr, lanes[0]);
        }
        let mut program = SsaProgram {
            ops: emit.ops,
            vreg_def: emit.vreg_def,
            vreg_count: emit.next_vreg_id,
            const_alternatives: emit.const_alternatives,
            zero_vreg: emit.zero_vreg,
            vector_group_lanes: emit.vector_group_lanes,
        };
        compute_ssa_dependencies(
            &mut program.ops,
            &program.vreg_def,
            program.zero_vreg,
            Some(&program.vector_group_lanes),
        );
        materialize_memory_dependencies(&mut program.ops).unwrap();
        if observe {
            // A header read has no value dependence on the broadcast and is
            // outside the bank footprint. Its explicit order must survive.
            let broadcast = program.ops[site].id;
            program.ops[site + 2].dep_ids.insert(broadcast);
        }
        (program, site)
    }

    #[test]
    fn native_original_forced_and_open() {
        for (pressure, observe) in [(false, false), (true, false), (false, true)] {
            let (original, site) = fixture(pressure, observe, false);
            let mut results = Vec::new();
            for (name, choice) in [("original", Some(0)), ("forced", Some(1)), ("open", None)] {
                let mut program = clone_program(&original);
                let alt = [offer(&mut program, SHAPE, site, BANK).unwrap()];
                let fixed = choice.map(|value| [value]);
                let config = SsaCpsatConfig {
                    deterministic_time_limit: Some(1.0),
                    force_zero_gap: true,
                    verbose: false,
                    scratch_budget: 1536,
                    tuning: CpsatTuning {
                        workers: 1,
                        random_seed: Some(0),
                        objective: CpsatObjective::Makespan,
                        ..Default::default()
                    },
                    ..Default::default()
                };
                let result = schedule_ssa_cpsat(
                    &program.ops,
                    config,
                    SsaCpsatHints {
                        alt_groups: Some(&alt),
                        fixed_alt_choices: fixed.as_ref().map(|v| v.as_slice()),
                        vector_group_lanes: Some(&program.vector_group_lanes),
                        ..Default::default()
                    },
                    None,
                )
                .unwrap()
                .expect("expected a native schedule");
                let chosen = result.alt_resolution.as_ref().unwrap().chosen[0];
                assert!(matches!(result.status, CpsatStatus::Optimal));
                assert_eq!(Some(result.makespan), result.lb_cycles);
                apply_resolution(
                    &mut program.ops,
                    &mut program.vreg_def,
                    &alt,
                    Some(&program.vector_group_lanes),
                    &result.cycle_assignments,
                    result.alt_resolution.as_ref(),
                    &mut result.schedule_constraints.clone(),
                    &mut Vec::new(),
                )
                .unwrap();
                check_store_legality(
                    &program.ops,
                    &benchmark::frame_preserving(),
                    &BenchmarkRegions { n_nodes: NODES, batch_size: BATCH },
                )
                .unwrap();
                if observe {
                    let materialization = program.ops.iter().find(|op| op.dest == original.ops[site].dest).unwrap();
                    let header_read = program.ops.iter().find(|op| op.id == original.ops[site + 2].id).unwrap();
                    assert!(header_read.dep_ids.contains(&materialization.id));
                    assert!(header_read.cycle > materialization.cycle);
                }
                let assignment = assign_addresses(
                    &program.ops,
                    &AddressAssignConfig {
                        vector_group_lanes: program.vector_group_lanes.clone(),
                        ..Default::default()
                    },
                )
                .unwrap();
                assert!(!assignment.budget_exceeded);
                assert!(verify_no_address_conflicts(&assignment.live_intervals, &assignment.vreg_to_addr).is_empty());
                let tape = lower_ssa_ops(&program.ops, &assignment.vreg_to_addr).unwrap();
                let footprint = |engine| tape.iter().filter(|op| op.engine == engine).count();
                for header in [7u32, 8] {
                    let index = header as usize + NODES;
                    let values = index + BATCH;
                    for word in [0, 7, 983, u32::MAX] {
                        let mut input: Vec<_> =
                            (0..values + BATCH).map(|i| 0xf457_c5e3u32.wrapping_mul(i as u32)).collect();
                        input[4] = header;
                        input[5] = index as u32;
                        input[6] = values as u32;
                        input[header as usize + 16] = word;
                        let mut expected = input.clone();
                        interp::run(&original, &mut expected).unwrap();
                        replay_lowered_fixture(&tape, &mut input);
                        assert_eq!(input, expected);
                    }
                }
                eprintln!("uniform pressure={pressure} observer={observe} {name} chosen={chosen} cycles={} VALU={} FLOW={} LOAD={} STORE={} scratch={} deterministic={}",
                    result.makespan, footprint(Engine::Valu), footprint(Engine::Flow), footprint(Engine::Load), footprint(Engine::Store), assignment.peak_live,
                    result.solve_stats.as_ref().unwrap().deterministic_time);
                results.push((result.makespan, chosen));
            }
            assert_eq!(results[0].1, 0);
            assert_eq!(results[1].1, 1);
            let wanted = if pressure { 1 } else { 0 };
            assert_eq!(results[2].1, wanted);
            assert_eq!(results[2].0, results[wanted].0);
            assert!(results[wanted].0 < results[1 - wanted].0);
        }
    }

    #[test]
    fn rejects_a_possible_fault_and_an_oversized_bank() {
        let (mut faulting, site) = fixture(false, false, true);
        assert!(offer(&mut faulting, SHAPE, site, BANK).unwrap_err().contains("may stop"));
        let (mut ordinary, site) = fixture(false, false, false);
        assert!(offer(&mut ordinary, SHAPE, site, -1).unwrap_err().contains("within Tree"));
    }
}
