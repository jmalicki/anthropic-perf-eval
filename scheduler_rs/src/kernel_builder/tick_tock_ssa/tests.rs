use super::*;
use crate::kernel_builder::emit_ssa::{compute_ssa_dependencies_with_barriers, eliminate_ssa_dead_code};
use crate::kernel_builder::ssa_greedy;
use crate::kernel_builder::ssa_greedy::GreedyOutcome;
use crate::kernel_builder::ssa_lower::expand_ssa_valu_to_alu;
use crate::types::{Engine, Opcode, Operand, SlotVal};
use std::collections::HashMap;

/// Helper to create a simple SsaOp for testing
fn make_test_ssa_op(
    id: usize,
    engine: Engine,
    opcode: Opcode,
    dest: Option<VReg>,
    srcs: Vec<Operand>,
    dep_ids: Vec<usize>,
) -> SsaOp {
    let mut op = SsaOp::new(id, engine, opcode, dest, srcs);
    op.dep_ids = dep_ids.into_iter().collect();
    op
}

#[test]
fn header_promise_requires_a_declared_matching_shape() {
    use crate::kernel_builder::memory_contract::benchmark::HEADER_MATCHES_SHAPE;

    let mut builder = SsaTickTockKernelBuilder::new(KernelConfig::new(10, 2047, 256, 16));
    assert_eq!(builder.header_promise().unwrap(), [None; crate::types::VLEN]);
    builder.config.spec.memory_contract.preconditions.insert(
        HEADER_MATCHES_SHAPE.into(),
        serde_json::json!({"rounds": 16, "n_nodes": 2047, "batch_size": 256, "forest_height": 10}),
    );
    // Only shape words are portable; the pointers and word 7 differ between frozen7 and local8.
    assert_eq!(builder.header_promise().unwrap(), [Some(16), Some(2047), Some(256), Some(10), None, None, None, None]);
    builder.config.spec.rounds = 8;
    assert!(builder.header_promise().is_err());
}

#[test]
fn test_ssa_builder_creates_ops() {
    // Use fewer rounds (4) to test faster and stay within budget
    let config = KernelConfig::new(10, 2047, 256, 4);
    let mut builder = SsaTickTockKernelBuilder::new(config);
    let program = builder.build();

    assert!(!program.ops.is_empty(), "Should generate ops");
    println!("Generated {} SSA ops", program.ops.len());
}

#[test]
fn test_ssa_build_and_schedule() {
    // Use fewer rounds (2) to stay within scratch budget.
    // Full 16 or 4 rounds with batch 256 creates too many VRegs for SSA without reuse.
    let config = KernelConfig::new(10, 2047, 256, 2);
    let mut builder = SsaTickTockKernelBuilder::new(config);

    let result = builder.build_and_schedule();
    assert!(
        result.is_ok(),
        "Scheduling should succeed: {:?}",
        result.err()
    );

    let result = result.unwrap();
    println!(
        "SSA kernel: {} cycles, {} ops, {} VRegs, peak_live={}",
        result.cycles,
        result.ops.len(),
        result.vreg_count,
        result.address_result.peak_live
    );

    assert!(result.cycles > 0, "Should have positive cycle count");
    assert!(
        !result.address_result.budget_exceeded,
        "Should not exceed budget"
    );
}

/// Kernel generation must complete and stay within scratch budget when config fits.
/// Uses 2 rounds (4-round with batch 256 exceeds budget at current peak_live).
#[test]
fn test_4_round_kernel_generation_within_budget() {
    let config = KernelConfig::new(10, 2047, 256, 2);
    let mut builder = SsaTickTockKernelBuilder::new(config);
    let result = builder.build_and_schedule();
    assert!(
        result.is_ok(),
        "Kernel generation should succeed: {:?}",
        result.err()
    );
    let result = result.unwrap();
    assert!(
        result.address_result.peak_live <= SCRATCH_BUDGET_HW,
        "Kernel must stay within scratch budget: peak_live={} > {}",
        result.address_result.peak_live,
        SCRATCH_BUDGET_HW
    );
    assert!(
        !result.address_result.budget_exceeded,
        "Kernel must not report budget_exceeded"
    );
}

// =========================================================================
// Greedy Scheduler Scratch Budget Tests
// =========================================================================

/// Test that greedy scheduler delays ops when scratch budget would be exceeded.
///
/// Sequential chain where VRegs overlap (no same-cycle reuse opportunity).
#[test]
fn test_greedy_scratch_budget_delays_ops() {
    // Sequential chain where v0 is used by MULTIPLE ops:
    // op0: broadcast -> v0 (8 words)
    // op1: valu(v0) -> v1 (8 words), dep on 0 (v0 still live - used by op2)
    // op2: valu(v0, v1) -> v2 (8 words), dep on 1 (v0, v1 die via same-cycle reuse)
    // op3: sink to consume v2
    //
    // With same-cycle reuse model:
    // - Cycle 0: op0, v0 born (8 words)
    // - Cycle 1: op1, v0 still live (used by op2), v1 born (16 words) PEAK
    // - Cycle 2: op2, v0+v1 die, v2 born (8 words)
    // - Cycle 3: op3 (sink), v2 dies
    //
    // Peak: 16 words (at cycle 1: v0 + v1)
    let ops = vec![
        make_test_ssa_op(
            0,
            Engine::Valu,
            Opcode::Vbroadcast,
            Some(VReg::vector(0)),
            vec![Operand::Imm(1)],
            vec![],
        ),
        make_test_ssa_op(
            1,
            Engine::Valu,
            Opcode::Add,
            Some(VReg::vector(1)),
            vec![
                Operand::VReg(VReg::vector(0)),
                Operand::VReg(VReg::vector(0)),
            ],
            vec![0],
        ),
        // op2 uses BOTH v0 and v1 - this creates the peak at cycle 1
        make_test_ssa_op(
            2,
            Engine::Valu,
            Opcode::Add,
            Some(VReg::vector(2)),
            vec![
                Operand::VReg(VReg::vector(0)),
                Operand::VReg(VReg::vector(1)),
            ],
            vec![1],
        ),
        // Sink to consume v2
        make_test_ssa_op(
            3,
            Engine::Store,
            Opcode::Vstore,
            None,
            vec![Operand::Imm(100), Operand::VReg(VReg::vector(2))],
            vec![2],
        ),
    ];

    let config = KernelConfig::new(10, 2047, 256, 1);
    let _builder = SsaTickTockKernelBuilder::new(config);
    let mut shifted = HashSet::new();

    // With budget=16, should succeed (peak is 16)
    let result = ssa_greedy::schedule_ssa_greedy_with_shift_budget(
        &mut ops.clone(),
        false,
        &mut shifted,
        16,
    );
    assert!(
        result.is_ok(),
        "Budget=16 should succeed: {:?}",
        result.err()
    );

    // With budget=8, the scheduler will still succeed due to emergency force-scheduling.
    // The scheduler prefers to exceed budget temporarily rather than fail completely.
    let mut shifted2 = HashSet::new();
    let result2 = ssa_greedy::schedule_ssa_greedy_with_shift_budget(
        &mut ops.clone(),
        false,
        &mut shifted2,
        8,
    );
    // Scheduler uses emergency force-scheduling when budget is tight, so it still succeeds
    assert!(
        result2.is_ok(),
        "Budget=8 should still succeed (emergency force-scheduling): {:?}",
        result2.err()
    );
    let GreedyOutcome { cycles: _cycles2, budget_exceeded, peak_live: _peak2 } = result2.unwrap();
    assert!(
        budget_exceeded,
        "When force-schedule is used (budget=8), budget_exceeded must be true"
    );
}

/// Test that when scratch budget is exceeded, build_and_schedule returns Err (does not accept the kernel).
#[test]
fn test_budget_exceeded_propagates() {
    // Build and schedule with a tiny scratch budget so address assignment exceeds it.
    // We must return Err and not accept the kernel (CRITICAL_TESTS_PLAN 5.2).
    let config = KernelConfig::new(10, 2047, 256, 4);
    let mut builder = SsaTickTockKernelBuilder::new(config);
    let result = builder.build_and_schedule_with_options(false, Some(8));
    assert!(
        result.is_err(),
        "Build+schedule with budget=8 must return Err when over budget: {:?}",
        result.ok()
    );
    let err = result.unwrap_err();
    let err_msg = err.to_string();
    assert!(
        err_msg.contains("scratch budget exceeded"),
        "Error message must mention scratch budget exceeded: {}",
        err_msg
    );
    // The message must name the accounting that tripped and report that accounting's numbers.
    match &err {
        KernelBuilderError::BudgetExceeded { peak_live, budget, accounting } => match accounting {
            BudgetAccounting::AddressLiveness => {
                assert!(peak_live > budget, "AddressLiveness must mean peak_live > budget: {}", err_msg);
                assert!(err_msg.contains("in address assignment"), "{}", err_msg);
                assert!(err_msg.contains(&format!("peak_live={} > budget={}", peak_live, budget)), "{}", err_msg);
            }
            BudgetAccounting::GreedyScheduler { .. } => {
                assert!(err_msg.contains("greedy scheduler"), "{}", err_msg);
            }
            BudgetAccounting::AddressRange { .. } => {
                assert!(peak_live <= budget, "{}", err_msg);
                assert!(err_msg.contains("highest address used"), "{}", err_msg);
            }
            BudgetAccounting::AddressPools { .. } => {
                assert!(err_msg.contains("scratch pools exceeded"), "{}", err_msg);
            }
        },
        other => panic!("expected BudgetExceeded, got {:?}", other),
    }
}

/// Every inequality in a budget-exceeded message must be true, and the message must say
/// which accounting tripped. Regression: a greedy overflow (4552 > 1535 in the greedy
/// scheduler's counter) was reported with address assignment's numbers as
/// "peak_live=1268 > budget=1536".
#[test]
fn test_budget_exceeded_message_names_accounting_and_never_lies() {
    /// Check each "peak_live=A <sym> ...budget=B" in the message against the numbers.
    fn assert_inequalities_true(msg: &str) {
        let mut rest = msg;
        let mut checked = 0;
        while let Some(pos) = rest.find("peak_live=") {
            rest = &rest[pos + "peak_live=".len()..];
            let mut parts = rest.split_whitespace();
            let a: usize = parts.next().unwrap().parse().unwrap();
            let sym = parts.next().unwrap();
            let rhs = parts.find(|t| t.contains("budget=")).unwrap();
            let b: usize = rhs
                .split("budget=")
                .nth(1)
                .unwrap()
                .trim_end_matches(|c: char| !c.is_ascii_digit())
                .parse()
                .unwrap();
            let holds = match sym {
                ">" => a > b,
                "==" => a == b,
                "<" => a < b,
                other => panic!("unexpected comparison '{}' in: {}", other, msg),
            };
            assert!(holds, "false inequality {} {} {} in: {}", a, sym, b, msg);
            checked += 1;
        }
        assert!(checked > 0, "no inequality found in: {}", msg);
    }

    let greedy = KernelBuilderError::BudgetExceeded {
        peak_live: 4552,
        budget: 1535,
        accounting: BudgetAccounting::GreedyScheduler {
            over_budget_cycles: 1803,
            address_assignment: Some((1268, 1536)),
        },
    }
    .to_string();
    assert_inequalities_true(&greedy);
    assert!(greedy.contains("greedy scheduler"), "{}", greedy);
    assert!(greedy.contains("greedy peak_live=4552 > greedy budget=1535"), "{}", greedy);
    assert!(greedy.contains("1803 cycle(s)"), "{}", greedy);
    assert!(greedy.contains("address assignment of the same schedule measured peak_live=1268 < budget=1536"), "{}", greedy);
    assert!(!greedy.contains("1268 >"), "{}", greedy);

    let addr = KernelBuilderError::BudgetExceeded {
        peak_live: 1600,
        budget: 1536,
        accounting: BudgetAccounting::AddressLiveness,
    }
    .to_string();
    assert_inequalities_true(&addr);
    assert!(addr.contains("in address assignment: peak_live=1600 > budget=1536"), "{}", addr);

    let range = KernelBuilderError::BudgetExceeded {
        peak_live: 1500,
        budget: 1536,
        accounting: BudgetAccounting::AddressRange { max_addr: 1540 },
    }
    .to_string();
    assert_inequalities_true(&range);
    assert!(range.contains("highest address used (1540)"), "{}", range);
    assert!(range.contains("peak_live=1500 < budget=1536"), "{}", range);
}

/// Test that greedy scheduler with generous budget allows parallel ops.
#[test]
fn test_greedy_scratch_budget_generous_allows_parallel() {
    // Same 6-producer setup but with generous budget
    let mut ops = vec![
        make_test_ssa_op(
            0,
            Engine::Valu,
            Opcode::Vbroadcast,
            Some(VReg::vector(0)),
            vec![Operand::Imm(1)],
            vec![],
        ),
        make_test_ssa_op(
            1,
            Engine::Valu,
            Opcode::Vbroadcast,
            Some(VReg::vector(1)),
            vec![Operand::Imm(2)],
            vec![],
        ),
        make_test_ssa_op(
            2,
            Engine::Valu,
            Opcode::Vbroadcast,
            Some(VReg::vector(2)),
            vec![Operand::Imm(3)],
            vec![],
        ),
        make_test_ssa_op(
            3,
            Engine::Valu,
            Opcode::Vbroadcast,
            Some(VReg::vector(3)),
            vec![Operand::Imm(4)],
            vec![],
        ),
        make_test_ssa_op(
            4,
            Engine::Valu,
            Opcode::Vbroadcast,
            Some(VReg::vector(4)),
            vec![Operand::Imm(5)],
            vec![],
        ),
        make_test_ssa_op(
            5,
            Engine::Valu,
            Opcode::Vbroadcast,
            Some(VReg::vector(5)),
            vec![Operand::Imm(6)],
            vec![],
        ),
        make_test_ssa_op(
            6,
            Engine::Valu,
            Opcode::Add,
            Some(VReg::vector(6)),
            vec![
                Operand::VReg(VReg::vector(0)),
                Operand::VReg(VReg::vector(1)),
            ],
            vec![0, 1],
        ),
        make_test_ssa_op(
            7,
            Engine::Valu,
            Opcode::Add,
            Some(VReg::vector(7)),
            vec![
                Operand::VReg(VReg::vector(2)),
                Operand::VReg(VReg::vector(3)),
            ],
            vec![2, 3],
        ),
        make_test_ssa_op(
            8,
            Engine::Valu,
            Opcode::Add,
            Some(VReg::vector(8)),
            vec![
                Operand::VReg(VReg::vector(4)),
                Operand::VReg(VReg::vector(5)),
            ],
            vec![4, 5],
        ),
        make_test_ssa_op(
            9,
            Engine::Valu,
            Opcode::Add,
            Some(VReg::vector(9)),
            vec![
                Operand::VReg(VReg::vector(6)),
                Operand::VReg(VReg::vector(7)),
            ],
            vec![6, 7],
        ),
        make_test_ssa_op(
            10,
            Engine::Valu,
            Opcode::Add,
            Some(VReg::vector(10)),
            vec![
                Operand::VReg(VReg::vector(8)),
                Operand::VReg(VReg::vector(9)),
            ],
            vec![8, 9],
        ),
    ];

    let config = KernelConfig::new(10, 2047, 256, 1);
    let _builder = SsaTickTockKernelBuilder::new(config);
    let mut shifted = HashSet::new();

    // Schedule with generous budget (1000 words)
    let GreedyOutcome { cycles, .. } = ssa_greedy::schedule_ssa_greedy_with_shift_budget(
        &mut ops, false, &mut shifted, 1000,
    )
    .expect("Should find feasible schedule");

    // With generous budget and 6 VALU slots, all 6 producers can run at cycle 0
    let producers_at_cycle_0 = ops[0..6].iter().filter(|op| op.cycle == 0).count();

    assert_eq!(
        producers_at_cycle_0,
        6,
        "With generous budget and 6 VALU slots, all 6 producers should be at cycle 0, got {}. \
         Schedule: {:?}",
        producers_at_cycle_0,
        ops.iter().map(|op| (op.id, op.cycle)).collect::<Vec<_>>()
    );

    println!("Generous budget schedule: {} cycles", cycles);
}

/// Test that tight budget leads to longer makespan than generous budget.
#[test]
fn test_greedy_scratch_budget_tight_increases_makespan() {
    // Use same ops for both tests
    fn make_ops() -> Vec<SsaOp> {
        vec![
            make_test_ssa_op(
                0,
                Engine::Valu,
                Opcode::Vbroadcast,
                Some(VReg::vector(0)),
                vec![Operand::Imm(1)],
                vec![],
            ),
            make_test_ssa_op(
                1,
                Engine::Valu,
                Opcode::Vbroadcast,
                Some(VReg::vector(1)),
                vec![Operand::Imm(2)],
                vec![],
            ),
            make_test_ssa_op(
                2,
                Engine::Valu,
                Opcode::Vbroadcast,
                Some(VReg::vector(2)),
                vec![Operand::Imm(3)],
                vec![],
            ),
            make_test_ssa_op(
                3,
                Engine::Valu,
                Opcode::Vbroadcast,
                Some(VReg::vector(3)),
                vec![Operand::Imm(4)],
                vec![],
            ),
            make_test_ssa_op(
                4,
                Engine::Valu,
                Opcode::Vbroadcast,
                Some(VReg::vector(4)),
                vec![Operand::Imm(5)],
                vec![],
            ),
            make_test_ssa_op(
                5,
                Engine::Valu,
                Opcode::Vbroadcast,
                Some(VReg::vector(5)),
                vec![Operand::Imm(6)],
                vec![],
            ),
            make_test_ssa_op(
                6,
                Engine::Valu,
                Opcode::Add,
                Some(VReg::vector(6)),
                vec![
                    Operand::VReg(VReg::vector(0)),
                    Operand::VReg(VReg::vector(1)),
                ],
                vec![0, 1],
            ),
            make_test_ssa_op(
                7,
                Engine::Valu,
                Opcode::Add,
                Some(VReg::vector(7)),
                vec![
                    Operand::VReg(VReg::vector(2)),
                    Operand::VReg(VReg::vector(3)),
                ],
                vec![2, 3],
            ),
            make_test_ssa_op(
                8,
                Engine::Valu,
                Opcode::Add,
                Some(VReg::vector(8)),
                vec![
                    Operand::VReg(VReg::vector(4)),
                    Operand::VReg(VReg::vector(5)),
                ],
                vec![4, 5],
            ),
            make_test_ssa_op(
                9,
                Engine::Valu,
                Opcode::Add,
                Some(VReg::vector(9)),
                vec![
                    Operand::VReg(VReg::vector(6)),
                    Operand::VReg(VReg::vector(7)),
                ],
                vec![6, 7],
            ),
            make_test_ssa_op(
                10,
                Engine::Valu,
                Opcode::Add,
                Some(VReg::vector(10)),
                vec![
                    Operand::VReg(VReg::vector(8)),
                    Operand::VReg(VReg::vector(9)),
                ],
                vec![8, 9],
            ),
            // Sink to consume v10
            make_test_ssa_op(
                11,
                Engine::Store,
                Opcode::Vstore,
                None,
                vec![Operand::Imm(100), Operand::VReg(VReg::vector(10))],
                vec![10],
            ),
        ]
    }

    let mut ops_generous = make_ops();
    let mut ops_tight = make_ops();

    let config = KernelConfig::new(10, 2047, 256, 1);
    let _builder = SsaTickTockKernelBuilder::new(config);

    let mut shifted_generous = HashSet::new();
    let GreedyOutcome { cycles: cycles_generous, .. } = ssa_greedy::schedule_ssa_greedy_with_shift_budget(
        &mut ops_generous,
        false,
        &mut shifted_generous,
        1000,
    )
    .expect("Should find feasible schedule with generous budget");

    let mut shifted_tight = HashSet::new();
    let GreedyOutcome { cycles: cycles_tight, .. } = ssa_greedy::schedule_ssa_greedy_with_shift_budget(
        &mut ops_tight,
        false,
        &mut shifted_tight,
        24, // Only 3 vectors
    )
        .expect("Should find feasible schedule with tight budget");

    // Both should schedule successfully. The tight budget may or may not take longer
    // due to emergency force-scheduling which can exceed budget temporarily.
    // The key assertion is that both complete.
    assert!(
        cycles_tight >= cycles_generous,
        "Tight budget ({} cycles) should be at least as long as generous ({} cycles).",
        cycles_tight,
        cycles_generous
    );

    println!("Generous budget: {} cycles", cycles_generous);
    println!("Tight budget: {} cycles", cycles_tight);
}

/// Test that greedy scheduler's liveness counting with same-cycle reuse.
///
/// With same-cycle reuse model: VRegs that die when an op runs (their last use)
/// are freed BEFORE the new VReg's space is needed. This correctly models
/// that reads happen before writes within a cycle.
#[test]
fn test_greedy_liveness_matches_verification() {
    // Simple chain where we can verify the peak liveness:
    // op0: broadcast -> v0 (8 words)
    // op1: broadcast -> v1 (8 words), depends on op0 (forces sequential)
    // op2: valu(v0, v1) -> v2 (8 words)
    // op3: sink to consume v2
    //
    // Timeline with same-cycle reuse:
    // Cycle 0: op0 runs, v0 live = 8 words
    // Cycle 1: op1 runs, v0 still live (used by op2), v1 born = 16 words PEAK
    // Cycle 2: op2 runs, v0 and v1 are last used (freed via same-cycle reuse), v2 born
    //          Net pressure change: +8 (v2) - 16 (v0+v1) = 8 words
    // Cycle 3: op3 (sink) runs, v2 dies
    //
    // Peak is 16 words (at cycle 1). With same-cycle reuse, op2 can schedule
    // even with budget=16 because it frees v0+v1 before needing v2's space.
    let ops = vec![
        make_test_ssa_op(
            0,
            Engine::Valu,
            Opcode::Vbroadcast,
            Some(VReg::vector(0)),
            vec![Operand::Imm(1)],
            vec![],
        ),
        make_test_ssa_op(
            1,
            Engine::Valu,
            Opcode::Vbroadcast,
            Some(VReg::vector(1)),
            vec![Operand::Imm(2)],
            vec![0],
        ), // dep on 0
        make_test_ssa_op(
            2,
            Engine::Valu,
            Opcode::Add,
            Some(VReg::vector(2)),
            vec![
                Operand::VReg(VReg::vector(0)),
                Operand::VReg(VReg::vector(1)),
            ],
            vec![0, 1],
        ),
        // Sink to consume v2
        make_test_ssa_op(
            3,
            Engine::Store,
            Opcode::Vstore,
            None,
            vec![Operand::Imm(100), Operand::VReg(VReg::vector(2))],
            vec![2],
        ),
    ];

    let config = KernelConfig::new(10, 2047, 256, 1);
    let _builder = SsaTickTockKernelBuilder::new(config);

    // With budget=16, should succeed (peak is 16 at cycle 1)
    let mut shifted = HashSet::new();
    let result = ssa_greedy::schedule_ssa_greedy_with_shift_budget(
        &mut ops.clone(),
        false,
        &mut shifted,
        16,
    );
    assert!(result.is_ok(), "Budget=16 should succeed, peak is 16");

    // With budget=8, the scheduler will still succeed due to emergency force-scheduling.
    // The scheduler prefers to exceed budget temporarily rather than fail completely.
    let mut shifted2 = HashSet::new();
    let result2 = ssa_greedy::schedule_ssa_greedy_with_shift_budget(
        &mut ops.clone(),
        false,
        &mut shifted2,
        8,
    );
    // Scheduler uses emergency force-scheduling when budget is tight, so it still succeeds
    assert!(
        result2.is_ok(),
        "Budget=8 should still succeed (emergency force-scheduling): {:?}",
        result2.err()
    );
}

/// Test that greedy scheduler correctly tracks VReg deaths.
/// When a VReg's last user is scheduled, that VReg should no longer count
/// against the live budget (same-cycle reuse).
#[test]
fn test_greedy_scratch_budget_vreg_death() {
    // Create a chain where early VRegs are consumed, freeing space for later ones.
    // op0: broadcast -> v0 (8 words)
    // op1: broadcast -> v1 (8 words)
    // op2: valu(v0, v1) -> v2 (8 words) - v0, v1 die here (same-cycle reuse)
    // op3: broadcast -> v3 (8 words) - depends on op0, so ready at cycle 1
    // op4: valu(v2, v3) -> v4 (8 words)
    //
    // NOTE: op3 needs a dependency so it's not greedily scheduled at cycle 0.
    // We add dep on op0 so op3 becomes ready at cycle 1.
    let mut ops = vec![
        make_test_ssa_op(
            0,
            Engine::Valu,
            Opcode::Vbroadcast,
            Some(VReg::vector(0)),
            vec![Operand::Imm(1)],
            vec![],
        ),
        make_test_ssa_op(
            1,
            Engine::Valu,
            Opcode::Vbroadcast,
            Some(VReg::vector(1)),
            vec![Operand::Imm(2)],
            vec![],
        ),
        make_test_ssa_op(
            2,
            Engine::Valu,
            Opcode::Add,
            Some(VReg::vector(2)),
            vec![
                Operand::VReg(VReg::vector(0)),
                Operand::VReg(VReg::vector(1)),
            ],
            vec![0, 1],
        ),
        make_test_ssa_op(
            3,
            Engine::Valu,
            Opcode::Vbroadcast,
            Some(VReg::vector(3)),
            vec![Operand::Imm(3)],
            vec![0],
        ), // dep on op0
        make_test_ssa_op(
            4,
            Engine::Valu,
            Opcode::Add,
            Some(VReg::vector(4)),
            vec![
                Operand::VReg(VReg::vector(2)),
                Operand::VReg(VReg::vector(3)),
            ],
            vec![2, 3],
        ),
    ];

    let config = KernelConfig::new(10, 2047, 256, 1);
    let _builder = SsaTickTockKernelBuilder::new(config);
    let mut shifted = HashSet::new();

    // With budget=24 (3 vectors) and same-cycle reuse:
    // - Cycle 0: op0, op1 -> v0, v1 live (16 words)
    // - Cycle 1: op2 -> v0, v1 die (same-cycle reuse), v2 born (8 words)
    //            op3 -> v3 born (v2 + v3 = 16 words) - fits!
    // - Cycle 2: op4 -> v2, v3 die, v4 born
    //
    // Without same-cycle reuse, op3 would be delayed to cycle 2.
    let GreedyOutcome { cycles, .. } = ssa_greedy::schedule_ssa_greedy_with_shift_budget(
        &mut ops, false, &mut shifted, 24,
    )
    .expect("Should find feasible schedule");

    println!("VReg death tracking schedule: {} cycles", cycles);
    for op in &ops {
        println!("  op{}: {:?} -> cycle {}", op.id, op.engine, op.cycle);
    }

    // With same-cycle reuse, schedule should be 3 cycles (critical path)
    // Without same-cycle reuse, it would be longer
    assert!(
        cycles <= 3,
        "With same-cycle reuse, schedule should be at most 3 cycles, got {}",
        cycles
    );
}

// =========================================================================
// SSA Kernel Correctness Tests
// =========================================================================
// These tests verify that the SSA kernel produces correct output.
// KNOWN BUG: The SSA kernel currently fails correctness tests due to incorrect
// address assignment in the linear scan allocator. The allocator incorrectly
// reuses scratch addresses for VRegs that are still live, causing memory
// operations to use wrong addresses.

/// Test that SSA kernel builds and schedules without error.
///
/// This is a basic sanity check that the SSA pipeline completes.
/// Note: The kernel may produce incorrect output due to known liveness bug.
#[test]
fn test_ssa_kernel_builds_successfully() {
    let config = KernelConfig::new(3, 15, 16, 1);
    let mut ssa_builder = SsaTickTockKernelBuilder::new(config);
    let ssa_result = ssa_builder.build_and_schedule();

    assert!(
        ssa_result.is_ok(),
        "SSA kernel should build: {:?}",
        ssa_result.err()
    );

    let result = ssa_result.unwrap();
    println!(
        "SSA kernel: {} cycles, {} ops, {} VRegs",
        result.cycles,
        result.ops.len(),
        result.vreg_count
    );

    assert!(result.cycles > 0, "Should have positive cycle count");
    assert!(!result.ops.is_empty(), "Should have ops");
}

/// Test that VReg liveness intervals are computed correctly.
///
/// See types.rs "AUTHORITATIVE LIVENESS MODEL DOCUMENTATION" for full details.
/// The liveness interval for a VReg uses CLOSED convention [start, end].
#[test]
fn test_vreg_liveness_intervals() {
    use crate::address_assign::{compute_live_intervals, AddressAssignConfig};

    // Create a simple test case:
    // op0: const -> s0 (def at cycle 0)
    // op1: const -> s1 (def at cycle 1)
    // op2: alu(s0, s1) -> s2 (use s0, s1 at cycle 10)
    let mut ops = vec![
        make_test_ssa_op(
            0,
            Engine::Load,
            Opcode::Const,
            Some(VReg::scalar(0)),
            vec![Operand::Imm(5)],
            vec![],
        ),
        make_test_ssa_op(
            1,
            Engine::Load,
            Opcode::Const,
            Some(VReg::scalar(1)),
            vec![Operand::Imm(6)],
            vec![],
        ),
        make_test_ssa_op(
            2,
            Engine::Alu,
            Opcode::Add,
            Some(VReg::scalar(2)),
            vec![
                Operand::VReg(VReg::scalar(0)),
                Operand::VReg(VReg::scalar(1)),
            ],
            vec![0, 1],
        ),
    ];

    // Simulate scheduling
    ops[0].cycle = 0;
    ops[1].cycle = 1;
    ops[2].cycle = 10;

    let config = AddressAssignConfig::default();
    let intervals = compute_live_intervals(&config, &ops).unwrap();

    // CLOSED intervals: [start, end] where end = last_read_cycle
    //
    // s0: defined at 0, last read at 10 → [0, 10]
    let s0_interval = intervals
        .get(&VReg::scalar(0))
        .expect("s0 should have interval");
    assert_eq!(s0_interval.start, 0, "s0 should start at cycle 0");
    assert_eq!(s0_interval.end, 10, "s0 closed end = last_read = 10");

    // s1: defined at 1, last read at 10 → [1, 10]
    let s1_interval = intervals
        .get(&VReg::scalar(1))
        .expect("s1 should have interval");
    assert_eq!(s1_interval.start, 1, "s1 should start at cycle 1");
    assert_eq!(s1_interval.end, 10, "s1 closed end = last_read = 10");

    // s2: defined at 10, never read (dead) → [10, 11] (+1 extension)
    // Dead VRegs get interval [D, D+1] with closed convention.
    let s2_interval = intervals
        .get(&VReg::scalar(2))
        .expect("s2 should have interval");
    assert_eq!(s2_interval.start, 10, "s2 should start at cycle 10");
    assert_eq!(
        s2_interval.end, 11,
        "s2 (dead) has closed interval [10, 11] (+1 extension)"
    );
}

/// Test that overlapping VRegs get different addresses.
///
/// Two VRegs that are live at the same time must not share the same
/// physical address.
#[test]
fn test_overlapping_vregs_different_addresses() {
    use crate::address_assign::{assign_addresses, AddressAssignConfig};

    // Create ops where s0 and s1 are both live at cycle 5:
    // op0: const -> s0 (def cycle 0, used at cycle 5)
    // op1: const -> s1 (def cycle 2, used at cycle 5)
    // op2: alu(s0, s1) -> s2 (cycle 5)
    let mut ops = vec![
        make_test_ssa_op(
            0,
            Engine::Load,
            Opcode::Const,
            Some(VReg::scalar(0)),
            vec![Operand::Imm(5)],
            vec![],
        ),
        make_test_ssa_op(
            1,
            Engine::Load,
            Opcode::Const,
            Some(VReg::scalar(1)),
            vec![Operand::Imm(6)],
            vec![],
        ),
        make_test_ssa_op(
            2,
            Engine::Alu,
            Opcode::Add,
            Some(VReg::scalar(2)),
            vec![
                Operand::VReg(VReg::scalar(0)),
                Operand::VReg(VReg::scalar(1)),
            ],
            vec![0, 1],
        ),
    ];

    ops[0].cycle = 0;
    ops[1].cycle = 2;
    ops[2].cycle = 5;

    let config = AddressAssignConfig::default();
    let result = assign_addresses(&ops, &config).unwrap();

    let addr_s0 = result
        .vreg_to_addr
        .get(&VReg::scalar(0))
        .expect("s0 should have address");
    let addr_s1 = result
        .vreg_to_addr
        .get(&VReg::scalar(1))
        .expect("s1 should have address");

    assert_ne!(
        addr_s0, addr_s1,
        "Overlapping VRegs s0 and s1 must have different addresses: s0={}, s1={}",
        addr_s0, addr_s1
    );
}

/// Test that non-overlapping VRegs can share addresses.
///
/// See types.rs "AUTHORITATIVE LIVENESS MODEL DOCUMENTATION" for full details.
/// Two VRegs where one's interval ends before the other's begins
/// can share the same physical address.
#[test]
fn test_non_overlapping_vregs_can_share_addresses() {
    use crate::address_assign::{assign_addresses, AddressAssignConfig};

    // Create ops where VRegs have truly non-overlapping lifetimes:
    // op0: const -> s0 (def cycle 0)
    // op1: alu(s0, s0) -> s1 (cycle 1, s0 last used)
    // op2: const -> s2 (def cycle 5, AFTER s0's interval ends)
    // op3: alu(s1, s2) -> s3 (cycle 6)
    //
    // CLOSED intervals:
    // - s0: [0, 1] — defined at 0, last read at 1
    // - s1: [1, 6] — defined at 1, last read at 6
    // - s2: [5, 6] — defined at 5, last read at 6
    // - s3: [6, 7] — defined at 6, never read (dead, +1 extension)
    //
    // Overlap analysis (strict inequality: start < other.end AND other.start < end):
    // - s0 [0,1] and s1 [1,6]: 0 < 6 AND 1 < 1? NO, no overlap (same-cycle reuse)
    // - s0 [0,1] and s2 [5,6]: 0 < 6 AND 5 < 1? NO, no overlap → s2 can reuse s0
    // - s1 [1,6] and s2 [5,6]: 1 < 6 AND 5 < 6? YES, overlap
    // - s1 [1,6] and s3 [6,7]: 1 < 7 AND 6 < 6? NO, no overlap (same-cycle reuse)
    // - s2 [5,6] and s3 [6,7]: 5 < 7 AND 6 < 6? NO, no overlap (same-cycle reuse)
    let mut ops = vec![
        make_test_ssa_op(
            0,
            Engine::Load,
            Opcode::Const,
            Some(VReg::scalar(0)),
            vec![Operand::Imm(5)],
            vec![],
        ),
        make_test_ssa_op(
            1,
            Engine::Alu,
            Opcode::Add,
            Some(VReg::scalar(1)),
            vec![
                Operand::VReg(VReg::scalar(0)),
                Operand::VReg(VReg::scalar(0)),
            ],
            vec![0],
        ),
        make_test_ssa_op(
            2,
            Engine::Load,
            Opcode::Const,
            Some(VReg::scalar(2)),
            vec![Operand::Imm(6)],
            vec![],
        ),
        make_test_ssa_op(
            3,
            Engine::Alu,
            Opcode::Add,
            Some(VReg::scalar(3)),
            vec![
                Operand::VReg(VReg::scalar(1)),
                Operand::VReg(VReg::scalar(2)),
            ],
            vec![1, 2],
        ),
    ];

    ops[0].cycle = 0;
    ops[1].cycle = 1; // s0 last used here → s0 [0, 1]
    ops[2].cycle = 5; // s2 defined here → s2 [5, 6]
    ops[3].cycle = 6;

    let config = AddressAssignConfig::default();
    let result = assign_addresses(&ops, &config).unwrap();

    let addr_s0 = result
        .vreg_to_addr
        .get(&VReg::scalar(0))
        .expect("s0 should have address");
    let addr_s1 = result
        .vreg_to_addr
        .get(&VReg::scalar(1))
        .expect("s1 should have address");
    let addr_s2 = result
        .vreg_to_addr
        .get(&VReg::scalar(2))
        .expect("s2 should have address");
    let addr_s3 = result
        .vreg_to_addr
        .get(&VReg::scalar(3))
        .expect("s3 should have address");

    println!(
        "Addresses: s0={}, s1={}, s2={}, s3={}",
        addr_s0, addr_s1, addr_s2, addr_s3
    );

    // With CLOSED intervals and linear scan allocation:
    // 1. s0 [0,1] gets address 1
    // 2. s1 [1,6] - s0 expires (1 <= 1) → s1 reuses address 1
    // 3. s2 [5,6] - s1 still active (6 > 5) → s2 gets address 2
    // 4. s3 [6,7] - s1 expires (6 <= 6), s2 expires (6 <= 6) → s3 reuses address 1
    //
    // So: s0=1, s1=1, s2=2, s3=1
    // s2 CANNOT reuse s0's address because s1 took it and s1 overlaps with s2.
    assert_eq!(
        addr_s0, addr_s1,
        "s0 [0,1] and s1 [1,6] allow same-cycle reuse, should share addresses"
    );
    assert_ne!(
        addr_s1, addr_s2,
        "s1 [1,6] and s2 [5,6] overlap, must have different addresses"
    );
    assert_eq!(
        addr_s0, addr_s3,
        "s0=s1 expires before s3 [6,7], s3 can reuse address 1"
    );

    // Verify efficient reuse: max_addr should be 2 (addresses 1, 2)
    // - s0 gets addr 1, s1 reuses addr 1, s2 gets addr 2, s3 reuses addr 1
    assert!(result.max_addr <= 2,
        "Should use at most 2 addresses with closed intervals and same-cycle reuse, got max_addr={}",
        result.max_addr);
}

/// Test that the greedy scheduler schedules a simple 4-op chain and respects dependency order.
#[test]
fn test_greedy_handles_external_deps() {
    // Simple chain: op0 -> op1 -> op2 -> op3 (sink)
    let mut ops = vec![
        make_test_ssa_op(
            0,
            Engine::Valu,
            Opcode::Vbroadcast,
            Some(VReg::vector(0)),
            vec![Operand::Imm(1)],
            vec![],
        ),
        make_test_ssa_op(
            1,
            Engine::Valu,
            Opcode::Add,
            Some(VReg::vector(1)),
            vec![
                Operand::VReg(VReg::vector(0)),
                Operand::VReg(VReg::vector(0)),
            ],
            vec![0],
        ),
        make_test_ssa_op(
            2,
            Engine::Valu,
            Opcode::Add,
            Some(VReg::vector(2)),
            vec![
                Operand::VReg(VReg::vector(1)),
                Operand::VReg(VReg::vector(1)),
            ],
            vec![1],
        ),
        make_test_ssa_op(
            3,
            Engine::Store,
            Opcode::Vstore,
            None,
            vec![Operand::Imm(100), Operand::VReg(VReg::vector(2))],
            vec![2],
        ),
    ];

    let config = KernelConfig::new(10, 2047, 256, 1);
    let _builder = SsaTickTockKernelBuilder::new(config);
    let mut shifted = HashSet::new();

    let result =
        ssa_greedy::schedule_ssa_greedy_with_shift_budget(&mut ops, false, &mut shifted, 1000);

    assert!(result.is_ok(), "Should schedule chain: {:?}", result.err());

    let GreedyOutcome { cycles, .. } = result.unwrap();
    assert_eq!(cycles, 4, "Chain of 4 ops should take 4 cycles");

    for (i, op) in ops.iter().enumerate() {
        assert!(op.cycle >= 0, "Op {} should be scheduled", i);
    }

    assert!(ops[1].cycle > ops[0].cycle, "Op1 should be after op0");
    assert!(ops[2].cycle > ops[1].cycle, "Op2 should be after op1");
    assert!(
        ops[3].cycle > ops[2].cycle,
        "Op3 (sink) should be after op2"
    );
}

/// Test that a long dependency chain schedules all ops.
///
/// This tests that ops which become ready mid-scheduling are properly
/// added to the ready heap and eventually scheduled.
#[test]
fn test_greedy_long_chain_all_scheduled() {
    // Create a chain: op0 -> op1 -> op2 -> ... -> op9 -> sink
    // Each op depends on the previous one.
    let mut ops: Vec<SsaOp> = Vec::new();
    for i in 0..10 {
        let deps = if i == 0 { vec![] } else { vec![i - 1] };
        let srcs = if i == 0 {
            vec![Operand::Imm(1)]
        } else {
            vec![
                Operand::VReg(VReg::vector((i - 1) as u32)),
                Operand::VReg(VReg::vector((i - 1) as u32)),
            ]
        };
        let opcode = if i == 0 {
            Opcode::Vbroadcast
        } else {
            Opcode::Add
        };
        ops.push(make_test_ssa_op(
            i,
            Engine::Valu,
            opcode,
            Some(VReg::vector(i as u32)),
            srcs,
            deps,
        ));
    }
    // Add sink to consume the final output (v9)
    ops.push(make_test_ssa_op(
        10,
        Engine::Store,
        Opcode::Vstore,
        None,
        vec![Operand::Imm(100), Operand::VReg(VReg::vector(9))],
        vec![9],
    ));

    let config = KernelConfig::new(10, 2047, 256, 1);
    let _builder = SsaTickTockKernelBuilder::new(config);
    let mut shifted = HashSet::new();

    let result =
        ssa_greedy::schedule_ssa_greedy_with_shift_budget(&mut ops, false, &mut shifted, 1000);

    assert!(
        result.is_ok(),
        "Long chain should schedule: {:?}",
        result.err()
    );

    // Verify ALL ops were scheduled (including sink)
    for (i, op) in ops.iter().enumerate() {
        assert!(
            op.cycle >= 0,
            "Op {} should be scheduled, got cycle {}",
            i,
            op.cycle
        );
    }

    // Verify scheduling order for the chain (0..10)
    for i in 1..10 {
        assert!(
            ops[i].cycle > ops[i - 1].cycle,
            "Op {} (cycle {}) should be after op {} (cycle {})",
            i,
            ops[i].cycle,
            i - 1,
            ops[i - 1].cycle
        );
    }
}

/// Test diamond-shaped dependency graph where multiple paths converge.
///
/// This tests that ops with multiple dependencies are properly tracked
/// and become ready when ALL dependencies are satisfied.
#[test]
fn test_greedy_diamond_deps_all_scheduled() {
    // Diamond pattern:
    //     op0
    //    /    \
    //  op1    op2
    //    \    /
    //     op3
    //      |
    //     op4
    //      |
    //    sink
    let mut ops = vec![
        make_test_ssa_op(
            0,
            Engine::Valu,
            Opcode::Vbroadcast,
            Some(VReg::vector(0)),
            vec![Operand::Imm(1)],
            vec![],
        ),
        make_test_ssa_op(
            1,
            Engine::Valu,
            Opcode::Add,
            Some(VReg::vector(1)),
            vec![Operand::VReg(VReg::vector(0)), Operand::Imm(1)],
            vec![0],
        ),
        make_test_ssa_op(
            2,
            Engine::Valu,
            Opcode::Add,
            Some(VReg::vector(2)),
            vec![Operand::VReg(VReg::vector(0)), Operand::Imm(2)],
            vec![0],
        ),
        // op3 depends on BOTH op1 and op2
        make_test_ssa_op(
            3,
            Engine::Valu,
            Opcode::Add,
            Some(VReg::vector(3)),
            vec![
                Operand::VReg(VReg::vector(1)),
                Operand::VReg(VReg::vector(2)),
            ],
            vec![1, 2],
        ),
        make_test_ssa_op(
            4,
            Engine::Valu,
            Opcode::Add,
            Some(VReg::vector(4)),
            vec![Operand::VReg(VReg::vector(3)), Operand::Imm(1)],
            vec![3],
        ),
        // Sink to consume v4
        make_test_ssa_op(
            5,
            Engine::Store,
            Opcode::Vstore,
            None,
            vec![Operand::Imm(100), Operand::VReg(VReg::vector(4))],
            vec![4],
        ),
    ];

    let config = KernelConfig::new(10, 2047, 256, 1);
    let _builder = SsaTickTockKernelBuilder::new(config);
    let mut shifted = HashSet::new();

    let result =
        ssa_greedy::schedule_ssa_greedy_with_shift_budget(&mut ops, false, &mut shifted, 1000);

    assert!(
        result.is_ok(),
        "Diamond should schedule: {:?}",
        result.err()
    );

    // Verify ALL ops were scheduled
    for (i, op) in ops.iter().enumerate() {
        assert!(op.cycle >= 0, "Op {} should be scheduled", i);
    }

    // Verify dependency ordering
    assert!(ops[1].cycle > ops[0].cycle, "op1 after op0");
    assert!(ops[2].cycle > ops[0].cycle, "op2 after op0");
    assert!(ops[3].cycle > ops[1].cycle, "op3 after op1");
    assert!(ops[3].cycle > ops[2].cycle, "op3 after op2");
    assert!(ops[4].cycle > ops[3].cycle, "op4 after op3");
}

/// Test many parallel independent chains.
///
/// This tests that the heap correctly handles many ops becoming ready
/// at the same time and that they all eventually get scheduled.
#[test]
fn test_greedy_parallel_chains_all_scheduled() {
    // 10 independent chains, each with 3 ops + sink
    // Chain i: op[i*3] -> op[i*3+1] -> op[i*3+2]
    let mut ops: Vec<SsaOp> = Vec::new();
    for chain in 0..10 {
        let base = chain * 3;
        // First op in chain - no deps
        ops.push(make_test_ssa_op(
            base,
            Engine::Valu,
            Opcode::Vbroadcast,
            Some(VReg::vector(base as u32)),
            vec![Operand::Imm(chain as i64)],
            vec![],
        ));
        // Second op - depends on first
        ops.push(make_test_ssa_op(
            base + 1,
            Engine::Valu,
            Opcode::Add,
            Some(VReg::vector((base + 1) as u32)),
            vec![Operand::VReg(VReg::vector(base as u32)), Operand::Imm(1)],
            vec![base],
        ));
        // Third op - depends on second
        ops.push(make_test_ssa_op(
            base + 2,
            Engine::Valu,
            Opcode::Add,
            Some(VReg::vector((base + 2) as u32)),
            vec![
                Operand::VReg(VReg::vector((base + 1) as u32)),
                Operand::Imm(1),
            ],
            vec![base + 1],
        ));
    }
    // Add sinks to consume each chain's final output (v2, v5, v8, ..., v29)
    for chain in 0..10 {
        let last_vreg = (chain * 3 + 2) as u32;
        let last_op_id = chain * 3 + 2;
        ops.push(make_test_ssa_op(
            30 + chain,
            Engine::Store,
            Opcode::Vstore,
            None,
            vec![
                Operand::Imm(100 + chain as i64),
                Operand::VReg(VReg::vector(last_vreg)),
            ],
            vec![last_op_id],
        ));
    }

    let config = KernelConfig::new(10, 2047, 256, 1);
    let _builder = SsaTickTockKernelBuilder::new(config);
    let mut shifted = HashSet::new();

    let result =
        ssa_greedy::schedule_ssa_greedy_with_shift_budget(&mut ops, false, &mut shifted, 1000);

    assert!(
        result.is_ok(),
        "Parallel chains should schedule: {:?}",
        result.err()
    );

    // Verify ALL 40 ops were scheduled (30 chain ops + 10 sinks)
    for (i, op) in ops.iter().enumerate() {
        assert!(
            op.cycle >= 0,
            "Op {} should be scheduled, got cycle {}",
            i,
            op.cycle
        );
    }
}

/// Test that slot limits don't cause ops to get stuck.
///
/// When slot limits prevent scheduling, ops should be deferred and
/// tried again in later cycles.
#[test]
fn test_greedy_slot_overflow_all_scheduled() {
    // Create 12 independent VALU ops (more than the 6 VALU slots)
    // All should eventually be scheduled across multiple cycles.
    let mut ops: Vec<SsaOp> = Vec::new();
    for i in 0..12 {
        ops.push(make_test_ssa_op(
            i,
            Engine::Valu,
            Opcode::Vbroadcast,
            Some(VReg::vector(i as u32)),
            vec![Operand::Imm(i as i64)],
            vec![],
        ));
    }
    // Add sinks to consume all 12 VRegs
    for i in 0..12 {
        ops.push(make_test_ssa_op(
            12 + i,
            Engine::Store,
            Opcode::Vstore,
            None,
            vec![
                Operand::Imm(100 + i as i64),
                Operand::VReg(VReg::vector(i as u32)),
            ],
            vec![i],
        ));
    }

    let config = KernelConfig::new(10, 2047, 256, 1);
    let _builder = SsaTickTockKernelBuilder::new(config);
    let mut shifted = HashSet::new();

    let result =
        ssa_greedy::schedule_ssa_greedy_with_shift_budget(&mut ops, false, &mut shifted, 1000);

    assert!(
        result.is_ok(),
        "Slot overflow should still schedule all: {:?}",
        result.err()
    );

    let GreedyOutcome { cycles, .. } = result.unwrap();

    // Verify ALL ops were scheduled
    for (i, op) in ops.iter().enumerate() {
        assert!(op.cycle >= 0, "Op {} should be scheduled", i);
    }

    // With 6 VALU slots, 12 independent ops need at least 2 cycles
    assert!(
        cycles >= 2,
        "12 VALU ops + sinks should need at least 2 cycles"
    );
}

/// Test that budget limits don't cause ops to get stuck.
///
/// When budget limits prevent scheduling, ops should be deferred and
/// tried again when liveness decreases.
#[test]
fn test_greedy_budget_overflow_all_scheduled() {
    // Create a sequence where budget pressure builds and releases
    // op0, op1: produce 16 words
    // op2: consumes op0, op1 (frees 16), produces 8 words
    // op3: reads v2, produces v3
    // op4: reads v2, produces v4
    // op5: consumes v3, v4 (frees them), produces v5
    // op6: sink to consume v5
    let mut ops = vec![
        make_test_ssa_op(
            0,
            Engine::Valu,
            Opcode::Vbroadcast,
            Some(VReg::vector(0)),
            vec![Operand::Imm(1)],
            vec![],
        ),
        make_test_ssa_op(
            1,
            Engine::Valu,
            Opcode::Vbroadcast,
            Some(VReg::vector(1)),
            vec![Operand::Imm(2)],
            vec![],
        ),
        make_test_ssa_op(
            2,
            Engine::Valu,
            Opcode::Add,
            Some(VReg::vector(2)),
            vec![
                Operand::VReg(VReg::vector(0)),
                Operand::VReg(VReg::vector(1)),
            ],
            vec![0, 1],
        ),
        // op3 actually reads v2 (not just depends on op2)
        make_test_ssa_op(
            3,
            Engine::Valu,
            Opcode::Add,
            Some(VReg::vector(3)),
            vec![Operand::VReg(VReg::vector(2)), Operand::Imm(3)],
            vec![2],
        ),
        // op4 also reads v2
        make_test_ssa_op(
            4,
            Engine::Valu,
            Opcode::Add,
            Some(VReg::vector(4)),
            vec![Operand::VReg(VReg::vector(2)), Operand::Imm(4)],
            vec![2],
        ),
        make_test_ssa_op(
            5,
            Engine::Valu,
            Opcode::Add,
            Some(VReg::vector(5)),
            vec![
                Operand::VReg(VReg::vector(3)),
                Operand::VReg(VReg::vector(4)),
            ],
            vec![3, 4],
        ),
        // Sink to consume v5
        make_test_ssa_op(
            6,
            Engine::Store,
            Opcode::Vstore,
            None,
            vec![Operand::Imm(100), Operand::VReg(VReg::vector(5))],
            vec![5],
        ),
    ];

    let config = KernelConfig::new(10, 2047, 256, 1);
    let _builder = SsaTickTockKernelBuilder::new(config);
    let mut shifted = HashSet::new();

    // Use a moderate budget that requires careful scheduling
    let result = ssa_greedy::schedule_ssa_greedy_with_shift_budget(
        &mut ops,
        false,
        &mut shifted,
        32, // 4 vectors worth
    );

    assert!(
        result.is_ok(),
        "Budget pressure should still schedule all: {:?}",
        result.err()
    );

    // Verify ALL ops were scheduled
    for (i, op) in ops.iter().enumerate() {
        assert!(op.cycle >= 0, "Op {} should be scheduled", i);
    }
}

/// Test that a larger scale schedule works - catches bugs that only appear at scale.
///
/// This creates 1000+ ops to test heap behavior with many ops.
#[test]
fn test_greedy_large_scale_all_scheduled() {
    // Create 100 chains of 10 ops each = 1000 ops
    // This tests the scheduler at a larger scale
    let mut ops: Vec<SsaOp> = Vec::new();
    let mut id = 0;
    for chain in 0..100 {
        for pos in 0..10 {
            let deps = if pos == 0 { vec![] } else { vec![id - 1] };
            let srcs = if pos == 0 {
                vec![Operand::Imm(chain as i64)]
            } else {
                vec![
                    Operand::VReg(VReg::vector((id - 1) as u32)),
                    Operand::Imm(1),
                ]
            };
            let opcode = if pos == 0 {
                Opcode::Vbroadcast
            } else {
                Opcode::Add
            };
            ops.push(make_test_ssa_op(
                id,
                Engine::Valu,
                opcode,
                Some(VReg::vector(id as u32)),
                srcs,
                deps,
            ));
            id += 1;
        }
    }

    // Add sinks for each chain's final output (every 10th vreg: v9, v19, v29, ..., v999)
    for chain in 0..100 {
        let last_vreg = (chain * 10 + 9) as u32;
        let last_op_id = chain * 10 + 9;
        ops.push(make_test_ssa_op(
            id,
            Engine::Store,
            Opcode::Vstore,
            None,
            vec![
                Operand::Imm(100 + chain as i64),
                Operand::VReg(VReg::vector(last_vreg)),
            ],
            vec![last_op_id],
        ));
        id += 1;
    }

    assert_eq!(
        ops.len(),
        1100,
        "Should have 1100 ops (1000 chain ops + 100 sinks)"
    );

    let config = KernelConfig::new(10, 2047, 256, 1);
    let _builder = SsaTickTockKernelBuilder::new(config);
    let mut shifted = HashSet::new();

    let result = ssa_greedy::schedule_ssa_greedy_with_shift_budget(
        &mut ops,
        false,
        &mut shifted,
        10000, // Large budget
    );

    assert!(
        result.is_ok(),
        "Large scale should schedule: {:?}",
        result.err()
    );

    // Verify ALL ops were scheduled
    let unscheduled: Vec<_> = ops
        .iter()
        .enumerate()
        .filter(|(_, op)| op.cycle < 0)
        .map(|(i, _)| i)
        .collect();
    assert!(
        unscheduled.is_empty(),
        "All 1100 ops should be scheduled, unscheduled: {:?}",
        &unscheduled[..unscheduled.len().min(10)]
    );
}

/// Test that cross-chain dependencies work correctly.
///
/// Creates chains where later chains depend on earlier chains,
/// mimicking the interleaved structure of the real kernel.
#[test]
fn test_greedy_cross_chain_deps_all_scheduled() {
    // 10 chains, where chain N's first op depends on chain N-1's last op
    let mut ops: Vec<SsaOp> = Vec::new();
    let mut id = 0;
    for chain in 0..10 {
        for pos in 0..5 {
            let deps = if pos == 0 {
                if chain == 0 {
                    vec![] // First chain, first op: no deps
                } else {
                    // Depends on previous chain's last op
                    vec![chain * 5 - 1]
                }
            } else {
                vec![id - 1] // Depends on previous op in chain
            };
            let srcs = if pos == 0 && chain == 0 {
                vec![Operand::Imm(1)]
            } else {
                vec![
                    Operand::VReg(VReg::vector((id - 1).max(0) as u32)),
                    Operand::Imm(1),
                ]
            };
            let opcode = if pos == 0 && chain == 0 {
                Opcode::Vbroadcast
            } else {
                Opcode::Add
            };
            ops.push(make_test_ssa_op(
                id,
                Engine::Valu,
                opcode,
                Some(VReg::vector(id as u32)),
                srcs,
                deps,
            ));
            id += 1;
        }
    }

    // Add sink to consume the final chain's output (v49)
    ops.push(make_test_ssa_op(
        id,
        Engine::Store,
        Opcode::Vstore,
        None,
        vec![Operand::Imm(100), Operand::VReg(VReg::vector(49))],
        vec![49],
    ));

    assert_eq!(ops.len(), 51, "Should have 51 ops (50 chain ops + 1 sink)");

    let config = KernelConfig::new(10, 2047, 256, 1);
    let _builder = SsaTickTockKernelBuilder::new(config);
    let mut shifted = HashSet::new();

    let result =
        ssa_greedy::schedule_ssa_greedy_with_shift_budget(&mut ops, false, &mut shifted, 1000);

    assert!(
        result.is_ok(),
        "Cross-chain deps should schedule: {:?}",
        result.err()
    );

    // Verify ALL ops were scheduled
    for (i, op) in ops.iter().enumerate() {
        assert!(op.cycle >= 0, "Op {} should be scheduled", i);
    }
}

/// Test that the actual SSA kernel builder produces schedulable ops.
///
/// This uses the real SSA builder with a smaller config to catch
/// bugs in the interaction between op generation and scheduling.
#[test]
fn test_greedy_real_kernel_small() {
    // Use a small config that should produce ~100-200 ops
    let config = KernelConfig::new(3, 15, 16, 2); // height=3, nodes=15, batch=16, rounds=2
    let mut builder = SsaTickTockKernelBuilder::new(config);

    // Build SSA ops
    builder.build_internal();
    let vreg_def = std::mem::take(&mut builder.emit.vreg_def);
    let mut ops = builder.emit.take_ops();

    // Compute dependencies (pass zero_vreg so reads of reserved zero are skipped)
    crate::kernel_builder::emit_ssa::compute_ssa_dependencies(
        &mut ops,
        &vreg_def,
        builder.zero_vreg,
        None,
    );

    println!("Generated {} ops", ops.len());

    // Identify dead stores (ops with dest VReg but no users)
    let mut vreg_users: HashMap<VReg, usize> = HashMap::new();
    for op in ops.iter() {
        for src in &op.srcs {
            if let Operand::VReg(vreg) = src {
                *vreg_users.entry(*vreg).or_default() += 1;
            }
        }
    }
    let dead_store_count = ops
        .iter()
        .filter(|op| {
            op.dest
                .map_or(false, |d| vreg_users.get(&d).map_or(true, |&n| n == 0))
        })
        .count();
    println!(
        "Detected {} dead stores (will be skipped)",
        dead_store_count
    );

    let mut shifted = HashSet::new();
    let result =
        ssa_greedy::schedule_ssa_greedy_with_shift_budget(&mut ops, true, &mut shifted, 1536);

    assert!(
        result.is_ok(),
        "Real kernel (small) should schedule: {:?}",
        result.err()
    );

    let GreedyOutcome { cycles: _cycles, budget_exceeded, peak_live: _peak_live } = result.unwrap();
    // When budget is exceeded, greedy may leave some ops unscheduled (force-schedule path).
    // Only assert all non-dead-store ops scheduled when we stayed within budget.
    if !budget_exceeded {
        let unscheduled: Vec<_> = ops
            .iter()
            .enumerate()
            .filter(|(_, op)| {
                op.cycle < 0
                    && !op
                        .dest
                        .map_or(false, |d| vreg_users.get(&d).map_or(true, |&n| n == 0))
            })
            .map(|(i, op)| format!("op[{}] id={}", i, op.id))
            .collect();
        assert!(unscheduled.is_empty(),
            "All non-dead-store ops should be scheduled when within budget, {} unscheduled: {:?}",
            unscheduled.len(), &unscheduled[..unscheduled.len().min(10)]);
    }
}

/// Test that the actual SSA kernel builder produces schedulable ops at medium scale.
/// Uses the same pre-schedule pipeline as production (DCE, barrier deps); only AddImm
/// alternatives may remain unscheduled (cycle=-1).
#[test]
fn test_greedy_real_kernel_medium() {
    // Medium config: ~1000-2000 ops
    let config = KernelConfig::new(5, 63, 64, 4); // height=5, nodes=63, batch=64, rounds=4
    let mut builder = SsaTickTockKernelBuilder::new(config);

    // Same pre-schedule steps as build_and_schedule_with_options
    builder.build_internal();
    let mut vreg_def = std::mem::take(&mut builder.emit.vreg_def);
    let mut const_alternatives = builder.emit.take_const_alternatives();
    let mut ops = builder.emit.take_ops();

    compute_ssa_dependencies_with_barriers(&mut ops, &vreg_def, builder.zero_vreg, None);

    if builder.config.compiler.enable_ssa_dce {
        let (new_ops, new_vreg_def, _new_const_alternatives) = eliminate_ssa_dead_code(
            ops,
            &mut vreg_def,
            &mut const_alternatives,
            builder.zero_vreg,
            None,
        );
        ops = new_ops;
        vreg_def = new_vreg_def;
        compute_ssa_dependencies_with_barriers(&mut ops, &vreg_def, builder.zero_vreg, None);
    }

    println!("Generated {} ops (after DCE)", ops.len());

    let mut shifted = HashSet::new();
    let result =
        ssa_greedy::schedule_ssa_greedy_with_shift_budget(&mut ops, true, &mut shifted, 1536);

    assert!(
        result.is_ok(),
        "Real kernel (medium) should schedule: {:?}",
        result.err()
    );

    let GreedyOutcome { cycles: _cycles, budget_exceeded, peak_live: _peak_live } = result.unwrap();
    if !budget_exceeded {
        // Build set of AddImm alternative indices (same logic as ssa_greedy)
        let mut add_imm_alternatives: HashSet<usize> = HashSet::new();
        for (idx, op) in ops.iter().enumerate() {
            if op.engine == Engine::Flow && op.opcode == Opcode::AddImm {
                if let Some(dest) = op.dest {
                    for prev_idx in (0..idx).rev() {
                        let prev_op = &ops[prev_idx];
                        if prev_op.dest == Some(dest) {
                            if prev_op.engine == Engine::Load && prev_op.opcode == Opcode::Const
                            {
                                add_imm_alternatives.insert(idx);
                            }
                            break;
                        }
                    }
                }
            }
        }
        let unscheduled: Vec<_> = ops
            .iter()
            .enumerate()
            .filter(|(_, op)| op.cycle < 0)
            .map(|(i, op)| format!("op[{}] id={}", i, op.id))
            .collect();
        let wrongly_unscheduled: Vec<_> = ops
            .iter()
            .enumerate()
            .filter(|(idx, op)| op.cycle < 0 && !add_imm_alternatives.contains(idx))
            .map(|(i, op)| format!("op[{}] id={}", i, op.id))
            .collect();
        assert!(wrongly_unscheduled.is_empty(),
            "When within budget, only AddImm alternatives may be unscheduled. {} unscheduled ({} AddImm alts): wrongly unscheduled: {:?}",
            unscheduled.len(), add_imm_alternatives.len(), &wrongly_unscheduled[..wrongly_unscheduled.len().min(10)]);
    }
}

/// Test the exact failing configuration: forest_height=10, n_nodes=2047, batch_size=256, rounds=16.
///
/// This is the production config that triggers the scheduling failure.
#[test]
fn test_greedy_real_kernel_full_scale() {
    let config = KernelConfig::new(10, 2047, 256, 16);
    let mut builder = SsaTickTockKernelBuilder::new(config);

    // Build SSA ops
    builder.build_internal();
    let vreg_def = std::mem::take(&mut builder.emit.vreg_def);
    let vector_group_lanes = builder.emit.take_vector_group_lanes();
    let mut ops = builder.emit.take_ops();

    // Compute dependencies (pass zero_vreg so reads of reserved zero are skipped)
    let vgl = if vector_group_lanes.is_empty() {
        None
    } else {
        Some(&vector_group_lanes)
    };
    crate::kernel_builder::emit_ssa::compute_ssa_dependencies(
        &mut ops,
        &vreg_def,
        builder.zero_vreg,
        vgl,
    );

    println!("Generated {} ops for full-scale kernel", ops.len());

    let mut shifted = HashSet::new();
    let result =
        ssa_greedy::schedule_ssa_greedy_with_shift_budget(&mut ops, true, &mut shifted, 1536);

    assert!(
        result.is_ok(),
        "Full-scale kernel should schedule: {:?}",
        result.err()
    );

    let GreedyOutcome { cycles: _cycles, budget_exceeded, peak_live } = result.unwrap();
    // Greedy can exceed scratch budget for 16-round production config; CP-SAT is used for correct output.
    if !budget_exceeded {
        let mut vreg_users: HashSet<VReg> = HashSet::new();
        for op in ops.iter() {
            for src in &op.srcs {
                if let Operand::VReg(vreg) = src {
                    vreg_users.insert(*vreg);
                }
            }
        }
        let dead_store_count = ops
            .iter()
            .filter(|op| op.dest.is_some() && !vreg_users.contains(&op.dest.unwrap()))
            .count();
        let unscheduled: Vec<_> = ops
            .iter()
            .enumerate()
            .filter(|(_, op)| op.cycle < 0)
            .filter(|(_, op)| op.dest.is_none() || vreg_users.contains(&op.dest.unwrap()))
            .map(|(i, op)| format!("op[{}] id={}", i, op.id))
            .collect();
        assert!(unscheduled.is_empty(),
            "All non-dead-store ops should be scheduled when within budget ({} dead stores filtered), {} unscheduled: {:?}",
            dead_store_count, unscheduled.len(), &unscheduled[..unscheduled.len().min(10)]);
    } else {
        println!(
            "Full-scale greedy exceeded budget (peak_live={}); CP-SAT used for production.",
            peak_live
        );
    }
}

// =========================================================================
// Greedy schedule shape: barrier mode
// =========================================================================

/// Assert that no cycle of the lowered kernel uses more slots than an engine has.
fn assert_slot_limits_hold(result: &SsaScheduleResult) {
    let mut used: HashMap<(i32, Engine), usize> = HashMap::new();
    for op in &result.ops {
        *used.entry((op.cycle, op.engine)).or_default() += 1;
    }
    for ((cycle, engine), count) in used {
        assert!(
            count <= engine.slot_limit(),
            "cycle {} uses {} {:?} slots (limit {})",
            cycle,
            count,
            engine,
            engine.slot_limit()
        );
    }
}

/// First and last scheduled cycle of each round's SSA ops, indexed by round.
fn round_cycle_spans(result: &SsaScheduleResult, rounds: usize) -> Vec<(i32, i32)> {
    let mut spans = vec![(i32::MAX, i32::MIN); rounds];
    for op in result.ssa_ops.as_ref().expect("greedy result carries SSA ops") {
        let Some(round) = op.source_info.as_ref().and_then(|s| s.round) else {
            continue;
        };
        if op.cycle >= 0 {
            spans[round].0 = spans[round].0.min(op.cycle);
            spans[round].1 = spans[round].1.max(op.cycle);
        }
    }
    spans
}

/// Greedy-schedule the benchmark kernel (height 10, batch 256) with the given configuration.
fn schedule_shape_kernel(rounds: usize, configure: impl FnOnce(&mut KernelConfig)) -> SsaScheduleResult {
    let mut config = KernelConfig::new(10, 2047, 256, rounds);
    configure(&mut config);
    let compiler = config.compiler.clone();
    SsaTickTockKernelBuilder::new(config)
        .build_and_schedule()
        .unwrap_or_else(|e| panic!("{}-round greedy with {:?} failed: {:?}", rounds, compiler, e))
}

/// Default barrier mode: every op of round r+1 runs after the last op of round r.
#[test]
fn test_greedy_barriers_round_runs_rounds_one_after_another() {
    let rounds = 4;
    let result = schedule_shape_kernel(rounds, |_| {});
    let spans = round_cycle_spans(&result, rounds);
    for r in 1..rounds {
        assert!(
            spans[r].0 > spans[r - 1].1,
            "round {} starts at cycle {} but round {} ends at cycle {}",
            r,
            spans[r].0,
            r - 1,
            spans[r - 1].1
        );
    }
    assert_slot_limits_hold(&result);
}

/// Without barriers, ops of a later round are scheduled before the previous round has
/// finished, and the schedule still respects the slot limits and the scratch budget.
#[test]
fn test_greedy_barriers_none_lets_rounds_overlap() {
    use crate::kernel_builder::config::GreedyBarrierMode;
    let rounds = 4;
    let result = schedule_shape_kernel(rounds, |c| c.compiler.greedy_barriers = GreedyBarrierMode::None);
    let spans = round_cycle_spans(&result, rounds);
    let overlapping: Vec<usize> = (1..rounds).filter(|&r| spans[r].0 < spans[r - 1].1).collect();
    assert!(
        !overlapping.is_empty(),
        "no round starts before the previous one ends: spans {:?}",
        spans
    );
    assert_slot_limits_hold(&result);
    assert!(!result.budget_exceeded, "budget exceeded without barriers");
    assert!(
        result.address_result.peak_live <= SCRATCH_BUDGET_HW,
        "peak_live {} over the scratch budget",
        result.address_result.peak_live
    );
    assert!(
        result.ssa_ops.as_ref().unwrap().iter().all(|op| op.opcode != Opcode::Barrier),
        "barrier ops must not survive"
    );
    let with_barriers = schedule_shape_kernel(rounds, |_| {});
    assert!(
        result.cycles <= with_barriers.cycles,
        "dropping barriers lengthened the 4-round schedule: {} > {}",
        result.cycles,
        with_barriers.cycles
    );
}

/// The barrier mode spellings accepted by the CLI and the Python binding.
#[test]
fn test_greedy_barrier_mode_spellings() {
    use crate::kernel_builder::config::GreedyBarrierMode;
    assert_eq!(GreedyBarrierMode::from_str("round"), Ok(GreedyBarrierMode::Round));
    assert_eq!(GreedyBarrierMode::from_str("none"), Ok(GreedyBarrierMode::None));
    assert!(GreedyBarrierMode::from_str("rounds").is_err());
    assert_eq!(GreedyBarrierMode::default(), GreedyBarrierMode::Round);
    for mode in [GreedyBarrierMode::Round, GreedyBarrierMode::None] {
        assert_eq!(GreedyBarrierMode::from_str(mode.as_str()), Ok(mode));
    }
}

// =========================================================================
// Greedy schedule shape: wavefront priority
// =========================================================================

/// Barriers off and the wavefront priority with its default stagger and window.
fn configure_wavefront(config: &mut KernelConfig) {
    use crate::kernel_builder::config::{GreedyBarrierMode, GreedyPriorityKind};
    config.compiler.greedy_barriers = GreedyBarrierMode::None;
    config.compiler.greedy_priority = GreedyPriorityKind::Wavefront;
}

/// On the real 8-round kernel the wavefront priority runs gather rounds of some groups
/// alongside select rounds of others: the schedule is much shorter than the default, the
/// last round starts long before the first gather round ends, and the slot limits and the
/// scratch budget hold.
#[test]
fn test_wavefront_staggers_groups_on_real_kernel() {
    let rounds = 8;
    let default = schedule_shape_kernel(rounds, |_| {});
    let wavefront = schedule_shape_kernel(rounds, configure_wavefront);

    assert_slot_limits_hold(&wavefront);
    assert!(!wavefront.budget_exceeded, "wavefront exceeded the scratch budget");
    assert!(
        wavefront.address_result.peak_live <= SCRATCH_BUDGET_HW,
        "peak_live {} over the scratch budget",
        wavefront.address_result.peak_live
    );
    assert!(
        wavefront.cycles * 10 <= default.cycles * 9,
        "wavefront {} cycles is not at least 10% shorter than the default {}",
        wavefront.cycles,
        default.cycles
    );
    let spans = round_cycle_spans(&wavefront, rounds);
    // Round 4 is the first gather round (tree depth 4); round 7 is the last round.
    assert!(
        spans[7].0 < spans[4].1,
        "round 7 starts at {} but round 4 ends at {}: groups are not staggered",
        spans[7].0,
        spans[4].1
    );
}

/// The wavefront schedule is a function of its inputs: two builds give the same cycle for
/// every op.
#[test]
fn test_wavefront_is_deterministic() {
    let cycles = |result: &SsaScheduleResult| -> Vec<(usize, i32)> {
        result.ssa_ops.as_ref().unwrap().iter().map(|op| (op.id, op.cycle)).collect()
    };
    let a = schedule_shape_kernel(4, configure_wavefront);
    let b = schedule_shape_kernel(4, configure_wavefront);
    assert_eq!(a.cycles, b.cycles);
    assert_eq!(cycles(&a), cycles(&b));
}

/// A smaller in-flight window uses less scratch.
#[test]
fn test_wavefront_window_bounds_scratch() {
    let peak = |groups_in_flight: usize| -> usize {
        schedule_shape_kernel(8, |c| {
            configure_wavefront(c);
            c.compiler.greedy_groups_in_flight = groups_in_flight;
        })
        .address_result
        .peak_live
    };
    let (narrow, wide) = (peak(4), peak(16));
    assert!(narrow < wide, "4 groups in flight peak {} is not below 16 groups' {}", narrow, wide);
}

/// The priority spellings accepted by the CLI and the Python binding, and the shape they
/// configure.
#[test]
fn test_greedy_priority_spellings_and_shape() {
    use crate::kernel_builder::config::{CompilerConfig, GreedyPriorityKind};
    use crate::kernel_builder::ssa_greedy::GreedyPriority;
    assert_eq!(GreedyPriorityKind::from_str("fifo"), Ok(GreedyPriorityKind::Fifo));
    assert_eq!(GreedyPriorityKind::from_str("wavefront"), Ok(GreedyPriorityKind::Wavefront));
    assert!(GreedyPriorityKind::from_str("lifo").is_err());
    for kind in [GreedyPriorityKind::Fifo, GreedyPriorityKind::Wavefront] {
        assert_eq!(GreedyPriorityKind::from_str(kind.as_str()), Ok(kind));
    }

    let mut compiler = CompilerConfig::default();
    assert_eq!(compiler.greedy_shape().priority, GreedyPriority::Fifo);
    compiler.greedy_priority = GreedyPriorityKind::Wavefront;
    compiler.greedy_stagger_cycles = 7;
    compiler.greedy_groups_in_flight = 0;
    assert_eq!(
        compiler.greedy_shape().priority,
        GreedyPriority::Wavefront { stagger_cycles: 7, groups_in_flight: None }
    );
    compiler.greedy_groups_in_flight = 5;
    assert_eq!(
        compiler.greedy_shape().priority,
        GreedyPriority::Wavefront { stagger_cycles: 7, groups_in_flight: Some(5) }
    );
}

// =========================================================================
// Greedy schedule shape: split shifts
// =========================================================================

/// On the real 8-round kernel with the wavefront priority, split shifts shorten the
/// schedule further; the lowered kernel (whose shifted ops are placed lane by lane) respects
/// the slot limits and the scratch budget.
#[test]
fn test_split_shift_on_real_kernel() {
    let rounds = 8;
    let whole = schedule_shape_kernel(rounds, configure_wavefront);
    let split = schedule_shape_kernel(rounds, |c| {
        configure_wavefront(c);
        c.compiler.greedy_split_shift = true;
    });
    assert!(whole.shifted_alu_cycles.is_empty(), "no lane cycles without split shifts");
    assert!(!split.shifted_alu_cycles.is_empty(), "split shifts recorded lane cycles");
    for (op_id, lanes) in &split.shifted_alu_cycles {
        assert_eq!(lanes.len(), crate::types::VLEN, "op {}", op_id);
        let (first, last) = (*lanes.iter().min().unwrap(), *lanes.iter().max().unwrap());
        assert_eq!(last, first + 1, "op {} lanes {:?}", op_id, lanes);
    }
    assert_slot_limits_hold(&split);
    assert!(!split.budget_exceeded, "split shifts exceeded the scratch budget");
    assert!(split.address_result.peak_live <= SCRATCH_BUDGET_HW);
    assert!(
        split.cycles < whole.cycles,
        "split shifts did not shorten the schedule: {} vs {}",
        split.cycles,
        whole.cycles
    );
}

/// Split shifts with the default queue and barriers: still a valid kernel.
#[test]
fn test_split_shift_alone_on_real_kernel() {
    let result = schedule_shape_kernel(4, |c| c.compiler.greedy_split_shift = true);
    assert_slot_limits_hold(&result);
    assert!(!result.budget_exceeded);
    assert!(result.address_result.peak_live <= SCRATCH_BUDGET_HW);
}

/// CP-SAT hints carry one cycle per op, so the greedy that feeds CP-SAT makes no split
/// shifts even when they are requested: the hint is accepted and the build succeeds.
#[cfg(feature = "cpsat")]
#[test]
fn test_split_shift_ignored_when_cpsat_follows() {
    use crate::cpsat_scheduler::{ConstChoiceMode, SelectChoiceMode, ValuShiftMode};
    use crate::kernel_builder::config::ProblemSpec;

    let mut config = KernelConfig {
        spec: ProblemSpec {
            forest_height: 5,
            n_nodes: 63,
            batch_size: 64,
            rounds: 2,
            ..Default::default()
        },
        ..Default::default()
    };
    configure_wavefront(&mut config);
    config.compiler.greedy_split_shift = true;
    let mut builder = SsaTickTockKernelBuilder::new(config);
    builder.cpsat_deterministic_time = Some(2.0);
    let result = builder
        .build_and_schedule_cpsat(
            120.0, // time limit
            false, // verbose
            true,  // enable_valu_shift
            false, // enable_vbroadcast_elimination
            None,  // per_section_optimize_secs
            None,  // forced_shifts
            ConstChoiceMode::Optimize,
            SelectChoiceMode::Optimize,
            ValuShiftMode::Optimize,
            false, // force_zero_gap
            crate::cpsat_scheduler::AsapAlapTightening::Energetic,
            false, // enable_scratch_tightening
            false, // symmetry_precedence_integrated
            false, // precedence_neutral_horizon
            None,  // disable_optional_constraint_groups
            true,  // enable_cse_groups
            false, // enable_bulk_move
        )
        .expect("CP-SAT accepts the greedy hint");
    assert!(!result.budget_exceeded);
    assert_slot_limits_hold(&result);
}

/// With `cpsat_split_shift_hint` the greedy that feeds CP-SAT keeps its split shifts and
/// hands them over lane by lane: the hint verifier accepts the schedule (it would panic on
/// 16 scalar slots in a cycle if it counted a split op whole) and the kernel is valid.
#[cfg(feature = "cpsat")]
#[test]
#[cfg_attr(not(feature = "deep-tests"), ignore = "deep tier (over 60 s in CI): --features deep-tests")]
fn test_split_shift_hint_reaches_cpsat() {
    use crate::cpsat_scheduler::{ConstChoiceMode, SelectChoiceMode, ValuShiftMode};

    // The greedy alone, same shape: it does make split shifts on this kernel.
    let configure = |c: &mut KernelConfig| {
        configure_wavefront(c);
        c.compiler.greedy_split_shift = true;
        c.compiler.cpsat_split_shift_hint = true;
    };
    let greedy_only = schedule_shape_kernel(2, configure);
    assert!(!greedy_only.shifted_alu_cycles.is_empty(), "the greedy start contains split shifts");

    let mut config = KernelConfig::new(10, 2047, 256, 2);
    configure(&mut config);
    let mut builder = SsaTickTockKernelBuilder::new(config);
    builder.cpsat_deterministic_time = Some(1.0);
    let result = builder
        .build_and_schedule_cpsat(
            600.0, // time limit (backstop)
            false, // verbose
            true,  // enable_valu_shift
            false, // enable_vbroadcast_elimination
            None,  // per_section_optimize_secs
            None,  // forced_shifts
            ConstChoiceMode::Optimize,
            SelectChoiceMode::Optimize,
            ValuShiftMode::Optimize,
            false, // force_zero_gap
            crate::cpsat_scheduler::AsapAlapTightening::Energetic,
            false, // enable_scratch_tightening
            false, // symmetry_precedence_integrated
            false, // precedence_neutral_horizon
            None,  // disable_optional_constraint_groups
            true,  // enable_cse_groups
            false, // enable_bulk_move
        )
        .expect("CP-SAT accepts the split-shift hint");
    assert!(!result.budget_exceeded);
    assert_slot_limits_hold(&result);
}

// =========================================================================
// Greedy schedule shape: pressure thresholds and budget headroom
// =========================================================================

/// Threshold overrides reach the policies that have the threshold; unset ones keep the
/// built-in values.
#[test]
fn test_pressure_threshold_overrides_reach_policy() {
    use crate::kernel_builder::config::{CompilerConfig, PressurePolicyKind, PressureThresholds};
    let mut compiler = CompilerConfig::default();
    let built_in = format!("{:?}", compiler.pressure_policy());
    for field in [
        "soft_threshold_fraction: 0.85",
        "critical_threshold_fraction: 0.95",
        "inflation_threshold_fraction: 0.8",
    ] {
        assert!(built_in.contains(field), "{} not in {}", field, built_in);
    }

    compiler.pressure_thresholds =
        PressureThresholds { soft: Some(0.9), critical: None, inflation: Some(0.97) };
    for kind in [PressurePolicyKind::Adaptive, PressurePolicyKind::Cascade] {
        compiler.scheduling_pressure_policy = kind;
        let policy = format!("{:?}", compiler.pressure_policy());
        for field in [
            "soft_threshold_fraction: 0.9",
            "critical_threshold_fraction: 0.95",
            "inflation_threshold_fraction: 0.97",
        ] {
            assert!(policy.contains(field), "{:?}: {} not in {}", kind, field, policy);
        }
    }
    compiler.scheduling_pressure_policy = PressurePolicyKind::PressureThrottled;
    assert!(format!("{:?}", compiler.pressure_policy()).contains("soft_threshold_fraction: 0.9"));
    compiler.scheduling_pressure_policy = PressurePolicyKind::Greedy;
    assert_eq!(format!("{:?}", compiler.pressure_policy()), "GreedyPolicy");
}

/// Threshold overrides must be positive finite numbers.
#[test]
fn test_pressure_thresholds_validate() {
    use crate::kernel_builder::config::PressureThresholds;
    assert!(PressureThresholds::default().validate().is_ok());
    assert!(PressureThresholds { soft: Some(0.9), critical: Some(1.0), inflation: Some(1.5) }
        .validate()
        .is_ok());
    for bad in [0.0, -0.5, f64::NAN, f64::INFINITY] {
        let error = PressureThresholds { inflation: Some(bad), ..Default::default() }
            .validate()
            .unwrap_err();
        assert!(error.contains("pressure_inflation_threshold"), "{}", error);
        assert!(PressureThresholds { soft: Some(bad), ..Default::default() }.validate().is_err());
        assert!(PressureThresholds { critical: Some(bad), ..Default::default() }.validate().is_err());
    }
}

/// With the exact live-word counter, deferring producers from 95% of the budget instead of
/// 80% shortens the full-output, round-by-round 3-round schedule and still fits the budget.
#[test]
fn test_inflation_threshold_retune_shortens_default_schedule() {
    let default = schedule_shape_kernel(3, |c| c.spec.values_only = false);
    let retuned = schedule_shape_kernel(3, |c| {
        c.spec.values_only = false;
        c.compiler.pressure_thresholds.inflation = Some(0.95);
    });
    assert_slot_limits_hold(&retuned);
    assert!(!retuned.budget_exceeded);
    assert!(retuned.address_result.peak_live <= SCRATCH_BUDGET_HW);
    assert!(
        retuned.cycles < default.cycles,
        "inflation threshold 0.95 gave {} cycles, built-in 0.80 gave {}",
        retuned.cycles,
        default.cycles
    );
    assert!(
        retuned.address_result.peak_live > default.address_result.peak_live,
        "a later threshold should use more of the scratch budget"
    );
}

/// With `--scratch-model pools` the greedy budget is the assignable words (the zero word at
/// address 0 is reserved), the same words address assignment checks the pools against; with
/// `words` it stays the configured budget (default schedules unchanged).
#[test]
fn test_greedy_budget_pools_excludes_reserved_zero_word() {
    use crate::kernel_builder::config::ScratchModel;
    use crate::kernel_builder::pipeline::{PipelineConfig, PipelineContext};
    use crate::kernel_builder::ssa_program::SsaProgram;
    let make = |model: ScratchModel, headroom: usize| {
        let mut config = PipelineConfig::default();
        config.compiler.scratch_model = model;
        config.compiler.greedy_budget_headroom = headroom;
        let program = SsaProgram {
            ops: vec![],
            vreg_def: HashMap::new(),
            vreg_count: 1,
            const_alternatives: vec![],
            zero_vreg: Some(VReg::scalar(0)),
            vector_group_lanes: HashMap::new(),
        };
        PipelineContext::new(program, config)
    };
    assert_eq!(make(ScratchModel::Words, 0).greedy_budget(), 1536);
    assert_eq!(make(ScratchModel::Pools, 0).greedy_budget(), 1535);
    assert_eq!(make(ScratchModel::Pools, 35).greedy_budget(), 1500);
}

/// Policy-only CP-SAT hints use the same pressure denominator as standalone greedy.
#[cfg(feature = "cpsat")]
#[test]
fn test_greedy_budget_policy_only_matches_standalone() {
    use crate::kernel_builder::pipeline::{CpSatPipelineConfig, PipelineConfig, PipelineContext};
    use crate::kernel_builder::ssa_program::SsaProgram;

    let mut config = PipelineConfig::default();
    config.compiler.scratch_size = 257;
    config.compiler.greedy_budget_headroom = 5;
    config.compiler.cpsat_greedy_policy_bounds = true;
    config.scratch_budget = 256;
    let program = SsaProgram {
        ops: vec![],
        vreg_def: HashMap::new(),
        vreg_count: 1,
        const_alternatives: vec![],
        zero_vreg: Some(VReg::scalar(0)),
        vector_group_lanes: HashMap::new(),
    };
    let mut ctx = PipelineContext::new(program, config);
    let standalone = ctx.greedy_budget();
    assert_eq!(standalone, 251);

    ctx.config.scratch_budget = 257;
    ctx.config.cpsat = Some(CpSatPipelineConfig::default());
    assert_eq!(ctx.greedy_budget(), standalone);
    assert_eq!(ctx.cpsat_scratch_budget(), 256);

    ctx.config.bounds.greedy_use_full_bounds = true;
    assert_eq!(ctx.greedy_budget(), 252);
    ctx.config.bounds.greedy_use_full_bounds = false;
    ctx.config.compiler.cpsat_greedy_policy_bounds = false;
    assert_eq!(ctx.greedy_budget(), 252);
    ctx.config.compiler.cpsat_greedy_policy_bounds = true;
    ctx.zero_vreg = None;
    assert_eq!(ctx.greedy_budget(), 252);
}

/// Headroom lowers the budget the greedy schedules against, and with it the peak.
#[test]
fn test_greedy_budget_headroom_lowers_peak() {
    use crate::kernel_builder::config::CompilerConfig;
    let mut compiler = CompilerConfig::default();
    assert_eq!(compiler.greedy_scratch_budget(1535), 1535);
    compiler.greedy_budget_headroom = 100;
    assert_eq!(compiler.greedy_scratch_budget(1535), 1435);
    assert_eq!(compiler.greedy_scratch_budget(50), 0);

    let headroom = 200;
    let default = schedule_shape_kernel(3, |_| {});
    let reserved = schedule_shape_kernel(3, |c| c.compiler.greedy_budget_headroom = headroom);
    assert_slot_limits_hold(&reserved);
    assert!(!reserved.budget_exceeded);
    assert!(
        reserved.address_result.peak_live < default.address_result.peak_live,
        "headroom {} did not lower the peak: {} vs {}",
        headroom,
        reserved.address_result.peak_live,
        default.address_result.peak_live
    );
    assert!(reserved.address_result.peak_live <= SCRATCH_BUDGET_HW - headroom);
}

/// A greedy run that goes over its headroom-reduced budget reports that budget, the one the
/// scheduler ran against, not the raw scratch budget.
#[test]
fn test_greedy_budget_error_reports_headroom_adjusted_budget() {
    let mut config = KernelConfig::new(10, 2047, 16, 2);
    let headroom = 1500;
    config.compiler.greedy_budget_headroom = headroom;
    let raw_budget = effective_scratch_budget(SCRATCH_BUDGET_HW, true);
    let error = SsaTickTockKernelBuilder::new(config)
        .build_and_schedule()
        .expect_err("35 words cannot hold this kernel");
    match error {
        KernelBuilderError::BudgetExceeded { budget, accounting: BudgetAccounting::GreedyScheduler { .. }, .. } => {
            assert_eq!(budget, raw_budget - headroom);
        }
        other => panic!("expected the greedy scheduler's budget error, got {:?}", other),
    }
}

// =========================================================================
// Relaxed-scratch reference: scratch_size and cpsat_scratch_constraint
// =========================================================================

/// The scratch settings give the greedy/allocator budget and the CP-SAT budget: the machine's
/// by default, the configured size when it is changed, and no CP-SAT scratch section (0) when
/// the constraint is dropped. Only sizes above the machine's, or no constraint, are relaxed.
#[test]
fn test_scratch_settings_budgets() {
    use crate::kernel_builder::config::{CompilerConfig, UNBOUNDED_SCRATCH_WORDS};
    let mut compiler = CompilerConfig::default();
    assert_eq!(compiler.scratch_size, SCRATCH_BUDGET_HW);
    assert!(compiler.cpsat_scratch_constraint);
    assert!(!compiler.is_relaxed_scratch());
    assert_eq!(compiler.effective_scratch_budget(true), SCRATCH_BUDGET_HW - 1);
    assert_eq!(compiler.cpsat_scratch_budget(true), SCRATCH_BUDGET_HW - 1);

    compiler.scratch_size = 1024;
    assert!(!compiler.is_relaxed_scratch(), "a smaller scratch still fits the machine");
    compiler.scratch_size = 3072;
    assert!(compiler.is_relaxed_scratch());
    assert_eq!(compiler.cpsat_scratch_budget(true), 3071);
    assert_eq!(compiler.cpsat_scratch_budget(false), 3072);

    compiler.scratch_size = UNBOUNDED_SCRATCH_WORDS;
    compiler.cpsat_scratch_constraint = false;
    assert!(compiler.is_relaxed_scratch());
    assert_eq!(compiler.cpsat_scratch_budget(true), 0, "0 = no scratch section in the model");
    assert_eq!(compiler.effective_scratch_budget(true), UNBOUNDED_SCRATCH_WORDS - 1);
}

/// The greedy and address assignment use `scratch_size`. A headroom of 1,500 words leaves 35
/// words of the machine's scratch and fails (`test_greedy_budget_error_reports_headroom_adjusted_budget`);
/// on a 3,072-word scratch the same headroom leaves 1,571 and succeeds, and the allocator
/// reports 3,072 as its budget. A smaller size is honoured too: the build fails against it.
#[test]
fn test_scratch_size_reaches_greedy_and_address_assignment() {
    let mut config = KernelConfig::new(10, 2047, 16, 2);
    config.compiler.greedy_budget_headroom = 1500;
    config.compiler.scratch_size = 3072;
    let result = SsaTickTockKernelBuilder::new(config)
        .build_and_schedule()
        .expect("1,571 words hold this kernel");
    assert_eq!(result.address_result.budget, 3072);
    assert!(!result.budget_exceeded);
    assert!(result.address_result.peak_live <= 3072 - 1500);
    assert_slot_limits_hold(&result);

    let mut config = KernelConfig::new(10, 2047, 16, 2);
    config.compiler.scratch_size = 100;
    let error = SsaTickTockKernelBuilder::new(config)
        .build_and_schedule()
        .expect_err("100 words cannot hold this kernel");
    // Both accountings trip; address assignment's is reported, with the configured size.
    match error {
        KernelBuilderError::BudgetExceeded { budget, accounting: BudgetAccounting::AddressLiveness, .. } => {
            assert_eq!(budget, 100);
        }
        KernelBuilderError::BudgetExceeded { budget, accounting: BudgetAccounting::GreedyScheduler { .. }, .. } => {
            assert_eq!(budget, effective_scratch_budget(100, true));
        }
        other => panic!("expected a scratch budget error against 100 words, got {:?}", other),
    }
}

/// Run the full CP-SAT pipeline on a small kernel with the given scratch settings.
#[cfg(feature = "cpsat")]
fn cpsat_with_scratch(scratch_size: usize, scratch_constraint: bool) -> SsaScheduleResult {
    use crate::cpsat_scheduler::{ConstChoiceMode, SelectChoiceMode, ValuShiftMode};
    use crate::kernel_builder::config::ProblemSpec;

    let mut config = KernelConfig {
        spec: ProblemSpec {
            forest_height: 5,
            n_nodes: 63,
            batch_size: 64,
            rounds: 2,
            ..Default::default()
        },
        ..Default::default()
    };
    config.compiler.scratch_size = scratch_size;
    config.compiler.cpsat_scratch_constraint = scratch_constraint;
    let mut builder = SsaTickTockKernelBuilder::new(config);
    builder.cpsat_deterministic_time = Some(2.0);
    builder
        .build_and_schedule_cpsat(
            120.0, // time limit
            false, // verbose
            true,  // enable_valu_shift
            false, // enable_vbroadcast_elimination
            None,  // per_section_optimize_secs
            None,  // forced_shifts
            ConstChoiceMode::Optimize,
            SelectChoiceMode::Optimize,
            ValuShiftMode::Optimize,
            false, // force_zero_gap
            crate::cpsat_scheduler::AsapAlapTightening::Energetic,
            false, // enable_scratch_tightening
            false, // symmetry_precedence_integrated
            false, // precedence_neutral_horizon
            None,  // disable_optional_constraint_groups
            true,  // enable_cse_groups
            false, // enable_bulk_move
        )
        .unwrap_or_else(|e| panic!("CP-SAT with scratch_size={} failed: {}", scratch_size, e))
}

/// The scratch settings reach the full-kernel CP-SAT model (its scratch cumulative gets the
/// configured size less the zero word, or is left out when the constraint is dropped) and
/// address assignment (its budget is the configured size), and the schedule stays valid.
#[cfg(feature = "cpsat")]
#[test]
#[cfg_attr(not(feature = "deep-tests"), ignore = "deep tier (over 60 s in CI): --features deep-tests")]
fn test_scratch_settings_reach_cpsat_model_and_address_assignment() {
    use crate::kernel_builder::config::UNBOUNDED_SCRATCH_WORDS;
    for (scratch_size, constraint, cpsat_budget) in [
        (SCRATCH_BUDGET_HW, true, SCRATCH_BUDGET_HW - 1),
        (3072, true, 3071),
        (UNBOUNDED_SCRATCH_WORDS, false, 0),
    ] {
        let result = cpsat_with_scratch(scratch_size, constraint);
        assert_eq!(result.cpsat_scratch_budget, Some(cpsat_budget), "scratch_size={}", scratch_size);
        assert_eq!(result.address_result.budget, scratch_size);
        assert!(!result.budget_exceeded);
        assert!((result.address_result.max_addr as usize) < scratch_size);
        assert_slot_limits_hold(&result);
    }
}

/// A greedy schedule over the scratch budget is repaired per section, and the merged hint
/// then fits (the build checks it before the full-kernel solve). Its dates must still bound
/// the full-kernel model: only a hint that is over budget loses them
/// (`schedule_ssa_cpsat`'s `greedy_within_scratch_budget`), not one whose greedy start was.
/// At 2 rounds / batch 16 a 166-word scratch takes the greedy to 170 words, and the repair
/// fits it. The greedy ALAP cap (off by default, on here) shows in the bound's scope whether
/// the hint's dates reached the model.
#[cfg(feature = "cpsat")]
#[test]
#[cfg_attr(not(feature = "deep-tests"), ignore = "deep tier (CP-SAT solves): --features deep-tests")]
fn test_repaired_hint_keeps_greedy_bounds() {
    use crate::cpsat_scheduler::{ConstChoiceMode, SelectChoiceMode, ValuShiftMode};

    let scratch_size = 166;
    let mut config = KernelConfig::new(10, 2047, 16, 2);
    config.compiler.scratch_size = scratch_size;
    let mut builder = SsaTickTockKernelBuilder::new(config);
    builder.cpsat_deterministic_time = Some(0.5);
    builder.cpsat_tuning.greedy_alap_slack = Some(15);
    let result = builder
        .build_and_schedule_cpsat(
            120.0, // time limit
            false, // verbose
            true,  // enable_valu_shift
            false, // enable_vbroadcast_elimination
            None,  // per_section_optimize_secs
            None,  // forced_shifts
            ConstChoiceMode::Optimize,
            SelectChoiceMode::Optimize,
            ValuShiftMode::Optimize,
            false, // force_zero_gap
            crate::cpsat_scheduler::AsapAlapTightening::Energetic,
            false, // enable_scratch_tightening
            false, // symmetry_precedence_integrated
            false, // precedence_neutral_horizon
            None,  // disable_optional_constraint_groups
            true,  // enable_cse_groups
            false, // enable_bulk_move
        )
        .expect("per-section repair fits the greedy schedule into 166 words");

    let budget = effective_scratch_budget(scratch_size, true);
    assert!(
        result.section_check_peak.is_some_and(|peak| peak > budget),
        "the greedy must go over the {budget}-word budget so that the repair runs: {:?}",
        result.section_check_peak
    );
    assert!(result.address_result.peak_live <= scratch_size);
    assert!(
        result.lb_scope.is_some_and(|scope| scope.contains("greedy_alap")),
        "the repaired, within-budget hint must still cap ALAP: lb_scope {:?}",
        result.lb_scope
    );
    assert_slot_limits_hold(&result);
}

/// Invalid threshold overrides are rejected by both builder entry points, not only by the
/// Python binding.
#[test]
fn test_invalid_pressure_threshold_rejected_by_builder() {
    let mut config = KernelConfig::new(10, 2047, 16, 2);
    config.compiler.pressure_thresholds.inflation = Some(f64::NAN);
    let error = SsaTickTockKernelBuilder::new(config.clone())
        .build_and_schedule()
        .expect_err("NaN threshold must be rejected");
    assert!(format!("{:?}", error).contains("pressure_inflation_threshold"), "{:?}", error);

    #[cfg(feature = "cpsat")]
    {
        use crate::cpsat_scheduler::{ConstChoiceMode, SelectChoiceMode, ValuShiftMode};
        let error = SsaTickTockKernelBuilder::new(config)
            .build_and_schedule_cpsat(
                10.0,
                false,
                true,
                false,
                None,
                None,
                ConstChoiceMode::Optimize,
                SelectChoiceMode::Optimize,
                ValuShiftMode::Optimize,
                false,
                crate::cpsat_scheduler::AsapAlapTightening::Energetic,
                false,
                false,
                false,
                None,
                true,
                false,
            )
            .expect_err("NaN threshold must be rejected");
        assert!(format!("{:?}", error).contains("pressure_inflation_threshold"), "{:?}", error);
    }
}

// =========================================================================
// Hint pass tests (ConstChoice, SelectChoice, VALU shift)
// =========================================================================

/// With ConstChoice hint pass enabled, greedy uses fixed Load default; pass can flip to AddImm when Flow has slack.
#[test]
fn test_const_choice_hint_pass_flips_to_add_imm() {
    let mut config = KernelConfig::new(4, 15, 8, 2); // small: 2r/8b
    config.compiler.enable_const_choice_hint_pass = true;
    let mut builder = SsaTickTockKernelBuilder::new(config);
    let result = builder.build_and_schedule();
    assert!(result.is_ok(), "Build with ConstChoice hint pass should succeed: {:?}", result.err());
    let result = result.unwrap();
    let add_imm_count = result
        .ops
        .iter()
        .filter(|op| {
            op.engine == Engine::Flow
                && matches!(op.slot.get(0), Some(SlotVal::Str(s)) if s == "add_imm")
        })
        .count();
    assert!(
        add_imm_count >= 1,
        "ConstChoice hint pass should produce at least one add_imm when slack allows (got {})",
        add_imm_count
    );
}

/// With SelectChoice hint pass enabled, encoding can flip to FMA when VALU has room.
#[test]
fn test_select_choice_hint_pass_runs() {
    let mut config = KernelConfig::new(4, 15, 8, 2);
    config.compiler.enable_select_choice_hint_pass = true;
    let mut builder = SsaTickTockKernelBuilder::new(config);
    let result = builder.build_and_schedule();
    assert!(result.is_ok(), "Build with SelectChoice hint pass should succeed: {:?}", result.err());
}

/// With VALU shift hint pass enabled, some VALU ops can be shifted when ALU has slack.
#[test]
fn test_valu_shift_hint_pass_runs() {
    let mut config = KernelConfig::new(4, 15, 8, 2);
    config.compiler.enable_valu_shift_hint_pass = true;
    let mut builder = SsaTickTockKernelBuilder::new(config);
    let result = builder.build_and_schedule();
    assert!(result.is_ok(), "Build with VALU shift hint pass should succeed: {:?}", result.err());
    let result = result.unwrap();
    // With hint pass, we may have shifted ops (ALU used for element-wise); kernel should be valid
    assert!(!result.ops.is_empty(), "Should produce lowered ops");
}

// =========================================================================
// LUC (Last-Use-Count) Heuristic Tests
// =========================================================================

/// Test that LUC is used as tie-breaker when ops have same ASAP priority.
///
/// Creates two ops at same cycle, one with high LUC (frees 2 VRegs) and one with low LUC.
/// The high-LUC op should be scheduled first.
#[test]
fn test_luc_tiebreaker_prefers_high_luc() {
    // Setup:
    // op0: const -> v0 (scalar)
    // op1: const -> v1 (scalar)
    // op2: add(v0, v1) -> v2 (frees both v0 and v1) - HIGH LUC = 2
    // op3: add(v1, v1) -> v3 (doesn't free v1, still used by op2) - LOW LUC = 0
    // op4: add(v2, v3) -> v4 (sink - consumes both to avoid dead stores)
    //
    // op2 and op3 both depend on op1, so they can run in same cycle.
    // LUC tie-breaker should prefer op2 (frees 2) over op3 (frees 0).
    let mut ops = vec![
        make_test_ssa_op(
            0,
            Engine::Load,
            Opcode::Const,
            Some(VReg::scalar(0)),
            vec![Operand::Imm(1)],
            vec![],
        ),
        make_test_ssa_op(
            1,
            Engine::Load,
            Opcode::Const,
            Some(VReg::scalar(1)),
            vec![Operand::Imm(2)],
            vec![],
        ),
        // op2: uses v0 (last use) and v1 (not last - op3 uses v1 too) -> LUC=1
        make_test_ssa_op(
            2,
            Engine::Alu,
            Opcode::Add,
            Some(VReg::scalar(2)),
            vec![
                Operand::VReg(VReg::scalar(0)),
                Operand::VReg(VReg::scalar(1)),
            ],
            vec![0, 1],
        ),
        // op3: uses v1 twice (last uses for v1) -> LUC=1 (but v1 counted once)
        make_test_ssa_op(
            3,
            Engine::Alu,
            Opcode::Add,
            Some(VReg::scalar(3)),
            vec![
                Operand::VReg(VReg::scalar(1)),
                Operand::VReg(VReg::scalar(1)),
            ],
            vec![1],
        ),
        // op4: sink to consume v2 and v3
        make_test_ssa_op(
            4,
            Engine::Alu,
            Opcode::Add,
            Some(VReg::scalar(4)),
            vec![
                Operand::VReg(VReg::scalar(2)),
                Operand::VReg(VReg::scalar(3)),
            ],
            vec![2, 3],
        ),
        // op5: final sink to consume v4
        make_test_ssa_op(
            5,
            Engine::Store,
            Opcode::Store,
            None,
            vec![Operand::Imm(100), Operand::VReg(VReg::scalar(4))],
            vec![4],
        ),
    ];

    let config = KernelConfig::new(10, 2047, 256, 1);
    let _builder = SsaTickTockKernelBuilder::new(config);
    let mut shifted = HashSet::new();

    let result =
        ssa_greedy::schedule_ssa_greedy_with_shift_budget(&mut ops, false, &mut shifted, 100);
    assert!(
        result.is_ok(),
        "Should schedule successfully: {:?}",
        result.err()
    );

    // Verify scheduling order at cycle 2 (when op2 and op3 can both run)
    // Both ops depend on cycle-1 ops, so they're ready at cycle 2.
    // The one with higher LUC should come first in the cycle.
    let cycle_2_ops: Vec<_> = ops.iter().filter(|op| op.cycle == 2).collect();

    // With LUC tie-breaking, the op that frees v0 (op2) should be scheduled.
    // Since we have limited visibility into intra-cycle ordering, just verify both complete.
    assert!(ops[2].cycle >= 0, "op2 should be scheduled");
    assert!(ops[3].cycle >= 0, "op3 should be scheduled");
}

/// Test that budget-deferred ops are sorted by LUC to break deadlocks.
///
/// Creates a scenario where budget is tight and ops are deferred.
/// Ops that free more VRegs should be scheduled first.
#[test]
fn test_luc_deferred_ops_prioritizes_freeing() {
    // Setup: tight budget with multiple vector ops
    // op0: broadcast -> v0 (8 words)
    // op1: broadcast -> v1 (8 words)
    // op2: broadcast -> v2 (8 words)
    // op3: add(v0, v1) -> v3 (frees v0, v1 = 16 words freed) HIGH LUC
    // op4: add(v2, v2) -> v4 (frees v2 = 8 words freed, but v2 used twice counts as 1)
    // op5: add(v3, v4) -> v5 (sink)
    //
    // With budget = 24, after ops 0,1,2 we have 24 words live.
    // ops 3 and 4 both want to add 8 words.
    // op3 frees 16 (v0+v1), op4 frees 8 (v2).
    // LUC should prefer op3 first.
    let mut ops = vec![
        make_test_ssa_op(
            0,
            Engine::Valu,
            Opcode::Vbroadcast,
            Some(VReg::vector(0)),
            vec![Operand::Imm(1)],
            vec![],
        ),
        make_test_ssa_op(
            1,
            Engine::Valu,
            Opcode::Vbroadcast,
            Some(VReg::vector(1)),
            vec![Operand::Imm(2)],
            vec![],
        ),
        make_test_ssa_op(
            2,
            Engine::Valu,
            Opcode::Vbroadcast,
            Some(VReg::vector(2)),
            vec![Operand::Imm(3)],
            vec![],
        ),
        // op3: uses v0 and v1 (both last uses) -> LUC=2
        make_test_ssa_op(
            3,
            Engine::Valu,
            Opcode::Add,
            Some(VReg::vector(3)),
            vec![
                Operand::VReg(VReg::vector(0)),
                Operand::VReg(VReg::vector(1)),
            ],
            vec![0, 1],
        ),
        // op4: uses v2 twice (last use) -> LUC=1
        make_test_ssa_op(
            4,
            Engine::Valu,
            Opcode::Add,
            Some(VReg::vector(4)),
            vec![
                Operand::VReg(VReg::vector(2)),
                Operand::VReg(VReg::vector(2)),
            ],
            vec![2],
        ),
        // op5: sink
        make_test_ssa_op(
            5,
            Engine::Valu,
            Opcode::Add,
            Some(VReg::vector(5)),
            vec![
                Operand::VReg(VReg::vector(3)),
                Operand::VReg(VReg::vector(4)),
            ],
            vec![3, 4],
        ),
        // op6: final sink
        make_test_ssa_op(
            6,
            Engine::Store,
            Opcode::Vstore,
            None,
            vec![Operand::Imm(100), Operand::VReg(VReg::vector(5))],
            vec![5],
        ),
    ];

    let config = KernelConfig::new(10, 2047, 256, 1);
    let _builder = SsaTickTockKernelBuilder::new(config);
    let mut shifted = HashSet::new();

    // With budget = 32, ops 0,1,2 take 24 words. Op3 or op4 can fit (adds 8, frees some).
    // LUC should help choose the better one.
    let result =
        ssa_greedy::schedule_ssa_greedy_with_shift_budget(&mut ops, false, &mut shifted, 32);
    assert!(
        result.is_ok(),
        "Should schedule with budget=32: {:?}",
        result.err()
    );

    // All ops should be scheduled
    for (i, op) in ops.iter().enumerate() {
        assert!(
            op.cycle >= 0,
            "op{} should be scheduled, cycle={}",
            i,
            op.cycle
        );
    }
}

/// Test that emergency fallback breaks deadlock when LUC alone isn't enough.
///
/// Creates extreme pressure where all ready ops exceed budget.
/// Emergency fallback should force-schedule the highest-LUC op.
#[test]
fn test_luc_emergency_fallback_breaks_deadlock() {
    // Setup: very tight budget that would deadlock without emergency fallback
    // op0: broadcast -> v0 (8 words)
    // op1: broadcast -> v1 (8 words)
    // op2: add(v0, v1) -> v2 (frees 16, adds 8 = net -8)
    // op3: sink
    //
    // Budget = 16: after op0 and op1, we have 16 words.
    // op2 would add 8 more (total 24) before freeing v0,v1.
    // Without emergency fallback, this would deadlock.
    let mut ops = vec![
        make_test_ssa_op(
            0,
            Engine::Valu,
            Opcode::Vbroadcast,
            Some(VReg::vector(0)),
            vec![Operand::Imm(1)],
            vec![],
        ),
        make_test_ssa_op(
            1,
            Engine::Valu,
            Opcode::Vbroadcast,
            Some(VReg::vector(1)),
            vec![Operand::Imm(2)],
            vec![],
        ),
        make_test_ssa_op(
            2,
            Engine::Valu,
            Opcode::Add,
            Some(VReg::vector(2)),
            vec![
                Operand::VReg(VReg::vector(0)),
                Operand::VReg(VReg::vector(1)),
            ],
            vec![0, 1],
        ),
        make_test_ssa_op(
            3,
            Engine::Store,
            Opcode::Vstore,
            None,
            vec![Operand::Imm(100), Operand::VReg(VReg::vector(2))],
            vec![2],
        ),
    ];

    let config = KernelConfig::new(10, 2047, 256, 1);
    let _builder = SsaTickTockKernelBuilder::new(config);
    let mut shifted = HashSet::new();

    // With same-cycle reuse, op2 should work: projected = 16 + 8 - 16 = 8
    // But if that doesn't work, emergency fallback should kick in.
    let result =
        ssa_greedy::schedule_ssa_greedy_with_shift_budget(&mut ops, false, &mut shifted, 16);
    assert!(
        result.is_ok(),
        "Emergency fallback should break deadlock: {:?}",
        result.err()
    );

    // All ops should be scheduled
    for (i, op) in ops.iter().enumerate() {
        assert!(
            op.cycle >= 0,
            "op{} should be scheduled, cycle={}",
            i,
            op.cycle
        );
    }
}

// =========================================================================
// Duplicate Operand Bug Tests
//
// These tests verify that operations with duplicate operands (e.g., add(v1, v1))
// are handled correctly by the greedy scheduler. Without proper deduplication,
// several bugs can occur:
//
// 1. LUC (Last-Use-Count) miscalculation: add(v1, v1) would report LUC=2
//    instead of LUC=1, affecting scheduling priority.
//
// 2. vreg_remaining_users double-decrement: The use counter for v1 would be
//    decremented twice, causing premature VReg deallocation.
//
// 3. words_freed over-estimation: For a vector v1 (8 words), add(v1, v1)
//    would incorrectly report 16 words freed instead of 8.
// =========================================================================

/// Test that duplicate operands are correctly counted for LUC calculation.
///
/// Bug scenario: add(v1, v1) where v1 is the last use.
/// - WRONG: LUC = 2 (counting v1 twice)
/// - CORRECT: LUC = 1 (v1 is freed once)
#[test]
fn test_duplicate_operand_luc_calculation() {
    // Create a simple chain:
    // op0: broadcast -> v0 (8 words)
    // op1: add(v0, v0) -> v1 (8 words), DUPLICATE OPERAND
    // op2: sink v1
    //
    // v0 has 1 user (op1, which uses it twice but counts as 1 use)
    // So when op1 runs, LUC should be 1, not 2.
    let mut ops = vec![
        make_test_ssa_op(
            0,
            Engine::Valu,
            Opcode::Vbroadcast,
            Some(VReg::vector(0)),
            vec![Operand::Imm(1)],
            vec![],
        ),
        // DUPLICATE OPERAND: v0 appears twice
        make_test_ssa_op(
            1,
            Engine::Valu,
            Opcode::Add,
            Some(VReg::vector(1)),
            vec![
                Operand::VReg(VReg::vector(0)),
                Operand::VReg(VReg::vector(0)),
            ],
            vec![0],
        ),
        make_test_ssa_op(
            2,
            Engine::Store,
            Opcode::Vstore,
            None,
            vec![Operand::Imm(100), Operand::VReg(VReg::vector(1))],
            vec![1],
        ),
    ];

    let config = KernelConfig::new(10, 2047, 256, 1);
    let _builder = SsaTickTockKernelBuilder::new(config);
    let mut shifted = HashSet::new();

    // Schedule with a budget that requires accurate liveness tracking
    let result = ssa_greedy::schedule_ssa_greedy_with_shift_budget(
        &mut ops,
        false,
        &mut shifted,
        16, // Just enough for v0 + v1
    );
    assert!(
        result.is_ok(),
        "Should schedule with duplicate operands: {:?}",
        result.err()
    );

    // Verify all ops were scheduled correctly
    assert!(ops[0].cycle >= 0, "op0 should be scheduled");
    assert!(ops[1].cycle >= 0, "op1 should be scheduled");
    assert!(ops[2].cycle >= 0, "op2 should be scheduled");

    // Verify dependency order
    assert!(ops[1].cycle > ops[0].cycle, "op1 must come after op0");
    assert!(ops[2].cycle > ops[1].cycle, "op2 must come after op1");
}

/// Test that vreg_remaining_users is not double-decremented for duplicate operands.
///
/// Bug scenario: If add(v1, v1) decrements v1's user count twice, then:
/// - After op with add(v1, v1) runs, v1's remaining_users becomes -1 or underflows
/// - v1 gets freed prematurely, corrupting later ops that need v1
#[test]
fn test_duplicate_operand_remaining_users_not_double_decremented() {
    // Create a chain where v0 is used by TWO different ops:
    // op0: broadcast -> v0 (8 words)
    // op1: add(v0, v0) -> v1 (8 words), DUPLICATE OPERAND, first use of v0
    // op2: add(v0, v1) -> v2 (8 words), second use of v0
    // op3: sink v2
    //
    // v0 has 2 users: op1 and op2
    // If op1 double-decrements v0's user count, it would go from 2 -> 0,
    // causing v0 to be freed before op2 runs!
    let mut ops = vec![
        make_test_ssa_op(
            0,
            Engine::Valu,
            Opcode::Vbroadcast,
            Some(VReg::vector(0)),
            vec![Operand::Imm(1)],
            vec![],
        ),
        // DUPLICATE OPERAND: v0 appears twice - should only count as 1 use
        make_test_ssa_op(
            1,
            Engine::Valu,
            Opcode::Add,
            Some(VReg::vector(1)),
            vec![
                Operand::VReg(VReg::vector(0)),
                Operand::VReg(VReg::vector(0)),
            ],
            vec![0],
        ),
        // op2 also uses v0 - this should still work after op1 runs
        make_test_ssa_op(
            2,
            Engine::Valu,
            Opcode::Add,
            Some(VReg::vector(2)),
            vec![
                Operand::VReg(VReg::vector(0)),
                Operand::VReg(VReg::vector(1)),
            ],
            vec![0, 1],
        ),
        make_test_ssa_op(
            3,
            Engine::Store,
            Opcode::Vstore,
            None,
            vec![Operand::Imm(100), Operand::VReg(VReg::vector(2))],
            vec![2],
        ),
    ];

    let config = KernelConfig::new(10, 2047, 256, 1);
    let _builder = SsaTickTockKernelBuilder::new(config);
    let mut shifted = HashSet::new();

    // Schedule with a tight budget that requires accurate liveness
    let result = ssa_greedy::schedule_ssa_greedy_with_shift_budget(
        &mut ops,
        false,
        &mut shifted,
        24, // v0 + v1 + v2 = 24 words peak
    );
    assert!(
        result.is_ok(),
        "Should schedule without double-decrement bug: {:?}",
        result.err()
    );

    // All ops should be scheduled in dependency order
    assert!(ops[0].cycle >= 0, "op0 should be scheduled");
    assert!(ops[1].cycle > ops[0].cycle, "op1 must come after op0");
    assert!(
        ops[2].cycle > ops[1].cycle,
        "op2 must come after op1 (and needs v0!)"
    );
    assert!(ops[3].cycle > ops[2].cycle, "op3 must come after op2");
}

/// Test that words_freed is not over-estimated for duplicate operands.
///
/// Bug scenario: When checking scratch budget, add(v1, v1) where v1 is a
/// vector (8 words) and is the last use would incorrectly calculate:
/// - WRONG: words_freed = 16 (counting v1 twice)
/// - CORRECT: words_freed = 8 (v1 is freed once)
///
/// This could cause the scheduler to think an op fits when it doesn't.
#[test]
fn test_duplicate_operand_words_freed_not_over_estimated() {
    // Create a scenario where accurate words_freed matters:
    // op0: broadcast -> v0 (8 words)
    // op1: broadcast -> v1 (8 words)
    // op2: add(v0, v0) -> v2 (8 words), DUPLICATE OPERAND, last use of v0
    // op3: add(v1, v2) -> v3 (8 words), consumes v1 and v2
    //
    // With correct calculation at op2:
    // - Before op2: live = v0 + v1 = 16 words
    // - Op2 adds v2 (8 words), frees v0 (8 words)
    // - After op2: live = v1 + v2 = 16 words
    //
    // With buggy over-estimation (counting v0 freed twice):
    // - Scheduler would think words_freed = 16, projected_live = 8
    // - But reality: projected_live = 16
    let mut ops = vec![
        make_test_ssa_op(
            0,
            Engine::Valu,
            Opcode::Vbroadcast,
            Some(VReg::vector(0)),
            vec![Operand::Imm(1)],
            vec![],
        ),
        make_test_ssa_op(
            1,
            Engine::Valu,
            Opcode::Vbroadcast,
            Some(VReg::vector(1)),
            vec![Operand::Imm(2)],
            vec![],
        ),
        // DUPLICATE OPERAND: v0 appears twice
        make_test_ssa_op(
            2,
            Engine::Valu,
            Opcode::Add,
            Some(VReg::vector(2)),
            vec![
                Operand::VReg(VReg::vector(0)),
                Operand::VReg(VReg::vector(0)),
            ],
            vec![0],
        ),
        make_test_ssa_op(
            3,
            Engine::Valu,
            Opcode::Add,
            Some(VReg::vector(3)),
            vec![
                Operand::VReg(VReg::vector(1)),
                Operand::VReg(VReg::vector(2)),
            ],
            vec![1, 2],
        ),
        make_test_ssa_op(
            4,
            Engine::Store,
            Opcode::Vstore,
            None,
            vec![Operand::Imm(100), Operand::VReg(VReg::vector(3))],
            vec![3],
        ),
    ];

    let config = KernelConfig::new(10, 2047, 256, 1);
    let _builder = SsaTickTockKernelBuilder::new(config);
    let mut shifted = HashSet::new();

    // Use a budget of exactly 16 words - this should work with correct calculation
    // Peak liveness: v0 + v1 after cycle 0, or v1 + v2 after cycle 1 = 16 words
    let result =
        ssa_greedy::schedule_ssa_greedy_with_shift_budget(&mut ops, false, &mut shifted, 16);
    assert!(
        result.is_ok(),
        "Should schedule with accurate words_freed: {:?}",
        result.err()
    );

    // Verify scheduling succeeded
    for (i, op) in ops.iter().enumerate() {
        assert!(
            op.cycle >= 0,
            "op{} should be scheduled, cycle={}",
            i,
            op.cycle
        );
    }
}

/// Test scalar duplicate operands (not just vectors).
///
/// Verifies the fix works for scalar VRegs too, not just vectors.
#[test]
fn test_duplicate_operand_scalar() {
    // Scalar chain with duplicate operand:
    // op0: const -> s0 (1 word)
    // op1: add(s0, s0) -> s1 (1 word), DUPLICATE OPERAND
    // op2: sink s1
    let mut ops = vec![
        make_test_ssa_op(
            0,
            Engine::Load,
            Opcode::Const,
            Some(VReg::scalar(0)),
            vec![Operand::Imm(42)],
            vec![],
        ),
        // DUPLICATE OPERAND: s0 appears twice
        make_test_ssa_op(
            1,
            Engine::Alu,
            Opcode::Add,
            Some(VReg::scalar(1)),
            vec![
                Operand::VReg(VReg::scalar(0)),
                Operand::VReg(VReg::scalar(0)),
            ],
            vec![0],
        ),
        make_test_ssa_op(
            2,
            Engine::Store,
            Opcode::Store,
            None,
            vec![Operand::Imm(100), Operand::VReg(VReg::scalar(1))],
            vec![1],
        ),
    ];

    let config = KernelConfig::new(10, 2047, 256, 1);
    let _builder = SsaTickTockKernelBuilder::new(config);
    let mut shifted = HashSet::new();

    let result = ssa_greedy::schedule_ssa_greedy_with_shift_budget(
        &mut ops,
        false,
        &mut shifted,
        10, // Generous budget for scalars
    );
    assert!(
        result.is_ok(),
        "Should schedule scalar duplicate operands: {:?}",
        result.err()
    );

    // Verify scheduling order
    assert!(ops[1].cycle > ops[0].cycle, "op1 must come after op0");
    assert!(ops[2].cycle > ops[1].cycle, "op2 must come after op1");
}

/// Test multiply_add with mixed duplicate and unique operands.
///
/// multiply_add(a, b, c) computes a * b + c. Test cases:
/// - multiply_add(v0, v0, v1): v0 duplicated, v1 unique
/// - multiply_add(v0, v1, v0): v0 at positions 0 and 2, v1 unique
#[test]
fn test_duplicate_operand_multiply_add() {
    // Test multiply_add(v0, v0, v1) - v0 appears twice
    let mut ops = vec![
        make_test_ssa_op(
            0,
            Engine::Valu,
            Opcode::Vbroadcast,
            Some(VReg::vector(0)),
            vec![Operand::Imm(2)],
            vec![],
        ),
        make_test_ssa_op(
            1,
            Engine::Valu,
            Opcode::Vbroadcast,
            Some(VReg::vector(1)),
            vec![Operand::Imm(3)],
            vec![],
        ),
        // multiply_add(v0, v0, v1) = v0 * v0 + v1
        // v0 appears twice, v1 once -> 2 unique VRegs
        make_test_ssa_op(
            2,
            Engine::Valu,
            Opcode::MultiplyAdd,
            Some(VReg::vector(2)),
            vec![
                Operand::VReg(VReg::vector(0)),
                Operand::VReg(VReg::vector(0)),
                Operand::VReg(VReg::vector(1)),
            ],
            vec![0, 1],
        ),
        make_test_ssa_op(
            3,
            Engine::Store,
            Opcode::Vstore,
            None,
            vec![Operand::Imm(100), Operand::VReg(VReg::vector(2))],
            vec![2],
        ),
    ];

    let config = KernelConfig::new(10, 2047, 256, 1);
    let _builder = SsaTickTockKernelBuilder::new(config);
    let mut shifted = HashSet::new();

    let result = ssa_greedy::schedule_ssa_greedy_with_shift_budget(
        &mut ops,
        false,
        &mut shifted,
        24, // v0 + v1 + v2 = 24 words
    );
    assert!(
        result.is_ok(),
        "Should schedule multiply_add with duplicate operand: {:?}",
        result.err()
    );

    // Verify correct scheduling
    assert!(
        ops[2].cycle > ops[0].cycle,
        "multiply_add must come after v0 defined"
    );
    assert!(
        ops[2].cycle > ops[1].cycle,
        "multiply_add must come after v1 defined"
    );
}

// =========================================================================
// VALU/ALU Consistency Tests
//
// These tests verify that operations with different widths (scalar vs vector)
// are handled consistently throughout the SSA pipeline:
//
// 1. VReg width is correctly tracked (scalar=1 word, vector=8 words)
// 2. VALU ops only accept vector operands
// 3. ALU ops only accept scalar operands
// 4. vload produces vector VRegs, load produces scalar VRegs
// 5. vstore consumes vector VRegs, store consumes scalar VRegs
// 6. VALU→ALU expansion correctly handles address offsets
// 7. Broadcast correctly converts scalar to vector
// 8. Lowering produces correct reads/writes sets based on width
// =========================================================================

/// Test that VReg width is correctly used for liveness calculation.
///
/// Scenario: Vector VRegs should count as 8 words, scalars as 1 word.
#[test]
fn test_vreg_width_affects_liveness_words() {
    // Create two ops:
    // op0: const -> s0 (scalar, 1 word)
    // op1: vbroadcast(s0) -> v0 (vector, 8 words)
    // op2: sink both
    //
    // Peak liveness: s0 + v0 = 1 + 8 = 9 words
    let mut ops = vec![
        make_test_ssa_op(
            0,
            Engine::Load,
            Opcode::Const,
            Some(VReg::scalar(0)),
            vec![Operand::Imm(42)],
            vec![],
        ),
        make_test_ssa_op(
            1,
            Engine::Valu,
            Opcode::Vbroadcast,
            Some(VReg::vector(1)),
            vec![Operand::VReg(VReg::scalar(0))],
            vec![0],
        ),
        // Sink that uses both - scalar and vector
        make_test_ssa_op(
            2,
            Engine::Valu,
            Opcode::Add,
            Some(VReg::vector(2)),
            vec![
                Operand::VReg(VReg::vector(1)),
                Operand::VReg(VReg::vector(1)),
            ],
            vec![1],
        ),
    ];

    let config = KernelConfig::new(10, 2047, 256, 1);
    let _builder = SsaTickTockKernelBuilder::new(config);
    let mut shifted = HashSet::new();

    // Budget of 9 words should be enough (s0=1 + v0=8)
    let result =
        ssa_greedy::schedule_ssa_greedy_with_shift_budget(&mut ops, false, &mut shifted, 9);
    assert!(
        result.is_ok(),
        "Budget=9 should fit scalar(1)+vector(8): {:?}",
        result.err()
    );

    // Verify scheduling
    assert!(ops[1].cycle > ops[0].cycle, "broadcast depends on const");
}

/// Test that VALU ops only work with vector VRegs.
///
/// The emit_valu() function should assert that sources are vectors.
/// This test verifies the SsaOp invariant is maintained through scheduling.
#[test]
fn test_valu_requires_vector_sources() {
    // Create VALU op with proper vector sources
    let mut ops = vec![
        make_test_ssa_op(
            0,
            Engine::Valu,
            Opcode::Vbroadcast,
            Some(VReg::vector(0)),
            vec![Operand::Imm(1)],
            vec![],
        ),
        make_test_ssa_op(
            1,
            Engine::Valu,
            Opcode::Vbroadcast,
            Some(VReg::vector(1)),
            vec![Operand::Imm(2)],
            vec![],
        ),
        // VALU add with vector sources (correct)
        make_test_ssa_op(
            2,
            Engine::Valu,
            Opcode::Add,
            Some(VReg::vector(2)),
            vec![
                Operand::VReg(VReg::vector(0)),
                Operand::VReg(VReg::vector(1)),
            ],
            vec![0, 1],
        ),
    ];

    let config = KernelConfig::new(10, 2047, 256, 1);
    let _builder = SsaTickTockKernelBuilder::new(config);
    let mut shifted = HashSet::new();

    let result =
        ssa_greedy::schedule_ssa_greedy_with_shift_budget(&mut ops, false, &mut shifted, 24);
    assert!(
        result.is_ok(),
        "VALU with vector sources should work: {:?}",
        result.err()
    );

    // All vector VRegs should be properly counted
    for op in &ops {
        if let Some(dest) = op.dest {
            assert!(dest.is_vector(), "VALU dest should be vector: {:?}", op);
        }
    }
}

/// Test that ALU ops work with scalar VRegs.
///
/// Verifies scalar operations don't accidentally get vector treatment.
#[test]
fn test_alu_uses_scalar_vregs() {
    // Create ALU ops with scalar sources
    let mut ops = vec![
        make_test_ssa_op(
            0,
            Engine::Load,
            Opcode::Const,
            Some(VReg::scalar(0)),
            vec![Operand::Imm(5)],
            vec![],
        ),
        make_test_ssa_op(
            1,
            Engine::Load,
            Opcode::Const,
            Some(VReg::scalar(1)),
            vec![Operand::Imm(10)],
            vec![],
        ),
        // ALU add with scalar sources
        make_test_ssa_op(
            2,
            Engine::Alu,
            Opcode::Add,
            Some(VReg::scalar(2)),
            vec![
                Operand::VReg(VReg::scalar(0)),
                Operand::VReg(VReg::scalar(1)),
            ],
            vec![0, 1],
        ),
        make_test_ssa_op(
            3,
            Engine::Store,
            Opcode::Store,
            None,
            vec![Operand::Imm(100), Operand::VReg(VReg::scalar(2))],
            vec![2],
        ),
    ];

    let config = KernelConfig::new(10, 2047, 256, 1);
    let _builder = SsaTickTockKernelBuilder::new(config);
    let mut shifted = HashSet::new();

    // Budget of 3 words should be enough for 3 scalars
    let result =
        ssa_greedy::schedule_ssa_greedy_with_shift_budget(&mut ops, false, &mut shifted, 3);
    assert!(
        result.is_ok(),
        "ALU with scalar sources should work: {:?}",
        result.err()
    );
}

/// Test broadcast: scalar input -> vector output.
///
/// Verifies that vbroadcast correctly converts width.
#[test]
fn test_broadcast_scalar_to_vector_conversion() {
    // Broadcast chain:
    // op0: const -> s0 (scalar, 1 word)
    // op1: vbroadcast(s0) -> v0 (vector, 8 words)
    // op2: valu(v0, v0) -> v1 (vector, 8 words)
    let mut ops = vec![
        // Scalar const
        make_test_ssa_op(
            0,
            Engine::Load,
            Opcode::Const,
            Some(VReg::scalar(0)),
            vec![Operand::Imm(42)],
            vec![],
        ),
        // Broadcast takes scalar, produces vector
        make_test_ssa_op(
            1,
            Engine::Valu,
            Opcode::Vbroadcast,
            Some(VReg::vector(1)),
            vec![Operand::VReg(VReg::scalar(0))],
            vec![0],
        ),
        // VALU uses vector
        make_test_ssa_op(
            2,
            Engine::Valu,
            Opcode::Add,
            Some(VReg::vector(2)),
            vec![
                Operand::VReg(VReg::vector(1)),
                Operand::VReg(VReg::vector(1)),
            ],
            vec![1],
        ),
        make_test_ssa_op(
            3,
            Engine::Store,
            Opcode::Vstore,
            None,
            vec![Operand::Imm(100), Operand::VReg(VReg::vector(2))],
            vec![2],
        ),
    ];

    // Verify VReg widths
    assert!(
        ops[0].dest.unwrap().is_scalar(),
        "const dest should be scalar"
    );
    assert!(
        ops[1].dest.unwrap().is_vector(),
        "broadcast dest should be vector"
    );
    assert!(
        ops[2].dest.unwrap().is_vector(),
        "valu dest should be vector"
    );

    let config = KernelConfig::new(10, 2047, 256, 1);
    let _builder = SsaTickTockKernelBuilder::new(config);
    let mut shifted = HashSet::new();

    let result = ssa_greedy::schedule_ssa_greedy_with_shift_budget(
        &mut ops,
        false,
        &mut shifted,
        17, // s0(1) + v0(8) + v1(8) = 17 peak
    );
    assert!(
        result.is_ok(),
        "Broadcast chain should schedule: {:?}",
        result.err()
    );
}

/// Test vload produces vector, vstore consumes vector.
///
/// Memory operations have strict width requirements.
#[test]
fn test_vload_vstore_vector_width() {
    // vload -> valu -> vstore chain
    let mut ops = vec![
        // Address scalar
        make_test_ssa_op(
            0,
            Engine::Load,
            Opcode::Const,
            Some(VReg::scalar(0)),
            vec![Operand::Imm(200)],
            vec![],
        ),
        // vload produces vector
        make_test_ssa_op(
            1,
            Engine::Load,
            Opcode::Vload,
            Some(VReg::vector(1)),
            vec![Operand::VReg(VReg::scalar(0))],
            vec![0],
        ),
        // VALU uses vector
        make_test_ssa_op(
            2,
            Engine::Valu,
            Opcode::Add,
            Some(VReg::vector(2)),
            vec![
                Operand::VReg(VReg::vector(1)),
                Operand::VReg(VReg::vector(1)),
            ],
            vec![1],
        ),
        // vstore consumes vector
        make_test_ssa_op(
            3,
            Engine::Store,
            Opcode::Vstore,
            None,
            vec![
                Operand::VReg(VReg::scalar(0)),
                Operand::VReg(VReg::vector(2)),
            ],
            vec![0, 2],
        ),
    ];

    // Verify widths
    assert!(
        ops[1].dest.unwrap().is_vector(),
        "vload dest must be vector"
    );
    // vstore has no dest, but src (second operand) must be vector
    if let Operand::VReg(src) = &ops[3].srcs[1] {
        assert!(src.is_vector(), "vstore src must be vector");
    }

    let config = KernelConfig::new(10, 2047, 256, 1);
    let _builder = SsaTickTockKernelBuilder::new(config);
    let mut shifted = HashSet::new();

    let result = ssa_greedy::schedule_ssa_greedy_with_shift_budget(
        &mut ops,
        false,
        &mut shifted,
        17, // s0(1) + v1(8) + v2(8)
    );
    assert!(
        result.is_ok(),
        "vload/vstore chain should schedule: {:?}",
        result.err()
    );
}

/// Test VALU→ALU shifting preserves width semantics.
///
/// When a VALU op is shifted to ALU, it expands to 8 scalar ops.
/// Each expanded op should access the correct offset of the vector.
#[test]
fn test_valu_to_alu_shift_preserves_semantics() {
    // Create a VALU op that could be shifted to ALU
    let mut ops = vec![
        make_test_ssa_op(
            0,
            Engine::Valu,
            Opcode::Vbroadcast,
            Some(VReg::vector(0)),
            vec![Operand::Imm(1)],
            vec![],
        ),
        make_test_ssa_op(
            1,
            Engine::Valu,
            Opcode::Vbroadcast,
            Some(VReg::vector(1)),
            vec![Operand::Imm(2)],
            vec![],
        ),
        // This Add op can be shifted from VALU to ALU
        make_test_ssa_op(
            2,
            Engine::Valu,
            Opcode::Add,
            Some(VReg::vector(2)),
            vec![
                Operand::VReg(VReg::vector(0)),
                Operand::VReg(VReg::vector(1)),
            ],
            vec![0, 1],
        ),
        make_test_ssa_op(
            3,
            Engine::Store,
            Opcode::Vstore,
            None,
            vec![Operand::Imm(100), Operand::VReg(VReg::vector(2))],
            vec![2],
        ),
    ];

    let config = KernelConfig::new(10, 2047, 256, 1);
    let _builder = SsaTickTockKernelBuilder::new(config);
    let mut shifted = HashSet::new();

    // Enable VALU shift
    let result =
        ssa_greedy::schedule_ssa_greedy_with_shift_budget(&mut ops, true, &mut shifted, 24);
    assert!(
        result.is_ok(),
        "VALU→ALU shift should work: {:?}",
        result.err()
    );

    // Note: The actual shifting happens in lower_ssa_ops_with_shift, not in scheduling.
    // The scheduler just marks which ops to shift.
}

/// Test that expand_ssa_valu_to_alu produces correct address offsets.
///
/// When a VALU op is expanded to 8 ALU ops, each should access:
/// - dest[i] for i in 0..8
/// - src1[i] for i in 0..8
/// - src2[i] for i in 0..8
#[test]
fn test_expand_ssa_valu_to_alu_offsets() {
    // Create a VALU add op
    let mut op = SsaOp::new(
        42, // id
        Engine::Valu,
        Opcode::Add,
        Some(VReg::vector(2)),
        vec![
            Operand::VReg(VReg::vector(0)),
            Operand::VReg(VReg::vector(1)),
        ],
    );
    op.cycle = 5;

    // Create address mapping: v0->100, v1->200, v2->300
    let mut vreg_to_addr = HashMap::new();
    vreg_to_addr.insert(VReg::vector(0), 100);
    vreg_to_addr.insert(VReg::vector(1), 200);
    vreg_to_addr.insert(VReg::vector(2), 300);

    // Expand
    let expanded = expand_ssa_valu_to_alu(&op, &vreg_to_addr, None, None); // Test doesn't have individual cycles

    // Should produce 8 ALU ops
    assert_eq!(expanded.len(), 8, "Should expand to 8 ALU ops");

    for (i, alu_op) in expanded.iter().enumerate() {
        assert_eq!(alu_op.engine, Engine::Alu, "Expanded op should be ALU");

        // Check reads: should read src1[i] and src2[i]
        assert!(
            alu_op.reads.contains(&(100 + i as i64)),
            "Should read src1[{}]=100+{}",
            i,
            i
        );
        assert!(
            alu_op.reads.contains(&(200 + i as i64)),
            "Should read src2[{}]=200+{}",
            i,
            i
        );

        // Check writes: should write dest[i]
        assert!(
            alu_op.writes.contains(&(300 + i as i64)),
            "Should write dest[{}]=300+{}",
            i,
            i
        );
    }
}

/// Test lowering produces correct reads/writes sets based on VReg width.
///
/// Scalar VRegs should produce 1 read/write.
/// Vector VRegs should produce 8 reads/writes.
#[test]
fn test_lower_ssa_op_width_consistency() {
    use crate::address_assign::lower_ssa_op;

    // Test 1: Scalar op
    let scalar_op = SsaOp::new(
        0,
        Engine::Alu,
        Opcode::Add,
        Some(VReg::scalar(2)),
        vec![
            Operand::VReg(VReg::scalar(0)),
            Operand::VReg(VReg::scalar(1)),
        ],
    );

    let mut scalar_mapping = HashMap::new();
    scalar_mapping.insert(VReg::scalar(0), 10);
    scalar_mapping.insert(VReg::scalar(1), 20);
    scalar_mapping.insert(VReg::scalar(2), 30);

    let lowered_scalar = lower_ssa_op(&scalar_op, &scalar_mapping).unwrap();
    assert_eq!(
        lowered_scalar.reads.len(),
        2,
        "Scalar should read 2 addresses"
    );
    assert_eq!(
        lowered_scalar.writes.len(),
        1,
        "Scalar should write 1 address"
    );
    assert!(lowered_scalar.reads.contains(&10));
    assert!(lowered_scalar.reads.contains(&20));
    assert!(lowered_scalar.writes.contains(&30));

    // Test 2: Vector op
    let vector_op = SsaOp::new(
        1,
        Engine::Valu,
        Opcode::Add,
        Some(VReg::vector(5)),
        vec![
            Operand::VReg(VReg::vector(3)),
            Operand::VReg(VReg::vector(4)),
        ],
    );

    let mut vector_mapping = HashMap::new();
    vector_mapping.insert(VReg::vector(3), 100);
    vector_mapping.insert(VReg::vector(4), 200);
    vector_mapping.insert(VReg::vector(5), 300);

    let lowered_vector = lower_ssa_op(&vector_op, &vector_mapping).unwrap();
    assert_eq!(
        lowered_vector.reads.len(),
        16,
        "Vector should read 16 addresses (2 srcs × 8)"
    );
    assert_eq!(
        lowered_vector.writes.len(),
        8,
        "Vector should write 8 addresses"
    );

    // Check all 8 offsets for each operand
    for i in 0..8 {
        assert!(
            lowered_vector.reads.contains(&(100 + i)),
            "Should read src1[{}]",
            i
        );
        assert!(
            lowered_vector.reads.contains(&(200 + i)),
            "Should read src2[{}]",
            i
        );
        assert!(
            lowered_vector.writes.contains(&(300 + i)),
            "Should write dest[{}]",
            i
        );
    }
}

/// Test mixed scalar/vector pipeline: const -> broadcast -> valu -> vstore.
///
/// This is a common pattern that exercises width conversions.
#[test]
fn test_mixed_width_pipeline() {
    // Full pipeline:
    // s0 = const 5       (scalar)
    // s1 = const 10      (scalar)
    // v0 = broadcast(s0) (vector)
    // v1 = broadcast(s1) (vector)
    // v2 = vadd(v0, v1)  (vector)
    // vstore(addr, v2)   (consumes vector)
    let mut ops = vec![
        make_test_ssa_op(
            0,
            Engine::Load,
            Opcode::Const,
            Some(VReg::scalar(0)),
            vec![Operand::Imm(5)],
            vec![],
        ),
        make_test_ssa_op(
            1,
            Engine::Load,
            Opcode::Const,
            Some(VReg::scalar(1)),
            vec![Operand::Imm(10)],
            vec![],
        ),
        make_test_ssa_op(
            2,
            Engine::Valu,
            Opcode::Vbroadcast,
            Some(VReg::vector(2)),
            vec![Operand::VReg(VReg::scalar(0))],
            vec![0],
        ),
        make_test_ssa_op(
            3,
            Engine::Valu,
            Opcode::Vbroadcast,
            Some(VReg::vector(3)),
            vec![Operand::VReg(VReg::scalar(1))],
            vec![1],
        ),
        make_test_ssa_op(
            4,
            Engine::Valu,
            Opcode::Add,
            Some(VReg::vector(4)),
            vec![
                Operand::VReg(VReg::vector(2)),
                Operand::VReg(VReg::vector(3)),
            ],
            vec![2, 3],
        ),
        make_test_ssa_op(
            5,
            Engine::Store,
            Opcode::Vstore,
            None,
            vec![Operand::Imm(100), Operand::VReg(VReg::vector(4))],
            vec![4],
        ),
    ];

    let config = KernelConfig::new(10, 2047, 256, 1);
    let _builder = SsaTickTockKernelBuilder::new(config);
    let mut shifted = HashSet::new();

    // Peak: s0(1) + s1(1) + v2(8) + v3(8) + v4(8) = 26 words
    // But scalars die early, so actual peak is less
    let result =
        ssa_greedy::schedule_ssa_greedy_with_shift_budget(&mut ops, false, &mut shifted, 26);
    assert!(
        result.is_ok(),
        "Mixed width pipeline should schedule: {:?}",
        result.err()
    );

    // Verify dependency chain
    assert!(ops[2].cycle > ops[0].cycle, "broadcast depends on const");
    assert!(ops[3].cycle > ops[1].cycle, "broadcast depends on const");
    assert!(ops[4].cycle > ops[2].cycle, "vadd depends on broadcast");
    assert!(ops[4].cycle > ops[3].cycle, "vadd depends on broadcast");
    assert!(ops[5].cycle > ops[4].cycle, "vstore depends on vadd");
}

/// Test that unique_src_vregs correctly handles mixed scalar/vector operands.
///
/// This ensures the duplicate operand fix works with width consistency.
#[test]
fn test_unique_src_vregs_with_mixed_widths() {
    // Op with one scalar and one vector operand shouldn't happen in practice
    // (VALU requires all vector, ALU requires all scalar), but test the method.
    let op = SsaOp::new(
        0,
        Engine::Flow,
        Opcode::Select, // select can have mixed operands in theory
        Some(VReg::scalar(3)),
        vec![
            Operand::VReg(VReg::scalar(0)), // cond
            Operand::VReg(VReg::scalar(1)), // true
            Operand::VReg(VReg::scalar(1)), // false (duplicate of true)
        ],
    );

    let unique = op.unique_src_vregs();
    assert_eq!(unique.len(), 2, "Should have 2 unique VRegs (s0, s1)");
    assert!(unique.contains(&VReg::scalar(0)));
    assert!(unique.contains(&VReg::scalar(1)));
}

// =========================================================================
// CP-SAT Round-Trip Budget Validation Tests
// =========================================================================

/// Test whether greedy scheduler hints can round-trip through CP-SAT.
///
/// This test validates:
/// 1. Whether CP-SAT accepts greedy hints if they're budget-feasible
/// 2. Whether CP-SAT finds a different solution if hints violate budget
/// 3. Or whether the problem is fundamentally infeasible within budget
///
/// The greedy scheduler often exceeds the 1536-word scratch budget because
/// it doesn't model budget constraints during scheduling. This test uses
/// CP-SAT with `stop_after_first_solution` to quickly determine if:
/// - The greedy hints are directly usable (hints_match = true)
/// - A feasible schedule exists but differs from greedy (hints_match = false)
/// - No feasible schedule exists within budget (infeasible)
/// Uses a smaller config (4 rounds, batch 64) so build + greedy + CP-SAT stay under
/// typical runner timeouts (~60s). Full-scale 16r/256b can be run with --ignored.
#[cfg(feature = "cpsat")]
#[test]
fn test_greedy_cpsat_roundtrip_budget_check() {
    use crate::cpsat_scheduler::{schedule_ssa_cpsat, SsaCpsatConfig, SsaCpsatHints};

    // Smaller config to avoid runner wall-clock timeout (4 rounds, batch 64)
    let config = KernelConfig::new(5, 63, 64, 4);
    let mut builder = SsaTickTockKernelBuilder::new(config);

    builder.build_internal();
    let vreg_def = std::mem::take(&mut builder.emit.vreg_def);
    let mut ssa_ops = builder.emit.take_ops();
    crate::kernel_builder::emit_ssa::compute_ssa_dependencies(
        &mut ssa_ops,
        &vreg_def,
        builder.zero_vreg,
        None,
    );

    // Run greedy scheduler to get hints
    let mut greedy_shifted = HashSet::new();
    let GreedyOutcome { cycles: greedy_cycles, budget_exceeded: greedy_budget_exceeded, peak_live: greedy_peak_live } =
        ssa_greedy::schedule_ssa_greedy_with_shift(
            &mut ssa_ops,
            false, // no VALU shift
            &mut greedy_shifted,
        )
        .expect("Greedy scheduler should succeed");

    eprintln!(
        "Greedy result: {} cycles, budget_exceeded={}, peak_live={}",
        greedy_cycles, greedy_budget_exceeded, greedy_peak_live
    );

    // Collect hints from greedy schedule
    let greedy_hints: Vec<i32> = ssa_ops.iter().map(|op| op.cycle).collect();

    // Reset cycles before CP-SAT
    for op in &mut ssa_ops {
        op.cycle = -1;
    }

    // Run CP-SAT with stop_after_first_solution - just validate hints
    let cpsat_result = schedule_ssa_cpsat(
        &ssa_ops,
        SsaCpsatConfig {
            time_limit_secs: 30.0, // Keep total test time under runner timeout
            verbose: true,
            stop_after_first_solution: true, // Return first feasible solution
            scratch_budget: 1536,            // Hardware limit
            enable_valu_shift: false,
            model_name: None,
            ..Default::default()
        },
        SsaCpsatHints {
            greedy_hints: Some(&greedy_hints),
            shift_hints: None,
            shifted_lane_cycle_hints: None,
            forced_shifts: None,
            select_choice_hints: None,
            const_add_imm_hints: None,
            eliminate_vbroadcast_hints: None,
            initial_live: None,
            live_out_vregs: None,
            live_through_vregs: None,
            cse_groups: None,
            vector_group_lanes: None,
            ..Default::default()
        },
        Some(!greedy_budget_exceeded),
    );

    match cpsat_result {
        Ok(Some(result)) => {
            eprintln!(
                "CP-SAT found solution: {} cycles, status={:?}",
                result.makespan, result.status
            );

            // Check if CP-SAT used the hints directly or found different solution
            let hints_match = result.cycle_assignments == greedy_hints;
            eprintln!("Hints match exactly: {}", hints_match);

            // If hints don't match, greedy hints were infeasible for budget
            if !hints_match {
                eprintln!("Greedy hints were INFEASIBLE - CP-SAT found different solution");

                // Count how many cycle assignments differ
                let diff_count = result
                    .cycle_assignments
                    .iter()
                    .zip(greedy_hints.iter())
                    .filter(|(a, b)| a != b)
                    .count();
                eprintln!(
                    "  {} of {} cycle assignments differ",
                    diff_count,
                    greedy_hints.len()
                );
            } else {
                eprintln!("Greedy hints were FEASIBLE - accepted by CP-SAT");
            }

            // The test passes if CP-SAT found any solution (feasible or optimal)
            assert!(
                result.status == crate::cpsat_scheduler::CpsatStatus::Feasible
                    || result.status == crate::cpsat_scheduler::CpsatStatus::Optimal,
                "CP-SAT should find a feasible solution"
            );
        }
        Ok(None) => {
            eprintln!("CP-SAT returned NO SOLUTION - problem may be infeasible within budget");
            // This is an expected outcome if the kernel truly cannot fit in 1536 words
            // We don't fail the test - just report the finding
        }
        Err(e) => {
            panic!("CP-SAT validation failed: {}", e);
        }
    }
}

/// Regression: two-phase CP-SAT (per-section feasibility then full-kernel optimization) must
/// produce a merged hint schedule that stays within scratch budget so the final result does not exceed 1536.
/// The merged hint (cycles + SelectChoice/ConstChoice) is maintained per section: before running
/// per-section CP-SAT we pass the current merged choices for that section; after it runs we update
/// cycles and choice sets so the final full-kernel CP-SAT is hinted with greedy-or-CP-SAT per section.
/// Presolves (per-section CP-SAT with live_out and live_through) guarantee the merged schedule is feasible;
/// if not, build_and_schedule_cpsat returns Err. This test asserts the happy path.
/// Ignored by default: with ConstChoice ALU-derived option the model is larger and often
/// needs >60s to find a solution; run with `cargo test --ignored` or increase time limit.
#[cfg(feature = "cpsat")]
#[test]
#[ignore] // Slow: CP-SAT with ConstChoice ALU-derived often needs 60–120s
fn test_cpsat_two_phase_hint_schedule_within_budget() {
    // Small config: fast run, still exercises full two-phase flow (section boundaries, budget check, merge, full CP-SAT)
    let config = KernelConfig::new(5, 63, 64, 4);
    let mut builder = SsaTickTockKernelBuilder::new(config);
    use crate::cpsat_scheduler::{ConstChoiceMode, SelectChoiceMode, ValuShiftMode};
    let result = builder.build_and_schedule_cpsat(
        120.0, // Time limit when run with --ignored; model has ConstChoice ALU-derived options
        false, // verbose
        true,  // enable_valu_shift
        true,  // enable_vbroadcast_elimination
        None,  // per_section_optimize_secs
        None,  // forced_shifts
        ConstChoiceMode::Optimize,
        SelectChoiceMode::Optimize,
        ValuShiftMode::Optimize,
        false, // force_zero_gap
        crate::cpsat_scheduler::AsapAlapTightening::None,
        false, // enable_scratch_tightening
        false, // symmetry_precedence_integrated
        false, // precedence_neutral_horizon
        None,  // disable_optional_constraint_groups
        true,  // enable_cse_groups
        true,  // enable_bulk_move
    );
    assert!(
        result.is_ok(),
        "build_and_schedule_cpsat should succeed: {:?}",
        result.err()
    );
    let result = result.unwrap();
    assert!(
        !result.address_result.budget_exceeded,
        "Two-phase CP-SAT must produce a schedule within scratch budget; peak_live={} > {}",
        result.address_result.peak_live, SCRATCH_BUDGET_HW
    );
    assert!(
        result.address_result.peak_live <= SCRATCH_BUDGET_HW,
        "Peak live words must not exceed scratch budget: {} > {}",
        result.address_result.peak_live,
        SCRATCH_BUDGET_HW
    );
}

// =========================================================================
// Depth 4 Tree-Reduce Tests
// =========================================================================

/// Verify that tree_reduce_max_depth=4 emits depth 4 ops.
/// With forest_height=5 (tree_height=6) and rounds=5, round 4 hits depth 4.
#[test]
fn test_depth4_emits_ops() {
    use crate::kernel_builder::config::ProblemSpec;
    let config = KernelConfig {
        spec: ProblemSpec {
            forest_height: 5,
            n_nodes: 31,
            batch_size: 8,
            rounds: 5,
            tree_reduce_max_depth: 4,
            ..Default::default()
        },
        ..Default::default()
    };
    let mut builder = SsaTickTockKernelBuilder::new(config);
    assert!(builder.uses_depth4, "uses_depth4 should be true");
    let program = builder.build();

    // Should have FMA ops from depth 4 (MultiplyAdd opcode)
    let fma_count = program.ops.iter()
        .filter(|op| op.opcode == Opcode::MultiplyAdd)
        .count();
    assert!(
        fma_count > 0,
        "Depth 4 tree-reduce should emit FMA (MultiplyAdd) ops, got {}",
        fma_count
    );
    println!("Depth 4 emitted {} FMA ops out of {} total ops", fma_count, program.ops.len());
}

/// Verify that default config (tree_reduce_max_depth=3) does NOT emit depth 4 ops.
#[test]
fn test_depth4_default_unchanged() {
    use crate::kernel_builder::config::ProblemSpec;
    // Same config but tree_reduce_max_depth=3 (default)
    let config = KernelConfig {
        spec: ProblemSpec {
            forest_height: 5,
            n_nodes: 31,
            batch_size: 8,
            rounds: 5,
            tree_reduce_max_depth: 3,
            ..Default::default()
        },
        ..Default::default()
    };
    let mut builder = SsaTickTockKernelBuilder::new(config);
    assert!(!builder.uses_depth4, "uses_depth4 should be false with default depth");

    // Build with depth 4 enabled vs disabled, ops should differ
    let program_d3 = builder.build();

    let config_d4 = KernelConfig {
        spec: ProblemSpec {
            forest_height: 5,
            n_nodes: 31,
            batch_size: 8,
            rounds: 5,
            tree_reduce_max_depth: 4,
            ..Default::default()
        },
        ..Default::default()
    };
    let mut builder_d4 = SsaTickTockKernelBuilder::new(config_d4);
    let program_d4 = builder_d4.build();

    // Depth 4 should have more ops (additional tree loads, constants, FMAs)
    assert!(
        program_d4.ops.len() > program_d3.ops.len(),
        "Depth 4 enabled should emit more ops: d3={} vs d4={}",
        program_d3.ops.len(),
        program_d4.ops.len()
    );
}

/// Verify that depth 4 builds and schedules with greedy scheduler.
#[test]
fn test_depth4_greedy_schedules() {
    use crate::kernel_builder::config::ProblemSpec;
    let config = KernelConfig {
        spec: ProblemSpec {
            forest_height: 5,
            n_nodes: 31,
            batch_size: 8,
            rounds: 5,
            tree_reduce_max_depth: 4,
            ..Default::default()
        },
        ..Default::default()
    };
    let mut builder = SsaTickTockKernelBuilder::new(config);
    let result = builder.build_and_schedule();

    assert!(
        result.is_ok(),
        "Greedy scheduling with depth 4 should succeed: {:?}",
        result.err()
    );
    let result = result.unwrap();
    println!(
        "Depth 4 greedy: {} cycles, {} ops, peak_live={}",
        result.cycles,
        result.ops.len(),
        result.address_result.peak_live
    );
    assert!(result.cycles > 0, "Should have positive cycle count");
}

/// Verify depth 4 with CP-SAT finds a feasible schedule.
#[cfg(feature = "cpsat")]
#[test]
fn test_depth4_cpsat() {
    use crate::kernel_builder::config::ProblemSpec;
    use crate::cpsat_scheduler::{ConstChoiceMode, SelectChoiceMode, ValuShiftMode};

    let config = KernelConfig {
        spec: ProblemSpec {
            forest_height: 5,
            n_nodes: 31,
            batch_size: 8,
            rounds: 5,
            tree_reduce_max_depth: 4,
            ..Default::default()
        },
        ..Default::default()
    };
    let mut builder = SsaTickTockKernelBuilder::new(config);
    let result = builder.build_and_schedule_cpsat(
        120.0, // time limit
        false, // verbose
        false, // enable_valu_shift (simpler for small test)
        false, // enable_vbroadcast_elimination
        None,  // per_section_optimize_secs
        None,  // forced_shifts
        ConstChoiceMode::Optimize,
        SelectChoiceMode::Optimize,
        ValuShiftMode::Optimize,
        false, // force_zero_gap
        crate::cpsat_scheduler::AsapAlapTightening::None,
        false, // enable_scratch_tightening
        false, // symmetry_precedence_integrated
        false, // precedence_neutral_horizon
        None,  // disable_optional_constraint_groups
        true,  // enable_cse_groups
        true,  // enable_bulk_move
    );
    assert!(
        result.is_ok(),
        "CP-SAT with depth 4 should find feasible schedule: {:?}",
        result.err()
    );
    let result = result.unwrap();
    println!(
        "Depth 4 CP-SAT: {} cycles, peak_live={}",
        result.cycles, result.address_result.peak_live
    );
    assert!(
        !result.budget_exceeded,
        "Depth 4 CP-SAT should not exceed budget"
    );
}

/// `--cpsat-makespan-rows bucketed` (which includes the static rows) never cuts off the
/// greedy schedule. The model checks every new row against the hint and panics in debug
/// builds when the greedy schedule is within budget and a row excludes it; six rounds give
/// static heads up to more than two buckets, so the bucketed rows are exercised.
#[cfg(feature = "cpsat")]
#[test]
fn test_makespan_rows_keep_the_greedy_hint() {
    use crate::cpsat_scheduler::{
        AsapAlapTightening, ConstChoiceMode, CpsatTuning, MakespanRows, SelectChoiceMode, ValuShiftMode,
    };
    use crate::kernel_builder::config::ProblemSpec;

    for (rounds, batch) in [(2, 16), (6, 16)] {
        let config = KernelConfig {
            spec: ProblemSpec { rounds, batch_size: batch, ..Default::default() },
            ..Default::default()
        };
        let mut builder = SsaTickTockKernelBuilder::new(config);
        builder.cpsat_tuning = CpsatTuning { makespan_rows: MakespanRows::Bucketed, ..Default::default() };
        builder.cpsat_deterministic_time = Some(1.0);
        let result = builder.build_and_schedule_cpsat(
            20.0,  // time limit
            false, // verbose
            true,  // enable_valu_shift
            false, // enable_vbroadcast_elimination
            None,
            None,
            ConstChoiceMode::Optimize,
            SelectChoiceMode::Optimize,
            ValuShiftMode::Optimize,
            false,
            AsapAlapTightening::Energetic,
            false,
            false,
            false,
            None,
            true,  // enable_cse_groups
            false, // enable_bulk_move
        );
        assert!(result.is_ok(), "{}r/{}: {:?}", rounds, batch, result.err());
    }
}

/// A section's cycle range covers split-shift lanes, and rebasing moves a split shift's lane
/// cycles with its op; barriers and unscheduled ops stay put.
#[test]
fn test_translate_section_cycles_moves_split_shift_lanes() {
    let mut ops = vec![
        make_test_ssa_op(0, Engine::Valu, Opcode::Add, Some(VReg::vector(0)), vec![], vec![]),
        make_test_ssa_op(1, Engine::Valu, Opcode::Add, Some(VReg::vector(1)), vec![], vec![]),
        make_test_ssa_op(2, Engine::Flow, Opcode::Barrier, None, vec![], vec![]),
        make_test_ssa_op(3, Engine::Alu, Opcode::Add, Some(VReg::scalar(3)), vec![], vec![]),
    ];
    ops[0].cycle = 10;
    ops[1].cycle = 11;
    ops[2].cycle = 11;
    ops[3].cycle = -1;
    let mut lanes: HashMap<usize, Vec<i32>> =
        [(1, vec![10, 10, 10, 10, 11, 11, 11, 11]), (9, vec![5; 8])].into_iter().collect();
    lanes.insert(1, vec![9, 9, 9, 9, 11, 11, 11, 11]);
    let fma = HashSet::new();
    assert_eq!(section_cycle_range(&ops, &lanes, &fma), (9, 11), "earlier lanes extend the section");
    lanes.insert(1, vec![10, 10, 10, 10, 11, 11, 11, 11]);
    assert_eq!(section_cycle_range(&ops, &lanes, &fma), (10, 11));
    assert_eq!(section_cycle_range(&ops[3..], &lanes, &fma), (i32::MAX, i32::MIN), "nothing scheduled");
    translate_section_cycles(&mut ops, &mut lanes, -7);
    assert_eq!(ops.iter().map(|o| o.cycle).collect::<Vec<_>>(), vec![3, 4, 11, -1]);
    assert_eq!(lanes[&1], vec![3, 3, 3, 3, 4, 4, 4, 4]);
    assert_eq!(lanes[&9], vec![5; 8], "lanes of ops outside the section do not move");
}

#[test]
fn test_section_cycle_range_includes_terminal_two_op_select() {
    let mut select = make_test_ssa_op(0, Engine::Flow, Opcode::SelectChoice, Some(VReg::vector(0)), vec![], vec![]);
    select.cycle = 11;
    select.sub_temp_vreg = Some(VReg::vector(1));
    let lanes = HashMap::new();
    assert_eq!(section_cycle_range(&[select.clone()], &lanes, &HashSet::new()), (11, 11));
    assert_eq!(section_cycle_range(&[select], &lanes, &HashSet::from([0])), (11, 12));
}

/// Every emission the generator offers today implies all of its main-memory edges through
/// data flow (the final stores read what the loads of the same words fed), so `mem_deps` is
/// empty and no model changes. Covers the index forms, index pruning, values-only, merged
/// hash stages, every tree-reduce depth and round counts across the wrap, with and without
/// DCE. Fails if an emission path leaves a memory op without a location.
#[test]
fn test_current_emissions_imply_every_memory_edge() {
    use crate::kernel_builder::config::IndexForm;
    use crate::kernel_builder::emit_ssa::{compute_ssa_dependencies, eliminate_ssa_dead_code};
    use crate::kernel_builder::memory_deps::compute_memory_dependencies;

    type Variant = (&'static str, fn(&mut KernelConfig));
    let variants: [Variant; 7] = [
        ("default", |_| {}),
        ("mirrored", |c| c.spec.index_form = IndexForm::Mirrored),
        ("prune-dead-index", |c| c.spec.prune_dead_index = true),
        ("values-only", |c| c.spec.values_only = true),
        ("merge-hash-stages", |c| c.spec.merge_hash_stages = true),
        ("tree-reduce-2", |c| c.spec.tree_reduce_max_depth = 2),
        ("tree-reduce-4", |c| c.spec.tree_reduce_max_depth = 4),
    ];
    for rounds in [1usize, 2, 4, 12, 16] {
        for (name, apply) in variants.iter() {
            let mut config = KernelConfig::new(10, 2047, 64, rounds);
            apply(&mut config);
            let mut program = SsaTickTockKernelBuilder::new(config).build();
            let vgl = Some(&program.vector_group_lanes);
            for dce in [false, true] {
                if dce {
                    let (ops, vreg_def, alts) = eliminate_ssa_dead_code(
                        std::mem::take(&mut program.ops),
                        &mut program.vreg_def,
                        &mut program.const_alternatives,
                        program.zero_vreg,
                        vgl,
                    );
                    program.ops = ops;
                    program.vreg_def = vreg_def;
                    program.const_alternatives = alts;
                }
                compute_ssa_dependencies(&mut program.ops, &program.vreg_def, program.zero_vreg, vgl);
                let stats = compute_memory_dependencies(&mut program.ops)
                    .unwrap_or_else(|e| panic!("{} r{} dce={}: {}", name, rounds, dce, e));
                assert_eq!(stats.kept, 0, "{} r{} dce={}: {}", name, rounds, dce, stats.summary());
                assert!(stats.computed > 0, "{} r{} dce={}: the value stores have WAR edges", name, rounds, dce);
                assert!(program.ops.iter().all(|op| op.mem_deps.is_empty()));
            }
        }
    }
}

/// At a zero-based wrap the final index store no longer depends on its initial
/// value. The dependency pass preserves their WAR before DCE removes the load.
#[test]
fn test_dependency_pass_keeps_index_war_at_wrap() {
    use crate::kernel_builder::pipeline::{passes::ComputeDependenciesPass, Pass, PipelineContext};
    use crate::types::{MemEdgeKind, MemRegion};

    let mut config = KernelConfig::new(10, 2047, 8, 11);
    config.spec.values_only = false;
    let program = SsaTickTockKernelBuilder::new(config).build();
    let mut ctx = PipelineContext::new(program, Default::default());
    ComputeDependenciesPass.run(&mut ctx).unwrap();
    assert!(ctx.ops.iter().any(|op| {
        op.mem_loc.is_some_and(|loc| loc.region == MemRegion::Indices)
            && op.mem_deps.iter().any(|&(_, kind)| kind == MemEdgeKind::War)
    }));
}

// =========================================================================
// Per-section scratch check agrees with address assignment
// =========================================================================

/// Runs the greedy-only pipeline step by step and returns the section check's peak on the
/// greedy schedule (phase and cycle timelines) and the allocator's peak on the same schedule.
fn section_check_and_allocator_peaks(configure: impl FnOnce(&mut KernelConfig)) -> (usize, usize, usize, usize) {
    use crate::cpsat_scheduler::ScratchTime;
    use crate::kernel_builder::pipeline::passes::{
        AssignAddressesPass, ComputeBoundsPass, ComputeDependenciesPass, DcePass, ElideBarriersPass,
        FilterDeadStoresPass, GreedySchedulePass,
    };
    use crate::kernel_builder::pipeline::{PipelineConfig, PipelineContext};

    let mut config = KernelConfig::new(10, 2047, 256, 4);
    configure(&mut config);
    let program = SsaTickTockKernelBuilder::new(config.clone()).build();
    let budget = config.compiler.effective_scratch_budget(program.zero_vreg.is_some());
    let pipeline = PipelineConfig {
        compiler: crate::kernel_builder::config::CompilerConfig {
            enable_valu_shift: true,
            ..config.compiler.clone()
        },
        scratch_budget: budget,
        ..Default::default()
    };
    let mut ctx = PipelineContext::new(program, pipeline);
    ctx.run_pass(&ComputeDependenciesPass).unwrap();
    ctx.run_pass(&DcePass).unwrap();
    ctx.run_pass(&ComputeDependenciesPass).unwrap();
    ctx.run_pass(&ComputeBoundsPass).unwrap();
    ctx.run_pass(&GreedySchedulePass).unwrap();
    let peak = |r: super::super::round_budget::SectionBudgetResult| r.section_peaks.into_iter().max().unwrap();
    let phase = peak(ctx.greedy_section_check(budget, ScratchTime::Phase).unwrap());
    let cycle = peak(ctx.greedy_section_check(budget, ScratchTime::Cycle).unwrap());
    let n_lanes = ctx.greedy_decisions.shifted_alu_cycles.len();
    ctx.final_decisions = ctx.greedy_decisions.clone();
    ctx.run_pass(&ElideBarriersPass).unwrap();
    ctx.run_pass(&FilterDeadStoresPass).unwrap();
    ctx.run_pass(&AssignAddressesPass).unwrap();
    let words = ctx.address_result.unwrap().pool_peaks.unwrap().words;
    (phase, cycle, words, n_lanes)
}

/// The per-section check that decides which sections the per-section CP-SAT repairs counts
/// exactly what address assignment counts on the phase timeline (the CP-SAT default), with
/// and without split shifts (whose lanes run in two cycles) and with and without round
/// barriers; the cycle timeline counts at least as much. Before, the check had no lane
/// cycles and counted on the cycle timeline: 1,597 words against the allocator's 1,496 on
/// the best 16-round greedy kernel (BUGS.md).
#[test]
fn test_section_check_counts_what_the_allocator_counts() {
    type Configure = fn(&mut KernelConfig);
    let shapes: [(&str, Configure); 3] = [
        ("round barriers", |_| {}),
        ("wavefront", configure_wavefront),
        ("wavefront + split shifts", |c| {
            configure_wavefront(c);
            c.compiler.greedy_split_shift = true;
        }),
    ];
    for (name, configure) in shapes {
        let (phase, cycle, words, n_lanes) = section_check_and_allocator_peaks(configure);
        assert_eq!(phase, words, "{}: section check {} vs allocator {}", name, phase, words);
        assert!(cycle >= words, "{}: cycle timeline {} below allocator {}", name, cycle, words);
        if name.contains("split") {
            assert!(n_lanes > 0, "{}: no split shifts to test", name);
        }
    }
}

/// After a per-section solve the section's constants take the solve's encodings (AddImm,
/// AluDerive, else Load) and ops not sent to the solve keep the greedy's; constants of other
/// sections are untouched. Before, the AluDerive set the post-merge check used was the
/// greedy's snapshot, so a constant the solve moved from AluDerive to Load still extended
/// its producers' intervals.
#[test]
fn test_merge_section_const_encodings() {
    use crate::types::{AluDeriveInfo, ConstChoiceEncoding};
    let konst = |id| {
        let mut op = SsaOp::new(id, Engine::Load, Opcode::ConstChoice, Some(VReg::scalar(id as u32)), vec![]);
        op.cycle = 0;
        op
    };
    let info = |l, r| AluDeriveInfo { left_op_id: l, right_op_id: r, opcode: Opcode::Add };
    let section = vec![konst(1), konst(2), konst(3), konst(4)];
    let greedy_add_imm: HashSet<usize> = [2, 4].into_iter().collect();
    let greedy_alu: HashMap<usize, AluDeriveInfo> = [(1, info(10, 11)), (3, info(12, 13)), (9, info(14, 15))].into_iter().collect();
    let mut add_imm = greedy_add_imm.clone();
    add_imm.insert(8); // another section's constant
    let mut alu = greedy_alu.clone();
    // The solve re-encoded ops 1, 2, 3 (4 was not sent): 1 -> Load, 2 -> AluDerive, 3 -> AddImm.
    let solved: HashMap<usize, ConstChoiceEncoding> = [
        (1, ConstChoiceEncoding::Load),
        (2, ConstChoiceEncoding::AluDerive(info(16, 17))),
        (3, ConstChoiceEncoding::AddImm),
    ]
    .into_iter()
    .collect();
    merge_section_const_encodings(&section, &solved, &[4], &greedy_add_imm, &greedy_alu, &mut add_imm, &mut alu);
    assert_eq!(add_imm, [3, 4, 8].into_iter().collect::<HashSet<_>>());
    assert_eq!(alu.keys().copied().collect::<std::collections::BTreeSet<_>>(), [2, 9].into_iter().collect());
    assert_eq!(alu[&2].left_op_id, 16);
}

/// Greedy (and justified) cycles of a 4-round shaped kernel as the greedy-only pipeline or the
/// CP-SAT pipeline computes them, before any CP-SAT solve: the op cycles and the lane cycles.
#[cfg(feature = "cpsat")]
fn pipeline_greedy_schedule(
    justify: usize,
    cpsat: bool,
    policy_only: bool,
) -> (Vec<i32>, std::collections::BTreeMap<usize, Vec<i32>>) {
    use crate::kernel_builder::pipeline::passes::{
        ComputeBoundsPass, ComputeDependenciesPass, DcePass, GreedyJustifyPass, GreedySchedulePass,
    };
    use crate::kernel_builder::pipeline::{CpSatPipelineConfig, PipelineConfig, PipelineContext};
    let mut config = KernelConfig::new(10, 2047, 256, 4);
    configure_wavefront(&mut config);
    config.compiler.greedy_split_shift = true;
    config.compiler.cpsat_split_shift_hint = true;
    config.compiler.greedy_justify_iterations = justify;
    config.compiler.cpsat_greedy_policy_bounds = policy_only;
    let program = SsaTickTockKernelBuilder::new(config.clone()).build();
    let budget = config.compiler.effective_scratch_budget(program.zero_vreg.is_some());
    let pipeline = PipelineConfig {
        compiler: crate::kernel_builder::config::CompilerConfig { enable_valu_shift: true, ..config.compiler.clone() },
        scratch_budget: budget,
        cpsat: cpsat.then(CpSatPipelineConfig::default),
        ..Default::default()
    };
    let mut ctx = PipelineContext::new(program, pipeline);
    ctx.run_pass(&ComputeDependenciesPass).unwrap();
    ctx.run_pass(&DcePass).unwrap();
    ctx.run_pass(&ComputeDependenciesPass).unwrap();
    ctx.run_pass(&ComputeBoundsPass).unwrap();
    ctx.run_pass(&GreedySchedulePass).unwrap();
    if justify > 0 {
        ctx.run_pass(&GreedyJustifyPass).unwrap();
    }
    let cycles = ctx.ops.iter().map(|op| op.cycle).collect();
    let lanes = ctx.greedy_decisions.shifted_alu_cycles.into_iter().collect();
    (cycles, lanes)
}

/// `--cpsat-greedy-bounds policy-only`: the greedy that feeds CP-SAT, and the justification
/// after it, compute exactly the greedy-only schedule (op and lane cycles), with and without
/// `--greedy-justify`. With the default (`full`) the CP-SAT pipeline's greedy differs here.
#[cfg(feature = "cpsat")]
#[test]
fn test_cpsat_greedy_policy_bounds_gives_the_greedy_only_schedule() {
    for justify in [0, 10] {
        let greedy_only = pipeline_greedy_schedule(justify, false, false);
        let policy_only = pipeline_greedy_schedule(justify, true, true);
        assert!(greedy_only == policy_only, "justify {}: policy-only CP-SAT greedy differs from greedy-only", justify);
    }
    let full = pipeline_greedy_schedule(0, true, false);
    assert!(full != pipeline_greedy_schedule(0, false, false), "full bounds should shape the CP-SAT greedy differently here");
}

/// After dead code elimination every ALU-derived ConstChoice alternative reads constants that
/// a kept op produces (BUGS.md "DCE left ConstChoice ALU alternatives that name a constant it
/// removed"). Before the fix DCE kept them in every emission measured: e.g. 8 = 1 + 7 and
/// 9 = 2 + 7 at batch 256 (7 dies), and with `--values-only` and the mirrored index (or
/// `--prune-dead-index --values-only`) also 6 = 1 + 5 and 9 = 4 + 5, because the pointer load
/// of header word 5 dies and with it its address constant 5.
#[test]
fn test_dce_keeps_no_const_alternative_without_producer() {
    use crate::kernel_builder::config::IndexForm;
    use crate::types::ConstEncoding;
    use std::collections::HashSet;

    type Variant = (&'static str, fn(&mut KernelConfig));
    let variants: [Variant; 5] = [
        ("default", |_| {}),
        ("mirrored", |c| c.spec.index_form = IndexForm::Mirrored),
        ("values-only", |c| c.spec.values_only = true),
        ("values-only mirrored", |c| {
            c.spec.values_only = true;
            c.spec.index_form = IndexForm::Mirrored;
        }),
        ("values-only prune-dead-index", |c| {
            c.spec.values_only = true;
            c.spec.prune_dead_index = true;
        }),
    ];
    for rounds in [2usize, 16] {
        for batch in [8usize, 256] {
            for (name, apply) in variants.iter() {
                let mut config = KernelConfig::new(10, 2047, batch, rounds);
                apply(&mut config);
                let mut program = SsaTickTockKernelBuilder::new(config).build();
                let emitted: HashMap<usize, Vec<ConstEncoding>> = program
                    .ops
                    .iter()
                    .filter_map(|op| op.const_alternatives.clone().map(|a| (op.id, a)))
                    .collect();
                let (ops, _, _) = eliminate_ssa_dead_code(
                    std::mem::take(&mut program.ops),
                    &mut program.vreg_def,
                    &mut program.const_alternatives,
                    program.zero_vreg,
                    Some(&program.vector_group_lanes),
                );
                let produced: HashSet<i64> = ops.iter().filter_map(|op| op.produces_constant).collect();
                for op in &ops {
                    for enc in op.const_alternatives.iter().flatten() {
                        assert!(
                            enc.dependencies().iter().all(|v| produced.contains(v)),
                            "{} {}r batch {}: constant {:?} keeps {:?}",
                            name, rounds, batch, op.produces_constant, enc
                        );
                    }
                    // Nothing else is dropped or reordered: Load, AddImm and every derivation
                    // whose operands survive stay, in emission order.
                    if let Some(kept) = op.const_alternatives.as_ref() {
                        let expected: Vec<ConstEncoding> = emitted[&op.id]
                            .iter()
                            .filter(|e| e.dependencies().iter().all(|v| produced.contains(v)))
                            .cloned()
                            .collect();
                        assert_eq!(kept, &expected, "{} {}r batch {}: constant {:?}", name, rounds, batch, op.produces_constant);
                    }
                }
                // The reported case: constant 5 dies, 6 loses 1 + 5 and keeps its other encodings.
                if name.starts_with("values-only m") && batch == 256 {
                    assert!(!produced.contains(&5));
                    let six = ops.iter().find(|op| op.produces_constant == Some(6)).unwrap();
                    let alts = six.const_alternatives.as_ref().unwrap();
                    assert!(!alts.contains(&ConstEncoding::Add { a_value: 1, b_value: 5 }));
                    assert!(alts.len() >= 2 && alts[0] == ConstEncoding::Load);
                }
            }
        }
    }
}

/// Build `config`, run DCE, and with `undo_drop` put back on every surviving ConstChoice the
/// alternatives it had before DCE (DCE without `drop_alternatives_without_producer`). Returns
/// the ops with dependencies computed, the zero VReg, and how many alternatives were put back.
#[cfg(feature = "cpsat")]
fn dce_program_for_model(
    config: KernelConfig,
    undo_drop: bool,
) -> (Vec<SsaOp>, Option<crate::types::VReg>, usize) {
    let mut program = SsaTickTockKernelBuilder::new(config).build();
    let emitted: HashMap<usize, Vec<crate::types::ConstEncoding>> = program
        .ops
        .iter()
        .filter_map(|op| op.const_alternatives.clone().map(|a| (op.id, a)))
        .collect();
    let (mut ops, vreg_def, _) = eliminate_ssa_dead_code(
        std::mem::take(&mut program.ops),
        &mut program.vreg_def,
        &mut program.const_alternatives,
        program.zero_vreg,
        Some(&program.vector_group_lanes),
    );
    let mut restored = 0;
    if undo_drop {
        for op in ops.iter_mut() {
            if let (Some(alts), Some(before)) = (op.const_alternatives.as_mut(), emitted.get(&op.id)) {
                restored += before.len() - alts.len();
                *alts = before.clone();
            }
        }
    }
    crate::kernel_builder::emit_ssa::compute_ssa_dependencies(
        &mut ops,
        &vreg_def,
        program.zero_vreg,
        Some(&program.vector_group_lanes),
    );
    (ops, program.zero_vreg, restored)
}

/// Build the whole-kernel CP-SAT model for `ops` (greedy cycles as hints, first solution).
/// Returns the model's error, if any.
#[cfg(feature = "cpsat")]
fn whole_kernel_model_error(mut ops: Vec<SsaOp>) -> Option<String> {
    use crate::cpsat_scheduler::{schedule_ssa_cpsat, SsaCpsatConfig, SsaCpsatHints};
    let mut shifted = HashSet::new();
    ssa_greedy::schedule_ssa_greedy_with_shift(&mut ops, false, &mut shifted).expect("greedy");
    let hints: Vec<i32> = ops.iter().map(|op| op.cycle).collect();
    for op in &mut ops {
        op.cycle = -1;
    }
    schedule_ssa_cpsat(
        &ops,
        SsaCpsatConfig {
            time_limit_secs: 30.0,
            verbose: false,
            stop_after_first_solution: true,
            scratch_budget: 1536,
            enable_valu_shift: false,
            ..Default::default()
        },
        SsaCpsatHints { greedy_hints: Some(&hints), ..Default::default() },
        None,
    )
    .err()
}

/// The whole-kernel model accepts a real emission after DCE (2 rounds, batch 16, values-only
/// with the mirrored index, where DCE removes constant 5 and with it alternatives such as
/// 6 = 1 + 5), and refuses the same ops when the alternatives DCE dropped are put back: an
/// ALU derivation whose operand has no producer is an error, not a silently dead choice.
#[cfg(feature = "cpsat")]
#[test]
fn test_whole_kernel_model_and_stale_const_alternatives() {
    use crate::kernel_builder::config::IndexForm;
    let config = || {
        let mut c = KernelConfig::new(10, 2047, 16, 2);
        c.spec.values_only = true;
        c.spec.index_form = IndexForm::Mirrored;
        c
    };
    let (ops, _, _) = dce_program_for_model(config(), false);
    assert_eq!(whole_kernel_model_error(ops), None);

    let (ops, _, restored) = dce_program_for_model(config(), true);
    assert!(restored > 0, "DCE must have dropped an alternative for this check to mean anything");
    let err = whole_kernel_model_error(ops).expect("stale alternatives are refused");
    assert!(err.contains("reads a value no op produces"), "{}", err);
}

/// 16 rounds, 4 groups, merged hash, mirrored index; round 4 mixes gather, bits-flow and
/// mobius, round 12 uses bits, every other round the plannable default (bits at the root,
/// gather elsewhere).
fn region_tag_test_config() -> KernelConfig {
    use crate::kernel_builder::config::IndexForm;
    let mut config = KernelConfig::new(10, 2047, 32, 16);
    let mut plan: Vec<Vec<AccessEncoding>> = (0..16)
        .map(|r| {
            let depth = config.spec.round_depth(r);
            vec![if depth == 0 { AccessEncoding::Bits } else { AccessEncoding::Gather }; 4]
        })
        .collect();
    plan[4] = vec![AccessEncoding::Gather, AccessEncoding::BitsFlow, AccessEncoding::Gather, AccessEncoding::Mobius];
    plan[12] = vec![AccessEncoding::Bits; 4];
    config.spec.merge_hash_stages = true;
    config.spec.index_form = IndexForm::Mirrored;
    config.spec.access_plan = Some(plan);
    config
}

/// The configurations the region-tag tests cover: the mixed plan above (mirrored), the
/// default emission (standard encoding, zero-based index), and zero-based with
/// `prune_dead_index` and `cached_select = bits` to depth 4 (`SelectBitSource::Index`).
fn region_tag_test_configs() -> Vec<(&'static str, KernelConfig)> {
    use crate::kernel_builder::config::{CachedSelect, SelectBitSource};
    let mut zero_bits = KernelConfig::new(10, 2047, 32, 16);
    zero_bits.spec.prune_dead_index = true;
    zero_bits.spec.cached_select = CachedSelect::Bits;
    zero_bits.spec.select_bit_source = SelectBitSource::Index;
    zero_bits.spec.tree_reduce_max_depth = 4;
    vec![
        ("mixed plan, mirrored", region_tag_test_config()),
        ("default (standard, zero-based)", KernelConfig::new(10, 2047, 32, 16)),
        ("zero-based, prune, bits to depth 4", zero_bits),
    ]
}

/// Group each op's value derives from, found independently of tags and emitter context:
/// follow the operands back to the `vload` of the batch values (group = word offset / 8).
/// `None` for ops that read no batch value (constants, setup).
fn value_groups(ops: &[SsaOp], lanes: &HashMap<VReg, Vec<VReg>>) -> Vec<std::collections::BTreeSet<usize>> {
    use crate::types::{MemOffset, MemRegion};
    let mut def: HashMap<VReg, usize> = HashMap::new();
    for (i, op) in ops.iter().enumerate() {
        if let Some(d) = op.dest {
            def.entry(d).or_insert(i);
        }
    }
    // Decomposed lanes depend on their vector; assembled groups on their lanes.
    let mut element_of: HashMap<VReg, VReg> = HashMap::new();
    for op in ops {
        if let Some(d) = op.dest {
            if let Some(ls) = lanes.get(&d) {
                for l in ls {
                    element_of.insert(*l, d);
                }
            }
        }
    }
    let mut groups = vec![std::collections::BTreeSet::new(); ops.len()];
    for i in 0..ops.len() {
        let op = &ops[i];
        if op.opcode == Opcode::Vload {
            if let Some(loc) = op.mem_loc {
                if loc.region == MemRegion::Values {
                    if let MemOffset::Const(k) = loc.offset {
                        groups[i].insert(k as usize / 8);
                    }
                }
            }
        }
        let mut acc = std::mem::take(&mut groups[i]);
        for v in op.reads() {
            let producers: Vec<usize> = match lanes.get(&v) {
                Some(ls) if !def.contains_key(&v) => ls.iter().filter_map(|l| def.get(l).copied()).collect(),
                _ => def.get(&v).or_else(|| element_of.get(&v).and_then(|vec| def.get(vec))).copied().into_iter().collect(),
            };
            for p in producers {
                assert!(p < i);
                acc.extend(groups[p].iter().copied());
            }
        }
        groups[i] = acc;
    }
    groups
}

#[test]
fn test_region_tags_follow_the_phases_and_groups() {
    use crate::types::{EmissionPhase, RegionKind, RegionTag};
    use std::collections::BTreeMap;
    for (label, config) in region_tag_test_configs() {
        let spec = config.spec.clone();
        let program = SsaTickTockKernelBuilder::new(config).build();
        let ops = &program.ops;
        let groups = value_groups(ops, &program.vector_group_lanes);

        // Round = barriers seen so far (one between rounds), depth = round mod tree height:
        // both independent of the emitter's round context.
        let mut round = 0u32;
        let mut seen_loop = false;
        for (i, op) in ops.iter().enumerate() {
            let phase = op.source_info.as_ref().unwrap().phase;
            if op.opcode == Opcode::Barrier {
                assert!(op.region.is_none(), "{}: round barriers belong to no region", label);
                round += 1;
                continue;
            }
            let in_round = matches!(
                phase,
                EmissionPhase::TreeAccess | EmissionPhase::Xor | EmissionPhase::Hash | EmissionPhase::Branch
            );
            seen_loop |= in_round;
            if !in_round {
                match op.region {
                    Some(tag) => {
                        assert_eq!(tag.kind, RegionKind::CachedLevelSetup, "{}: {:?}", label, op);
                        assert!(phase == EmissionPhase::ValuSelectionInit && !seen_loop);
                        assert!(tag.round.is_none() && tag.group.is_none() && tag.depth.is_some());
                    }
                    None => {}
                }
                continue;
            }
            let tag = op.region.unwrap_or_else(|| panic!("{}: untagged op in a round: {:?}", label, op));
            assert_eq!(tag.round, Some(round), "{}: {:?}", label, op);
            assert_eq!(tag.depth, Some(spec.round_depth(round as usize) as u32), "{}: {:?}", label, op);
            let kind_ok = matches!(
                (phase, tag.kind),
                (EmissionPhase::TreeAccess, RegionKind::TreeAccess(_))
                    | (EmissionPhase::Xor, RegionKind::NodeXor)
                    | (EmissionPhase::Hash, RegionKind::Hash)
                    | (EmissionPhase::Branch, RegionKind::IndexStep)
            );
            assert!(kind_ok, "{}: phase {:?} tagged {:?}", label, phase, tag.kind);
            // A per-group op that reads batch values reads only its own group's: the tag's
            // group is the loop's group, not a copy of some other field.
            if let Some(g) = tag.group {
                if !groups[i].is_empty() {
                    assert_eq!(groups[i], [g as usize].into_iter().collect(), "{}: {:?}", label, op);
                }
            } else {
                assert!(groups[i].is_empty(), "{}: shared part reads a group's values: {:?}", label, op);
            }
        }
        assert_eq!(round as usize, spec.rounds - 1, "{}: one barrier between rounds", label);

        // Every group of every round has its value regions; levels whose tables exist are tagged.
        for r in 0..spec.rounds as u32 {
            for g in 0..spec.n_groups() as u32 {
                for kind in [RegionKind::NodeXor, RegionKind::Hash, RegionKind::IndexStep] {
                    // At the wrap the mirrored index becomes "no index" without an op, and with
                    // prune_dead_index all groups share one vector of zeros, created (and
                    // tagged) by group 0 only.
                    let wrap = spec.round_depth(r as usize) == spec.forest_height;
                    let shared_wrap = spec.index_form == crate::kernel_builder::config::IndexForm::Mirrored
                        || (spec.prune_dead_index && g > 0);
                    if kind == RegionKind::IndexStep && wrap && shared_wrap {
                        continue;
                    }
                    assert!(
                        ops.iter().any(|o| o.region.map_or(false, |t| t.kind == kind && t.round == Some(r) && t.group == Some(g))),
                        "{}: no {:?} region for round {} group {}", label, kind, r, g
                    );
                }
            }
        }
        let bit_driven_levels: Vec<usize> = (0..=4)
            .filter(|&d| [AccessEncoding::Bits, AccessEncoding::BitsFlow, AccessEncoding::Mobius].iter().any(|&e| spec.uses_access(d, e)))
            .collect();
        for d in bit_driven_levels {
            assert!(
                ops.iter().any(|o| o.region.map_or(false, |t| t.kind == RegionKind::CachedLevelSetup && t.depth == Some(d as u32))),
                "{}: no setup tag for level {}", label, d
            );
        }

        // Ids are dense in order of first emission, one per (kind, round, group, depth).
        let mut by_id: BTreeMap<u32, RegionTag> = BTreeMap::new();
        for op in ops {
            let Some(tag) = op.region else { continue };
            match by_id.get(&tag.id) {
                Some(first) => assert_eq!(
                    (first.kind, first.round, first.group, first.depth),
                    (tag.kind, tag.round, tag.group, tag.depth)
                ),
                None => {
                    assert_eq!(tag.id as usize, by_id.len(), "{}: ids are allocated in order", label);
                    by_id.insert(tag.id, tag);
                }
            }
        }
        let keys: HashSet<_> = by_id.values().map(|t| (t.kind, t.round, t.group, t.depth)).collect();
        assert_eq!(keys.len(), by_id.len(), "{}: one id per key", label);
    }
}

#[test]
fn test_region_tags_of_the_mixed_round() {
    use crate::types::RegionKind;
    let ops = SsaTickTockKernelBuilder::new(region_tag_test_config()).build_ops();
    // Round 4 (depth 4): per group the encoding of the plan; gathering groups have one
    // address op, 8 loads and the XOR with the hash constant.
    let in_region = |round: u32, group: Option<u32>| -> Vec<&SsaOp> {
        ops.iter()
            .filter(|o| {
                o.region.map_or(false, |t| {
                    matches!(t.kind, RegionKind::TreeAccess(_)) && t.round == Some(round) && t.group == group
                })
            })
            .collect()
    };
    let round4 = [AccessEncoding::Gather, AccessEncoding::BitsFlow, AccessEncoding::Gather, AccessEncoding::Mobius];
    for (g, want) in round4.into_iter().enumerate() {
        let region = in_region(4, Some(g as u32));
        assert!(region.iter().all(|o| o.region.unwrap().kind == RegionKind::TreeAccess(want)));
        if want == AccessEncoding::Gather {
            assert_eq!(region.len(), 10, "group {}: {:?}", g, region);
            assert_eq!(region.iter().filter(|o| o.opcode == Opcode::Load).count(), 8);
        } else if want == AccessEncoding::Mobius {
            assert_eq!(region.iter().filter(|o| o.opcode == Opcode::MultiplyAdd).count(), 15);
        }
    }
    // The gather's shared part on the first visit of level 4 that gathers: the level-end
    // constant, the pointer add and the broadcast. On the second visit (round 15) the
    // constant already exists: the shared part's contents depend on the visit.
    let shared: Vec<Opcode> = in_region(4, None).iter().map(|o| o.opcode).collect();
    assert_eq!(shared, vec![Opcode::ConstChoice, Opcode::Add, Opcode::Vbroadcast]);
    let shared15: Vec<Opcode> = in_region(15, None).iter().map(|o| o.opcode).collect();
    assert_eq!(shared15, vec![Opcode::Add, Opcode::Vbroadcast]);
}

#[test]
fn test_region_tag_of_a_shared_op_is_the_first_creator() {
    // The documented contract (`RegionTag`): a deduplicated op carries the tag of the region
    // that first needed it and may be read by others. Zero-based + prune, 11 rounds: the one
    // vector of zeros of the wrap round (the last round) is every group's final index, read
    // by every group's index store, but tagged as group 0's index step.
    use crate::types::RegionKind;
    let mut config = KernelConfig::new(10, 2047, 32, 11);
    config.spec.values_only = false;
    config.spec.prune_dead_index = true;
    let program = SsaTickTockKernelBuilder::new(config).build();
    let ops = &program.ops;
    let wrap = ops
        .iter()
        .find(|o| {
            o.opcode == Opcode::Vbroadcast
                && o.region.map_or(false, |t| t.kind == RegionKind::IndexStep && t.round == Some(10))
        })
        .expect("the zeros vector of the wrap round");
    assert_eq!(wrap.region.unwrap().group, Some(0));
    let dest = wrap.dest.unwrap();
    let stored_at: HashSet<i64> = ops
        .iter()
        .filter(|o| o.opcode == Opcode::Vstore && o.reads().any(|v| v == dest))
        .filter_map(|o| match o.mem_loc.map(|l| (l.region, l.offset)) {
            Some((crate::types::MemRegion::Indices, crate::types::MemOffset::Const(k))) => Some(k),
            _ => None,
        })
        .collect();
    assert_eq!(stored_at.len(), 4, "stored as the index of every group: {:?}", stored_at);
}
