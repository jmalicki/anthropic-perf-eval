//! Fixed-arm control for moving a conditional address behind a vector load.
//! This does not add optional memory operations to AltGroup.

use crate::kernel_builder::emit_ssa::compute_ssa_dependencies;
use crate::kernel_builder::{SsaEmitContext, SsaProgram};
use crate::types::Opcode;

use super::interp;

fn program(early: bool, depth: usize) -> SsaProgram {
    let mut e = SsaEmitContext::new();
    let zero = e.reserve_zero_vreg();
    let raw = e.emit_load(zero);
    let one = e.emit_const_choice(1);
    let mut bit = e.emit_alu(Opcode::And, raw, one);
    // Delayed predicate: these remain real, data-dependent scalar operations.
    for _ in 0..depth {
        bit = e.emit_alu(Opcode::Xor, bit, one);
    }
    let base = e.emit_const_choice(16);
    let address = if early {
        base
    } else {
        let shifted = e.emit_const_choice(12);
        e.emit_select(bit, shifted, base)
    };
    let packet = e.emit_vload(address);
    let lanes = e.decompose_vector(packet);
    for lane in 1..=3 {
        let mut value = if early { e.emit_select(bit, lanes[lane], lanes[lane + 4]) } else { lanes[lane + 4] };
        // A later hash-like scalar recurrence makes the first loaded word's
        // availability visible on the end-to-end critical path.
        if depth != 0 && lane == 1 {
            for _ in 0..12 {
                value = e.emit_alu(Opcode::Xor, value, one);
            }
        }
        let output = e.emit_const_choice(48 + lane as i64);
        e.emit_store(output, value);
    }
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

#[test]
fn all_predicates_and_memory_words_match() {
    for depth in [0, 12] {
        for seed in [0u32, 1, u32::MAX] {
            for pred in [0, 1, 2, 3] {
                let mut a: Vec<_> = (0..64).map(|i: u32| seed.wrapping_add(i.wrapping_mul(7919))).collect();
                a[0] = pred;
                let mut b = a.clone();
                interp::run(&program(false, depth), &mut a).unwrap();
                interp::run(&program(true, depth), &mut b).unwrap();
                assert_eq!(a, b);
            }
        }
    }
}

#[cfg(feature = "cpsat")]
#[test]
fn fixed_native_instructions_are_rescheduled() {
    use crate::cpsat_scheduler::{
        schedule_ssa_cpsat, ConstChoiceMode, CpsatObjective, CpsatStatus, CpsatTuning, SsaCpsatConfig, SsaCpsatHints,
    };
    use std::io::Write;
    for depth in [0, 12] {
        let mut objectives = Vec::new();
        for early in [false, true] {
            let p = program(early, depth);
            let result = schedule_ssa_cpsat(
                &p.ops,
                SsaCpsatConfig {
                    const_choice_mode: ConstChoiceMode::ForceLoad,
                    enable_valu_shift: false,
                    deterministic_time_limit: Some(2.0),
                    tuning: CpsatTuning {
                        workers: 1,
                        random_seed: Some(0),
                        objective: CpsatObjective::Makespan,
                        ..Default::default()
                    },
                    ..Default::default()
                },
                SsaCpsatHints {
                    vector_group_lanes: Some(&p.vector_group_lanes),
                    zero_reserved: true,
                    ..Default::default()
                },
                None,
            )
            .unwrap()
            .unwrap();
            assert_eq!(result.status, CpsatStatus::Optimal);
            assert_eq!(result.lb_cycles, Some(result.makespan));
            objectives.push(result.makespan);
            writeln!(
                std::io::stderr().lock(),
                "conditional-window depth={depth} early={early} objective={} bound={:?} stats={:?}",
                result.makespan,
                result.lb_cycles,
                result.solve_stats
            )
            .unwrap();
        }
        assert_eq!(objectives, if depth == 0 { [6, 7] } else { [29, 28] });
    }
}
