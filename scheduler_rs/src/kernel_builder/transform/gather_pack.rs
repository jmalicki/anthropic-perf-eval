//! Offer a vector implementation of one assembled row of private scalar load users.

use std::collections::{BTreeSet, HashMap, HashSet};

use crate::cpsat_scheduler::alt_groups::{AltGroup, AltImpl, ConditionalScratchInput};
use crate::kernel_builder::SsaProgram;
use crate::types::{Engine, Opcode, Operand, SsaOp, VReg, VLEN};

use super::graph::SsaGraph;

/// Keep the scalar operations inline. The alternate consumes the same load
/// versions, placed into one contiguous input, and defines eight result lanes.
pub(crate) struct GatherPack {
    pub(crate) group: AltGroup,
    pub(crate) aliases: HashMap<VReg, Vec<VReg>>,
    pub(crate) next_vreg_id: u32,
}

pub(crate) fn prune_unused_inputs(ops: &[SsaOp], groups: &[AltGroup], aliases: &mut HashMap<VReg, Vec<VReg>>) {
    let mut inputs = groups.iter().filter_map(|group| group.conditional_scratch_input).peekable();
    if inputs.peek().is_none() {
        return;
    }
    let reads: HashSet<_> = ops
        .iter()
        .flat_map(|op| op.reads().chain(op.delta_vreg).chain(op.keep_live.iter().flatten().copied()))
        .collect();
    for input in inputs {
        if !reads.contains(&input.alias) {
            aliases.remove(&input.alias);
        }
    }
}

pub(crate) fn discover(program: &SsaProgram) -> Result<Vec<GatherPack>, String> {
    if program.ops.iter().any(|op| {
        op.trace_id.is_some()
            || op.engine == Engine::Debug
            || matches!(op.opcode, Opcode::Jump | Opcode::CondJump | Opcode::Halt | Opcode::Pause)
    }) {
        return Ok(Vec::new());
    }
    let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
    let mut groups: Vec<_> = program.vector_group_lanes.iter().collect();
    groups.sort_by_key(|(vector, _)| vector.id);
    let mut membership = HashMap::new();
    let defs: HashSet<_> = program.ops.iter().filter_map(|op| op.dest).collect();
    if defs.len() != program.ops.iter().filter(|op| op.dest.is_some()).count()
        || program.ops.iter().map(|op| op.id).collect::<HashSet<_>>().len() != program.ops.len()
    {
        return Err("gather packing requires unique SSA definitions and op IDs".into());
    }
    let mut successors: HashMap<usize, Vec<usize>> = HashMap::new();
    for (pos, op) in program.ops.iter().enumerate() {
        for &dependency in &op.dep_ids {
            successors.entry(dependency).or_default().push(pos);
        }
    }
    for (&owner, words) in &groups {
        if !owner.is_vector() || words.len() != VLEN || words.iter().any(|word| !word.is_scalar()) {
            return Err("invalid vector grouping".into());
        }
        for word in words.iter().copied() {
            // Inputs may have several existing views. Such words cannot be
            // allocated as a new private group.
            membership.entry(word).and_modify(|unique| *unique = false).or_insert(true);
        }
    }
    let ordered_groups: HashMap<_, _> = groups.iter().map(|(&owner, words)| (words.as_slice(), owner)).collect();
    let blocked: HashSet<_> = program
        .ops
        .iter()
        .flat_map(|op| {
            op.mem_deps
                .iter()
                .map(|(src, _)| *src)
                .chain(op.fma_only_deps.iter().copied())
                .chain(op.vselect_only_deps.iter().copied())
        })
        .collect();
    let mut next_op = program.ops.iter().map(|op| op.id).max().unwrap_or(0);
    let mut next_reg = program.vreg_count;
    let mut offers = Vec::new();
    let mut conditional_reads: HashSet<_> = program.ops.iter().filter_map(|op| op.delta_vreg).collect();
    for op in &program.ops {
        if op.opcode == Opcode::SelectChoice && op.sub_temp_vreg.is_some() {
            conditional_reads.extend(op.srcs.iter().skip(1).filter_map(Operand::as_vreg));
        }
    }
    let mut packed_outputs = HashSet::new();
    let mut retained_inputs = HashSet::new();
    for (&owner, words) in groups {
        if defs.contains(&owner)
            || conditional_reads.contains(&owner)
            || words.iter().any(|word| conditional_reads.contains(word))
            || graph.is_kept_live(owner)
            || words.iter().any(|word| membership.get(word) != Some(&true))
        {
            continue;
        }
        let Some(positions) = words.iter().map(|&word| graph.def_index(word)).collect::<Option<Vec<_>>>() else {
            continue;
        };
        let last = *positions.iter().max().unwrap();
        let first = &program.ops[positions[0]];
        let code = first.opcode;
        if !matches!(code, Opcode::Xor | Opcode::Add | Opcode::Mul | Opcode::And | Opcode::Or) {
            continue;
        }
        let inputs = |reg| {
            let pos = graph.def_index(reg)?;
            let op = &program.ops[pos];
            (reg.is_scalar()
                && !membership.contains_key(&reg)
                && op.engine == Engine::Load
                && op.opcode == Opcode::Load
                && op.trace_id.is_none()
                && !op.live_out
                && !graph.is_kept_live(reg)
                && graph.readers(pos).len() == 1)
                .then_some(pos)
        };
        let mut loads = Vec::new();
        let mut others = Vec::new();
        let mut parents = BTreeSet::new();
        let ids: BTreeSet<_> = positions.iter().map(|&pos| program.ops[pos].id).collect();
        for &position in &positions {
            let op = &program.ops[position];
            let [Operand::VReg(a), Operand::VReg(b)] = op.srcs.as_slice() else { break };
            if op.engine != Engine::Alu
                || op.opcode != code
                || !a.is_scalar()
                || !b.is_scalar()
                || op.live_out
                || op.earliest_issue.is_some()
                || op.trace_id.is_some()
                || op.keep_live.is_some()
                || !op.fma_only_deps.is_empty()
                || !op.vselect_only_deps.is_empty()
                || op.delta_vreg.is_some()
                || op.produces_constant.is_some()
                || !op.mem_deps.is_empty()
                || blocked.contains(&op.id)
                || graph.is_kept_live(op.dest.unwrap())
                || graph.readers(position).is_empty()
                || graph.readers(position).iter().any(|&reader| reader <= last)
                || successors
                    .get(&op.id)
                    .is_some_and(|uses| uses.iter().any(|reader| !graph.readers(position).contains(reader)))
            {
                break;
            }
            let (load, other) = match (inputs(*a), inputs(*b)) {
                (Some(load), None) => (load, *b),
                (None, Some(load)) => (load, *a),
                _ => break,
            };
            let other_def = graph
                .def_index(other)
                .or_else(|| graph.element_of(other).and_then(|(owner, _)| graph.def_index(owner)));
            if load >= position
                || graph.readers(load) != [position]
                || !op.dep_ids.contains(&program.ops[load].id)
                || !other_def.is_some_and(|pos| pos < position && op.dep_ids.contains(&program.ops[pos].id))
                || op.dep_ids.iter().any(|id| ids.contains(id))
            {
                break;
            }
            loads.push(program.ops[load].dest.unwrap());
            others.push(other);
            parents.extend(op.dep_ids.iter().copied());
        }
        if loads.len() != VLEN || loads.iter().collect::<HashSet<_>>().len() != VLEN {
            continue;
        }
        let Some(&other) = ordered_groups.get(others.as_slice()) else { continue };
        // Follow precisely the physical producer of each source lane. An
        // overlapping second view cannot stand in for the original operand.
        let direct = defs.contains(&other);
        if others.iter().enumerate().any(|(k, &word)| {
            membership.get(&word) != Some(&true)
                || if direct {
                    graph.def_index(word).is_some() || graph.element_of(word) != Some((other, k))
                } else {
                    graph.def_index(word).is_none() || graph.element_of(word).is_some()
                }
        }) {
            continue;
        }
        // A scalar-written operand keeps its original vector allocation in both
        // arms. A concurrent offer cannot also make that allocation conditional.
        if (!direct && packed_outputs.contains(&other)) || retained_inputs.contains(&owner) {
            continue;
        }
        if !defs.contains(&other) {
            retained_inputs.insert(other);
        }
        packed_outputs.insert(owner);
        let input_assembly = VReg::vector(next_reg);
        let result = VReg::vector(next_reg.checked_add(1).ok_or("no register IDs left")?);
        next_reg = next_reg.checked_add(2 + VLEN as u32).ok_or("no register IDs left")?;
        let lanes: Vec<_> = (next_reg - VLEN as u32..next_reg).map(VReg::scalar).collect();
        next_op = next_op.checked_add(1).ok_or("no op IDs left")?;
        let mut packed = SsaOp::new(
            next_op,
            Engine::Valu,
            code,
            Some(result),
            vec![Operand::VReg(input_assembly), Operand::VReg(other)],
        );
        packed.dep_ids = parents;
        if positions.iter().all(|&index| program.ops[index].source_info == first.source_info) {
            packed.source_info = first.source_info.clone();
        }
        if positions.iter().all(|&index| program.ops[index].region == first.region) {
            packed.region = first.region;
        }
        offers.push(GatherPack {
            group: AltGroup {
                inline_ops: positions.iter().map(|&position| program.ops[position].id).collect(),
                outputs: words.clone(),
                implementations: vec![
                    AltImpl { name: "scalar".into(), ops: vec![], outputs: words.clone() },
                    AltImpl { name: "packed".into(), ops: vec![packed], outputs: lanes.clone() },
                ],
                address_bindings: vec![],
                conditional_scratch_input: Some(ConditionalScratchInput { alias: input_assembly, implementation: 1 }),
            },
            aliases: HashMap::from([(input_assembly, loads), (result, lanes)]),
            next_vreg_id: next_reg,
        });
    }
    Ok(offers)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::address_assign::{assign_addresses, lower_ssa_ops, verify_no_address_conflicts, AddressAssignConfig};
    use crate::cpsat_scheduler::{
        alt_groups::{apply_resolution, resolve, AltResolution, Expansion},
        schedule_ssa_cpsat, CpsatObjective, CpsatStatus, CpsatTuning, SsaCpsatConfig, SsaCpsatHints,
    };
    use crate::kernel_builder::{emit_ssa::compute_ssa_dependencies, SsaEmitContext};
    use crate::types::{MachineConfig, MemLocation, MemRegion};

    fn fixture(valu_chain: usize, assembled_other: bool) -> SsaProgram {
        fixture_with_reader(valu_chain, assembled_other, None)
    }

    fn fixture_with_reader(valu_chain: usize, assembled_other: bool, with_delta: Option<bool>) -> SsaProgram {
        let mut e = SsaEmitContext::new();
        let input = e.emit_const_force(0);
        let output = e.emit_const_force(16);
        let (other, other_lanes) = if assembled_other {
            let (other, lanes) = e.fresh_vector_group();
            for (index, &lane) in lanes.iter().enumerate() {
                let address = e.emit_const_force(index as i64);
                e.set_next_mem_loc(MemLocation::word(MemRegion::Values, index as i64));
                e.emit_load_into(address, lane);
            }
            (other, lanes)
        } else {
            e.set_next_mem_loc(MemLocation::block(MemRegion::Values, 0, VLEN as u32));
            let other = e.emit_vload(input);
            (other, e.decompose_vector(other))
        };
        let (result, lanes) = e.fresh_vector_group();
        for (&rhs, lane) in other_lanes.iter().zip(lanes) {
            e.set_next_mem_loc(MemLocation::word(MemRegion::Values, 0));
            let node = e.emit_load(input);
            e.emit_alu_into(Opcode::Xor, node, rhs, lane);
        }
        e.set_next_mem_loc(MemLocation::block(MemRegion::Values, 16, VLEN as u32));
        e.emit_vstore(output, result);
        // Exercise both the assembled vector redirect and an individual lane.
        let single_output = e.emit_const_force(24);
        e.set_next_mem_loc(MemLocation::word(MemRegion::Values, 24));
        e.emit_store(single_output, e.vector_group_lanes[&result][3]);
        if let Some(with_delta) = with_delta {
            let zero = e.emit_vbroadcast(input);
            let selected = if with_delta {
                e.emit_select_choice_with_delta(zero, result, result)
            } else {
                e.emit_select_choice(zero, other, result)
            };
            let addr = e.emit_const_force(32);
            e.set_next_mem_loc(MemLocation::block(MemRegion::Values, 32, VLEN as u32));
            e.emit_vstore(addr, selected);
        }
        if valu_chain > 0 {
            let chain_output = e.emit_const_force(32);
            let mut chain = other;
            for _ in 0..valu_chain {
                chain = e.emit_valu(Opcode::Xor, chain, chain);
            }
            e.set_next_mem_loc(MemLocation::block(MemRegion::Values, 32, VLEN as u32));
            e.emit_vstore(chain_output, chain);
        }
        let mut program = SsaProgram {
            ops: e.ops,
            vreg_def: e.vreg_def,
            vreg_count: e.next_vreg_id,
            zero_vreg: e.zero_vreg,
            const_alternatives: e.const_alternatives,
            vector_group_lanes: e.vector_group_lanes,
        };
        compute_ssa_dependencies(
            &mut program.ops,
            &program.vreg_def,
            program.zero_vreg,
            Some(&program.vector_group_lanes),
        );
        program
    }

    fn replay(ops: &[SsaOp], defs: &HashMap<VReg, usize>, lanes: &HashMap<VReg, Vec<VReg>>, valu_chain: bool) -> bool {
        let allocation = assign_addresses(
            ops,
            &AddressAssignConfig {
                start_addr: 0,
                vreg_def: defs.clone(),
                vector_group_lanes: lanes.clone(),
                ..Default::default()
            },
        )
        .unwrap();
        assert!(!allocation.budget_exceeded);
        assert!(verify_no_address_conflicts(&allocation.live_intervals, &allocation.vreg_to_addr).is_empty());
        let lowered = lower_ssa_ops(ops, &allocation.vreg_to_addr).unwrap();
        for start in [0u32, 91, u32::MAX - 7] {
            let mut memory: Vec<_> = (0..40).map(|i| start.wrapping_add(i)).collect();
            let mut expected = memory.clone();
            for i in 0..VLEN {
                expected[16 + i] = memory[0] ^ memory[i];
            }
            expected[24] = expected[19];
            if valu_chain {
                expected[32..40].fill(0);
            }
            crate::kernel_builder::transform::tests_lowered_fixture::replay_lowered_fixture(&lowered, &mut memory);
            assert_eq!(memory, expected);
        }
        lowered.iter().any(|writer| {
            lowered.iter().any(|reader| {
                reader.id != writer.id && reader.cycle == writer.cycle && !writer.writes.is_disjoint(&reader.reads)
            })
        })
    }

    #[test]
    fn original_and_packed_choices_both_lower_and_replay() {
        let mut program = fixture(0, false);
        let mut offers = discover(&program).unwrap();
        assert_eq!(offers.len(), 1);
        let pack = offers.pop().unwrap();
        let mut aliases = program.vector_group_lanes.clone();
        aliases.extend(pack.aliases);
        let input = pack.group.conditional_scratch_input.unwrap().alias;
        let groups = [pack.group];
        let roots = |op: &SsaOp| op.is_memory_op();
        let expansion = Expansion::build(&program.ops, &groups, &roots, Some(&aliases)).unwrap();
        let base_config = SsaCpsatConfig {
            deterministic_time_limit: Some(1.0),
            scratch_budget: 40,
            force_zero_gap: true,
            enable_valu_shift: false,
            verbose: false,
            machine: MachineConfig { alu_slots: 1, ..Default::default() },
            tuning: CpsatTuning {
                workers: 1,
                random_seed: Some(0),
                objective: CpsatObjective::Makespan,
                ..Default::default()
            },
            ..Default::default()
        };
        let original = schedule_ssa_cpsat(
            &program.ops,
            base_config.clone(),
            SsaCpsatHints { vector_group_lanes: Some(&program.vector_group_lanes), ..Default::default() },
            None,
        )
        .unwrap()
        .unwrap();
        assert_eq!(original.status, CpsatStatus::Optimal);
        let retain = AltResolution { chosen: vec![0], ..Default::default() };
        let kept = resolve(&expansion, &original.cycle_assignments, &retain).unwrap();
        let mut keep_groups = aliases.clone();
        prune_unused_inputs(&kept, &groups, &mut keep_groups);
        assert!(!keep_groups.contains_key(&input));
        assert!(kept.iter().zip(&program.ops).all(|(a, b)| a.id == b.id && a.dest == b.dest && a.srcs == b.srcs));
        replay(&kept, &program.vreg_def, &keep_groups, false);

        let forced = schedule_ssa_cpsat(
            &program.ops,
            base_config.clone(),
            SsaCpsatHints {
                alt_groups: Some(&groups),
                vector_group_lanes: Some(&aliases),
                fixed_alt_choices: Some(&[1]),
                ..Default::default()
            },
            None,
        )
        .unwrap()
        .unwrap();
        assert_eq!(forced.lb_cycles, Some(forced.makespan));
        let forced_ops =
            resolve(&expansion, &forced.cycle_assignments, forced.alt_resolution.as_ref().unwrap()).unwrap();
        let forced_defs = forced_ops.iter().filter_map(|op| op.dest.map(|v| (v, op.id))).collect();
        replay(&forced_ops, &forced_defs, &aliases, false);

        let mut open = schedule_ssa_cpsat(
            &program.ops,
            base_config,
            SsaCpsatHints { alt_groups: Some(&groups), vector_group_lanes: Some(&aliases), ..Default::default() },
            None,
        )
        .unwrap()
        .unwrap();
        assert_eq!(open.lb_cycles, Some(open.makespan));
        assert_eq!(open.alt_resolution.as_ref().unwrap().chosen, vec![1]);
        assert_eq!(open.makespan, forced.makespan);
        assert_eq!((original.makespan, forced.makespan, open.makespan), (11, 8, 8));
        apply_resolution(
            &mut program.ops,
            &mut program.vreg_def,
            &groups,
            Some(&aliases),
            &open.cycle_assignments,
            open.alt_resolution.as_ref(),
            &mut open.schedule_constraints,
            &mut vec![],
        )
        .unwrap();
        prune_unused_inputs(&program.ops, &groups, &mut aliases);
        assert!(aliases.contains_key(&input));
        let packed = program.ops.iter().find(|op| op.engine == Engine::Valu && op.opcode == Opcode::Xor).unwrap();
        for reader in program.ops.iter().filter(|op| matches!(op.opcode, Opcode::Store | Opcode::Vstore)) {
            assert!(reader.dep_ids.contains(&packed.id), "resolved SSA must retain the packed RAW edge");
        }
        replay(&program.ops, &program.vreg_def, &aliases, false);
        eprintln!("gather pack fixture: original {} and open {} cycles", original.makespan, open.makespan);
    }

    #[test]
    fn preexisting_scalar_load_assembly_stays_independent_of_the_choice() {
        let mut program = fixture(0, true);
        // An individual result word remains live after the full vector store.
        program.ops.iter_mut().find(|op| op.opcode == Opcode::Store).unwrap().earliest_issue = Some(20);
        let offer = discover(&program).unwrap().pop().unwrap();
        let input = offer.group.conditional_scratch_input.unwrap().alias;
        let groups = [offer.group];
        let mut aliases = program.vector_group_lanes.clone();
        aliases.extend(offer.aliases);
        let roots = |op: &SsaOp| op.is_memory_op();
        let expansion = Expansion::build(&program.ops, &groups, &roots, Some(&aliases)).unwrap();
        let conditional_inputs: Vec<_> = expansion
            .conditional_assemblies
            .iter()
            .filter(|assembly| assembly.implementation != 0)
            .map(|assembly| assembly.alias)
            .collect();
        assert_eq!(conditional_inputs, [input]);
        assert_eq!(expansion.retained_assemblies.len(), 1);

        for chosen in [0, 1] {
            let config = SsaCpsatConfig {
                deterministic_time_limit: Some(1.0),
                scratch_budget: 48,
                enable_valu_shift: false,
                force_zero_gap: true,
                tuning: CpsatTuning { workers: 1, objective: CpsatObjective::Makespan, ..Default::default() },
                ..Default::default()
            };
            let schedule = schedule_ssa_cpsat(
                &program.ops,
                config,
                SsaCpsatHints {
                    vector_group_lanes: Some(&aliases),
                    alt_groups: Some(&groups),
                    fixed_alt_choices: Some(&[chosen]),
                    ..Default::default()
                },
                None,
            )
            .unwrap()
            .unwrap();
            let mut ops = program.ops.clone();
            let mut defs = program.vreg_def.clone();
            apply_resolution(
                &mut ops,
                &mut defs,
                &groups,
                Some(&aliases),
                &schedule.cycle_assignments,
                schedule.alt_resolution.as_ref(),
                &mut vec![],
                &mut vec![],
            )
            .unwrap();
            assert!(ops.iter().find(|op| op.opcode == Opcode::Store).unwrap().cycle >= 20);
            let mut resolved_aliases = aliases.clone();
            prune_unused_inputs(&ops, &groups, &mut resolved_aliases);
            assert!(replay(&ops, &defs, &resolved_aliases, false), "expected same-cycle physical read/write reuse");
            assert_eq!(resolved_aliases.contains_key(&input), chosen == 1);
            for (alias, lanes) in &program.vector_group_lanes {
                assert_eq!(resolved_aliases.get(alias), Some(lanes));
            }
        }
    }

    #[test]
    fn refuses_second_alias_over_an_alternate_only_allocation() {
        let program = fixture(0, false);
        let offer = discover(&program).unwrap().pop().unwrap();
        let input = offer.group.conditional_scratch_input.unwrap().alias;
        let mut aliases = program.vector_group_lanes.clone();
        aliases.extend(offer.aliases);
        aliases.insert(VReg::vector(offer.next_vreg_id), aliases[&input].clone());
        let result = Expansion::build(&program.ops, &[offer.group], &SsaOp::is_memory_op, Some(&aliases));
        assert!(result.unwrap_err().contains("shared outside its arm"));
    }

    #[test]
    fn native_pipeline_retains_unrepresentable_select_readers_and_original_data() {
        use crate::kernel_builder::pipeline::passes::{
            AssignAddressesPass, ComputeBoundsPass, CpSatSchedulePass, GreedySchedulePass, LowerToOpsPass,
        };
        use crate::kernel_builder::pipeline::{CpSatPipelineConfig, PipelineConfig, PipelineContext};
        for with_delta in [None, Some(false), Some(true)] {
            let program = fixture_with_reader(0, false, with_delta);
            let mut cp =
                CpSatPipelineConfig { deterministic_time_limit: Some(1.0), force_zero_gap: true, ..Default::default() };
            cp.tuning.workers = 1;
            cp.tuning.gather_pack_choice = true;
            let mut ctx =
                PipelineContext::new(program, PipelineConfig { cpsat: Some(cp), verbose: false, ..Default::default() });
            ctx.run_pass(&ComputeBoundsPass).unwrap();
            ctx.run_pass(&GreedySchedulePass).unwrap();
            ctx.run_pass(&CpSatSchedulePass).unwrap();
            assert!(ctx.transform_sites.contains(&("gather-pack-choice".into(), usize::from(with_delta.is_none()))));
            ctx.run_pass(&AssignAddressesPass).unwrap();
            ctx.run_pass(&LowerToOpsPass).unwrap();
            let lowered = ctx.lowered_ops.unwrap();
            let mut memory: Vec<u32> = (100..140).collect();
            let mut expected = memory.clone();
            for i in 0..VLEN {
                expected[16 + i] = memory[0] ^ memory[i];
                if with_delta.is_some() {
                    expected[32 + i] = expected[16 + i];
                }
            }
            expected[24] = expected[19];
            crate::kernel_builder::transform::tests_lowered_fixture::replay_lowered_fixture(&lowered, &mut memory);
            assert_eq!(memory, expected);
        }
    }

    #[test]
    fn dead_scalar_writers_are_not_coalesced_when_dce_is_off() {
        let mut program = fixture(0, false);
        program.ops.retain(|op| op.opcode != Opcode::Vstore);
        assert_eq!(program.ops.iter().filter(|op| op.opcode == Opcode::Xor).count(), VLEN);
        assert!(discover(&program).unwrap().is_empty());
    }

    #[test]
    fn competing_vector_chain_keeps_the_original_choice() {
        let mut program = fixture(10, false);
        let offer = discover(&program).unwrap().pop().unwrap();
        let mut aliases = program.vector_group_lanes.clone();
        aliases.extend(offer.aliases);
        let input = offer.group.conditional_scratch_input.unwrap().alias;
        let groups = [offer.group];
        let config = SsaCpsatConfig {
            deterministic_time_limit: Some(1.0),
            scratch_budget: 80,
            force_zero_gap: true,
            enable_valu_shift: false,
            verbose: false,
            machine: MachineConfig { valu_slots: 1, ..Default::default() },
            tuning: CpsatTuning {
                workers: 1,
                random_seed: Some(0),
                objective: CpsatObjective::Makespan,
                ..Default::default()
            },
            ..Default::default()
        };
        let solve = |ops: &[SsaOp], lanes: &HashMap<VReg, Vec<VReg>>, alt_groups| {
            schedule_ssa_cpsat(
                ops,
                config.clone(),
                SsaCpsatHints { alt_groups, vector_group_lanes: Some(lanes), ..Default::default() },
                None,
            )
            .unwrap()
            .unwrap()
        };
        let original = solve(&program.ops, &program.vector_group_lanes, None);
        let mut open = solve(&program.ops, &aliases, Some(&groups));
        assert_eq!(original.lb_cycles, Some(original.makespan));
        assert_eq!(open.lb_cycles, Some(open.makespan));
        assert_eq!(open.alt_resolution.as_ref().unwrap().chosen, vec![0]);
        assert_eq!(open.makespan, original.makespan);

        let mut packed = program.ops.clone();
        let mut packed_defs = program.vreg_def.clone();
        apply_resolution(
            &mut packed,
            &mut packed_defs,
            &groups,
            Some(&aliases),
            &[],
            Some(&AltResolution { chosen: vec![1], ..Default::default() }),
            &mut vec![],
            &mut vec![],
        )
        .unwrap();
        let forced = solve(&packed, &aliases, None);
        assert_eq!(forced.lb_cycles, Some(forced.makespan));
        assert_eq!((original.makespan, forced.makespan, open.makespan), (13, 14, 13));
        let mut original_ops = program.ops.clone();
        for (op, cycle) in original_ops.iter_mut().zip(original.cycle_assignments) {
            op.cycle = cycle;
        }
        replay(&original_ops, &program.vreg_def, &program.vector_group_lanes, true);
        for (op, cycle) in packed.iter_mut().zip(forced.cycle_assignments) {
            op.cycle = cycle;
        }
        replay(&packed, &packed_defs, &aliases, true);

        apply_resolution(
            &mut program.ops,
            &mut program.vreg_def,
            &groups,
            Some(&aliases),
            &open.cycle_assignments,
            open.alt_resolution.as_ref(),
            &mut open.schedule_constraints,
            &mut vec![],
        )
        .unwrap();
        prune_unused_inputs(&program.ops, &groups, &mut aliases);
        assert!(!aliases.contains_key(&input));
        replay(&program.ops, &program.vreg_def, &aliases, true);
        eprintln!(
            "vector-pressure control: original {}, forced {}, open {} cycles",
            original.makespan, forced.makespan, open.makespan
        );
    }
}
