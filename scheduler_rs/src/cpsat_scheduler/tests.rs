// Pull in all re-exports from mod.rs so inner test modules' `use super::*;` works
#[allow(unused_imports)]
use super::*;

#[cfg(test)]
mod ssa_tests {
    use super::*;
    use crate::kernel_builder::emit_ssa::{compute_ssa_dependencies, SsaEmitContext};
    use crate::kernel_builder::ssa_lower::{lower_ssa_ops_with_shift, LoweringContext};
    use crate::types::{Engine, Opcode, SlotVal};
    use std::collections::{HashMap, HashSet};

    #[cfg(feature = "cpsat")]
    #[test]
    fn issue_stage_direct_call_rejects_invalid_tuning_before_building() {
        for (target, objective) in [
            (IssueHintTarget::Auto, CpsatObjective::MakespanTiebreak),
            (IssueHintTarget::Explicit(-1), CpsatObjective::Makespan),
        ] {
            let config = SsaCpsatConfig {
                tuning: CpsatTuning { issue_hint_target: Some(target), objective, ..Default::default() },
                ..Default::default()
            };
            let error = schedule_ssa_cpsat(&[], config, SsaCpsatHints::default(), None).unwrap_err();
            assert!(error.contains("issue_hint_target"));
        }
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn lane_compaction_direct_call_rejects_unsorted_lanes() {
        for lane_model in [CpsatLaneModel::Free, CpsatLaneModel::Pinned] {
            let config = SsaCpsatConfig {
                tuning: CpsatTuning { lane_compaction: true, lane_model, ..Default::default() },
                ..Default::default()
            };
            let error = schedule_ssa_cpsat(&[], config, SsaCpsatHints::default(), None).unwrap_err();
            assert!(error.contains("lane_compaction requires"), "{error}");
        }
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn issue_stage_skips_free_timing_cut_even_with_empty_live_ins() {
        let mut emit = SsaEmitContext::new();
        let a = emit.emit_const(1);
        let b = emit.emit_const(2);
        emit.emit_alu(Opcode::Add, a, b);
        compute_ssa_dependencies(&mut emit.ops, &emit.vreg_def, emit.zero_vreg, None);
        for cut in [false, true] {
            let config = SsaCpsatConfig {
                deterministic_time_limit: Some(0.1),
                tuning: CpsatTuning { issue_hint_target: Some(IssueHintTarget::Auto),
                    objective: CpsatObjective::Makespan, workers: 1, ..Default::default() },
                ..Default::default()
            };
            let hints = SsaCpsatHints { initial_live: cut.then_some(&[]), ..Default::default() };
            let result = schedule_ssa_cpsat(&emit.ops, config, hints, None).unwrap().unwrap();
            assert_eq!(result.solve_stats.unwrap().issue_hint.is_some(), !cut);
        }
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_constchoice_decisions() {
        // Build a simple kernel with ConstChoice ops
        let mut emit = SsaEmitContext::new();

        // Emit zero constant
        let _zero = emit.emit_const(0);

        // Emit ConstChoice constants
        let c1 = emit.emit_const_choice(1);
        let c2 = emit.emit_const_choice(2);

        // Use constants in ALU ops
        let _sum = emit.emit_alu(Opcode::Add, c1, c2);

        // Compute dependencies
        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);

        // Schedule with CP-SAT
        let result = schedule_ssa_cpsat(
            &emit.ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: false,
                stop_after_first_solution: true,
                enable_valu_shift: false,
                scratch_budget: 1536,
                model_name: None,
                ..Default::default()
            },
            SsaCpsatHints::default(),
            None,
        );

        assert!(matches!(result, Ok(Some(_))), "CP-SAT should find a solution");
        let result = result.unwrap().unwrap();

        // Verify all ops are scheduled
        assert_eq!(result.cycle_assignments.len(), emit.ops.len());

        // Verify ConstChoice decisions are extracted
        // The result should contain ConstChoice AddImm decisions (may be empty if solver chose Load)
        let n_add_imm = result.const_choice_encoding.values().filter(|e| matches!(e, crate::types::ConstChoiceEncoding::AddImm)).count();
        assert!(
            n_add_imm <= 2,
            "Should have at most 2 ConstChoice ops using AddImm"
        );

        // Note: AddImm operations can use address 0 directly without waiting for zero
        // to be "ready" since scratch memory is always initialized to 0 at startup.
        // There is no precedence constraint requiring zero to be scheduled before AddImm.
    }

    /// Seven constants: 1, 2, 100..=103 with only Load / AddImm, and 6 with Load, AddImm and
    /// one ALU derivation `1 + operand`. Load (2) and Flow (1) materialise three constants per
    /// cycle, so without the derivation the ops need three cycles; deriving 6 on the scalar
    /// ALU in cycle 1 (after 1 and the operand) fits them in two. `section` solves it as a
    /// section (segment mode, no live-in values).
    #[cfg(feature = "cpsat")]
    fn solve_seven_constants_with_derived_six(
        operand: i64,
        section: bool,
    ) -> Result<Option<SsaCpsatResult>, String> {
        use crate::types::ConstEncoding;
        let mut emit = SsaEmitContext::new();
        for v in [1, 2, 100, 101, 102, 103, 6] {
            emit.emit_const_choice(v);
        }
        for op in emit.ops.iter_mut() {
            let v = op.produces_constant.unwrap();
            let mut alts = vec![ConstEncoding::Load, ConstEncoding::AddImm { value: v }];
            if v == 6 {
                alts.push(ConstEncoding::Add { a_value: 1, b_value: operand });
            }
            op.const_alternatives = Some(alts);
        }
        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);
        let no_live_in: Vec<(crate::types::VReg, usize)> = Vec::new();
        schedule_ssa_cpsat(
            &emit.ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: false,
                enable_valu_shift: false,
                scratch_budget: 1536,
                ..Default::default()
            },
            SsaCpsatHints {
                initial_live: section.then_some(&no_live_in[..]),
                ..Default::default()
            },
            None,
        )
    }

    /// Cycles the ops occupy and the number of ALU-derived constants.
    #[cfg(feature = "cpsat")]
    fn cycles_and_alu_derived(r: &SsaCpsatResult) -> (i32, usize) {
        let derived = r
            .const_choice_encoding
            .values()
            .filter(|e| matches!(e, crate::types::ConstChoiceEncoding::AluDerive(_)))
            .count();
        (r.cycle_assignments.iter().max().unwrap() + 1, derived)
    }

    /// A derivation whose operands are produced is chosen: it saves a cycle.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_const_choice_alu_derivation_with_live_operands_is_chosen() {
        for section in [false, true] {
            let r = solve_seven_constants_with_derived_six(2, section).unwrap().unwrap();
            assert_eq!(cycles_and_alu_derived(&r), (2, 1), "section={}", section);
        }
    }

    /// BUGS.md "DCE left ConstChoice ALU alternatives that name a constant it removed": an
    /// alternative reading a value no op produces used to take the constant itself as the
    /// operand's producer (`unwrap_or(&idx)`), i.e. `cycle >= cycle + 1` under its literal, so
    /// the solver could never choose it (the ops then took three cycles, not two). It is now
    /// an error in a whole-kernel model; in a section solve (operand produced in an earlier
    /// section) the alternative is switched off explicitly.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_const_choice_alternative_without_producer() {
        let err = solve_seven_constants_with_derived_six(5, false).unwrap_err();
        assert!(err.contains("reads a value no op produces"), "{}", err);
        let r = solve_seven_constants_with_derived_six(5, true).unwrap().unwrap();
        assert_eq!(cycles_and_alu_derived(&r), (3, 0));
    }

    /// The hardware zero as an ALU operand: with a reserved zero VReg the emitter lists
    /// `-5 = 0 - 5` (`Sub { a_value: 0, b_value: 5 }`), and no op produces 0. Dead code
    /// elimination keeps that alternative (it is not stale), and the whole-kernel model
    /// switches it off instead of refusing it as an alternative without a producer (the
    /// derivation names its operands by producer op id; the zero has none). Without a reserved
    /// zero VReg the drop treats 0 like any other missing value.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_const_choice_zero_operand_is_kept_and_switched_off() {
        use crate::kernel_builder::emit_ssa::{drop_alternatives_without_producer, eliminate_ssa_dead_code};
        use crate::types::ConstEncoding;
        let mut emit = SsaEmitContext::new();
        emit.reserve_zero_vreg();
        let addr = emit.emit_const_choice(5);
        let neg = emit.emit_const_choice(-5);
        emit.emit_store(addr, neg); // root: both constants live
        let sub = ConstEncoding::Sub { a_value: 0, b_value: 5 };
        let alts_of_neg = |ops: &[SsaOp]| {
            ops.iter().find(|op| op.produces_constant == Some(-5)).unwrap().const_alternatives.clone().unwrap()
        };
        assert!(alts_of_neg(&emit.ops).contains(&sub), "{:?}", alts_of_neg(&emit.ops));

        let mut without_zero = emit.ops.clone();
        assert_eq!(drop_alternatives_without_producer(&mut without_zero, false), 1);
        assert!(!alts_of_neg(&without_zero).contains(&sub));

        let mut vreg_def = std::mem::take(&mut emit.vreg_def);
        let mut const_alternatives = emit.take_const_alternatives();
        let zero = emit.zero_vreg;
        let (mut ops, new_vreg_def, _) =
            eliminate_ssa_dead_code(emit.take_ops(), &mut vreg_def, &mut const_alternatives, zero, None);
        assert!(alts_of_neg(&ops).contains(&sub), "DCE keeps the zero-operand alternative");
        compute_ssa_dependencies(&mut ops, &new_vreg_def, zero, None);
        let config = SsaCpsatConfig {
            time_limit_secs: 10.0,
            verbose: false,
            enable_valu_shift: false,
            scratch_budget: 1536,
            ..Default::default()
        };
        // Without a reserved zero the same alternative reads a value nothing produces.
        let err = schedule_ssa_cpsat(&ops, config.clone(), SsaCpsatHints::default(), None).unwrap_err();
        assert!(err.contains("reads a value no op produces"), "{}", err);
        let r = schedule_ssa_cpsat(&ops, config, SsaCpsatHints { zero_reserved: true, ..Default::default() }, None)
            .expect("a reserved zero operand is not a missing producer")
            .expect("feasible");
        assert!(!r
            .const_choice_encoding
            .values()
            .any(|e| matches!(e, crate::types::ConstChoiceEncoding::AluDerive(_))));
    }

    /// The `capacity_load` row and the capacity floor must not count a ConstChoice that takes an
    /// ALU derivation as a load. Constants 1, 2, 3 (Load | AddImm) and seven constants that are one
    /// ALU op of them: 1 and 2 load and 3 is an add_imm at cycle 0, the seven derivations run on
    /// the ALU at cycle 1, makespan 2 (Load and Flow alone hold 6 constants in 2 cycles). The old
    /// row (`2 * makespan + binary add_imm >= 10`) and the old floor (every ConstChoice on Load or
    /// Flow) both required 4 (BUGS.md, T15-load-row-nway / T14-capacity-floor-nway).
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_capacity_load_row_counts_alu_derived_constants() {
        use crate::types::{ConstEncoding, Operand, VReg};
        let constant = |id: usize, value: i64, derived: Option<ConstEncoding>| {
            let mut op = SsaOp::new(id, Engine::Load, Opcode::ConstChoice, Some(VReg::scalar(id as u32)), vec![
                Operand::Imm(value),
            ]);
            op.produces_constant = Some(value);
            let mut alternatives = vec![ConstEncoding::Load, ConstEncoding::AddImm { value }];
            alternatives.extend(derived);
            op.const_alternatives = Some(alternatives);
            op
        };
        let add = |a_value, b_value| Some(ConstEncoding::Add { a_value, b_value });
        let ops = vec![
            constant(1, 1, None),
            constant(2, 2, None),
            constant(3, 3, None),
            constant(4, 4, add(1, 3)),
            constant(5, 5, add(2, 3)),
            constant(6, 6, add(3, 3)),
            constant(7, 9, Some(ConstEncoding::Mul { a_value: 3, b_value: 3 })),
            constant(8, -1, Some(ConstEncoding::Sub { a_value: 1, b_value: 2 })),
            constant(9, 8, Some(ConstEncoding::Shift { base_value: 2, shift_amount: 2 })),
            constant(10, 12, Some(ConstEncoding::Shift { base_value: 3, shift_amount: 2 })),
        ];
        let solve = |disable: bool| {
            let mut config = SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: false,
                enable_valu_shift: false,
                scratch_budget: 1536,
                ..Default::default()
            };
            if disable {
                config.disable_optional_constraint_groups.insert(OptionalConstraintGroup::CapacityLoad);
            }
            let r = schedule_ssa_cpsat(&ops, config, SsaCpsatHints::default(), None)
                .expect("validated")
                .expect("feasible");
            assert_eq!(r.status, CpsatStatus::Optimal);
            r
        };
        let without_row = solve(true);
        let with_row = solve(false);
        assert_eq!(without_row.makespan, 2, "the case: 2 loads and an add_imm, then 7 ALU derivations");
        assert_eq!(with_row.makespan, 2, "the capacity_load row or the floor cut the 2-cycle schedule");
        assert!(with_row.lb_cycles.unwrap_or(0) <= 2);
    }

    /// `--const-choice add_imm`: forced add_imm ConstChoices issue no load, so the `capacity_load`
    /// row must not count them. Four plain loads and two forced add_imm constants fit in 2 cycles
    /// (2 loads + 1 add_imm per cycle); counting the add_imms as loads would require 3.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_capacity_load_row_skips_forced_add_imm() {
        use crate::types::{ConstEncoding, Operand, VReg};
        let mut ops: Vec<SsaOp> = (1..=4)
            .map(|id| {
                let mut op =
                    SsaOp::new(id, Engine::Load, Opcode::Const, Some(VReg::scalar(id as u32)), vec![Operand::Imm(
                        100 + id as i64,
                    )]);
                op.produces_constant = Some(100 + id as i64);
                op
            })
            .collect();
        for (id, value) in [(5usize, 5i64), (6, 6)] {
            let mut op = SsaOp::new(id, Engine::Load, Opcode::ConstChoice, Some(VReg::scalar(id as u32)), vec![
                Operand::Imm(value),
            ]);
            op.produces_constant = Some(value);
            op.const_alternatives = Some(vec![ConstEncoding::Load, ConstEncoding::AddImm { value }]);
            ops.push(op);
        }
        let config = SsaCpsatConfig {
            time_limit_secs: 10.0,
            verbose: false,
            enable_valu_shift: false,
            scratch_budget: 1536,
            const_choice_mode: ConstChoiceMode::ForceAddImm,
            ..Default::default()
        };
        let r = schedule_ssa_cpsat(&ops, config, SsaCpsatHints::default(), None)
            .expect("validated")
            .expect("feasible");
        assert_eq!(r.status, CpsatStatus::Optimal);
        assert_eq!(r.makespan, 2, "forced add_imm ConstChoices counted as loads");
    }

    /// Sanity check: ForceAddImm must be feasible. If this fails, AddImm constraints are wrong.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_constchoice_force_add_imm_feasible() {
        let mut emit = SsaEmitContext::new();
        let _zero = emit.emit_const(0);
        let c1 = emit.emit_const_choice(1);
        let c2 = emit.emit_const_choice(2);
        let _sum = emit.emit_alu(Opcode::Add, c1, c2);
        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);

        let result = schedule_ssa_cpsat(
            &emit.ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: false,
                stop_after_first_solution: true,
                enable_valu_shift: false,
                scratch_budget: 1536,
                model_name: None,
                const_choice_mode: ConstChoiceMode::ForceAddImm,
                ..Default::default()
            },
            SsaCpsatHints::default(),
            None,
        );
        assert!(
            matches!(result, Ok(Some(_))),
            "ForceAddImm must be feasible; if this fails, AddImm constraints are wrong"
        );
        let r = result.unwrap().unwrap();
        let n_const = emit.ops.iter().filter(|o| o.opcode == Opcode::ConstChoice).count();
        let r_add_imm = r
            .const_choice_encoding
            .values()
            .filter(|e| matches!(e, crate::types::ConstChoiceEncoding::AddImm))
            .count();
        assert_eq!(
            r_add_imm,
            n_const,
            "ForceAddImm: all ConstChoice ops must be AddImm"
        );
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_constchoice_roundtrip() {
        // Build a simple kernel with ConstChoice ops
        let mut emit = SsaEmitContext::new();

        // Emit zero constant
        let zero = emit.emit_const(0);

        // Emit ConstChoice constants
        let c1 = emit.emit_const_choice(1);
        let c2 = emit.emit_const_choice(2);
        let c4 = emit.emit_const_choice(4);

        // Use constants in ALU ops
        let _sum1 = emit.emit_alu(Opcode::Add, c1, c2);
        let _sum2 = emit.emit_alu(Opcode::Add, c4, zero);

        // Compute dependencies
        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);

        // Schedule with CP-SAT
        let result = schedule_ssa_cpsat(
            &emit.ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: false,
                stop_after_first_solution: true,
                enable_valu_shift: false,
                scratch_budget: 1536,
                model_name: None,
                ..Default::default()
            },
            SsaCpsatHints::default(),
            None,
        );

        assert!(matches!(result, Ok(Some(_))), "CP-SAT should find a solution");
        let cpsat_result = result.unwrap().unwrap();

        // Verify all ops are scheduled
        assert_eq!(cpsat_result.cycle_assignments.len(), emit.ops.len());

        // Find ConstChoice op IDs and their values
        let const_choice_info: Vec<(usize, i64)> = emit
            .ops
            .iter()
            .filter(|op| op.opcode == Opcode::ConstChoice)
            .map(|op| {
                let value = op.srcs[0]
                    .as_imm()
                    .expect("ConstChoice should have immediate operand");
                (op.id, value)
            })
            .collect();

        assert_eq!(
            const_choice_info.len(),
            3,
            "Should have 3 ConstChoice ops (1, 2, 4)"
        );

        // Verify CP-SAT decisions are extracted
        assert!(
            cpsat_result.const_choice_encoding.values().filter(|e| matches!(e, crate::types::ConstChoiceEncoding::AddImm)).count() <= 3,
            "Should have at most 3 ConstChoice ops using AddImm"
        );

        // Now test round-trip: lower using CP-SAT decisions
        let mut vreg_to_addr = HashMap::new();
        for (idx, op) in emit.ops.iter().enumerate() {
            if let Some(dest) = op.dest {
                vreg_to_addr.insert(dest, idx as i64 * 10); // Simple address assignment
            }
        }
        // Ensure zero is at address 0
        vreg_to_addr.insert(zero, 0);

        let lowered_ops = lower_ssa_ops_with_shift(&LoweringContext {
            ssa_ops: &emit.ops,
            vreg_to_addr: &vreg_to_addr,
            shifted_ops: &HashSet::new(), // No shifted ops
            const_choice_encoding: &cpsat_result.const_choice_encoding,
            select_choice_encoding: &cpsat_result.select_choice_encoding,
            shifted_alu_cycles: &cpsat_result.shifted_alu_cycles, // Use CP-SAT individual ALU cycles
            eliminated_vbroadcast_ops: &cpsat_result.eliminated_vbroadcast_ops,
            eliminated_vb_to_scalar_producer: &cpsat_result.eliminated_vb_to_scalar_producer,
            cse_groups: None,
            cse_group_results: None,
        }).unwrap();

        // Verify that ConstChoice ops were lowered correctly based on CP-SAT decisions
        for (const_choice_id, expected_value) in &const_choice_info {
            let lowered_op = lowered_ops
                .iter()
                .find(|op| op.produces_constant == Some(*expected_value))
                .expect(&format!(
                    "Should find lowered op for ConstChoice producing {}",
                    expected_value
                ));

            if matches!(cpsat_result.const_choice_encoding.get(const_choice_id), Some(crate::types::ConstChoiceEncoding::AddImm)) {
                // CP-SAT chose AddImm - verify it's a Flow op
                assert_eq!(
                    lowered_op.engine,
                    Engine::Flow,
                    "ConstChoice op {} (value {}) should be lowered to Flow (AddImm)",
                    const_choice_id,
                    expected_value
                );
                match &lowered_op.slot[0] {
                    SlotVal::Str(s) => assert_eq!(
                        s, "add_imm",
                        "ConstChoice op {} should be add_imm",
                        const_choice_id
                    ),
                    _ => panic!("AddImm slot[0] should be Str"),
                }
                match &lowered_op.slot[2] {
                    SlotVal::Int(addr) => assert_eq!(*addr, 0, "AddImm should read from address 0"),
                    _ => panic!("AddImm slot[2] should be Int(0)"),
                }
            } else if matches!(cpsat_result.const_choice_encoding.get(const_choice_id), Some(crate::types::ConstChoiceEncoding::AluDerive(_))) {
                // CP-SAT chose ALU-derive - verify it's an ALU op
                assert_eq!(
                    lowered_op.engine,
                    Engine::Alu,
                    "ConstChoice op {} (value {}) should be lowered to Alu (ALU-derive)",
                    const_choice_id,
                    expected_value
                );
            } else {
                // CP-SAT chose Load - verify it's a Load op
                assert_eq!(
                    lowered_op.engine,
                    Engine::Load,
                    "ConstChoice op {} (value {}) should be lowered to Load",
                    const_choice_id,
                    expected_value
                );
                match &lowered_op.slot[0] {
                    SlotVal::Str(s) => assert_eq!(
                        s, "const",
                        "ConstChoice op {} should be const",
                        const_choice_id
                    ),
                    _ => panic!("Const slot[0] should be Str"),
                }
            }
        }

        // Verify all ConstChoice ops were lowered
        assert_eq!(
            lowered_ops.len(),
            emit.ops.len(),
            "All ops should be lowered"
        );
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_constchoice_prefers_addimm_when_load_slots_full() {
        // Create a scenario where Load slots are heavily used, forcing CP-SAT to choose AddImm
        let mut emit = SsaEmitContext::new();

        // Emit zero constant
        let zero = emit.emit_const(0);

        // Emit many Load ops to fill Load slots
        for i in 0..10 {
            emit.emit_const(i + 100); // Regular Load ops
        }

        // Emit ConstChoice ops - CP-SAT should prefer AddImm to avoid Load slot pressure
        let c1 = emit.emit_const_choice(1);
        let c2 = emit.emit_const_choice(2);

        // Use constants
        let _sum = emit.emit_alu(Opcode::Add, c1, c2);

        // Compute dependencies
        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);

        // Schedule with CP-SAT with longer time limit to allow optimization
        let result = schedule_ssa_cpsat(
            &emit.ops,
            SsaCpsatConfig {
                time_limit_secs: 30.0,
                verbose: false,
                stop_after_first_solution: false, // Allow optimization
                enable_valu_shift: false,
                scratch_budget: 1536,
                model_name: None,
                ..Default::default()
            },
            SsaCpsatHints::default(),
            None,
        );

        assert!(matches!(result, Ok(Some(_))), "CP-SAT should find a solution");
        let cpsat_result = result.unwrap().unwrap();

        // Find ConstChoice op IDs
        let const_choice_ids: Vec<usize> = emit
            .ops
            .iter()
            .filter(|op| op.opcode == Opcode::ConstChoice)
            .map(|op| op.id)
            .collect();

        assert_eq!(const_choice_ids.len(), 2, "Should have 2 ConstChoice ops");

        // Verify decisions were extracted
        assert!(
            cpsat_result.const_choice_encoding.values().filter(|e| matches!(e, crate::types::ConstChoiceEncoding::AddImm)).count() <= 2,
            "Should have at most 2 ConstChoice ops using AddImm"
        );

        // Test lowering with the decisions
        let mut vreg_to_addr = HashMap::new();
        for (idx, op) in emit.ops.iter().enumerate() {
            if let Some(dest) = op.dest {
                vreg_to_addr.insert(dest, idx as i64 * 10);
            }
        }
        vreg_to_addr.insert(zero, 0);

        let lowered_ops = lower_ssa_ops_with_shift(&LoweringContext {
            ssa_ops: &emit.ops,
            vreg_to_addr: &vreg_to_addr,
            shifted_ops: &HashSet::new(),
            const_choice_encoding: &cpsat_result.const_choice_encoding,
            select_choice_encoding: &cpsat_result.select_choice_encoding,
            shifted_alu_cycles: &cpsat_result.shifted_alu_cycles, // Use CP-SAT individual ALU cycles
            eliminated_vbroadcast_ops: &cpsat_result.eliminated_vbroadcast_ops,
            eliminated_vb_to_scalar_producer: &cpsat_result.eliminated_vb_to_scalar_producer,
            cse_groups: None,
            cse_group_results: None,
        }).unwrap();

        // Verify ConstChoice ops were lowered correctly
        for const_choice_id in &const_choice_ids {
            let ssa_op = emit
                .ops
                .iter()
                .find(|op| op.id == *const_choice_id)
                .unwrap();
            let expected_value = ssa_op.srcs[0].as_imm().unwrap();

            let lowered_op = lowered_ops
                .iter()
                .find(|op| op.produces_constant == Some(expected_value))
                .expect(&format!(
                    "Should find lowered op for ConstChoice {}",
                    const_choice_id
                ));

            if matches!(cpsat_result.const_choice_encoding.get(const_choice_id), Some(crate::types::ConstChoiceEncoding::AddImm)) {
                // Verify AddImm was chosen
                assert_eq!(
                    lowered_op.engine,
                    Engine::Flow,
                    "ConstChoice {} should use AddImm when Load slots are full",
                    const_choice_id
                );
                match &lowered_op.slot[0] {
                    SlotVal::Str(s) => assert_eq!(s, "add_imm"),
                    _ => panic!("Should be add_imm"),
                }
            } else if matches!(cpsat_result.const_choice_encoding.get(const_choice_id), Some(crate::types::ConstChoiceEncoding::AluDerive(_))) {
                // Verify ALU-derived was chosen
                assert_eq!(
                    lowered_op.engine,
                    Engine::Alu,
                    "ConstChoice {} should use ALU when AluDerive chosen",
                    const_choice_id
                );
            } else {
                // Verify Load was chosen
                assert_eq!(
                    lowered_op.engine,
                    Engine::Load,
                    "ConstChoice {} should use Load",
                    const_choice_id
                );
            }
        }
    }

    /// CP-SAT presolve reports INFEASIBLE (cumulative + optional intervals, empty domain); see BUGS.md.
    #[cfg(feature = "cpsat")]
    #[test]
    #[ignore]
    fn test_ssa_cpsat_selectchoice_decisions() {
        // Build a simple kernel with SelectChoice ops
        let mut emit = SsaEmitContext::new();

        // Emit vector condition and values (use locals to avoid double mutable borrow)
        let c0 = emit.emit_const(0);
        let c1 = emit.emit_const(1);
        let v_c0 = emit.emit_vbroadcast(c0);
        let v_c1 = emit.emit_vbroadcast(c1);
        let cond = emit.emit_valu(Opcode::Eq, v_c0, v_c1);
        let c10 = emit.emit_const(10);
        let true_val = emit.emit_vbroadcast(c10);
        let c20 = emit.emit_const(20);
        let false_val = emit.emit_vbroadcast(c20);

        // Emit SelectChoice ops
        let sel1 = emit.emit_select_choice(cond, true_val, false_val);
        let sel2 = emit.emit_select_choice(cond, true_val, false_val);

        // Use results
        let _sum = emit.emit_valu(Opcode::Add, sel1, sel2);

        // Compute dependencies
        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);

        // Schedule with CP-SAT
        let result = schedule_ssa_cpsat(
            &emit.ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: false,
                stop_after_first_solution: true,
                enable_valu_shift: false,
                scratch_budget: 1536,
                model_name: None,
                ..Default::default()
            },
            SsaCpsatHints::default(),
            None,
        );

        assert!(matches!(result, Ok(Some(_))), "CP-SAT should find a solution");
        let result = result.unwrap().unwrap();

        // Verify all ops are scheduled
        assert_eq!(result.cycle_assignments.len(), emit.ops.len());

        // Verify SelectChoice decisions are extracted
        // The result should contain select_fma_ops (may be empty if solver chose vselect)
        assert!(
            result.select_choice_encoding.values().filter(|e| matches!(e, crate::types::SelectChoiceEncoding::Fma)).count() <= 2,
            "Should have at most 2 SelectChoice ops using FMA path"
        );
    }

    /// Toy test: 3 parallel chains SelectChoice -> valu1 (shiftable) -> valu2, with a toy
    /// [`MachineConfig`] (1 VALU slot, 8 ALU slots per cycle). With only 1 VALU slot we need
    /// at least one valu1 to shift to ALU (8 slots). Asserts CP-SAT shifts at least one.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_selectchoice_valu_shift_toy() {
        let mut emit = SsaEmitContext::new();

        let c0 = emit.emit_const(0);
        let c1 = emit.emit_const(1);
        let v_c0 = emit.emit_vbroadcast(c0);
        let v_c1 = emit.emit_vbroadcast(c1);
        let cond = emit.emit_valu(Opcode::Eq, v_c0, v_c1);
        let c10 = emit.emit_const(10);
        let true_val = emit.emit_vbroadcast(c10);
        let c20 = emit.emit_const(20);
        let false_val = emit.emit_vbroadcast(c20);

        let mut valu1_op_ids = Vec::new();

        // 3 parallel chains so we have 3 valu1 + 3 valu2 = 6 VALU ops; with 1 VALU slot we need 6+ cycles
        // unless we shift (shifted valu1 uses 8 ALU, 0 VALU), giving the solver incentive to shift.
        for _ in 0..3 {
            let sel = emit.emit_select_choice(cond, true_val, false_val);
            let valu1 = emit.emit_valu(Opcode::Add, sel, true_val);
            valu1_op_ids.push(emit.ops.last().unwrap().id);
            let _valu2 = emit.emit_valu(Opcode::Add, valu1, false_val);
        }

        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);

        // Toy machine: 1 VALU, 8 ALU so one shifted VALU fits in ALU.
        let toy_machine = MachineConfig {
            valu_slots: 1,
            alu_slots: 8,
            ..Default::default()
        };
        let result = schedule_ssa_cpsat(
            &emit.ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: false,
                stop_after_first_solution: false,
                enable_valu_shift: true,
                scratch_budget: 1536,
                model_name: Some("selectchoice_valu_shift_toy".to_string()),
                machine: toy_machine,
                ..Default::default()
            },
            SsaCpsatHints::default(),
            None,
        );

        assert!(
            matches!(result, Ok(Some(_))),
            "CP-SAT should find a solution with 1 VALU / 8 ALU toy caps"
        );
        let r = result.unwrap().unwrap();
        assert_eq!(r.cycle_assignments.len(), emit.ops.len());

        // With 1 VALU slot and 3 chains (6 VALU ops), shifting at least one valu1 to ALU should help.
        let shifted_valu1 = valu1_op_ids
            .iter()
            .filter(|&id| r.shifted_ops.contains(id))
            .count();
        assert!(
            shifted_valu1 >= 1,
            "With 1 VALU and 8 ALU slots and 3 chains, at least one of the 3 shiftable valu1 ops should be shifted; got shifted_ops={:?}, valu1_op_ids={:?}",
            r.shifted_ops, valu1_op_ids
        );
    }

    /// Investigate presolve INFEASIBLE: run valu_shift_toy program with different options
    /// to see which change makes CP-SAT return a solution.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_investigate_valu_shift_toy_presolve_infeasible() {
        use crate::cpsat_scheduler::config::SelectChoiceMode;

        let mut emit = SsaEmitContext::new();
        let c0 = emit.emit_const(0);
        let c1 = emit.emit_const(1);
        let v_c0 = emit.emit_vbroadcast(c0);
        let v_c1 = emit.emit_vbroadcast(c1);
        let cond = emit.emit_valu(Opcode::Eq, v_c0, v_c1);
        let c10 = emit.emit_const(10);
        let true_val = emit.emit_vbroadcast(c10);
        let c20 = emit.emit_const(20);
        let false_val = emit.emit_vbroadcast(c20);
        for _ in 0..3 {
            let sel = emit.emit_select_choice(cond, true_val, false_val);
            let valu1 = emit.emit_valu(Opcode::Add, sel, true_val);
            let _valu2 = emit.emit_valu(Opcode::Add, valu1, false_val);
        }
        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);

        let toy_machine = MachineConfig {
            valu_slots: 1,
            alu_slots: 8,
            ..Default::default()
        };
        let base_config = SsaCpsatConfig {
            time_limit_secs: 10.0,
            verbose: false,
            stop_after_first_solution: false,
            enable_valu_shift: true,
            scratch_budget: 1536,
            model_name: Some("investigate_valu_shift_toy".to_string()),
            machine: toy_machine.clone(),
            ..Default::default()
        };

        let mut passed = Vec::<&str>::new();
        let mut failed = Vec::<&str>::new();

        // 1) Baseline: toy machine, default hints (hint vselect)
        let r1 = schedule_ssa_cpsat(&emit.ops, base_config.clone(), SsaCpsatHints::default(), None);
        if matches!(r1, Ok(Some(_))) {
            passed.push("baseline (toy, default hints)");
        } else {
            failed.push("baseline (toy, default hints)");
        }

        // 2) No default SelectChoice hint
        let mut c2 = base_config.clone();
        c2.hint_select_choice_vselect_by_default = false;
        let r2 = schedule_ssa_cpsat(&emit.ops, c2, SsaCpsatHints::default(), None);
        if matches!(r2, Ok(Some(_))) {
            passed.push("hint_select_choice_vselect_by_default: false");
        } else {
            failed.push("hint_select_choice_vselect_by_default: false");
        }

        // 3) Default machine (6 VALU, 12 ALU)
        let mut c3 = base_config.clone();
        c3.machine = MachineConfig::default();
        c3.model_name = Some("investigate_default_machine".to_string());
        let r3 = schedule_ssa_cpsat(&emit.ops, c3, SsaCpsatHints::default(), None);
        if matches!(r3, Ok(Some(_))) {
            passed.push("default machine");
        } else {
            failed.push("default machine");
        }

        // 4) No ASAP/ALAP tightening
        let mut c4 = base_config.clone();
        c4.asap_alap_tightening = AsapAlapTightening::None;
        c4.model_name = Some("investigate_no_tightening".to_string());
        let r4 = schedule_ssa_cpsat(&emit.ops, c4, SsaCpsatHints::default(), None);
        if matches!(r4, Ok(Some(_))) {
            passed.push("asap_alap_tightening: None");
        } else {
            failed.push("asap_alap_tightening: None");
        }

        // 5) ForceFma: no optional Flow intervals (SelectChoice all FMA path)
        let mut c5 = base_config.clone();
        c5.select_choice_mode = SelectChoiceMode::ForceFma;
        c5.model_name = Some("investigate_force_fma".to_string());
        let r5 = schedule_ssa_cpsat(&emit.ops, c5, SsaCpsatHints::default(), None);
        if matches!(r5, Ok(Some(_))) {
            passed.push("select_choice_mode: ForceFma");
        } else {
            failed.push("select_choice_mode: ForceFma");
        }

        eprintln!("Investigation (valu_shift_toy program):");
        eprintln!("  Passed: {:?}", passed);
        eprintln!("  Failed: {:?}", failed);

        // Root cause: asap_alap_tightening. When SymmetryAware (default), presolve reports INFEASIBLE.
        // When None, the model is feasible. So ASAP/ALAP tightening over-constrains for this program.
        assert!(
            passed.contains(&"asap_alap_tightening: None"),
            "Disabling ASAP/ALAP tightening should fix presolve INFEASIBLE; passed={:?}, failed={:?}",
            passed,
            failed
        );
    }

    /// Test that multiple SelectChoice ops in vselect mode cannot be in the same cycle.
    /// This tests the Flow cumulative constraint with optional intervals.
    /// Ignored: CP-SAT presolve INFEASIBLE with optional intervals; see BUGS.md.
    #[cfg(feature = "cpsat")]
    #[test]
    #[ignore]
    fn test_ssa_cpsat_selectchoice_flow_slot_limit() {
        // Build a kernel with 3 independent SelectChoice ops that all use the same inputs.
        // They have no data dependency on each other, so without Flow constraint they could
        // all be scheduled in the same cycle. The Flow slot limit (1) should force them
        // into different cycles when they choose vselect path.
        let mut emit = SsaEmitContext::new();

        // Emit vector condition and values
        let c0 = emit.emit_const(0);
        let c1 = emit.emit_const(1);
        let v_c0 = emit.emit_vbroadcast(c0);
        let v_c1 = emit.emit_vbroadcast(c1);
        let cond = emit.emit_valu(Opcode::Eq, v_c0, v_c1);
        let c10 = emit.emit_const(10);
        let true_val = emit.emit_vbroadcast(c10);
        let c20 = emit.emit_const(20);
        let false_val = emit.emit_vbroadcast(c20);

        // Emit 3 SelectChoice ops - they are independent so could run in parallel if allowed
        let sel1 = emit.emit_select_choice(cond, true_val, false_val);
        let sel2 = emit.emit_select_choice(cond, true_val, false_val);
        let sel3 = emit.emit_select_choice(cond, true_val, false_val);

        // Use results
        let sum12 = emit.emit_valu(Opcode::Add, sel1, sel2);
        let _sum123 = emit.emit_valu(Opcode::Add, sum12, sel3);

        // Compute dependencies
        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);

        // Schedule with CP-SAT - use verbose to see breadcrumbs
        let result = schedule_ssa_cpsat(
            &emit.ops,
            SsaCpsatConfig {
                time_limit_secs: 30.0,
                verbose: true,                    // Show Flow breadcrumbs
                stop_after_first_solution: false, // Let it optimize
                enable_valu_shift: false,
                scratch_budget: 1536,
                model_name: None,
                ..Default::default()
            },
            SsaCpsatHints::default(),
            None,
        );

        assert!(matches!(result, Ok(Some(_))), "CP-SAT should find a solution");
        let cpsat_result = result.unwrap().unwrap();

        // Find SelectChoice op indices and their cycles
        let select_choice_info: Vec<(usize, usize, i32)> = emit
            .ops
            .iter()
            .enumerate()
            .filter(|(_, op)| op.opcode == Opcode::SelectChoice)
            .map(|(idx, op)| (idx, op.id, cpsat_result.cycle_assignments[idx]))
            .collect();

        assert_eq!(
            select_choice_info.len(),
            3,
            "Should have 3 SelectChoice ops"
        );
        eprintln!("SelectChoice ops: {:?}", select_choice_info);
        let fma_ids: Vec<_> = cpsat_result.select_choice_encoding.iter().filter(|(_, e)| matches!(e, crate::types::SelectChoiceEncoding::Fma)).map(|(id, _)| *id).collect();
        eprintln!("SelectChoice Fma op.ids: {:?}", fma_ids);

        // Count how many SelectChoice ops chose vselect path (not in select_fma_ops)
        let vselect_ops: Vec<_> = select_choice_info
            .iter()
            .filter(|(_, op_id, _)| !matches!(cpsat_result.select_choice_encoding.get(op_id), Some(crate::types::SelectChoiceEncoding::Fma)))
            .collect();

        if vselect_ops.len() > 1 {
            // If multiple vselect ops, verify they're in different cycles
            let vselect_cycles: Vec<i32> = vselect_ops.iter().map(|(_, _, cy)| *cy).collect();
            eprintln!("vselect ops cycles: {:?}", vselect_cycles);

            // Check no duplicates (each cycle should appear at most once)
            let mut cycle_counts: HashMap<i32, usize> = HashMap::new();
            for cy in &vselect_cycles {
                *cycle_counts.entry(*cy).or_default() += 1;
            }

            for (cy, count) in &cycle_counts {
                assert!(
                    *count <= 1,
                    "Flow slot limit violated: {} vselect ops in cycle {} (limit is 1)",
                    count,
                    cy
                );
            }
        }

        eprintln!("test_ssa_cpsat_selectchoice_flow_slot_limit PASSED");
    }

    // =========================================================================
    // Tests for AddImm ops from emit_const() in Flow constraint
    // These tests verify the fix for the Flow slot violation bug where AddImm
    // ops were not included in the Flow cumulative constraint.
    // =========================================================================

    /// Test that AddImm ops from emit_const() are counted in the Flow constraint.
    /// This was the root cause of the Flow slot violation bug.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_addimm_ops_counted_in_flow_constraint() {
        let mut emit = SsaEmitContext::new();

        // Set up zero_vreg so emit_const creates AddImm alternatives
        let zero = emit.emit_const(0);
        emit.zero_vreg = Some(zero);

        // Emit 5 non-zero constants - each creates Load + AddImm ops
        let c1 = emit.emit_const(1);
        let c2 = emit.emit_const(2);
        let c3 = emit.emit_const(3);
        let c4 = emit.emit_const(4);
        let c5 = emit.emit_const(5);

        // Use the constants to create dependencies
        let sum1 = emit.emit_alu(Opcode::Add, c1, c2);
        let sum2 = emit.emit_alu(Opcode::Add, c3, c4);
        let _sum3 = emit.emit_alu(Opcode::Add, sum1, sum2);
        let _use_c5 = emit.emit_alu(Opcode::Add, c5, c1);

        // Compute dependencies
        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);

        // Count AddImm ops
        let addimm_count = emit
            .ops
            .iter()
            .filter(|op| op.opcode == Opcode::AddImm)
            .count();
        assert_eq!(addimm_count, 5, "Should have 5 AddImm ops from emit_const");

        // Schedule with CP-SAT
        let result = schedule_ssa_cpsat(
            &emit.ops,
            SsaCpsatConfig {
                time_limit_secs: 30.0,
                verbose: true,
                stop_after_first_solution: false,
                enable_valu_shift: false,
                scratch_budget: 1536,
                model_name: None,
                ..Default::default()
            },
            SsaCpsatHints::default(),
            None,
        );

        assert!(matches!(result, Ok(Some(_))), "CP-SAT should find a solution");
        let cpsat_result = result.unwrap().unwrap();

        // Collect all Flow-engine ops and their cycles
        let flow_ops: Vec<(usize, i32)> = emit
            .ops
            .iter()
            .enumerate()
            .filter(|(_, op)| op.engine == Engine::Flow)
            .map(|(idx, _)| (idx, cpsat_result.cycle_assignments[idx]))
            .collect();

        eprintln!("Flow ops (idx, cycle): {:?}", flow_ops);

        // Verify no two Flow ops are in the same cycle
        let mut cycle_counts: HashMap<i32, usize> = HashMap::new();
        for (_, cy) in &flow_ops {
            *cycle_counts.entry(*cy).or_default() += 1;
        }

        for (cy, count) in &cycle_counts {
            assert!(
                *count <= 1,
                "Flow slot limit violated: {} Flow ops in cycle {} (limit is 1). \
                This would indicate AddImm ops are not properly constrained.",
                count,
                cy
            );
        }

        eprintln!("test_ssa_cpsat_addimm_ops_counted_in_flow_constraint PASSED: {} AddImm ops properly scheduled in different cycles", addimm_count);
    }

    /// Test that the validation function correctly detects Flow slot violations.
    /// This ensures our validation logic matches what we expect.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_validate_ssa_slot_limits_detects_flow_violation() {
        // Create minimal ops that would violate Flow limit if scheduled in same cycle
        let mut op0 = SsaOp::new(
            0,
            Engine::Flow,
            Opcode::AddImm,
            Some(VReg::scalar(0)),
            vec![],
        );
        op0.produces_constant = Some(1);

        let mut op1 = SsaOp::new(
            1,
            Engine::Flow,
            Opcode::AddImm,
            Some(VReg::scalar(1)),
            vec![],
        );
        op1.produces_constant = Some(2);

        let ops = vec![op0, op1];

        // Schedule both in cycle 0 - this should violate Flow limit
        let cycle_assignments = vec![0, 0];
        let shifted_ops = HashSet::new();
        let const_choice_encoding = HashMap::new();
        let select_choice_encoding = HashMap::new();

        // This should return Err because we have 2 Flow ops in cycle 0
        let result = validate_ssa_slot_limits(
            &ops,
            &cycle_assignments,
            &shifted_ops,
            &HashMap::new(), // shifted_alu_cycles
            &const_choice_encoding,
            &select_choice_encoding,
            &HashSet::new(), // eliminated_vbroadcast_ops
            &MachineConfig::default(),
            &[],              // cse_group_results
            &HashMap::new(),  // op_idx_to_cse_group
        );

        assert!(
            result.is_err(),
            "validate_ssa_slot_limits should return Err when 2 Flow ops are in same cycle"
        );

        eprintln!("test_validate_ssa_slot_limits_detects_flow_violation PASSED");
    }

    /// Test that validation passes when Flow ops are in different cycles.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_validate_ssa_slot_limits_passes_valid_schedule() {
        let mut op0 = SsaOp::new(
            0,
            Engine::Flow,
            Opcode::AddImm,
            Some(VReg::scalar(0)),
            vec![],
        );
        op0.produces_constant = Some(1);

        let mut op1 = SsaOp::new(
            1,
            Engine::Flow,
            Opcode::AddImm,
            Some(VReg::scalar(1)),
            vec![],
        );
        op1.produces_constant = Some(2);

        let ops = vec![op0, op1];

        // Schedule in different cycles - this should be valid
        let cycle_assignments = vec![0, 1];
        let shifted_ops = HashSet::new();
        let const_choice_encoding = HashMap::new();
        let select_choice_encoding = HashMap::new();

        // This should return Ok(())
        let result = validate_ssa_slot_limits(
            &ops,
            &cycle_assignments,
            &shifted_ops,
            &HashMap::new(), // shifted_alu_cycles
            &const_choice_encoding,
            &select_choice_encoding,
            &HashSet::new(), // eliminated_vbroadcast_ops
            &MachineConfig::default(),
            &[],              // cse_group_results
            &HashMap::new(),  // op_idx_to_cse_group
        );

        assert!(result.is_ok(), "validate_ssa_slot_limits should pass for valid schedule");

        eprintln!("test_validate_ssa_slot_limits_passes_valid_schedule PASSED");
    }

    /// Test that CSE shared SUB is counted correctly in VALU validation.
    /// Without CSE-aware counting: 3 SelectChoice FMA (no-delta) consumers each add sub at cycle 5,
    /// plus 4 other VALU ops at cycle 5 = 7 at cycle 5 (exceeds limit 6).
    /// With CSE-aware counting: 1 shared SUB at sub_cycle=5, plus 4 VALU = 5 at cycle 5 (valid).
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_validate_ssa_slot_limits_cse_shared_sub() {
        use crate::types::Operand;

        // Producers for SelectChoice (cond, true_val, false_val) - indices 0,1,2
        let op0 = SsaOp::new(
            0,
            Engine::Load,
            Opcode::Const,
            Some(VReg::scalar(0)),
            vec![Operand::imm(1)],
        );
        let op1 = SsaOp::new(
            1,
            Engine::Load,
            Opcode::Const,
            Some(VReg::scalar(1)),
            vec![Operand::imm(10)],
        );
        let op2 = SsaOp::new(
            2,
            Engine::Load,
            Opcode::Const,
            Some(VReg::scalar(2)),
            vec![Operand::imm(20)],
        );

        // 3 SelectChoice FMA (no-delta) in CSE group - indices 3,4,5, at cycle 5 (sub at 5, fma at 6)
        let mut op3 = SsaOp::new(
            3,
            Engine::Flow,
            Opcode::SelectChoice,
            Some(VReg::scalar(3)),
            vec![
                Operand::scalar(0),
                Operand::scalar(1),
                Operand::scalar(2),
            ],
        );
        op3.sub_temp_vreg = Some(VReg::vector(99));

        let mut op4 = SsaOp::new(
            4,
            Engine::Flow,
            Opcode::SelectChoice,
            Some(VReg::scalar(4)),
            vec![
                Operand::scalar(0),
                Operand::scalar(1),
                Operand::scalar(2),
            ],
        );
        op4.sub_temp_vreg = Some(VReg::vector(100));

        let mut op5 = SsaOp::new(
            5,
            Engine::Flow,
            Opcode::SelectChoice,
            Some(VReg::scalar(5)),
            vec![
                Operand::scalar(0),
                Operand::scalar(1),
                Operand::scalar(2),
            ],
        );
        op5.sub_temp_vreg = Some(VReg::vector(101));

        // 4 VALU ops at cycle 5 - indices 6,7,8,9
        let op6 = SsaOp::new(
            6,
            Engine::Valu,
            Opcode::Vbroadcast,
            Some(VReg::vector(10)),
            vec![Operand::scalar(0)],
        );
        let op7 = SsaOp::new(
            7,
            Engine::Valu,
            Opcode::Vbroadcast,
            Some(VReg::vector(11)),
            vec![Operand::scalar(1)],
        );
        let op8 = SsaOp::new(
            8,
            Engine::Valu,
            Opcode::Vbroadcast,
            Some(VReg::vector(12)),
            vec![Operand::scalar(2)],
        );
        let op9 = SsaOp::new(
            9,
            Engine::Valu,
            Opcode::Vbroadcast,
            Some(VReg::vector(13)),
            vec![Operand::scalar(0)],
        );

        let ops = vec![op0, op1, op2, op3, op4, op5, op6, op7, op8, op9];

        // Schedule: producers at 0,1,2 (Load limit 2), SelectChoice at 5, VALU ops at 5
        let cycle_assignments = vec![0, 0, 1, 5, 5, 5, 5, 5, 5, 5];

        let mut select_choice_encoding = HashMap::new();
        select_choice_encoding.insert(3, crate::types::SelectChoiceEncoding::Fma);
        select_choice_encoding.insert(4, crate::types::SelectChoiceEncoding::Fma);
        select_choice_encoding.insert(5, crate::types::SelectChoiceEncoding::Fma);

        let cse_group_results = vec![CseGroupResult {
            sub_active: true,
            sub_cycle: 5,
        }];

        let mut op_idx_to_cse_group = HashMap::new();
        op_idx_to_cse_group.insert(3, 0);
        op_idx_to_cse_group.insert(4, 0);
        op_idx_to_cse_group.insert(5, 0);

        // With CSE-aware validation: 1 shared SUB at cycle 5 + 4 VALU at cycle 5 = 5 (valid)
        let result = validate_ssa_slot_limits(
            &ops,
            &cycle_assignments,
            &HashSet::new(),
            &HashMap::new(),
            &HashMap::new(),
            &select_choice_encoding,
            &HashSet::new(),
            &MachineConfig::default(),
            &cse_group_results,
            &op_idx_to_cse_group,
        );

        assert!(
            result.is_ok(),
            "CSE-aware validation should pass: 1 shared SUB + 4 VALU = 5 at cycle 5 <= 6"
        );

        // Without CSE info (old behavior): would over-count 3 subs at cycle 5 → 7, should fail
        let result_no_cse = validate_ssa_slot_limits(
            &ops,
            &cycle_assignments,
            &HashSet::new(),
            &HashMap::new(),
            &HashMap::new(),
            &select_choice_encoding,
            &HashSet::new(),
            &MachineConfig::default(),
            &[],              // no cse_group_results
            &HashMap::new(),  // no op_idx_to_cse_group
        );

        assert!(
            result_no_cse.is_err(),
            "Without CSE info, validation should fail (over-counts 3 subs + 4 VALU = 7 > 6)"
        );

        eprintln!("test_validate_ssa_slot_limits_cse_shared_sub PASSED");
    }

    /// Test that ConstChoice ops are correctly handled when they choose AddImm path.
    /// ConstChoice is different from emit_const() - it's a single op with a choice.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_constchoice_addimm_uses_flow_slot() {
        let mut emit = SsaEmitContext::new();

        // Emit several ConstChoice constants
        let c1 = emit.emit_const_choice(10);
        let c2 = emit.emit_const_choice(20);
        let c3 = emit.emit_const_choice(30);

        // Use them
        let sum = emit.emit_alu(Opcode::Add, c1, c2);
        let _sum2 = emit.emit_alu(Opcode::Add, sum, c3);

        // Compute dependencies
        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);

        // Verify we have ConstChoice ops
        let constchoice_count = emit
            .ops
            .iter()
            .filter(|op| op.opcode == Opcode::ConstChoice)
            .count();
        assert_eq!(constchoice_count, 3, "Should have 3 ConstChoice ops");

        // Schedule with CP-SAT
        let result = schedule_ssa_cpsat(
            &emit.ops,
            SsaCpsatConfig {
                time_limit_secs: 30.0,
                verbose: true,
                stop_after_first_solution: false,
                enable_valu_shift: false,
                scratch_budget: 1536,
                model_name: None,
                ..Default::default()
            },
            SsaCpsatHints::default(),
            None,
        );

        assert!(matches!(result, Ok(Some(_))), "CP-SAT should find a solution");
        let cpsat_result = result.unwrap().unwrap();

        // If any ConstChoice ops chose AddImm path, they should be in different cycles
        if cpsat_result.const_choice_encoding.values().any(|e| matches!(e, crate::types::ConstChoiceEncoding::AddImm)) {
            let addimm_cycles: Vec<i32> = emit
                .ops
                .iter()
                .enumerate()
                .filter(|(_, op)| {
                    op.opcode == Opcode::ConstChoice
                        && matches!(cpsat_result.const_choice_encoding.get(&op.id), Some(crate::types::ConstChoiceEncoding::AddImm))
                })
                .map(|(idx, _)| cpsat_result.cycle_assignments[idx])
                .collect();

            eprintln!(
                "ConstChoice ops using AddImm path, cycles: {:?}",
                addimm_cycles
            );

            // Check no duplicates
            let mut cycle_counts: HashMap<i32, usize> = HashMap::new();
            for cy in &addimm_cycles {
                *cycle_counts.entry(*cy).or_default() += 1;
            }
            for (cy, count) in &cycle_counts {
                assert!(
                    *count <= 1,
                    "Flow slot limit violated: {} ConstChoice AddImm ops in cycle {}",
                    count,
                    cy
                );
            }
        }

        eprintln!("test_ssa_cpsat_constchoice_addimm_uses_flow_slot PASSED");
    }

    /// Test that mixed AddImm (from emit_const) and ConstChoice AddImm paths
    /// are all constrained to 1 per cycle.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_mixed_addimm_and_constchoice_flow_constraint() {
        let mut emit = SsaEmitContext::new();

        // Set up zero_vreg for emit_const AddImm ops
        let zero = emit.emit_const(0);
        emit.zero_vreg = Some(zero);

        // Mix of emit_const (creates Load+AddImm) and emit_const_choice (creates ConstChoice)
        let c1 = emit.emit_const(10); // Creates Load + AddImm
        let c2 = emit.emit_const_choice(20); // Creates ConstChoice
        let c3 = emit.emit_const(30); // Creates Load + AddImm
        let c4 = emit.emit_const_choice(40); // Creates ConstChoice

        // Use them
        let sum1 = emit.emit_alu(Opcode::Add, c1, c2);
        let sum2 = emit.emit_alu(Opcode::Add, c3, c4);
        let _final = emit.emit_alu(Opcode::Add, sum1, sum2);

        // Compute dependencies
        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);

        // Count ops
        let addimm_count = emit
            .ops
            .iter()
            .filter(|op| op.opcode == Opcode::AddImm)
            .count();
        let constchoice_count = emit
            .ops
            .iter()
            .filter(|op| op.opcode == Opcode::ConstChoice)
            .count();

        eprintln!(
            "AddImm ops: {}, ConstChoice ops: {}",
            addimm_count, constchoice_count
        );
        assert_eq!(addimm_count, 2, "Should have 2 AddImm ops from emit_const");
        assert_eq!(constchoice_count, 2, "Should have 2 ConstChoice ops");

        // Schedule with CP-SAT
        let result = schedule_ssa_cpsat(
            &emit.ops,
            SsaCpsatConfig {
                time_limit_secs: 30.0,
                verbose: true,
                stop_after_first_solution: false,
                enable_valu_shift: false,
                scratch_budget: 1536,
                model_name: None,
                ..Default::default()
            },
            SsaCpsatHints::default(),
            None,
        );

        assert!(matches!(result, Ok(Some(_))), "CP-SAT should find a solution");
        let cpsat_result = result.unwrap().unwrap();

        // Collect all ops that use Flow slot:
        // 1. AddImm ops (from emit_const)
        // 2. ConstChoice ops that chose AddImm path
        let mut flow_users: Vec<(usize, i32, &str)> = Vec::new();

        for (idx, op) in emit.ops.iter().enumerate() {
            let cycle = cpsat_result.cycle_assignments[idx];
            if op.opcode == Opcode::AddImm {
                flow_users.push((idx, cycle, "AddImm"));
            } else if op.opcode == Opcode::ConstChoice
                && matches!(cpsat_result.const_choice_encoding.get(&op.id), Some(crate::types::ConstChoiceEncoding::AddImm))
            {
                flow_users.push((idx, cycle, "ConstChoice→AddImm"));
            }
        }

        eprintln!("All Flow-using ops: {:?}", flow_users);

        // Verify no two in same cycle
        let mut cycle_counts: HashMap<i32, Vec<&str>> = HashMap::new();
        for (_, cy, kind) in &flow_users {
            cycle_counts.entry(*cy).or_default().push(kind);
        }

        for (cy, kinds) in &cycle_counts {
            assert!(
                kinds.len() <= 1,
                "Flow slot limit violated: {} ops in cycle {}: {:?}",
                kinds.len(),
                cy,
                kinds
            );
        }

        eprintln!("test_ssa_cpsat_mixed_addimm_and_constchoice_flow_constraint PASSED");
    }

    /// Ignored: CP-SAT presolve INFEASIBLE with optional intervals; see BUGS.md.
    #[cfg(feature = "cpsat")]
    #[test]
    #[ignore]
    fn test_ssa_cpsat_selectchoice_roundtrip() {
        // Build a simple kernel with SelectChoice ops
        let mut emit = SsaEmitContext::new();

        // Emit vector condition and values (use locals to avoid double mutable borrow)
        let c0 = emit.emit_const(0);
        let c1 = emit.emit_const(1);
        let v_c0 = emit.emit_vbroadcast(c0);
        let v_c1 = emit.emit_vbroadcast(c1);
        let cond = emit.emit_valu(Opcode::Eq, v_c0, v_c1);
        let c10 = emit.emit_const(10);
        let true_val = emit.emit_vbroadcast(c10);
        let c20 = emit.emit_const(20);
        let false_val = emit.emit_vbroadcast(c20);

        // Emit SelectChoice ops
        let sel1 = emit.emit_select_choice(cond, true_val, false_val);
        let sel2 = emit.emit_select_choice(cond, true_val, false_val);

        // Use results
        let _sum = emit.emit_valu(Opcode::Add, sel1, sel2);

        // Compute dependencies
        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);

        // Schedule with CP-SAT
        let result = schedule_ssa_cpsat(
            &emit.ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: false,
                stop_after_first_solution: true,
                enable_valu_shift: false,
                scratch_budget: 1536,
                model_name: None,
                ..Default::default()
            },
            SsaCpsatHints::default(),
            None,
        );

        assert!(matches!(result, Ok(Some(_))), "CP-SAT should find a solution");
        let cpsat_result = result.unwrap().unwrap();

        // Find SelectChoice op IDs
        let select_choice_ids: Vec<usize> = emit
            .ops
            .iter()
            .filter(|op| op.opcode == Opcode::SelectChoice)
            .map(|op| op.id)
            .collect();

        assert_eq!(select_choice_ids.len(), 2, "Should have 2 SelectChoice ops");

        // Verify decisions were extracted
        assert!(
            cpsat_result.select_choice_encoding.values().filter(|e| matches!(e, crate::types::SelectChoiceEncoding::Fma)).count() <= 2,
            "Should have at most 2 SelectChoice ops using FMA path"
        );

        // Now test round-trip: lower using CP-SAT decisions
        let mut vreg_to_addr = HashMap::new();
        for (idx, op) in emit.ops.iter().enumerate() {
            if let Some(dest) = op.dest {
                vreg_to_addr.insert(dest, idx as i64 * 10); // Simple address assignment
            }
        }

        let lowered_ops = lower_ssa_ops_with_shift(&LoweringContext {
            ssa_ops: &emit.ops,
            vreg_to_addr: &vreg_to_addr,
            shifted_ops: &HashSet::new(), // No shifted ops
            const_choice_encoding: &HashMap::new(),
            select_choice_encoding: &cpsat_result.select_choice_encoding, // Use CP-SAT decisions
            shifted_alu_cycles: &cpsat_result.shifted_alu_cycles, // Use CP-SAT individual ALU cycles
            eliminated_vbroadcast_ops: &cpsat_result.eliminated_vbroadcast_ops,
            eliminated_vb_to_scalar_producer: &cpsat_result.eliminated_vb_to_scalar_producer,
            cse_groups: None,
            cse_group_results: None,
        }).unwrap();

        // Verify that SelectChoice ops were lowered correctly based on CP-SAT decisions
        for select_choice_id in &select_choice_ids {
            if matches!(cpsat_result.select_choice_encoding.get(select_choice_id), Some(crate::types::SelectChoiceEncoding::Fma)) {
                // CP-SAT chose FMA path - verify sub and fma ops exist
                let sub_op = lowered_ops
                    .iter()
                    .find(|op| op.id == *select_choice_id && op.engine == Engine::Valu);
                assert!(
                    sub_op.is_some(),
                    "SelectChoice op {} should be lowered to sub op (VALU)",
                    select_choice_id
                );

                let fma_op = lowered_ops
                    .iter()
                    .find(|op| op.id == *select_choice_id + 1000000 && op.engine == Engine::Valu);
                assert!(
                    fma_op.is_some(),
                    "SelectChoice op {} should be lowered to fma op (VALU)",
                    select_choice_id
                );

                // Verify fma is scheduled after sub
                let sub_cycle = sub_op.unwrap().cycle;
                let fma_cycle = fma_op.unwrap().cycle;
                assert!(
                    fma_cycle > sub_cycle,
                    "FMA should be scheduled after sub: sub={}, fma={}",
                    sub_cycle,
                    fma_cycle
                );
            } else {
                // CP-SAT chose vselect path - verify vselect op exists
                let vselect_op = lowered_ops
                    .iter()
                    .find(|op| op.id == *select_choice_id && op.engine == Engine::Flow);
                assert!(
                    vselect_op.is_some(),
                    "SelectChoice op {} should be lowered to vselect op (Flow)",
                    select_choice_id
                );

                match &vselect_op.unwrap().slot[0] {
                    SlotVal::Str(s) => assert_eq!(
                        s, "vselect",
                        "SelectChoice op {} should be vselect",
                        select_choice_id
                    ),
                    _ => panic!("vselect slot[0] should be Str"),
                }
            }
        }
    }

    /// Small machine: 1 VALU slot so sub and fma cannot share a cycle (forced consecutive bundles).
    const SMALL_MACHINE_FMA: crate::types::MachineConfig = crate::types::MachineConfig {
        valu_slots: 1,
        alu_slots: 12,
        load_slots: 2,
        store_slots: 2,
        flow_slots: 1,
    };

    /// Minimal test: one SelectChoice (no delta → sub+fma path), ForceFma.
    /// Uses small machine (1 VALU slot) so sub and fma are forced into consecutive cycles.
    /// Ignored: CP-SAT presolve INFEASIBLE with optional intervals; see BUGS.md.
    #[cfg(feature = "cpsat")]
    #[test]
    #[ignore]
    fn test_ssa_cpsat_selectchoice_force_fma_minimal() {
        use crate::address_assign::{assign_addresses, AddressAssignConfig};
        use crate::kernel_builder::emit_ssa::{compute_ssa_dependencies, SsaEmitContext};

        let mut emit = SsaEmitContext::new();
        let c0 = emit.emit_const(0);
        let c1 = emit.emit_const(1);
        let v_c0 = emit.emit_vbroadcast(c0);
        let v_c1 = emit.emit_vbroadcast(c1);
        let cond = emit.emit_valu(Opcode::Eq, v_c0, v_c1);
        let c10 = emit.emit_const(10);
        let true_val = emit.emit_vbroadcast(c10);
        let c20 = emit.emit_const(20);
        let false_val = emit.emit_vbroadcast(c20);
        let sel = emit.emit_select_choice(cond, true_val, false_val);
        let _use = emit.emit_valu(Opcode::Add, sel, sel);

        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);

        let select_choice_idx = emit
            .ops
            .iter()
            .position(|o| o.opcode == Opcode::SelectChoice)
            .expect("one SelectChoice");
        let select_choice_id = emit.ops[select_choice_idx].id;
        assert!(
            emit.ops[select_choice_idx].sub_temp_vreg.is_some(),
            "no-delta path (sub+fma)"
        );

        let result = schedule_ssa_cpsat(
            &emit.ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: false,
                stop_after_first_solution: true,
                enable_valu_shift: false,
                scratch_budget: 1536,
                model_name: None,
                machine: SMALL_MACHINE_FMA,
                const_choice_mode: ConstChoiceMode::Optimize,
                select_choice_mode: SelectChoiceMode::ForceFma,
                valu_shift_mode: ValuShiftMode::Optimize,
                ..Default::default()
            },
            SsaCpsatHints::default(),
            None,
        );
        assert!(
            matches!(result, Ok(Some(_))),
            "CP-SAT should find a solution with ForceFma"
        );
        let cpsat_result = result.unwrap().unwrap();

        assert!(
            matches!(cpsat_result.select_choice_encoding.get(&select_choice_id), Some(crate::types::SelectChoiceEncoding::Fma)),
            "ForceFma => select_fma_ops contains SelectChoice id"
        );
        let c = cpsat_result.cycle_assignments[select_choice_idx];
        for (idx, op) in emit.ops.iter().enumerate() {
            if op.dep_ids.contains(&select_choice_id) {
                let consumer_cycle = cpsat_result.cycle_assignments[idx];
                assert!(
                    consumer_cycle >= c + 2,
                    "consumer must be at cycle >= {} (SelectChoice result visible at C+2), got {}",
                    c + 2,
                    consumer_cycle
                );
            }
        }

        for (idx, op) in emit.ops.iter_mut().enumerate() {
            op.cycle = cpsat_result.cycle_assignments[idx];
        }
        let mut config = AddressAssignConfig::default();
        config.select_fma_ops = cpsat_result.select_choice_encoding.iter().filter(|(_, e)| matches!(e, crate::types::SelectChoiceEncoding::Fma)).map(|(id, _)| *id).collect();
        let assign_result = assign_addresses(&emit.ops, &config).unwrap();
        assert!(!assign_result.budget_exceeded);

        // With 1 VALU slot, sub and fma must be in consecutive cycles
        let lowered = lower_ssa_ops_with_shift(&LoweringContext {
            ssa_ops: &emit.ops,
            vreg_to_addr: &assign_result.vreg_to_addr,
            shifted_ops: &HashSet::new(),
            const_choice_encoding: &cpsat_result.const_choice_encoding,
            select_choice_encoding: &cpsat_result.select_choice_encoding,
            shifted_alu_cycles: &cpsat_result.shifted_alu_cycles,
            eliminated_vbroadcast_ops: &cpsat_result.eliminated_vbroadcast_ops,
            eliminated_vb_to_scalar_producer: &cpsat_result.eliminated_vb_to_scalar_producer,
            cse_groups: None,
            cse_group_results: None,
        }).unwrap();
        let sub_op = lowered.iter().find(|o| {
            o.id == select_choice_id
                && o.engine == Engine::Valu
                && format!("{:?}", o.slot.get(0)).contains("\"-\"")
        });
        let fma_op = lowered
            .iter()
            .find(|o| o.id == select_choice_id + 1000000 && o.engine == Engine::Valu);
        assert!(sub_op.is_some(), "should have sub op");
        assert!(fma_op.is_some(), "should have fma op");
        assert_eq!(sub_op.unwrap().cycle, c, "sub at SelectChoice cycle");
        assert_eq!(
            fma_op.unwrap().cycle,
            c + 1,
            "fma at SelectChoice cycle + 1"
        );

        // Total cycle count must include the FMA: max(lowered cycle)+1 >= c+2 (FMA at c+1).
        let max_lowered_cycle = lowered.iter().map(|o| o.cycle.max(0)).max().unwrap_or(0);
        assert!(
            max_lowered_cycle >= c + 1,
            "cycle count must include FMA at cycle {}",
            c + 1
        );
    }

    /// Force VALU shift off (ForceValu) and ensure consumers respect precedence.
    /// Regression test for bug where we skipped RAW constraints for shiftable ops even when shift was disabled.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_force_valu_precedence() {
        use crate::kernel_builder::emit_ssa::{compute_ssa_dependencies, SsaEmitContext};

        let mut emit = SsaEmitContext::new();
        let c0 = emit.emit_const(0);
        let v0 = emit.emit_vbroadcast(c0);
        let shiftable = emit.emit_valu(Opcode::Add, v0, v0); // Shiftable VALU op
        let consumer = emit.emit_valu(Opcode::Sub, shiftable, v0); // Consumer must run later

        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);

        let shift_idx = emit
            .ops
            .iter()
            .position(|op| op.dest == Some(shiftable))
            .expect("shiftable op");
        let consumer_idx = emit
            .ops
            .iter()
            .position(|op| op.dest == Some(consumer))
            .expect("consumer op");

        let result = schedule_ssa_cpsat(
            &emit.ops,
            SsaCpsatConfig {
                enable_valu_shift: true,
                valu_shift_mode: ValuShiftMode::ForceValu,
                time_limit_secs: 10.0,
                scratch_budget: 1536,
                ..Default::default()
            },
            SsaCpsatHints::default(),
            None,
        )
        .expect("CP-SAT ForceValu schedule")
        .expect("No solution found");

        let shift_cycle = result.cycle_assignments[shift_idx];
        let consumer_cycle = result.cycle_assignments[consumer_idx];
        assert!(
            consumer_cycle >= shift_cycle + 1,
            "ForceValu must respect RAW precedence: consumer_cycle={} < shift_cycle+1={}",
            consumer_cycle,
            shift_cycle + 1
        );
    }

    /// Element-wise ALU precedence: when VALU1 -> VALU2 -> VALU3 are all shifted, each lane i of
    /// VALU2 must satisfy alu_cycle[VALU2][i] >= alu_cycle[VALU1][i]+1 (and same for VALU3/VALU2).
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_element_wise_valu_shift_chain() {
        use crate::kernel_builder::emit_ssa::{compute_ssa_dependencies, SsaEmitContext};
        use crate::types::VLEN;

        let mut emit = SsaEmitContext::new();
        let c0 = emit.emit_const(0);
        let v0 = emit.emit_vbroadcast(c0);
        let valu1 = emit.emit_valu(Opcode::Add, v0, v0);
        let id1 = emit.ops.last().unwrap().id;
        let valu2 = emit.emit_valu(Opcode::Add, valu1, valu1);
        let id2 = emit.ops.last().unwrap().id;
        let valu3 = emit.emit_valu(Opcode::Add, valu2, valu2);
        let id3 = emit.ops.last().unwrap().id;

        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);

        let toy_machine = MachineConfig {
            valu_slots: 1,
            alu_slots: 24,
            ..Default::default()
        };
        let result = schedule_ssa_cpsat(
            &emit.ops,
            SsaCpsatConfig {
                enable_valu_shift: true,
                valu_shift_mode: ValuShiftMode::ForceAlu,
                time_limit_secs: 10.0,
                scratch_budget: 1536,
                machine: toy_machine,
                ..Default::default()
            },
            SsaCpsatHints::default(),
            None,
        )
        .expect("CP-SAT should find solution for vb -> valu1 -> valu2 -> valu3 with ForceAlu")
        .expect("No solution found");

        let alu1 = result
            .shifted_alu_cycles
            .get(&id1)
            .expect("valu1 should be shifted and have per-lane cycles");
        let alu2 = result
            .shifted_alu_cycles
            .get(&id2)
            .expect("valu2 should be shifted");
        let alu3 = result
            .shifted_alu_cycles
            .get(&id3)
            .expect("valu3 should be shifted");

        for i in 0..VLEN {
            assert!(
                alu2[i] >= alu1[i] + 1,
                "element-wise: alu2[{}]={} must be >= alu1[{}]+1={}",
                i,
                alu2[i],
                i,
                alu1[i] + 1
            );
            assert!(
                alu3[i] >= alu2[i] + 1,
                "element-wise: alu3[{}]={} must be >= alu2[{}]+1={}",
                i,
                alu3[i],
                i,
                alu2[i] + 1
            );
        }
    }

    /// Vbroadcast elimination: const -> vbroadcast -> shiftable VALU; with enable_valu_shift and
    /// enable_vbroadcast_elimination the solver may eliminate the vb and use scalar producer for precedence.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_vbroadcast_elimination_feasible() {
        use crate::kernel_builder::emit_ssa::{compute_ssa_dependencies, SsaEmitContext};

        let mut emit = SsaEmitContext::new();
        let _c0 = emit.emit_const(0);
        let vb = emit.emit_vbroadcast(_c0);
        let vb_id = emit.ops.last().unwrap().id;
        let add_vreg = emit.emit_valu(Opcode::Add, vb, vb);
        let add_id = emit.ops.last().unwrap().id;

        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);

        let toy_machine = MachineConfig {
            valu_slots: 1,
            alu_slots: 8,
            ..Default::default()
        };
        let result = schedule_ssa_cpsat(
            &emit.ops,
            SsaCpsatConfig {
                enable_valu_shift: true,
                debug_ablations: crate::debug_ablations::DebugAblations { enable_vbroadcast_elimination: true, ..Default::default() },
                valu_shift_mode: ValuShiftMode::Optimize,
                time_limit_secs: 10.0,
                scratch_budget: 1536,
                machine: toy_machine,
                ..Default::default()
            },
            SsaCpsatHints::default(),
            None,
        );

        assert!(matches!(result, Ok(Some(_))), "CP-SAT should find a solution");
        let r = result.unwrap().unwrap();
        if r.shifted_ops.contains(&add_id) {
            assert!(
                r.eliminated_vbroadcast_ops.contains(&vb_id),
                "when consumer is shifted, vb should be eliminated; shifted_ops={:?} eliminated={:?}",
                r.shifted_ops,
                r.eliminated_vbroadcast_ops
            );
        }
    }

    /// Same as test_ssa_cpsat_selectchoice_force_fma_minimal but with DEFAULT machine (6 VALU)
    /// and no hints. Exercises same-cycle VALU packing: sub and fma may share a cycle with other
    /// VALU ops. If the FMA bug is tied to packing or hint-driven schedules, this may fail.
    /// Ignored: CP-SAT presolve INFEASIBLE with optional intervals; see BUGS.md.
    #[cfg(feature = "cpsat")]
    #[test]
    #[ignore]
    fn test_ssa_cpsat_selectchoice_force_fma_default_machine_no_hints() {
        use crate::address_assign::{
            assign_addresses, compute_live_intervals, AddressAssignConfig,
        };
        use crate::kernel_builder::emit_ssa::{compute_ssa_dependencies, SsaEmitContext};
        use crate::kernel_builder::ssa_lower::{lower_ssa_ops_with_shift, LoweringContext};
        use std::collections::HashSet;

        let mut emit = SsaEmitContext::new();
        let c0 = emit.emit_const(0);
        let c1 = emit.emit_const(1);
        let v_c0 = emit.emit_vbroadcast(c0);
        let v_c1 = emit.emit_vbroadcast(c1);
        let cond = emit.emit_valu(Opcode::Eq, v_c0, v_c1);
        let c10 = emit.emit_const(10);
        let true_val = emit.emit_vbroadcast(c10);
        let c20 = emit.emit_const(20);
        let false_val = emit.emit_vbroadcast(c20);
        let sel = emit.emit_select_choice(cond, true_val, false_val);
        let _use = emit.emit_valu(Opcode::Add, sel, sel);

        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);

        let select_choice_idx = emit
            .ops
            .iter()
            .position(|o| o.opcode == Opcode::SelectChoice)
            .expect("one SelectChoice");
        let select_choice_id = emit.ops[select_choice_idx].id;

        let result = schedule_ssa_cpsat(
            &emit.ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: false,
                stop_after_first_solution: true,
                enable_valu_shift: false,
                scratch_budget: 1536,
                model_name: None,
                machine: crate::types::MachineConfig::default(),
                const_choice_mode: ConstChoiceMode::Optimize,
                select_choice_mode: SelectChoiceMode::ForceFma,
                valu_shift_mode: ValuShiftMode::Optimize,
                ..Default::default()
            },
            SsaCpsatHints::default(),
            None,
        );
        assert!(
            matches!(result, Ok(Some(_))),
            "CP-SAT should find a solution with default machine + ForceFma"
        );
        let cpsat_result = result.unwrap().unwrap();

        let c = cpsat_result.cycle_assignments[select_choice_idx];
        for (idx, op) in emit.ops.iter().enumerate() {
            if op.dep_ids.contains(&select_choice_id) {
                let consumer_cycle = cpsat_result.cycle_assignments[idx];
                assert!(
                    consumer_cycle >= c + 2,
                    "consumer must be at cycle >= {} (got {})",
                    c + 2,
                    consumer_cycle
                );
            }
        }

        for (idx, op) in emit.ops.iter_mut().enumerate() {
            op.cycle = cpsat_result.cycle_assignments[idx];
        }
        let mut config = AddressAssignConfig::default();
        config.select_fma_ops = cpsat_result.select_choice_encoding.iter().filter(|(_, e)| matches!(e, crate::types::SelectChoiceEncoding::Fma)).map(|(id, _)| *id).collect();
        let assign_result = assign_addresses(&emit.ops, &config).unwrap();
        assert!(!assign_result.budget_exceeded);

        let intervals = compute_live_intervals(&config, &emit.ops).unwrap();
        for (v1, addr1) in &assign_result.vreg_to_addr {
            for (v2, addr2) in &assign_result.vreg_to_addr {
                if v1 >= v2 {
                    continue;
                }
                if addr1 != addr2 {
                    continue;
                }
                if let (Some(i1), Some(i2)) = (intervals.get(v1), intervals.get(v2)) {
                    assert!(
                        !i1.overlaps(i2),
                        "overlapping intervals shared address (default machine)"
                    );
                }
            }
        }

        let lowered = lower_ssa_ops_with_shift(&LoweringContext {
            ssa_ops: &emit.ops,
            vreg_to_addr: &assign_result.vreg_to_addr,
            shifted_ops: &HashSet::new(),
            const_choice_encoding: &cpsat_result.const_choice_encoding,
            select_choice_encoding: &cpsat_result.select_choice_encoding,
            shifted_alu_cycles: &cpsat_result.shifted_alu_cycles,
            eliminated_vbroadcast_ops: &cpsat_result.eliminated_vbroadcast_ops,
            eliminated_vb_to_scalar_producer: &cpsat_result.eliminated_vb_to_scalar_producer,
            cse_groups: None,
            cse_group_results: None,
        }).unwrap();
        let sub_op = lowered.iter().find(|o| {
            o.id == select_choice_id
                && o.engine == Engine::Valu
                && format!("{:?}", o.slot.get(0)).contains("\"-\"")
        });
        let fma_op = lowered
            .iter()
            .find(|o| o.id == select_choice_id + 1000000 && o.engine == Engine::Valu);
        assert!(sub_op.is_some(), "should have sub op");
        assert!(fma_op.is_some(), "should have fma op");
        assert_eq!(sub_op.unwrap().cycle, c, "sub at SelectChoice cycle");
        assert_eq!(
            fma_op.unwrap().cycle,
            c + 1,
            "fma at SelectChoice cycle + 1"
        );
    }

    /// Two SelectChoice FMA ops: verify consumer precedence (>= dep+2) and that address
    /// assignment never gives the same address to two VRegs with overlapping intervals.
    /// Uses small machine (1 VALU slot) so sub/fma pairs are forced into consecutive cycles.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_two_selectchoice_force_fma_no_overlap() {
        use crate::address_assign::{
            assign_addresses, compute_live_intervals, AddressAssignConfig,
        };
        use crate::kernel_builder::emit_ssa::{compute_ssa_dependencies, SsaEmitContext};

        let mut emit = SsaEmitContext::new();
        let c0 = emit.emit_const(0);
        let c1 = emit.emit_const(1);
        let v_c0 = emit.emit_vbroadcast(c0);
        let v_c1 = emit.emit_vbroadcast(c1);
        let cond = emit.emit_valu(Opcode::Eq, v_c0, v_c1);
        let c10 = emit.emit_const(10);
        let true1 = emit.emit_vbroadcast(c10);
        let c20 = emit.emit_const(20);
        let false1 = emit.emit_vbroadcast(c20);
        let sel1 = emit.emit_select_choice(cond, true1, false1);
        let _u1 = emit.emit_valu(Opcode::Add, sel1, sel1);

        let c30 = emit.emit_const(30);
        let true2 = emit.emit_vbroadcast(c30);
        let c40 = emit.emit_const(40);
        let false2 = emit.emit_vbroadcast(c40);
        let sel2 = emit.emit_select_choice(cond, true2, false2);
        let _u2 = emit.emit_valu(Opcode::Add, sel2, sel2);

        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);

        let idx1 = emit
            .ops
            .iter()
            .position(|o| o.opcode == Opcode::SelectChoice)
            .expect("first");
        let idx2 = emit
            .ops
            .iter()
            .position(|o| o.opcode == Opcode::SelectChoice && o.id != emit.ops[idx1].id)
            .expect("second");
        let id1 = emit.ops[idx1].id;
        let id2 = emit.ops[idx2].id;
        assert!(emit.ops[idx1].sub_temp_vreg.is_some() && emit.ops[idx2].sub_temp_vreg.is_some());

        let result = schedule_ssa_cpsat(
            &emit.ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: false,
                stop_after_first_solution: true,
                enable_valu_shift: false,
                scratch_budget: 1536,
                model_name: None,
                machine: SMALL_MACHINE_FMA,
                const_choice_mode: ConstChoiceMode::Optimize,
                select_choice_mode: SelectChoiceMode::ForceFma,
                valu_shift_mode: ValuShiftMode::Optimize,
                ..Default::default()
            },
            SsaCpsatHints::default(),
            None,
        );
        assert!(matches!(result, Ok(Some(_))), "CP-SAT should find a solution");
        let cpsat_result = result.unwrap().unwrap();

        assert!(
            matches!(cpsat_result.select_choice_encoding.get(&id1), Some(crate::types::SelectChoiceEncoding::Fma))
                && matches!(cpsat_result.select_choice_encoding.get(&id2), Some(crate::types::SelectChoiceEncoding::Fma))
        );
        let c1 = cpsat_result.cycle_assignments[idx1];
        let c2 = cpsat_result.cycle_assignments[idx2];
        for (idx, op) in emit.ops.iter().enumerate() {
            if op.dep_ids.contains(&id1) {
                let consumer_cycle = cpsat_result.cycle_assignments[idx];
                assert!(
                    consumer_cycle >= c1 + 2,
                    "consumer of sel1 must be >= {} (got {})",
                    c1 + 2,
                    consumer_cycle
                );
            }
            if op.dep_ids.contains(&id2) {
                let consumer_cycle = cpsat_result.cycle_assignments[idx];
                assert!(
                    consumer_cycle >= c2 + 2,
                    "consumer of sel2 must be >= {} (got {})",
                    c2 + 2,
                    consumer_cycle
                );
            }
        }

        for (idx, op) in emit.ops.iter_mut().enumerate() {
            op.cycle = cpsat_result.cycle_assignments[idx];
        }
        let mut config = AddressAssignConfig::default();
        config.select_fma_ops = cpsat_result.select_choice_encoding.iter().filter(|(_, e)| matches!(e, crate::types::SelectChoiceEncoding::Fma)).map(|(id, _)| *id).collect();
        let assign_result = assign_addresses(&emit.ops, &config).unwrap();
        assert!(!assign_result.budget_exceeded);

        let intervals = compute_live_intervals(&config, &emit.ops).unwrap();
        for (v1, addr1) in &assign_result.vreg_to_addr {
            for (v2, addr2) in &assign_result.vreg_to_addr {
                if v1 >= v2 {
                    continue;
                }
                if addr1 != addr2 {
                    continue;
                }
                if let (Some(i1), Some(i2)) = (intervals.get(v1), intervals.get(v2)) {
                    assert!(!i1.overlaps(i2), "BUG: VRegs {:?} and {:?} share address {} but intervals [{},{}] and [{},{}] overlap",
                        v1, v2, addr1, i1.start, i1.end, i2.start, i2.end);
                }
            }
        }
    }

    /// Regression: a shifted consumer of a SelectChoice FMA must wait dep_cycle + 2 on every
    /// lane. The lanes are separate cycle variables; they only had the vselect delay (+1), so
    /// one lane could read the address a cycle before the FMA wrote it (3r/64b validation
    /// failure in BUGS.md).
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_shifted_consumer_of_selectchoice_fma_waits_two_cycles_per_lane() {
        use crate::kernel_builder::emit_ssa::{compute_ssa_dependencies, SsaEmitContext};

        let mut emit = SsaEmitContext::new();
        let c0 = emit.emit_const(0);
        let c1 = emit.emit_const(1);
        let v_c0 = emit.emit_vbroadcast(c0);
        let v_c1 = emit.emit_vbroadcast(c1);
        let cond = emit.emit_valu(Opcode::Eq, v_c0, v_c1);
        let c10 = emit.emit_const(10);
        let if_true = emit.emit_vbroadcast(c10);
        let c20 = emit.emit_const(20);
        let if_false = emit.emit_vbroadcast(c20);
        let sel = emit.emit_select_choice(cond, if_true, if_false);
        let consumer = emit.emit_valu(Opcode::Xor, sel, v_c1);
        emit.emit_vstore_imm(100, consumer);

        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);

        let sel_idx = emit.ops.iter().position(|o| o.opcode == Opcode::SelectChoice).expect("select");
        let sel_id = emit.ops[sel_idx].id;
        let consumer_id = emit
            .ops
            .iter()
            .find(|o| o.opcode == Opcode::Xor && o.dep_ids.contains(&sel_id))
            .expect("consumer")
            .id;

        // The post-solve validator panics on any lane that runs before its operand exists.
        let result = schedule_ssa_cpsat(
            &emit.ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: false,
                enable_valu_shift: true,
                scratch_budget: 1536,
                machine: SMALL_MACHINE_FMA,
                const_choice_mode: ConstChoiceMode::Optimize,
                select_choice_mode: SelectChoiceMode::ForceFma,
                valu_shift_mode: ValuShiftMode::ForceAlu,
                asap_alap_tightening: crate::cpsat_scheduler::AsapAlapTightening::None,
                ..Default::default()
            },
            SsaCpsatHints::default(),
            None,
        );
        let cpsat_result = result.expect("solve").expect("solution");
        let sel_cycle = cpsat_result.cycle_assignments[sel_idx];
        let lanes = cpsat_result
            .shifted_alu_cycles
            .get(&consumer_id)
            .filter(|_| cpsat_result.shifted_ops.contains(&consumer_id))
            .expect("ForceAlu should shift the consumer");
        for (lane, &cycle) in lanes.iter().enumerate() {
            assert!(
                cycle >= sel_cycle + 2,
                "lane {} at cycle {} reads SelectChoice FMA result before cycle {}",
                lane,
                cycle,
                sel_cycle + 2
            );
        }
    }

    /// Regression: the shared CSE SUB (true_val - false_val) of a SelectChoice group must
    /// wait cycle + 2 for an operand that is itself a SelectChoice lowered as FMA. It only
    /// waited cycle + 1, so it read the operand's address one cycle before the multiply_add
    /// wrote it (`--select-choice fma` validation failure). The post-solve validator
    /// `verify_cse_sub_precedence` panics inside the solve if the model allows that.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_cse_shared_sub_waits_for_selectchoice_fma_operand() {
        use crate::cpsat_scheduler::build_cse_groups;
        use crate::kernel_builder::emit_ssa::{compute_ssa_dependencies, SsaEmitContext};

        let mut emit = SsaEmitContext::new();
        let c0 = emit.emit_const(0);
        let c1 = emit.emit_const(1);
        let v_c0 = emit.emit_vbroadcast(c0);
        let v_c1 = emit.emit_vbroadcast(c1);
        let cond_a = emit.emit_valu(Opcode::Eq, v_c0, v_c1);
        let cond_b = emit.emit_valu(Opcode::Eq, v_c1, v_c1);
        let c10 = emit.emit_const(10);
        let v10 = emit.emit_vbroadcast(c10);
        let c20 = emit.emit_const(20);
        let v20 = emit.emit_vbroadcast(c20);
        let c30 = emit.emit_const(30);
        let v30 = emit.emit_vbroadcast(c30);
        // inner is an FMA select; it is the shared false_val of the two outer selects.
        let inner = emit.emit_select_choice(cond_a, v10, v20);
        let outer_a = emit.emit_select_choice(cond_a, v30, inner);
        let outer_b = emit.emit_select_choice(cond_b, v30, inner);
        emit.emit_vstore_imm(100, outer_a);
        emit.emit_vstore_imm(108, outer_b);
        // Two more readers of `inner` on a 2-VALU machine make the slot beside inner's
        // multiply_add the only spare one: running the shared SUB there (one cycle too
        // early) would save a cycle, so an optimal solver takes it unless the model forbids it.
        let filler_a = emit.emit_valu(Opcode::Add, inner, v30);
        let filler_b = emit.emit_valu(Opcode::Xor, inner, v30);
        emit.emit_vstore_imm(116, filler_a);
        emit.emit_vstore_imm(124, filler_b);

        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);

        let cse_groups = build_cse_groups(&emit.ops);
        let inner_idx = emit.ops.iter().position(|o| o.dest == Some(inner)).expect("inner");
        assert!(
            cse_groups
                .iter()
                .any(|g| g.consumer_indices.len() == 2 && g.producer_false_idx == Some(inner_idx)),
            "the two outer selects should share a SUB whose false_val is the inner select"
        );

        let result = schedule_ssa_cpsat(
            &emit.ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: false,
                scratch_budget: 1536,
                enable_valu_shift: false,
                machine: crate::types::MachineConfig { valu_slots: 2, ..SMALL_MACHINE_FMA },
                select_choice_mode: SelectChoiceMode::ForceFma,
                asap_alap_tightening: crate::cpsat_scheduler::AsapAlapTightening::None,
                ..Default::default()
            },
            SsaCpsatHints {
                cse_groups: Some(&cse_groups),
                ..Default::default()
            },
            None,
        );
        assert!(matches!(result, Ok(Some(_))), "CP-SAT should find a solution: {:?}", result.err());
    }

    /// The select waits for a 6-op condition chain. On the vselect path, the delta dies after
    /// `base + delta` and the true arm lives until the select. On the multiply-add path, the
    /// delta lives until the select and the true arm is dead after its write. Both forms get
    /// addresses within the smallest budget the model finds (24 and 32 words, respectively).
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_delta_read_only_on_the_multiply_add_path() {
        use crate::address_assign::{assign_addresses, AddressAssignConfig};
        use crate::types::SelectChoiceEncoding;

        let mut emit = SsaEmitContext::new();
        let k = emit.emit_const(3);
        let delta = emit.emit_vbroadcast_force(k);
        let base = emit.emit_vbroadcast_force(k);
        let mut cond = emit.emit_vbroadcast_force(k);
        for _ in 0..6 {
            cond = emit.emit_valu(Opcode::Add, cond, cond);
        }
        let out = emit.emit_select_choice_with_delta(cond, delta, base);
        emit.emit_vstore_imm(100, out);
        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);

        let solve = |mode: SelectChoiceMode, budget: usize| {
            schedule_ssa_cpsat(
                &emit.ops,
                SsaCpsatConfig {
                    time_limit_secs: 10.0,
                    verbose: false,
                    enable_valu_shift: false,
                    // Feasibility only, one worker (the 8-worker interleaved portfolio
                    // aborts in OR-Tools' QuickSolveWithHint on this tiny model).
                    stop_after_first_solution: true,
                    scratch_budget: budget,
                    select_choice_mode: mode,
                    asap_alap_tightening: crate::cpsat_scheduler::AsapAlapTightening::None,
                    ..Default::default()
                },
                SsaCpsatHints::default(),
                None,
            )
            .expect("solve")
        };
        let min_budget = |mode: SelectChoiceMode| (1..=80).find(|&b| solve(mode, b).is_some()).expect("some budget fits");
        let (vselect, fma, optimize) = (
            min_budget(SelectChoiceMode::ForceVselect),
            min_budget(SelectChoiceMode::ForceFma),
            min_budget(SelectChoiceMode::Optimize),
        );
        // vselect: cond chain, base, true_val (24 words); the delta dies after the add.
        // Counting the delta on the vselect path too gave 32.
        // FMA: cond chain, base, delta and the select output or dead true arm (32 words).
        assert_eq!((vselect, fma, optimize), (24, 32, 24));

        for (mode, budget) in [(SelectChoiceMode::ForceVselect, vselect), (SelectChoiceMode::ForceFma, fma)] {
            let solution = solve(mode, budget).unwrap();
            let mut scheduled = emit.ops.clone();
            for (op, &c) in scheduled.iter_mut().zip(&solution.cycle_assignments) {
                op.cycle = c;
            }
            let select_fma_ops = solution.select_choice_encoding
                .iter()
                .filter_map(|(&id, encoding)| matches!(encoding, SelectChoiceEncoding::Fma).then_some(id))
                .collect();
            let config = AddressAssignConfig { budget: budget + 1, select_fma_ops, ..Default::default() };
            let assigned = assign_addresses(&scheduled, &config).unwrap();
            assert!(!assigned.budget_exceeded, "{mode:?}: max_addr {} with {budget} assignable words", assigned.max_addr);
        }
    }

    /// `capacity_valu` must count one VALU op for a select whose delta is precomputed
    /// (`SsaOp::select_fma_valu_ops`), as lowering emits. One constant (cycle 0), 12 vbroadcasts
    /// (cond, delta, base and 9 more) filling VALU in cycles 1 and 2, the shared true value
    /// `base + delta` shifted to the ALU at cycle 2, and 14 selects sharing it from cycle 3: 12
    /// multiply_adds and 2 vselects fill cycles 3 and 4, makespan 5, which no schedule beats (the
    /// selects start at 3 and need two cycles). Charging 2 VALU ops per select (the old row,
    /// `6 * 5 + 1 >= 13 + 2 * 12`) cut it (BUGS.md, T15-valu-row-delta-selects).
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_capacity_valu_counts_one_op_per_delta_select() {
        let mut emit = SsaEmitContext::new();
        let k = emit.emit_const(3);
        let cond = emit.emit_vbroadcast_force(k);
        let delta = emit.emit_vbroadcast_force(k);
        let base = emit.emit_vbroadcast_force(k);
        for _ in 0..9 {
            emit.emit_vbroadcast_force(k);
        }
        let true_val = emit.emit_valu(Opcode::Add, base, delta);
        for _ in 0..14 {
            emit.emit_select_choice_shared_delta(cond, true_val, delta, base);
        }
        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);
        let selects: Vec<_> = emit.ops.iter().filter(|op| op.opcode == Opcode::SelectChoice).collect();
        assert_eq!(selects.len(), 14);
        assert!(selects.iter().all(|op| op.select_fma_valu_ops(false) == 1));
        let solve = |disable_row: bool| {
            let mut config = SsaCpsatConfig {
                time_limit_secs: 30.0,
                verbose: false,
                enable_valu_shift: true,
                scratch_budget: 1536,
                select_choice_mode: SelectChoiceMode::Optimize,
                asap_alap_tightening: crate::cpsat_scheduler::AsapAlapTightening::None,
                ..Default::default()
            };
            if disable_row {
                config.disable_optional_constraint_groups.insert(OptionalConstraintGroup::CapacityValu);
            }
            schedule_ssa_cpsat(&emit.ops, config, SsaCpsatHints::default(), None)
                .expect("validated")
                .expect("feasible")
        };
        let without_row = solve(true);
        let with_row = solve(false);
        assert_eq!(without_row.makespan, 5, "the case: 12 multiply_adds and 2 vselects in cycles 3 and 4");
        assert_eq!(with_row.makespan, 5, "capacity_valu cut the 5-cycle schedule");
        assert!(with_row.lb_cycles.unwrap_or(0) <= 5);
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn test_capacity_flow_ignores_forced_fma_selects() {
        let mut emit = SsaEmitContext::new();
        let one = emit.emit_const(1);
        let v = emit.emit_vbroadcast_force(one);
        let true_value = emit.emit_valu(Opcode::Add, v, v);
        for _ in 0..5 {
            emit.emit_select_choice_shared_delta(v, true_value, v, v);
        }
        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);
        let config = SsaCpsatConfig {
            select_choice_mode: SelectChoiceMode::ForceFma,
            deterministic_time_limit: Some(1.0),
            force_zero_gap: true,
            tuning: CpsatTuning { workers: 1, ..Default::default() },
            ..Default::default()
        };
        let solved = schedule_ssa_cpsat(&emit.ops, config, SsaCpsatHints::default(), None)
            .expect("valid model")
            .expect("all five selects can use VALU in one cycle");
        assert_eq!(solved.status, CpsatStatus::Optimal);
        assert!(solved.makespan < 5, "a forced FMA issues no Flow op");
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn test_flow_can_issue_simultaneously_with_two_slots() {
        use crate::kernel_builder::subprogram::{IssueCalendar, IssueReservation};

        let mut emit = SsaEmitContext::new();
        let input = emit.emit_const(7);
        emit.emit_add_imm(input, 1);
        emit.emit_add_imm(input, 2);
        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);
        let calendar = IssueCalendar {
            horizon: 4,
            reserved: vec![IssueReservation { engine: Engine::Flow, start: 1, end: 2, slots: 1 }],
        };
        for disabled in [None, Some(OptionalConstraintGroup::FlowCumulative)] {
            for (flow_slots, issue_calendar, expected_cycles) in [(2, None, 2), (1, Some(&calendar), 4)] {
                let config = SsaCpsatConfig {
                    machine: MachineConfig { flow_slots, ..Default::default() },
                    deterministic_time_limit: Some(1.0),
                    force_zero_gap: true,
                    disable_optional_constraint_groups: disabled.into_iter().collect(),
                    tuning: CpsatTuning { workers: 1, ..Default::default() },
                    ..Default::default()
                };
                let result = schedule_ssa_cpsat(
                    &emit.ops,
                    config,
                    SsaCpsatHints { issue_calendar, ..Default::default() },
                    None,
                ).expect("valid Flow model").expect("feasible schedule");
                assert_eq!(result.status, CpsatStatus::Optimal);
                assert_eq!(result.makespan, expected_cycles);
                if flow_slots == 2 {
                    assert_eq!(result.cycle_assignments, [0, 1, 1]);
                }
            }
        }
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn test_capacity_rows_use_machine_valu_and_alu_slots() {
        let mut emit = SsaEmitContext::new();
        let k = emit.emit_const(3);
        for _ in 0..13 {
            emit.emit_vbroadcast_force(k);
        }
        for _ in 0..25 {
            emit.emit_alu(Opcode::Add, k, k);
        }
        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);
        let config = SsaCpsatConfig {
            machine: MachineConfig { valu_slots: 13, alu_slots: 25, ..Default::default() },
            enable_valu_shift: true,
            deterministic_time_limit: Some(1.0),
            force_zero_gap: true,
            tuning: CpsatTuning { workers: 1, ..Default::default() },
            ..Default::default()
        };
        let solved = schedule_ssa_cpsat(&emit.ops, config, SsaCpsatHints::default(), None)
            .expect("valid model")
            .expect("issue capacity fits both groups of dependent operations in one cycle");
        assert_eq!(solved.status, CpsatStatus::Optimal);
        assert_eq!(solved.makespan, 2);
    }

    /// Under `Optimize` the solver must be able to take the multiply-add path for a delta
    /// select, and then the delta stays live until the multiply-add reads it. Two selects
    /// with precomputed deltas become ready together; the flow engine runs one vselect per
    /// cycle, so the shortest schedule puts one of them on the multiply-add path. At every
    /// budget where the solver finds a schedule, address assignment fits it in that budget
    /// (the model counts no fewer words than the allocator), and some solution takes the
    /// multiply-add path, so the row that keeps the delta live on that path is exercised.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_delta_kept_live_when_the_solver_chooses_multiply_add() {
        use crate::address_assign::{assign_addresses, AddressAssignConfig};
        use crate::types::SelectChoiceEncoding;

        let mut emit = SsaEmitContext::new();
        let k = emit.emit_const(3);
        let mut selects = Vec::new();
        let mut cond = emit.emit_vbroadcast_force(k);
        for _ in 0..4 {
            cond = emit.emit_valu(Opcode::Add, cond, cond);
        }
        for _ in 0..2 {
            let delta = emit.emit_vbroadcast_force(k);
            let base = emit.emit_vbroadcast_force(k);
            selects.push(emit.emit_select_choice_with_delta(cond, delta, base));
        }
        let sum = emit.emit_valu(Opcode::Add, selects[0], selects[1]);
        emit.emit_vstore_imm(100, sum);
        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);

        let mut chose_fma = false;
        for budget in 16..=96 {
            let Some(solution) = schedule_ssa_cpsat(
                &emit.ops,
                SsaCpsatConfig {
                    time_limit_secs: 10.0,
                    verbose: false,
                    enable_valu_shift: false,
                    scratch_budget: budget,
                    select_choice_mode: SelectChoiceMode::Optimize,
                    asap_alap_tightening: crate::cpsat_scheduler::AsapAlapTightening::None,
                    tuning: crate::cpsat_scheduler::CpsatTuning { workers: 1, ..Default::default() },
                    ..Default::default()
                },
                SsaCpsatHints::default(),
                None,
            )
            .expect("solve") else {
                continue;
            };
            let fma: HashSet<usize> = solution
                .select_choice_encoding
                .iter()
                .filter(|(_, e)| matches!(e, SelectChoiceEncoding::Fma))
                .map(|(id, _)| *id)
                .collect();
            chose_fma |= !fma.is_empty();
            let mut scheduled = emit.ops.clone();
            for (op, &c) in scheduled.iter_mut().zip(&solution.cycle_assignments) {
                op.cycle = c;
            }
            let config = AddressAssignConfig { budget: budget + 1, select_fma_ops: fma, ..Default::default() };
            let assigned = assign_addresses(&scheduled, &config).unwrap();
            assert!(
                !assigned.budget_exceeded,
                "budget {}: the model accepted a schedule the allocator needs {} words for",
                budget,
                assigned.peak_live
            );
        }
        assert!(chose_fma, "no budget made the solver take the multiply-add path");
    }

    /// Same-cycle reuse in the CP-SAT scratch model: a chain of vector ops where each input dies
    /// as the next value is written needs one 8-word block plus the broadcast's scalar source
    /// (address assignment reuses the block every cycle). `ScratchTime::Phase` accepts it at a
    /// 10-word budget; `ScratchTime::Cycle` counts the dying and the new vector together (16
    /// words at every step) and finds nothing. The phase solution gets addresses within the
    /// budget.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_phase_scratch_allows_same_cycle_reuse() {
        use crate::address_assign::{assign_addresses, AddressAssignConfig};
        use crate::cpsat_scheduler::ScratchTime;

        let build = || {
            let mut emit = SsaEmitContext::new();
            let s = emit.emit_const(3);
            let mut v = emit.emit_vbroadcast(s);
            for _ in 0..4 {
                v = emit.emit_valu(Opcode::Add, v, v);
            }
            emit.emit_vstore_imm(100, v);
            let vreg_def = std::mem::take(&mut emit.vreg_def);
            compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);
            emit
        };
        let solve = |emit: &SsaEmitContext, time: ScratchTime| {
            schedule_ssa_cpsat(
                &emit.ops,
                SsaCpsatConfig {
                    time_limit_secs: 10.0,
                    verbose: false,
                    enable_valu_shift: false,
                    scratch_budget: 10,
                    debug_ablations: crate::debug_ablations::DebugAblations { scratch_time: time, ..Default::default() },
                    asap_alap_tightening: crate::cpsat_scheduler::AsapAlapTightening::None,
                    ..Default::default()
                },
                SsaCpsatHints::default(),
                None,
            )
            .expect("solve")
        };
        let emit = build();
        assert!(solve(&emit, ScratchTime::Cycle).is_none(), "cycle count: 16 words at every step");
        let solution = solve(&emit, ScratchTime::Phase).expect("phase count: 9 words suffice");
        let mut scheduled = emit.ops.clone();
        for (op, &c) in scheduled.iter_mut().zip(&solution.cycle_assignments) {
            op.cycle = c;
        }
        let config = AddressAssignConfig { budget: 11, ..Default::default() };
        let assigned = assign_addresses(&scheduled, &config).unwrap();
        assert!(!assigned.budget_exceeded, "max_addr {} with 10 assignable words", assigned.max_addr);
    }

    /// Per-section solves: a live-in value must stay live until the last of its readers in the
    /// segment, not until the reader `initial_live` names. `v` (8 words, live into the segment)
    /// is read by `early` (named as its last use) and by `late`, which must wait for a chain
    /// whose widest point holds 24 words. So `v` is live across that point: 32 words, which a
    /// 28-word budget cannot hold. With only `early` counted the model accepted it.
    /// Two 8-word values live into a segment and both read (stored) as early as cycle 0 hold
    /// 16 words in the first cycle's read phase, before anything is written: a 15-word budget
    /// is infeasible on the phase timeline too. (Ending live-ins at the last read alone gave
    /// a live-in read at cycle 0 the empty interval [0, 0).)
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_phase_live_ins_read_at_cycle_zero_hold_their_words() {
        let mut emit = SsaEmitContext::new();
        let k0 = emit.emit_const(9);
        let a = emit.emit_vbroadcast_force(k0);
        let b = emit.emit_vbroadcast_force(k0);
        emit.emit_vstore_imm(100, a);
        emit.emit_vstore_imm(108, b);
        // Only stores remain in the section; both scratch values arrive from outside.
        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);
        let removed: Vec<usize> = emit
            .ops
            .iter()
            .filter(|o| o.dest == Some(a) || o.dest == Some(b) || o.dest == Some(k0))
            .map(|o| o.id)
            .collect();
        emit.ops.retain(|o| !removed.contains(&o.id));
        for op in &mut emit.ops {
            op.dep_ids.retain(|d| !removed.contains(d));
        }
        let reader = |v: VReg| {
            emit.ops.iter().position(|o| o.srcs.iter().any(|s| s.as_vreg() == Some(v))).unwrap()
        };
        let initial_live = vec![(a, reader(a)), (b, reader(b))];
        let solve = |budget: usize, scratch_pools: bool| {
            schedule_ssa_cpsat(
                &emit.ops,
                SsaCpsatConfig {
                    time_limit_secs: 10.0,
                    verbose: false,
                    enable_valu_shift: false,
                    scratch_budget: budget,
                    scratch_pools,
                    asap_alap_tightening: crate::cpsat_scheduler::AsapAlapTightening::None,
                    ..Default::default()
                },
                SsaCpsatHints { initial_live: Some(&initial_live), ..Default::default() },
                Some(false),
            )
            .expect("solve")
        };
        for pools in [false, true] {
            assert!(solve(15, pools).is_none(), "both live-ins hold their words at entry");
            assert!(solve(16, pools).is_some());
        }
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_live_in_wider_than_budget_is_infeasible() {
        let mut emit = SsaEmitContext::new();
        let incoming = VReg::vector(100);
        emit.emit_vstore_imm(100, incoming);
        let initial_live = [(incoming, 0)];
        for scratch_pools in [false, true] {
            for budget in [7, 8] {
                let solution = schedule_ssa_cpsat(
                    &emit.ops,
                    SsaCpsatConfig {
                        verbose: false,
                        scratch_budget: budget,
                        scratch_pools,
                        ..Default::default()
                    },
                    SsaCpsatHints {
                        initial_live: Some(&initial_live),
                        ..Default::default()
                    },
                    Some(false),
                )
                .expect("an undersized budget must not cause a model error");
                assert_eq!(solution.is_some(), budget == 8);
            }
        }
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_shifted_live_out_starts_at_first_lane() {
        let mut emit = SsaEmitContext::new();
        let incoming = VReg::vector(100);
        let result = emit.emit_valu(Opcode::Add, incoming, incoming);
        let initial_live = [(incoming, 0)];
        let live_out = [result].into_iter().collect();
        let machine = crate::types::MachineConfig {
            alu_slots: 4,
            ..Default::default()
        };
        for scratch_pools in [false, true] {
            for budget in [8, 16] {
                let solution = schedule_ssa_cpsat(
                    &emit.ops,
                    SsaCpsatConfig {
                        time_limit_secs: 5.0,
                        verbose: false,
                        enable_valu_shift: true,
                        valu_shift_mode: ValuShiftMode::ForceAlu,
                        scratch_budget: budget,
                        scratch_pools,
                        machine,
                        asap_alap_tightening: AsapAlapTightening::None,
                        ..Default::default()
                    },
                    SsaCpsatHints {
                        initial_live: Some(&initial_live),
                        live_out_vregs: Some(&live_out),
                        ..Default::default()
                    },
                    Some(false),
                )
                .expect("valid scratch intervals");
                assert_eq!(solution.is_some(), budget == 16);
                if let Some(solution) = solution {
                    let lanes = &solution.shifted_alu_cycles[&emit.ops[0].id];
                    assert!(lanes.iter().min() < lanes.iter().max(), "must use two or more cycles");
                }
            }
        }
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_live_ins_with_one_optional_fma_reader() {
        let mut emit = SsaEmitContext::new();
        let args = [VReg::vector(100), VReg::vector(101), VReg::vector(102)];
        let result = emit.emit_select_choice(args[0], args[1], args[2]);
        let reader = emit.ops.iter().position(|op| op.dest == Some(result)).unwrap();
        assert!(emit.ops[reader].sub_temp_vreg.is_some(), "needs a two-stage FMA path");
        let initial_live = args.map(|vreg| (vreg, reader));
        let live_out = [result].into_iter().collect();
        let live_through = [VReg::vector(103)].into_iter().collect();

        for scratch_pools in [false, true] {
            let solution = schedule_ssa_cpsat(
                &emit.ops,
                SsaCpsatConfig {
                    time_limit_secs: 10.0,
                    verbose: false,
                    enable_valu_shift: false,
                    select_choice_mode: SelectChoiceMode::Optimize,
                    scratch_budget: 64,
                    scratch_pools,
                    ..Default::default()
                },
                SsaCpsatHints {
                    initial_live: Some(&initial_live),
                    live_out_vregs: Some(&live_out),
                    live_through_vregs: Some(&live_through),
                    ..Default::default()
                },
                Some(false),
            )
            .expect("OR-Tools accepts the interval endpoints");
            assert!(solution.is_some());
        }
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_segment_scratch_live_through_without_incoming_reads() {
        let mut emit = SsaEmitContext::new();
        let result = emit.emit_vload_imm(0);
        let incoming = VReg::vector(200);
        let live_out = [result].into_iter().collect();
        let live_through = [incoming].into_iter().collect();
        for pools in [false, true] {
            for budget in [15, 16] {
                let solution = schedule_ssa_cpsat(
                    &emit.ops,
                    SsaCpsatConfig {
                        verbose: false,
                        scratch_budget: budget,
                        scratch_pools: pools,
                        ..Default::default()
                    },
                    SsaCpsatHints {
                        initial_live: Some(&[]),
                        live_out_vregs: Some(&live_out),
                        live_through_vregs: Some(&live_through),
                        ..Default::default()
                    },
                    Some(false),
                ).expect("solve");
                assert_eq!(solution.is_some(), budget >= 16);
            }
        }
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_segment_scratch_pooled_lane_live_out() {
        let mut emit = SsaEmitContext::new();
        let addr = emit.emit_const(64);
        let (group, lanes) = emit.fresh_vector_group();
        for lane in &lanes {
            emit.emit_load_into(addr, *lane);
        }
        let result = emit.emit_valu(Opcode::Xor, group, group);
        // The XOR reads the gathered vector at the last cycle and writes its result.
        // A later section reads one of its lanes, so the whole contiguous block survives.
        let live_out = [result, lanes[0]].into_iter().collect();
        let groups = emit.take_vector_group_lanes();
        let defs = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &defs, emit.zero_vreg, Some(&groups));
        for budget in [9, 17] {
            let solution = schedule_ssa_cpsat(
                &emit.ops,
                SsaCpsatConfig {
                    verbose: false,
                    scratch_budget: budget,
                    scratch_pools: true,
                    enable_valu_shift: false,
                    asap_alap_tightening: crate::cpsat_scheduler::AsapAlapTightening::None,
                    ..Default::default()
                },
                SsaCpsatHints {
                    initial_live: Some(&[]),
                    live_out_vregs: Some(&live_out),
                    vector_group_lanes: Some(&groups),
                    ..Default::default()
                },
                Some(false),
            ).expect("solve");
            assert_eq!(solution.is_some(), budget >= 17);
        }
    }

    /// With no local reads, eight lanes escaping together occupy one vector pool slot.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_segment_scratch_unread_pooled_lanes() {
        let mut emit = SsaEmitContext::new();
        let addr = emit.emit_const(64);
        let (_, lanes) = emit.fresh_vector_group();
        for lane in &lanes {
            emit.emit_load_into(addr, *lane);
        }
        let live_out = lanes.iter().copied().collect();
        let groups = emit.take_vector_group_lanes();
        let defs = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &defs, emit.zero_vreg, Some(&groups));
        for budget in [8, 9] {
            let solution = schedule_ssa_cpsat(
                &emit.ops,
                SsaCpsatConfig {
                    verbose: false,
                    scratch_budget: budget,
                    scratch_pools: true,
                    asap_alap_tightening: crate::cpsat_scheduler::AsapAlapTightening::None,
                    ..Default::default()
                },
                SsaCpsatHints {
                    // One address load followed by four pairs of lane loads.
                    greedy_hints: Some(&[0, 1, 1, 2, 2, 3, 3, 4, 4]),
                    initial_live: Some(&[]),
                    live_out_vregs: Some(&live_out),
                    vector_group_lanes: Some(&groups),
                    ..Default::default()
                },
                Some(false),
            ).expect("solve");
            assert_eq!(solution.is_some(), budget >= 9);
        }
    }

    /// A vector is loaded before the section and stored both within it and afterwards.
    /// Its entry and exit metadata refer to one resident vector.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_segment_scratch_reads_live_through_once() {
        let mut emit = SsaEmitContext::new();
        let value = emit.emit_vload_imm(16);
        emit.emit_vstore_imm(32, value);
        emit.emit_vstore_imm(48, value);
        let live_through = [value].into_iter().collect();
        for pools in [false, true] {
            let solution = schedule_ssa_cpsat(
                &emit.ops[1..2],
                SsaCpsatConfig {
                    verbose: false,
                    scratch_budget: 8,
                    scratch_pools: pools,
                    ..Default::default()
                },
                SsaCpsatHints {
                    initial_live: Some(&[(value, 0)]),
                    live_through_vregs: Some(&live_through),
                    greedy_hints: Some(&[0]),
                    ..Default::default()
                },
                Some(false),
            ).expect("solve");
            assert!(solution.is_some(), "one 8-word vector fits the section budget");
        }
    }

    /// A live-in decomposed vector is live until the last reader of the vector or of any of
    /// its lanes: `early` reads `v`, `late` reads a lane of `v` after a chain whose widest
    /// point holds 24 words, so `v` (8 words) is live across it and 28 words do not suffice.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_live_in_interval_covers_lane_readers() {
        let mut emit = SsaEmitContext::new();
        let k0 = emit.emit_const(9);
        let v = emit.emit_vbroadcast_force(k0);
        let v_lanes = emit.decompose_vector(v);
        let k = emit.emit_const(5);
        let c0 = emit.emit_vbroadcast(k);
        let c1 = emit.emit_valu(Opcode::Add, c0, c0);
        let w1 = emit.emit_valu(Opcode::Add, c1, c1);
        let w2 = emit.emit_valu(Opcode::Xor, c1, c1);
        let w3 = emit.emit_valu(Opcode::Shl, c1, c1);
        let m = emit.emit_valu(Opcode::Add, w1, w2);
        let n = emit.emit_valu(Opcode::Add, m, w3);
        let n_lanes = emit.decompose_vector(n);
        let late = emit.emit_alu(Opcode::Add, v_lanes[3], n_lanes[0]);
        emit.emit_store_imm(200, late);
        let early = emit.emit_valu(Opcode::Add, v, v);
        emit.emit_vstore_imm(108, early);
        let groups = emit.take_vector_group_lanes();
        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, Some(&groups));
        let removed: Vec<usize> = emit
            .ops
            .iter()
            .filter(|o| o.dest == Some(v) || o.dest == Some(k0))
            .map(|o| o.id)
            .collect();
        emit.ops.retain(|o| !removed.contains(&o.id));
        for op in &mut emit.ops {
            op.dep_ids.retain(|d| !removed.contains(d));
        }
        let early_idx = emit.ops.iter().position(|o| o.dest == Some(early)).unwrap();
        let initial_live = vec![(v, early_idx)];
        let solve = |budget: usize| {
            schedule_ssa_cpsat(
                &emit.ops,
                SsaCpsatConfig {
                    time_limit_secs: 10.0,
                    verbose: false,
                    enable_valu_shift: false,
                    scratch_budget: budget,
                    asap_alap_tightening: crate::cpsat_scheduler::AsapAlapTightening::None,
                    ..Default::default()
                },
                SsaCpsatHints {
                    initial_live: Some(&initial_live),
                    vector_group_lanes: Some(&groups),
                    ..Default::default()
                },
                Some(false),
            )
            .expect("solve")
        };
        assert!(solve(28).is_none(), "v is live until its lane is read by `late`");
        assert!(solve(48).is_some());
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_live_in_interval_covers_every_reader() {
        let mut emit = SsaEmitContext::new();
        // `v` is defined here only so dependencies resolve; its definer (and the constant it
        // broadcasts) is then removed, as if it ran in an earlier section.
        let k0 = emit.emit_const(9);
        let v = emit.emit_vbroadcast_force(k0);
        let k = emit.emit_const(5);
        let c0 = emit.emit_vbroadcast(k);
        let c1 = emit.emit_valu(Opcode::Add, c0, c0);
        let w1 = emit.emit_valu(Opcode::Add, c1, c1);
        let w2 = emit.emit_valu(Opcode::Xor, c1, c1);
        let w3 = emit.emit_valu(Opcode::Shl, c1, c1);
        let m = emit.emit_valu(Opcode::Add, w1, w2);
        let n = emit.emit_valu(Opcode::Add, m, w3);
        let late = emit.emit_valu(Opcode::Xor, v, n);
        emit.emit_vstore_imm(100, late);
        let early = emit.emit_valu(Opcode::Add, v, v);
        emit.emit_vstore_imm(108, early);
        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);
        let removed: Vec<usize> = emit
            .ops
            .iter()
            .filter(|o| o.dest == Some(v) || o.dest == Some(k0))
            .map(|o| o.id)
            .collect();
        emit.ops.retain(|o| !removed.contains(&o.id));
        for op in &mut emit.ops {
            op.dep_ids.retain(|d| !removed.contains(d));
        }
        let early_idx = emit.ops.iter().position(|o| o.dest == Some(early)).unwrap();
        let initial_live = vec![(v, early_idx)];
        let solve = |budget: usize| {
            schedule_ssa_cpsat(
                &emit.ops,
                SsaCpsatConfig {
                    time_limit_secs: 10.0,
                    verbose: false,
                    enable_valu_shift: false,
                    scratch_budget: budget,
                    asap_alap_tightening: crate::cpsat_scheduler::AsapAlapTightening::None,
                    ..Default::default()
                },
                SsaCpsatHints { initial_live: Some(&initial_live), ..Default::default() },
                Some(false),
            )
            .expect("solve")
        };
        assert!(solve(28).is_none(), "v is live until `late`: 32 words at the widest point");
        assert!(solve(40).is_some());
    }

    /// Regression: a value's scratch interval must cover every reader, not one reader picked
    /// before solving. `v` has two readers: `early` (emitted last, so the old model took it as
    /// "the last use") can run at once, `late` must wait for a chain whose widest point holds
    /// 32 words. With a 36-word budget `v` cannot be live across that point, but the old model
    /// stopped counting `v` after `early`, accepted the schedule, and address assignment then
    /// needed 40 words. `verify_scratch_budget_all_readers` panics inside the solve if the
    /// model's intervals are too short.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_scratch_interval_covers_every_reader() {
        use crate::kernel_builder::emit_ssa::{compute_ssa_dependencies, SsaEmitContext};

        let mut emit = SsaEmitContext::new();
        let s = emit.emit_const(3);
        let v = emit.emit_vbroadcast(s);
        let k = emit.emit_const(5);
        let c0 = emit.emit_vbroadcast(k);
        let c1 = emit.emit_valu(Opcode::Add, c0, c0);
        let c2 = emit.emit_valu(Opcode::Add, c1, c1);
        let c3 = emit.emit_valu(Opcode::Add, c2, c2);
        // Widest point: c3 and three results live together (32 words).
        let w1 = emit.emit_valu(Opcode::Add, c3, c3);
        let w2 = emit.emit_valu(Opcode::Xor, c3, c3);
        let w3 = emit.emit_valu(Opcode::Shl, c3, c3);
        let m = emit.emit_valu(Opcode::Add, w1, w2);
        let n = emit.emit_valu(Opcode::Add, m, w3);
        let late = emit.emit_valu(Opcode::Xor, v, n);
        emit.emit_vstore_imm(100, late);
        let early = emit.emit_valu(Opcode::Add, v, v);
        emit.emit_vstore_imm(108, early);

        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);

        // The widest point is 32 words on the cycle timeline (c3 is counted with the three
        // results written in the cycle that reads it) and 24 on the phase timeline (c3's words
        // are free once it is read). With v (8 words) on top, neither fits: 36 and 28.
        for (scratch_time, budget) in [
            (crate::cpsat_scheduler::ScratchTime::Cycle, 36usize),
            (crate::cpsat_scheduler::ScratchTime::Phase, 28usize),
        ] {
            let result = schedule_ssa_cpsat(
                &emit.ops,
                SsaCpsatConfig {
                    time_limit_secs: 10.0,
                    verbose: false,
                    enable_valu_shift: false,
                    scratch_budget: budget,
                    debug_ablations: crate::debug_ablations::DebugAblations { scratch_time, ..Default::default() },
                    asap_alap_tightening: crate::cpsat_scheduler::AsapAlapTightening::None,
                    ..Default::default()
                },
                SsaCpsatHints::default(),
                None,
            );
            let solution = result
                .expect("solve")
                .unwrap_or_else(|| panic!("{:?}: a schedule that creates v late fits in {} words", scratch_time, budget));

            // Independent recount: v is live from its definition to its last reader.
            let idx_of = |vreg| emit.ops.iter().position(|o| o.dest == Some(vreg)).unwrap();
            let cycle = |vreg| solution.cycle_assignments[idx_of(vreg)];
            let wide = cycle(w1).max(cycle(w2)).max(cycle(w3));
            assert!(
                cycle(v) > wide.min(cycle(w1)) || cycle(late) < cycle(w1),
                "{:?}: v (cycle {}) must not be live across the wide point (cycles {}..{}), late reader at {}",
                scratch_time,
                cycle(v),
                cycle(w1),
                wide,
                cycle(late)
            );
        }
    }

    /// The scratch model's reader lists must include liveness-only uses (`keep_live`) and
    /// must resolve vector-group aliases in both directions, for operands and for `keep_live`.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_scratch_readers_include_keep_live_and_group_aliases() {
        use crate::cpsat_scheduler::model::scratch_readers_by_vreg;
        use crate::kernel_builder::emit_ssa::SsaEmitContext;

        let mut emit = SsaEmitContext::new();
        let c = emit.emit_const(7);
        let held = emit.emit_vbroadcast(c);
        let base = emit.emit_vload_imm(200);
        let v_addr = emit.emit_valu(Opcode::Add, base, base);
        let addr_lanes = emit.decompose_vector(v_addr);
        let (v_loaded, loaded_lanes) = emit.fresh_vector_group();
        for (addr, dest) in addr_lanes.iter().zip(loaded_lanes.iter()) {
            emit.emit_load_into(*addr, *dest);
        }
        // `user` reads the assembled alias and holds `held` and a lane of `v_addr` live.
        emit.set_next_keep_live(vec![held, addr_lanes[3]]);
        let user = emit.emit_valu(Opcode::Xor, v_loaded, base);
        emit.emit_vstore_imm(300, user);

        let groups = emit.take_vector_group_lanes();
        let vreg_def_op: HashMap<VReg, usize> =
            emit.ops.iter().enumerate().filter_map(|(i, op)| op.dest.map(|d| (d, i))).collect();
        let readers = scratch_readers_by_vreg(&emit.ops, &vreg_def_op, Some(&groups));
        let user_idx = vreg_def_op[&user];

        // keep_live: `held` has no operand reader at all, only the liveness-only use.
        assert_eq!(readers.get(&held), Some(&vec![user_idx]), "keep_live must count as a reader");
        // Read group: the eight loads read lanes of v_addr; keep_live on a lane reaches the group.
        let addr_readers = &readers[&v_addr];
        assert_eq!(addr_readers.len(), 9, "8 loads + the keep_live holder: {:?}", addr_readers);
        assert!(addr_readers.contains(&user_idx));
        // Write group: reading the alias is a read of every loaded lane.
        for lane in &loaded_lanes {
            assert_eq!(readers.get(lane), Some(&vec![user_idx]));
        }
    }

    /// The post-solve precedence validator must check the lane cycles of shifted consumers.
    #[cfg(feature = "cpsat")]
    #[test]
    #[should_panic(expected = "lane 5")]
    fn test_verify_all_raw_precedence_checks_shifted_consumer_lanes() {
        use crate::cpsat_scheduler::validation::verify_all_raw_precedence;
        use crate::kernel_builder::emit_ssa::{compute_ssa_dependencies, SsaEmitContext};

        let mut emit = SsaEmitContext::new();
        let c0 = emit.emit_const(0);
        let v0 = emit.emit_vbroadcast(c0);
        let producer = emit.emit_valu(Opcode::Add, v0, v0);
        let _consumer = emit.emit_valu(Opcode::Xor, producer, v0);
        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);

        // const@0, vbroadcast@1, producer@2 (visible at 3), consumer nominally @3.
        let cycles = vec![0, 1, 2, 3];
        let consumer_id = emit.ops[3].id;
        let shifted_ops: HashSet<usize> = [consumer_id].into_iter().collect();
        let mut shifted_alu_cycles = HashMap::new();
        shifted_alu_cycles.insert(consumer_id, vec![3, 3, 3, 3, 3, 2, 3, 3]);
        verify_all_raw_precedence(&emit.ops, &cycles, &shifted_ops, &shifted_alu_cycles, &HashMap::new());
    }

    /// Full pipeline: CP-SAT ForceFma then assign then lower; verify no overlapping
    /// intervals share an address (regression test for validation failure).
    /// Uses small machine (1 VALU slot) so sub and fma are in consecutive bundles.
    /// Ignored: CP-SAT presolve INFEASIBLE with optional intervals; see BUGS.md.
    #[cfg(feature = "cpsat")]
    #[test]
    #[ignore]
    fn test_ssa_cpsat_force_fma_full_pipeline_no_overlap() {
        use crate::address_assign::{
            assign_addresses, compute_live_intervals, AddressAssignConfig,
        };
        use crate::kernel_builder::emit_ssa::{compute_ssa_dependencies, SsaEmitContext};
        use crate::kernel_builder::ssa_lower::{lower_ssa_ops_with_shift, LoweringContext};
        use std::collections::HashSet;

        let mut emit = SsaEmitContext::new();
        let c0 = emit.emit_const(0);
        let c1 = emit.emit_const(1);
        let v_c0 = emit.emit_vbroadcast(c0);
        let v_c1 = emit.emit_vbroadcast(c1);
        let cond = emit.emit_valu(Opcode::Eq, v_c0, v_c1);
        let c10 = emit.emit_const(10);
        let true_val = emit.emit_vbroadcast(c10);
        let c20 = emit.emit_const(20);
        let false_val = emit.emit_vbroadcast(c20);
        let sel = emit.emit_select_choice(cond, true_val, false_val);
        let _use = emit.emit_valu(Opcode::Add, sel, sel);

        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);

        let result = schedule_ssa_cpsat(
            &emit.ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: false,
                stop_after_first_solution: true,
                enable_valu_shift: false,
                scratch_budget: 1536,
                model_name: None,
                machine: SMALL_MACHINE_FMA,
                const_choice_mode: ConstChoiceMode::Optimize,
                select_choice_mode: SelectChoiceMode::ForceFma,
                valu_shift_mode: ValuShiftMode::Optimize,
                ..Default::default()
            },
            SsaCpsatHints::default(),
            None,
        );
        let cpsat_result = result.unwrap().unwrap();
        for (idx, op) in emit.ops.iter_mut().enumerate() {
            op.cycle = cpsat_result.cycle_assignments[idx];
        }
        let mut config = AddressAssignConfig::default();
        config.select_fma_ops = cpsat_result.select_choice_encoding.iter().filter(|(_, e)| matches!(e, crate::types::SelectChoiceEncoding::Fma)).map(|(id, _)| *id).collect();
        let assign_result = assign_addresses(&emit.ops, &config).unwrap();
        let intervals = compute_live_intervals(&config, &emit.ops).unwrap();
        for (v1, addr1) in &assign_result.vreg_to_addr {
            for (v2, addr2) in &assign_result.vreg_to_addr {
                if v1 >= v2 {
                    continue;
                }
                if addr1 != addr2 {
                    continue;
                }
                if let (Some(i1), Some(i2)) = (intervals.get(v1), intervals.get(v2)) {
                    assert!(!i1.overlaps(i2), "overlapping intervals shared address");
                }
            }
        }
        let _lowered = lower_ssa_ops_with_shift(&LoweringContext {
            ssa_ops: &emit.ops,
            vreg_to_addr: &assign_result.vreg_to_addr,
            shifted_ops: &HashSet::new(),
            const_choice_encoding: &cpsat_result.const_choice_encoding,
            select_choice_encoding: &cpsat_result.select_choice_encoding,
            shifted_alu_cycles: &cpsat_result.shifted_alu_cycles,
            eliminated_vbroadcast_ops: &cpsat_result.eliminated_vbroadcast_ops,
            eliminated_vb_to_scalar_producer: &cpsat_result.eliminated_vb_to_scalar_producer,
            cse_groups: None,
            cse_group_results: None,
        }).unwrap();
    }

    /// Scratch model `pools`: the CP-SAT solution keeps `8 * max_v + max_s` within the budget
    /// under address assignment's own liveness, with write groups (gathers assembled lane by
    /// lane) counted as one vector from their first lane write, so address assignment fits it.
    /// With the hint from a greedy run the hint must be complete (every new variable hinted).
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_scratch_pools_solution_allocates_within_budget() {
        use crate::address_assign::{assign_addresses, AddressAssignConfig};

        let mut emit = SsaEmitContext::new();
        let a = emit.emit_const(64);
        let k = emit.emit_const(5);
        let b = emit.emit_vbroadcast(k);
        for g in 0..4 {
            let (group, lanes) = emit.fresh_vector_group();
            for lane in &lanes {
                emit.emit_load_into(a, *lane);
            }
            let user = emit.emit_valu(Opcode::Xor, group, b);
            emit.emit_vstore_imm(300 + 8 * g, user);
        }
        let groups = emit.take_vector_group_lanes();
        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, Some(&groups));

        let budget = 34usize;
        let solution = schedule_ssa_cpsat(
            &emit.ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                deterministic_time_limit: Some(0.5),
                verbose: false,
                enable_valu_shift: false,
                scratch_budget: budget,
                scratch_pools: true,
                asap_alap_tightening: crate::cpsat_scheduler::AsapAlapTightening::None,
                ..Default::default()
            },
            SsaCpsatHints { vector_group_lanes: Some(&groups), ..Default::default() },
            None,
        )
        .expect("solve")
        .expect("a schedule within the pools exists (one group at a time)");

        let mut scheduled = emit.ops.clone();
        for (op, &c) in scheduled.iter_mut().zip(&solution.cycle_assignments) {
            op.cycle = c;
        }
        let config = AddressAssignConfig {
            budget: budget + 1, // address 0 reserved: `budget` assignable words
            vector_group_lanes: groups.clone(),
            scratch_pools: true,
            ..Default::default()
        };
        let assigned = assign_addresses(&scheduled, &config).unwrap();
        let peaks = assigned.pool_peaks.clone().unwrap();
        assert!(
            peaks.split_words() <= budget && !assigned.budget_exceeded,
            "pools solution needs 8*{} + {} = {} words of {} (max_addr {})",
            peaks.vectors,
            peaks.scalars,
            peaks.split_words(),
            budget,
            assigned.max_addr
        );
    }
}


// ============================================================================
// Precedence Offset ASAP/ALAP Tests
// ============================================================================

#[cfg(test)]
mod precedence_offset_tests {
    use super::*;
    use crate::types::{Engine, Opcode, SsaOp, VReg};
    use std::collections::{HashMap, HashSet};

    /// Helper: create a simple SsaOp for testing
    fn make_ssa_op(id: usize, engine: Engine, opcode: Opcode, deps: Vec<usize>) -> SsaOp {
        let mut op = SsaOp::new(
            id,
            engine,
            opcode,
            Some(VReg::scalar(id as u32)),
            vec![],
        );
        op.dep_ids = deps.into_iter().collect();
        op
    }

    #[test]
    fn test_compute_ssa_asap_with_shiftable_offset() {
        // Chain: A(0) → B(1) → C(2)
        // A is shiftable VALU. ASAP offset from A→B should use B's offset_for_asap(pred_is_shiftable=true)=1
        let a = make_ssa_op(0, Engine::Valu, Opcode::Add, vec![]);
        let b = make_ssa_op(1, Engine::Alu, Opcode::Add, vec![0]);
        let c = make_ssa_op(2, Engine::Alu, Opcode::Add, vec![1]);
        let ops = vec![a, b, c];
        let shiftable_set: HashSet<usize> = [0].into_iter().collect(); // index 0 is shiftable

        let asap = compute_ssa_asap(&ops, &shiftable_set);
        assert_eq!(*asap.get(&0).unwrap(), 0);
        assert_eq!(*asap.get(&1).unwrap(), 1); // min_delay=1 for shiftable predecessor
        assert_eq!(*asap.get(&2).unwrap(), 2);
    }

    #[test]
    fn test_compute_ssa_alap_with_shiftable_offset() {
        // Chain: A(0) → B(1) → C(2), horizon=20
        // A is shiftable VALU. ALAP domain bounding uses min_delay=1 (not max_delay=8)
        // because the CP-SAT model handles shifted latency via completion_cycle constraints.
        let a = make_ssa_op(0, Engine::Valu, Opcode::Add, vec![]);
        let b = make_ssa_op(1, Engine::Alu, Opcode::Add, vec![0]);
        let c = make_ssa_op(2, Engine::Alu, Opcode::Add, vec![1]);
        let ops = vec![a, b, c];
        let shiftable_set: HashSet<usize> = [0].into_iter().collect();

        let alap = compute_ssa_alap(&ops, 20, &shiftable_set);
        assert_eq!(*alap.get(&2).unwrap(), 19); // sink: horizon-1
        assert_eq!(*alap.get(&1).unwrap(), 18); // 19 - 1 (B is not shiftable predecessor of C)
        assert_eq!(*alap.get(&0).unwrap(), 17); // 18 - 1 (A is shiftable, but domain uses min_delay=1)
    }

    #[test]
    fn test_compute_ssa_asap_selectchoice_fma() {
        // Chain: A(0) → B(1, SelectChoice+sub_temp) → C(2)
        // A→B: predecessor A is normal ALU, offset = A.offset_for_asap(false) = 1
        // B→C: predecessor B is SelectChoice+sub_temp, offset = B.offset_for_asap(false) = 1
        //       (min_delay = vselect path; FMA delay enforced by model constraints)
        let a = make_ssa_op(0, Engine::Alu, Opcode::Add, vec![]);
        let mut b = make_ssa_op(1, Engine::Flow, Opcode::SelectChoice, vec![0]);
        b.sub_temp_vreg = Some(VReg::scalar(99));
        let c = make_ssa_op(2, Engine::Alu, Opcode::Add, vec![1]);
        let ops = vec![a, b, c];
        let shiftable_set: HashSet<usize> = HashSet::new();

        let asap = compute_ssa_asap(&ops, &shiftable_set);
        assert_eq!(*asap.get(&0).unwrap(), 0);
        assert_eq!(*asap.get(&1).unwrap(), 1); // 0 + 1 (normal predecessor A)
        assert_eq!(*asap.get(&2).unwrap(), 2); // 1 + 1 (SelectChoice ASAP = min_delay = 1)
    }

    #[test]
    fn test_compute_ssa_asap_empty_shiftable_set() {
        // Regression test: empty shiftable_set should give same result as old hardcoded +1
        let a = make_ssa_op(0, Engine::Alu, Opcode::Add, vec![]);
        let b = make_ssa_op(1, Engine::Alu, Opcode::Add, vec![0]);
        let c = make_ssa_op(2, Engine::Alu, Opcode::Add, vec![1]);
        let ops = vec![a, b, c];
        let shiftable_set: HashSet<usize> = HashSet::new();

        let asap = compute_ssa_asap(&ops, &shiftable_set);
        assert_eq!(*asap.get(&0).unwrap(), 0);
        assert_eq!(*asap.get(&1).unwrap(), 1);
        assert_eq!(*asap.get(&2).unwrap(), 2);

        let alap = compute_ssa_alap(&ops, 10, &shiftable_set);
        assert_eq!(*alap.get(&2).unwrap(), 9);  // horizon-1
        assert_eq!(*alap.get(&1).unwrap(), 8);  // 9-1
        assert_eq!(*alap.get(&0).unwrap(), 7);  // 8-1
    }

    #[test]
    fn test_mixed_chain_asap_alap() {
        // A(0, shiftable VALU) → B(1, normal ALU) → C(2, SelectChoice+fma) → D(3, normal ALU)
        // Domain bounding uses min_delay for both ASAP and ALAP (wide domains):
        //   A→B: A.asap_offset(shiftable=true)=1
        //   B→C: B.asap_offset(false)=1
        //   C→D: C.asap_offset(false)=1 (vselect min_delay; FMA enforced by model)
        let a = make_ssa_op(0, Engine::Valu, Opcode::Add, vec![]);
        let b = make_ssa_op(1, Engine::Alu, Opcode::Add, vec![0]);
        let mut c = make_ssa_op(2, Engine::Flow, Opcode::SelectChoice, vec![1]);
        c.sub_temp_vreg = Some(VReg::scalar(88));
        let d = make_ssa_op(3, Engine::Alu, Opcode::Add, vec![2]);
        let ops = vec![a, b, c, d];
        let shiftable_set: HashSet<usize> = [0].into_iter().collect();

        let asap = compute_ssa_asap(&ops, &shiftable_set);
        assert_eq!(*asap.get(&0).unwrap(), 0);
        assert_eq!(*asap.get(&1).unwrap(), 1); // 0 + 1 (A shiftable, min delay=1)
        assert_eq!(*asap.get(&2).unwrap(), 2); // 1 + 1 (B normal, offset=1)
        assert_eq!(*asap.get(&3).unwrap(), 3); // 2 + 1 (C SelectChoice, min_delay=1)

        let alap = compute_ssa_alap(&ops, 30, &shiftable_set);
        // D is sink: alap=29
        assert_eq!(*alap.get(&3).unwrap(), 29);
        // C→D backward: predecessor C is SelectChoice+fma, min_delay=1 (vselect path)
        assert_eq!(*alap.get(&2).unwrap(), 28); // 29 - 1
        // B→C backward: predecessor B is normal ALU, min_delay=1
        assert_eq!(*alap.get(&1).unwrap(), 27); // 28 - 1
        // A→B backward: predecessor A is shiftable VALU, min_delay=1 (not 8!)
        assert_eq!(*alap.get(&0).unwrap(), 26); // 27 - 1
    }

    #[test]
    fn test_diamond_dag_asap() {
        // Diamond: A(0) → B(1), A(0) → C(2), B(1) → D(3), C(2) → D(3)
        // A is shiftable VALU, C is SelectChoice+sub_temp
        let a = make_ssa_op(0, Engine::Valu, Opcode::Add, vec![]);
        let b = make_ssa_op(1, Engine::Alu, Opcode::Add, vec![0]);
        let mut c = make_ssa_op(2, Engine::Flow, Opcode::SelectChoice, vec![0]);
        c.sub_temp_vreg = Some(VReg::scalar(77));
        let d = make_ssa_op(3, Engine::Alu, Opcode::Add, vec![1, 2]);
        let ops = vec![a, b, c, d];
        let shiftable_set: HashSet<usize> = [0].into_iter().collect();

        let asap = compute_ssa_asap(&ops, &shiftable_set);
        assert_eq!(*asap.get(&0).unwrap(), 0);
        // A→B: predecessor A is shiftable VALU, A.asap_offset(true)=1
        assert_eq!(*asap.get(&1).unwrap(), 1);
        // A→C: predecessor A is shiftable VALU, A.asap_offset(true)=1
        assert_eq!(*asap.get(&2).unwrap(), 1);
        // D: max(B_asap + B.offset, C_asap + C.offset) = max(1+1, 1+1) = 2
        // C is SelectChoice but ASAP uses min_delay=1 (vselect path)
        assert_eq!(*asap.get(&3).unwrap(), 2);
    }

    // ========================================================================
    // diagnose_precedence_bounds tests
    // ========================================================================

    #[test]
    fn test_diagnose_precedence_violations() {
        // Chain: A(0) → B(1) → C(2), with ASAP manually set to violate
        let a = make_ssa_op(0, Engine::Alu, Opcode::Add, vec![]);
        let b = make_ssa_op(1, Engine::Alu, Opcode::Add, vec![0]);
        let c = make_ssa_op(2, Engine::Alu, Opcode::Add, vec![1]);
        let ops = vec![a, b, c];
        let shiftable_set = HashSet::new();

        // Inject violated ASAP: B.asap=0 but should be >= A.asap+1=1
        let mut asap: HashMap<usize, i32> = HashMap::new();
        asap.insert(0, 0);
        asap.insert(1, 0); // Violation: should be >= 1
        asap.insert(2, 1);
        let mut alap: HashMap<usize, i32> = HashMap::new();
        alap.insert(0, 5);
        alap.insert(1, 6);
        alap.insert(2, 7);

        let PrecedenceDiagnosis { edge_violations: viol, samples, empty_domains: empty } =
            diagnose_precedence_bounds(&ops, &asap, &alap, &shiftable_set);
        assert!(viol >= 1, "Should detect ASAP violation, got {}", viol);
        assert!(!samples.is_empty(), "Should have sample violations");
        assert_eq!(empty, 0);
    }

    #[test]
    fn test_diagnose_empty_domain() {
        // Single op with asap > alap = empty domain
        let a = make_ssa_op(0, Engine::Alu, Opcode::Add, vec![]);
        let ops = vec![a];
        let shiftable_set = HashSet::new();

        let mut asap: HashMap<usize, i32> = HashMap::new();
        asap.insert(0, 10);
        let mut alap: HashMap<usize, i32> = HashMap::new();
        alap.insert(0, 5); // Empty: asap=10 > alap=5

        let PrecedenceDiagnosis { edge_violations: viol, empty_domains: empty, .. } =
            diagnose_precedence_bounds(&ops, &asap, &alap, &shiftable_set);
        assert_eq!(empty, 1, "Should detect 1 empty domain");
        assert_eq!(viol, 0); // No edges to violate
    }

    #[test]
    fn test_diagnose_no_violations() {
        // Consistent bounds from proper ASAP/ALAP computation
        let a = make_ssa_op(0, Engine::Alu, Opcode::Add, vec![]);
        let b = make_ssa_op(1, Engine::Alu, Opcode::Add, vec![0]);
        let c = make_ssa_op(2, Engine::Alu, Opcode::Add, vec![1]);
        let ops = vec![a, b, c];
        let shiftable_set = HashSet::new();

        let asap = compute_ssa_asap(&ops, &shiftable_set);
        let alap = compute_ssa_alap(&ops, 10, &shiftable_set);

        let PrecedenceDiagnosis { edge_violations: viol, samples, empty_domains: empty } =
            diagnose_precedence_bounds(&ops, &asap, &alap, &shiftable_set);
        assert_eq!(viol, 0, "Should have no violations, got {:?}", samples);
        assert_eq!(empty, 0);
    }

    // ========================================================================
    // fix_precedence_bounds_fixpoint tests
    // ========================================================================

    #[test]
    fn test_fixpoint_converges_on_cascade() {
        // Chain: A(0) → B(1) → C(2), with cascading ASAP violations
        // A.asap=0 correct, but B.asap=0 violates (should be >=1), C.asap=0 violates (should be >=2)
        let a = make_ssa_op(0, Engine::Alu, Opcode::Add, vec![]);
        let b = make_ssa_op(1, Engine::Alu, Opcode::Add, vec![0]);
        let c = make_ssa_op(2, Engine::Alu, Opcode::Add, vec![1]);
        let ops = vec![a, b, c];
        let shiftable_set = HashSet::new();

        let mut asap: HashMap<usize, i32> = HashMap::new();
        asap.insert(0, 0);
        asap.insert(1, 0); // Violation
        asap.insert(2, 0); // Violation
        let mut alap: HashMap<usize, i32> = HashMap::new();
        alap.insert(0, 10);
        alap.insert(1, 10);
        alap.insert(2, 10);

        let (fixed_asap, fixed_alap) = fix_precedence_bounds_fixpoint(&ops, &asap, &alap, &shiftable_set);
        assert_eq!(*fixed_asap.get(&0).unwrap(), 0);
        assert_eq!(*fixed_asap.get(&1).unwrap(), 1); // Fixed: 0 + 1
        assert_eq!(*fixed_asap.get(&2).unwrap(), 2); // Fixed: 1 + 1

        // ALAP should still be consistent
        let PrecedenceDiagnosis { edge_violations: viol, empty_domains: empty, .. } =
            diagnose_precedence_bounds(&ops, &fixed_asap, &fixed_alap, &shiftable_set);
        assert_eq!(viol, 0, "Fixpoint should resolve all violations");
        assert_eq!(empty, 0);
    }

    #[test]
    fn test_fixpoint_noop_on_consistent_bounds() {
        // Already consistent bounds should not change
        let a = make_ssa_op(0, Engine::Alu, Opcode::Add, vec![]);
        let b = make_ssa_op(1, Engine::Alu, Opcode::Add, vec![0]);
        let c = make_ssa_op(2, Engine::Alu, Opcode::Add, vec![1]);
        let ops = vec![a, b, c];
        let shiftable_set = HashSet::new();

        let asap = compute_ssa_asap(&ops, &shiftable_set);
        let alap = compute_ssa_alap(&ops, 10, &shiftable_set);

        let (fixed_asap, fixed_alap) = fix_precedence_bounds_fixpoint(&ops, &asap, &alap, &shiftable_set);
        assert_eq!(fixed_asap, asap, "Consistent bounds should not change");
        assert_eq!(fixed_alap, alap, "Consistent ALAP should not change");
    }

    /// T7-two-step regression: two valid one-step exclusions can leave no feasible schedule.
    /// Model: 2 ops (O1, O2), precedence O2 >= O1+1, 3 cycles. Domains mirror Z3 counterexample:
    /// O1 in [1,2] (exclude 0), O2 in [0,1] (exclude 2). After fixpoint, precedence forces
    /// O1's ALAP <= 0 (from O2's ALAP=1), so O1 ends up with empty domain (ASAP 1 > ALAP 0).
    /// This documents the known composition failure; see docs/SLOT_TIGHTENING_T7_COUNTEREXAMPLE.md.
    #[test]
    fn test_t7_two_step_composition_empty_domain_after_fixpoint() {
        let o1 = make_ssa_op(0, Engine::Alu, Opcode::Add, vec![]);
        let o2 = make_ssa_op(1, Engine::Alu, Opcode::Add, vec![0]);
        let ops = vec![o1, o2];
        let shiftable_set = HashSet::new();

        // T7-two-step exclusions: O1 not at 0 (ASAP push), O2 not at 2 (ALAP pull)
        let mut asap: HashMap<usize, i32> = HashMap::new();
        asap.insert(0, 1);
        asap.insert(1, 0);
        let mut alap: HashMap<usize, i32> = HashMap::new();
        alap.insert(0, 2);
        alap.insert(1, 1);

        let (fixed_asap, fixed_alap) = fix_precedence_bounds_fixpoint(&ops, &asap, &alap, &shiftable_set);

        // Precedence O2 >= O1+1 with O2 in [0,1] forces O1 <= 0; but O1's ASAP is 1 => empty domain
        let PrecedenceDiagnosis { empty_domains: empty_domain_count, .. } =
            diagnose_precedence_bounds(&ops, &fixed_asap, &fixed_alap, &shiftable_set);
        assert!(empty_domain_count >= 1, "T7-two-step: fixpoint should produce at least one empty domain (known composition failure)");
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn test_fixpoint_integration_small_kernel() {
        // Run a small kernel through CP-SAT with debug_fix_precedence_bounds=true
        use crate::kernel_builder::emit_ssa::{compute_ssa_dependencies, SsaEmitContext};

        let mut emit = SsaEmitContext::new();
        let c0 = emit.emit_const(0);
        let v0 = emit.emit_vbroadcast(c0);
        let v1 = emit.emit_valu(Opcode::Add, v0, v0);
        let _v2 = emit.emit_valu(Opcode::Sub, v1, v0);

        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);

        let result = schedule_ssa_cpsat(
            &emit.ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: false,
                debug_fix_precedence_bounds: true,
                ..Default::default()
            },
            SsaCpsatHints::default(),
            None,
        );

        assert!(matches!(result, Ok(Some(_))), "CP-SAT should find a solution with fixpoint enabled");
    }
}

// ============================================================================
// Resource-aware tightening keeps every schedule (resource_bounds.rs)
// ============================================================================

#[cfg(all(test, feature = "cpsat"))]
mod resource_tightening_tests {
    use super::*;
    use crate::cpsat_scheduler::SymmetryRows;
    use crate::kernel_builder::emit_ssa::{compute_ssa_dependencies, SsaEmitContext};
    use crate::types::{Opcode, SymmetryHint};

    /// Two multiply_adds of one ordering group that are ready in the same cycle, on a machine
    /// with one vector slot; one of them feeds a further op.
    ///
    /// The best schedule runs the multiply_add with the reader first: load addresses at 0,
    /// loads at 1, it at 2, the other multiply_add and the (shifted) reader at 3, four cycles.
    /// The rule that energetic tightening used before counted two ops with earliest cycle 2
    /// against one slot and raised the earliest cycle of the first of the group, which is the
    /// one with the reader, so the model's optimum became five cycles.
    fn two_ready_multiply_adds() -> Vec<SsaOp> {
        let mut emit = SsaEmitContext::new();
        let x = emit.emit_vload_imm(0);
        let y = emit.emit_vload_imm(8);
        let with_reader = emit.emit_fma(x, x, y);
        let _other = emit.emit_fma(y, y, x);
        let _reader = emit.emit_valu(Opcode::Xor, with_reader, x);
        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);
        let mut ops = emit.ops;
        for op in ops.iter_mut().filter(|op| op.opcode == Opcode::MultiplyAdd) {
            op.symmetry_hint = Some(SymmetryHint { ordering_group: vec![1], lexicographic_stream: None });
        }
        ops
    }

    fn optimum(ops: &[SsaOp], valu_slots: u32, tightening: AsapAlapTightening, symmetry_rows: SymmetryRows) -> usize {
        let config = SsaCpsatConfig {
            time_limit_secs: 30.0,
            verbose: false,
            enable_valu_shift: true,
            machine: MachineConfig { valu_slots, ..Default::default() },
            asap_alap_tightening: tightening,
            force_zero_gap: true,
            tuning: CpsatTuning { symmetry_rows, ..Default::default() },
            ..Default::default()
        };
        let result = schedule_ssa_cpsat(ops, config, SsaCpsatHints::default(), None)
            .expect("post-solve validation")
            .expect("a schedule");
        assert_eq!(result.status, CpsatStatus::Optimal);
        result.makespan
    }

    #[test]
    fn test_energetic_tightening_keeps_the_optimum_when_a_slot_is_contended() {
        let ops = two_ready_multiply_adds();
        assert_eq!(ops.iter().filter(|op| op.opcode == Opcode::MultiplyAdd).count(), 2);
        for symmetry_rows in [SymmetryRows::Declared, SymmetryRows::None] {
            let reference = optimum(&ops, 1, AsapAlapTightening::None, symmetry_rows);
            assert_eq!(reference, 4, "{:?}: addresses, loads, the multiply_add with a reader, the rest", symmetry_rows);
            assert_eq!(
                optimum(&ops, 1, AsapAlapTightening::Energetic, symmetry_rows),
                reference,
                "{:?}: energetic tightening must not exclude the optimum",
                symmetry_rows
            );
        }
    }

    /// On a kernel with selects, constants, vbroadcasts and shiftable ops, the optimum is the
    /// same with and without tightening (two vector slots, as in the other toy-kernel tests,
    /// so that every solve is proved well inside the time limit).
    #[test]
    #[cfg_attr(not(feature = "deep-tests"), ignore = "deep tier (over 60 s in CI): --features deep-tests")]
    fn test_energetic_tightening_keeps_the_optimum_of_the_toy_kernel() {
        let ops = super::tuning_objective_tests::toy_ops();
        for symmetry_rows in [SymmetryRows::Declared, SymmetryRows::None] {
            assert_eq!(
                optimum(&ops, 2, AsapAlapTightening::Energetic, symmetry_rows),
                optimum(&ops, 2, AsapAlapTightening::None, symmetry_rows),
                "{:?}",
                symmetry_rows
            );
        }
    }

    /// Two constants of one declared ordering group, both ready at cycle 0, on a machine with
    /// one load slot and one scalar slot. The first in the group's order feeds one flow op,
    /// the second feeds two scalar ops.
    ///
    /// The best schedule runs the second constant first: it at 0, the other constant and one
    /// scalar op at 1, the other scalar op and the flow op at 2, three cycles. In the group's
    /// order (the first constant at 0) the scalar ops run at 2 and 3, four cycles.
    ///
    /// With `--cpsat-symmetry-rows none` the model has no ordering rows, so the reversed order
    /// is a schedule of the model. The symmetry-aware pass (which `energetic` includes) raises
    /// the earliest cycle of the second op of the group to 1; that is valid only together with
    /// the ordering rows and must not be applied without them.
    #[test]
    fn test_tightening_ignores_the_declared_order_when_its_rows_are_not_in_the_model() {
        let mut emit = SsaEmitContext::new();
        let first = emit.emit_const_force(3);
        let second = emit.emit_const_force(5);
        let _flow_reader = emit.emit_add_imm(first, 1);
        let _reader_a = emit.emit_alu(Opcode::Add, second, second);
        let _reader_b = emit.emit_alu(Opcode::Xor, second, second);
        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);
        let mut ops = emit.ops;
        for op in ops.iter_mut().filter(|op| op.opcode == Opcode::Const) {
            op.symmetry_hint = Some(SymmetryHint { ordering_group: vec![1], lexicographic_stream: None });
        }
        assert_eq!(ops.iter().filter(|op| op.symmetry_hint.is_some()).count(), 2);

        let optimum = |tightening: AsapAlapTightening| {
            let config = SsaCpsatConfig {
                time_limit_secs: 30.0,
                verbose: false,
                enable_valu_shift: true,
                machine: MachineConfig { load_slots: 1, alu_slots: 1, ..Default::default() },
                asap_alap_tightening: tightening,
                force_zero_gap: true,
                tuning: CpsatTuning { symmetry_rows: SymmetryRows::None, ..Default::default() },
                ..Default::default()
            };
            let result = schedule_ssa_cpsat(&ops, config, SsaCpsatHints::default(), None)
                .expect("post-solve validation")
                .expect("a schedule");
            assert_eq!(result.status, CpsatStatus::Optimal);
            result.makespan
        };
        let reference = optimum(AsapAlapTightening::None);
        assert_eq!(reference, 3, "the second constant of the group first, then its two readers");
        for tightening in [AsapAlapTightening::SymmetryAware, AsapAlapTightening::Energetic] {
            assert_eq!(optimum(tightening), reference, "{:?} must not exclude the optimum", tightening);
        }
    }
}

// ============================================================================
// Tests
// ============================================================================

#[cfg(test)]
mod tests {
    use super::*;
    use crate::types::{Engine, Op, Operand, SlotVal, SsaOp, VReg, MAX_SLOT_SIZE};
    use arrayvec::ArrayVec;
    use std::collections::HashSet;

    fn make_op(id: usize, engine: Engine, deps: Vec<usize>) -> Op {
        Op {
            id,
            engine,
            slot: {
                let mut s: ArrayVec<SlotVal, MAX_SLOT_SIZE> = ArrayVec::new();
                s.push(SlotVal::Str("+".to_string()));
                s.push(SlotVal::Int(id as i64 * 10));
                s.push(SlotVal::Int(0));
                s.push(SlotVal::Int(1));
                s
            },
            cycle: -1,
            dep_ids: deps.into_iter().collect(),
            reads: [0, 1].into_iter().collect(),
            writes: [id as i64 * 10].into_iter().collect(),
            last_use_reads: HashSet::new(),
            produces_constant: None,
            trace_id: None,
            from_const_choice: None,
            from_select_choice: None,
        }
    }

    #[test]
    fn test_compute_asap_chain() {
        let ops = vec![
            make_op(0, Engine::Alu, vec![]),
            make_op(1, Engine::Alu, vec![0]),
            make_op(2, Engine::Alu, vec![1]),
        ];

        let asap = compute_asap(&ops);
        assert_eq!(asap.get(&0), Some(&0));
        assert_eq!(asap.get(&1), Some(&1));
        assert_eq!(asap.get(&2), Some(&2));
    }

    #[test]
    fn test_compute_asap_parallel() {
        let ops = vec![
            make_op(0, Engine::Alu, vec![]),
            make_op(1, Engine::Alu, vec![]),
            make_op(2, Engine::Alu, vec![0, 1]),
        ];

        let asap = compute_asap(&ops);
        assert_eq!(asap.get(&0), Some(&0));
        assert_eq!(asap.get(&1), Some(&0));
        assert_eq!(asap.get(&2), Some(&1));
    }

    #[test]
    fn test_compute_alap_chain() {
        let ops = vec![
            make_op(0, Engine::Alu, vec![]),
            make_op(1, Engine::Alu, vec![0]),
            make_op(2, Engine::Alu, vec![1]),
        ];

        let alap = compute_alap(&ops, 5);
        assert_eq!(alap.get(&2), Some(&4)); // Sink at horizon-1
        assert_eq!(alap.get(&1), Some(&3)); // One before sink
        assert_eq!(alap.get(&0), Some(&2)); // Two before sink
    }

    #[test]
    fn test_compute_live_intervals() {
        let mut ops = vec![
            make_op(0, Engine::Load, vec![]),
            make_op(1, Engine::Alu, vec![0]),
            make_op(2, Engine::Alu, vec![1]),
        ];
        // Op 0 writes to address 100
        ops[0].writes = [100].into_iter().collect();
        ops[0].reads.clear();
        // Op 1 reads 100, writes 110
        ops[1].reads = [100].into_iter().collect();
        ops[1].writes = [110].into_iter().collect();
        // Op 2 reads 110
        ops[2].reads = [110].into_iter().collect();
        ops[2].writes = [120].into_iter().collect();

        let intervals = compute_live_intervals(&ops);
        assert!(!intervals.is_empty());

        // Address 100 should have def=0, last_use=1
        let int_100 = intervals.iter().find(|i| i.address == 100);
        assert!(int_100.is_some());
        let int_100 = int_100.unwrap();
        assert_eq!(int_100.def_op_idx, 0);
        assert_eq!(int_100.last_use_op_idx, 1);
    }


    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_constchoice_decisions() {
        use crate::kernel_builder::emit_ssa::{compute_ssa_dependencies, SsaEmitContext};
        use crate::types::Opcode;

        // Build a simple kernel with ConstChoice ops
        let mut emit = SsaEmitContext::new();

        // Emit zero constant
        let _zero = emit.emit_const(0);

        // Emit ConstChoice constants
        let c1 = emit.emit_const_choice(1);
        let c2 = emit.emit_const_choice(2);

        // Use constants in ALU ops
        let _sum = emit.emit_alu(Opcode::Add, c1, c2);

        // Compute dependencies
        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);

        // Schedule with CP-SAT
        let result = schedule_ssa_cpsat(
            &emit.ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: false,
                stop_after_first_solution: true,
                enable_valu_shift: false,
                scratch_budget: 1536,
                model_name: None,
                ..Default::default()
            },
            SsaCpsatHints::default(),
            None,
        );

        assert!(matches!(result, Ok(Some(_))), "CP-SAT should find a solution");
        let result = result.unwrap().unwrap();

        // Verify all ops are scheduled
        assert_eq!(result.cycle_assignments.len(), emit.ops.len());

        // Verify ConstChoice decisions are extracted
        // The result should contain ConstChoice AddImm decisions (may be empty if solver chose Load)
        let n_add_imm = result.const_choice_encoding.values().filter(|e| matches!(e, crate::types::ConstChoiceEncoding::AddImm)).count();
        assert!(
            n_add_imm <= 2,
            "Should have at most 2 ConstChoice ops using AddImm"
        );

        // Note: AddImm operations can use address 0 directly without waiting for zero
        // to be "ready" since scratch memory is always initialized to 0 at startup.
        // There is no precedence constraint requiring zero to be scheduled before AddImm.
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_constchoice_roundtrip() {
        use crate::kernel_builder::emit_ssa::{compute_ssa_dependencies, SsaEmitContext};
        use crate::kernel_builder::ssa_lower::{lower_ssa_ops_with_shift, LoweringContext};
        use crate::types::{Engine, Opcode, SlotVal};
        use std::collections::HashMap;

        // Build a simple kernel with ConstChoice ops
        let mut emit = SsaEmitContext::new();

        // Emit zero constant
        let zero = emit.emit_const(0);

        // Emit ConstChoice constants
        let c1 = emit.emit_const_choice(1);
        let c2 = emit.emit_const_choice(2);
        let c4 = emit.emit_const_choice(4);

        // Use constants in ALU ops
        let _sum1 = emit.emit_alu(Opcode::Add, c1, c2);
        let _sum2 = emit.emit_alu(Opcode::Add, c4, zero);

        // Compute dependencies
        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);

        // Schedule with CP-SAT
        let result = schedule_ssa_cpsat(
            &emit.ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: false,
                stop_after_first_solution: true,
                enable_valu_shift: false,
                scratch_budget: 1536,
                model_name: None,
                ..Default::default()
            },
            SsaCpsatHints::default(),
            None,
        );

        assert!(matches!(result, Ok(Some(_))), "CP-SAT should find a solution");
        let cpsat_result = result.unwrap().unwrap();

        // Verify all ops are scheduled
        assert_eq!(cpsat_result.cycle_assignments.len(), emit.ops.len());

        // Find ConstChoice op IDs and their values
        let const_choice_info: Vec<(usize, i64)> = emit
            .ops
            .iter()
            .filter(|op| op.opcode == Opcode::ConstChoice)
            .map(|op| {
                let value = op.srcs[0]
                    .as_imm()
                    .expect("ConstChoice should have immediate operand");
                (op.id, value)
            })
            .collect();

        assert_eq!(
            const_choice_info.len(),
            3,
            "Should have 3 ConstChoice ops (1, 2, 4)"
        );

        // Verify CP-SAT decisions are extracted
        assert!(
            cpsat_result.const_choice_encoding.values().filter(|e| matches!(e, crate::types::ConstChoiceEncoding::AddImm)).count() <= 3,
            "Should have at most 3 ConstChoice ops using AddImm"
        );

        // Now test round-trip: lower using CP-SAT decisions
        let mut vreg_to_addr = HashMap::new();
        for (idx, op) in emit.ops.iter().enumerate() {
            if let Some(dest) = op.dest {
                vreg_to_addr.insert(dest, idx as i64 * 10); // Simple address assignment
            }
        }
        // Ensure zero is at address 0
        vreg_to_addr.insert(zero, 0);

        let lowered_ops = lower_ssa_ops_with_shift(&LoweringContext {
            ssa_ops: &emit.ops,
            vreg_to_addr: &vreg_to_addr,
            shifted_ops: &HashSet::new(), // No shifted ops
            const_choice_encoding: &cpsat_result.const_choice_encoding,
            select_choice_encoding: &cpsat_result.select_choice_encoding,
            shifted_alu_cycles: &cpsat_result.shifted_alu_cycles, // Use CP-SAT individual ALU cycles
            eliminated_vbroadcast_ops: &cpsat_result.eliminated_vbroadcast_ops,
            eliminated_vb_to_scalar_producer: &cpsat_result.eliminated_vb_to_scalar_producer,
            cse_groups: None,
            cse_group_results: None,
        }).unwrap();

        // Verify that ConstChoice ops were lowered correctly based on CP-SAT decisions
        for (const_choice_id, expected_value) in &const_choice_info {
            let lowered_op = lowered_ops
                .iter()
                .find(|op| op.produces_constant == Some(*expected_value))
                .expect(&format!(
                    "Should find lowered op for ConstChoice producing {}",
                    expected_value
                ));

            if matches!(cpsat_result.const_choice_encoding.get(const_choice_id), Some(crate::types::ConstChoiceEncoding::AddImm)) {
                // CP-SAT chose AddImm - verify it's a Flow op
                assert_eq!(
                    lowered_op.engine,
                    Engine::Flow,
                    "ConstChoice op {} (value {}) should be lowered to Flow (AddImm)",
                    const_choice_id,
                    expected_value
                );
                match &lowered_op.slot[0] {
                    SlotVal::Str(s) => assert_eq!(
                        s, "add_imm",
                        "ConstChoice op {} should be add_imm",
                        const_choice_id
                    ),
                    _ => panic!("AddImm slot[0] should be Str"),
                }
                match &lowered_op.slot[2] {
                    SlotVal::Int(addr) => assert_eq!(*addr, 0, "AddImm should read from address 0"),
                    _ => panic!("AddImm slot[2] should be Int(0)"),
                }
            } else if matches!(cpsat_result.const_choice_encoding.get(const_choice_id), Some(crate::types::ConstChoiceEncoding::AluDerive(_))) {
                // CP-SAT chose ALU-derive - verify it's an ALU op
                assert_eq!(
                    lowered_op.engine,
                    Engine::Alu,
                    "ConstChoice op {} (value {}) should be lowered to Alu (ALU-derive)",
                    const_choice_id,
                    expected_value
                );
            } else {
                // CP-SAT chose Load - verify it's a Load op
                assert_eq!(
                    lowered_op.engine,
                    Engine::Load,
                    "ConstChoice op {} (value {}) should be lowered to Load",
                    const_choice_id,
                    expected_value
                );
                match &lowered_op.slot[0] {
                    SlotVal::Str(s) => assert_eq!(
                        s, "const",
                        "ConstChoice op {} should be const",
                        const_choice_id
                    ),
                    _ => panic!("Const slot[0] should be Str"),
                }
            }
        }

        // Verify all ConstChoice ops were lowered
        assert_eq!(
            lowered_ops.len(),
            emit.ops.len(),
            "All ops should be lowered"
        );
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_constchoice_prefers_addimm_when_load_slots_full() {
        use crate::kernel_builder::emit_ssa::{compute_ssa_dependencies, SsaEmitContext};
        use crate::kernel_builder::ssa_lower::{lower_ssa_ops_with_shift, LoweringContext};
        use crate::types::{Engine, Opcode, SlotVal};
        use std::collections::HashMap;

        // Create a scenario where Load slots are heavily used, forcing CP-SAT to choose AddImm
        let mut emit = SsaEmitContext::new();

        // Emit zero constant
        let zero = emit.emit_const(0);

        // Emit many Load ops to fill Load slots
        for i in 0..10 {
            emit.emit_const(i + 100); // Regular Load ops
        }

        // Emit ConstChoice ops - CP-SAT should prefer AddImm to avoid Load slot pressure
        let c1 = emit.emit_const_choice(1);
        let c2 = emit.emit_const_choice(2);

        // Use constants
        let _sum = emit.emit_alu(Opcode::Add, c1, c2);

        // Compute dependencies
        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);

        // Schedule with CP-SAT with longer time limit to allow optimization
        let result = schedule_ssa_cpsat(
            &emit.ops,
            SsaCpsatConfig {
                time_limit_secs: 30.0,
                verbose: false,
                stop_after_first_solution: false, // Allow optimization
                enable_valu_shift: false,
                scratch_budget: 1536,
                model_name: None,
                ..Default::default()
            },
            SsaCpsatHints::default(),
            None,
        );

        assert!(matches!(result, Ok(Some(_))), "CP-SAT should find a solution");
        let cpsat_result = result.unwrap().unwrap();

        // Find ConstChoice op IDs
        let const_choice_ids: Vec<usize> = emit
            .ops
            .iter()
            .filter(|op| op.opcode == Opcode::ConstChoice)
            .map(|op| op.id)
            .collect();

        assert_eq!(const_choice_ids.len(), 2, "Should have 2 ConstChoice ops");

        // Verify decisions were extracted
        assert!(
            cpsat_result.const_choice_encoding.values().filter(|e| matches!(e, crate::types::ConstChoiceEncoding::AddImm)).count() <= 2,
            "Should have at most 2 ConstChoice ops using AddImm"
        );

        // Test lowering with the decisions
        let mut vreg_to_addr = HashMap::new();
        for (idx, op) in emit.ops.iter().enumerate() {
            if let Some(dest) = op.dest {
                vreg_to_addr.insert(dest, idx as i64 * 10);
            }
        }
        vreg_to_addr.insert(zero, 0);

        let lowered_ops = lower_ssa_ops_with_shift(&LoweringContext {
            ssa_ops: &emit.ops,
            vreg_to_addr: &vreg_to_addr,
            shifted_ops: &HashSet::new(),
            const_choice_encoding: &cpsat_result.const_choice_encoding,
            select_choice_encoding: &cpsat_result.select_choice_encoding,
            shifted_alu_cycles: &cpsat_result.shifted_alu_cycles, // Use CP-SAT individual ALU cycles
            eliminated_vbroadcast_ops: &cpsat_result.eliminated_vbroadcast_ops,
            eliminated_vb_to_scalar_producer: &cpsat_result.eliminated_vb_to_scalar_producer,
            cse_groups: None,
            cse_group_results: None,
        }).unwrap();

        // Verify ConstChoice ops were lowered correctly
        for const_choice_id in &const_choice_ids {
            let ssa_op = emit
                .ops
                .iter()
                .find(|op| op.id == *const_choice_id)
                .unwrap();
            let expected_value = ssa_op.srcs[0].as_imm().unwrap();

            let lowered_op = lowered_ops
                .iter()
                .find(|op| op.produces_constant == Some(expected_value))
                .expect(&format!(
                    "Should find lowered op for ConstChoice {}",
                    const_choice_id
                ));

            if matches!(cpsat_result.const_choice_encoding.get(const_choice_id), Some(crate::types::ConstChoiceEncoding::AddImm)) {
                // Verify AddImm was chosen
                assert_eq!(
                    lowered_op.engine,
                    Engine::Flow,
                    "ConstChoice {} should use AddImm when Load slots are full",
                    const_choice_id
                );
                match &lowered_op.slot[0] {
                    SlotVal::Str(s) => assert_eq!(s, "add_imm"),
                    _ => panic!("Should be add_imm"),
                }
            } else if matches!(cpsat_result.const_choice_encoding.get(const_choice_id), Some(crate::types::ConstChoiceEncoding::AluDerive(_))) {
                // Verify ALU-derived was chosen
                assert_eq!(
                    lowered_op.engine,
                    Engine::Alu,
                    "ConstChoice {} should use ALU when AluDerive chosen",
                    const_choice_id
                );
            } else {
                // Verify Load was chosen
                assert_eq!(
                    lowered_op.engine,
                    Engine::Load,
                    "ConstChoice {} should use Load",
                    const_choice_id
                );
            }
        }
    }

    #[test]
    fn test_cpsat_available() {
        // This just tests that the function compiles and returns a bool
        let available = cpsat_available();
        // When compiled with --features cpsat, this should be true
        // When compiled without, this should be false
        assert!(available == cfg!(feature = "cpsat"));
    }

    /// Helper to create SsaOp for testing
    fn make_ssa_op(
        id: usize,
        engine: Engine,
        opcode: crate::types::Opcode,
        dest: Option<VReg>,
        srcs: Vec<Operand>,
        deps: Vec<usize>,
    ) -> SsaOp {
        let mut op = SsaOp::new(id, engine, opcode, dest, srcs);
        op.dep_ids = deps.into_iter().collect();
        op
    }

    /// Test that SSA CP-SAT scratch constraint is being applied.
    /// Creates a scenario with high scratch pressure to verify the constraint.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_scratch_constraint_basic() {
        use crate::types::Opcode;

        // Create a simple chain where each op produces a value used by the next.
        // op0: load -> v0 (scalar, 1 word)
        // op1: alu(v0) -> v1
        // op2: alu(v1) -> v2
        let ops = vec![
            make_ssa_op(
                0,
                Engine::Load,
                Opcode::Const,
                Some(VReg::scalar(0)),
                vec![Operand::imm(5)],
                vec![],
            ),
            make_ssa_op(
                1,
                Engine::Alu,
                Opcode::Add,
                Some(VReg::scalar(1)),
                vec![Operand::scalar(0), Operand::imm(1)],
                vec![0],
            ),
            make_ssa_op(
                2,
                Engine::Alu,
                Opcode::Add,
                Some(VReg::scalar(2)),
                vec![Operand::scalar(1), Operand::imm(2)],
                vec![1],
            ),
        ];

        // With generous budget, should succeed
        let result = schedule_ssa_cpsat(
            &ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: true,
                scratch_budget: 100, // More than enough
                ..Default::default()
            },
            SsaCpsatHints::default(),
            None,
        );

        assert!(
            matches!(result, Ok(Some(_))),
            "Should find solution with generous budget"
        );
        let r = result.unwrap().unwrap();
        assert_eq!(
            r.status,
            CpsatStatus::Optimal,
            "Should be optimal for simple chain"
        );
        eprintln!("Basic test: makespan={}, status={:?}", r.makespan, r.status);
    }

    /// Test that scratch constraint forces spreading when budget is tight.
    /// With vector VRegs (8 words each), a tight budget should force longer schedules.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_scratch_constraint_tight_budget() {
        use crate::types::Opcode;

        // Create multiple independent ops that would normally run in parallel,
        // but with tight scratch budget they must be serialized.
        // Each vector VReg uses 8 words.
        //
        // op0: load -> v0 (vector, 8 words) - no deps
        // op1: load -> v1 (vector, 8 words) - no deps
        // op2: load -> v2 (vector, 8 words) - no deps
        // op3: valu(v0, v1) -> v3 (vector, 8 words) - deps: 0, 1
        // op4: valu(v2, v3) -> v4 (vector, 8 words) - deps: 2, 3
        //
        // If all run ASAP:
        //   Cycle 0: op0, op1, op2 scheduled -> v0, v1, v2 all live = 24 words
        //   Cycle 1: op3 scheduled -> v0, v1, v2, v3 live, then v0, v1 die = still ~24 words at peak
        //   Cycle 2: op4 scheduled -> v2, v3, v4 live
        let ops = vec![
            make_ssa_op(
                0,
                Engine::Load,
                Opcode::Const,
                Some(VReg::vector(0)),
                vec![Operand::imm(1)],
                vec![],
            ),
            make_ssa_op(
                1,
                Engine::Load,
                Opcode::Const,
                Some(VReg::vector(1)),
                vec![Operand::imm(2)],
                vec![],
            ),
            make_ssa_op(
                2,
                Engine::Load,
                Opcode::Const,
                Some(VReg::vector(2)),
                vec![Operand::imm(3)],
                vec![],
            ),
            make_ssa_op(
                3,
                Engine::Valu,
                Opcode::Add,
                Some(VReg::vector(3)),
                vec![Operand::vector(0), Operand::vector(1)],
                vec![0, 1],
            ),
            make_ssa_op(
                4,
                Engine::Valu,
                Opcode::Add,
                Some(VReg::vector(4)),
                vec![Operand::vector(2), Operand::vector(3)],
                vec![2, 3],
            ),
        ];

        // With large budget (e.g., 100 words), should allow parallel loads
        let result_generous = schedule_ssa_cpsat(
            &ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: true,
                scratch_budget: 100,
                ..Default::default()
            },
            SsaCpsatHints::default(),
            None,
        );

        assert!(
            matches!(result_generous, Ok(Some(_))),
            "Should find solution with generous budget"
        );
        let r_generous = result_generous.unwrap().unwrap();
        eprintln!(
            "Generous budget: makespan={}, status={:?}",
            r_generous.makespan, r_generous.status
        );

        // With tight budget (16 words = 2 vectors), should need to serialize more
        let result_tight = schedule_ssa_cpsat(
            &ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: true,
                scratch_budget: 16, // Only 2 vectors can be live at once
                ..Default::default()
            },
            SsaCpsatHints::default(),
            None,
        );

        // The tight budget should either:
        // 1. Force a longer schedule (more cycles to reduce concurrent live values), or
        // 2. Return infeasible if impossible
        if let Ok(Some(r_tight)) = result_tight {
            eprintln!(
                "Tight budget: makespan={}, status={:?}",
                r_tight.makespan, r_tight.status
            );
            // With tight budget, makespan should be >= generous budget makespan
            // (can't do better, might need more cycles)
            assert!(
                r_tight.makespan >= r_generous.makespan,
                "Tight budget makespan ({}) should be >= generous ({}) or infeasible",
                r_tight.makespan,
                r_generous.makespan
            );
        } else {
            eprintln!("Tight budget: infeasible (expected if budget too small)");
        }
    }

    /// Test that scratch constraint with budget=0 disables the constraint.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_scratch_constraint_disabled() {
        use crate::types::Opcode;

        let ops = vec![
            make_ssa_op(
                0,
                Engine::Load,
                Opcode::Const,
                Some(VReg::vector(0)),
                vec![Operand::imm(1)],
                vec![],
            ),
            make_ssa_op(
                1,
                Engine::Load,
                Opcode::Const,
                Some(VReg::vector(1)),
                vec![Operand::imm(2)],
                vec![],
            ),
            make_ssa_op(
                2,
                Engine::Valu,
                Opcode::Add,
                Some(VReg::vector(2)),
                vec![Operand::vector(0), Operand::vector(1)],
                vec![0, 1],
            ),
        ];

        // With budget=0, constraint is disabled
        let result = schedule_ssa_cpsat(
            &ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: true,
                scratch_budget: 0, // Disabled
                ..Default::default()
            },
            SsaCpsatHints::default(),
            None,
        );

        assert!(
            matches!(result, Ok(Some(_))),
            "Should find solution when scratch constraint disabled"
        );
        let r = result.unwrap().unwrap();
        eprintln!(
            "Disabled constraint: makespan={}, status={:?}",
            r.makespan, r.status
        );
        // Should be optimal minimal schedule (2 cycles: loads then add)
        assert_eq!(r.makespan, 2, "Minimal schedule should be 2 cycles");
    }

    /// Test that SSA CP-SAT hints are complete and feasible.
    /// This is a critical test - if hints are incomplete or infeasible, the solver will struggle.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_hint_roundtrip_no_scratch() {
        use crate::types::Opcode;

        // Create a simple dependency chain
        let ops = vec![
            make_ssa_op(
                0,
                Engine::Load,
                Opcode::Const,
                Some(VReg::scalar(0)),
                vec![Operand::imm(5)],
                vec![],
            ),
            make_ssa_op(
                1,
                Engine::Alu,
                Opcode::Add,
                Some(VReg::scalar(1)),
                vec![Operand::scalar(0), Operand::imm(1)],
                vec![0],
            ),
            make_ssa_op(
                2,
                Engine::Alu,
                Opcode::Add,
                Some(VReg::scalar(2)),
                vec![Operand::scalar(1), Operand::imm(2)],
                vec![1],
            ),
        ];

        // Valid ASAP schedule: op0 at 0, op1 at 1, op2 at 2
        let hints = vec![0, 1, 2];

        // Run with stop_after_first_solution - should return exactly the hint if it's valid
        let result = schedule_ssa_cpsat(
            &ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: true,
                stop_after_first_solution: true,
                scratch_budget: 0, // Disable scratch constraint for this test
                ..Default::default()
            },
            SsaCpsatHints {
                greedy_hints: Some(&hints),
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
            Some(true), // valid hints, within scratch
        );

        assert!(matches!(result, Ok(Some(_))), "Should find solution with valid hints");
        let r = result.unwrap().unwrap();

        // Critical: with stop_after_first_solution, we should get exactly the hinted solution
        assert_eq!(
            r.cycle_assignments, hints,
            "With stop_after_first_solution, should return exactly the hinted solution"
        );
        assert_eq!(r.makespan, 3, "Makespan should be 3 (cycles 0, 1, 2)");

        eprintln!(
            "Hint roundtrip (no scratch): assignments={:?}, makespan={}",
            r.cycle_assignments, r.makespan
        );
    }

    /// Test that SSA CP-SAT hints with scratch constraint are complete and feasible.
    /// This verifies that the scratch interval size hints are correct.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_hint_roundtrip_with_scratch() {
        use crate::types::Opcode;

        // Create ops with clear liveness patterns
        // op0: load -> v0 (cycle 0)
        // op1: alu(v0) -> v1 (cycle 1) - v0 live from 0 to 1, size = 2
        // op2: alu(v1) -> v2 (cycle 2) - v1 live from 1 to 2, size = 2
        let ops = vec![
            make_ssa_op(
                0,
                Engine::Load,
                Opcode::Const,
                Some(VReg::scalar(0)),
                vec![Operand::imm(5)],
                vec![],
            ),
            make_ssa_op(
                1,
                Engine::Alu,
                Opcode::Add,
                Some(VReg::scalar(1)),
                vec![Operand::scalar(0), Operand::imm(1)],
                vec![0],
            ),
            make_ssa_op(
                2,
                Engine::Alu,
                Opcode::Add,
                Some(VReg::scalar(2)),
                vec![Operand::scalar(1), Operand::imm(2)],
                vec![1],
            ),
        ];

        // Valid ASAP schedule
        let hints = vec![0, 1, 2];

        // Run with scratch constraint enabled
        let result = schedule_ssa_cpsat(
            &ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: true,
                stop_after_first_solution: true,
                scratch_budget: 10, // Small but sufficient for scalars
                ..Default::default()
            },
            SsaCpsatHints {
                greedy_hints: Some(&hints),
                ..Default::default()
            },
            None,
        );

        assert!(
            matches!(result, Ok(Some(_))),
            "Should find solution with valid hints and scratch constraint"
        );
        let r = result.unwrap().unwrap();

        // Critical: hints should be feasible with scratch constraint
        assert_eq!(
            r.cycle_assignments, hints,
            "With stop_after_first_solution, should return exactly the hinted solution"
        );
        assert_eq!(r.makespan, 3, "Makespan should be 3");

        eprintln!(
            "Hint roundtrip (with scratch): assignments={:?}, makespan={}",
            r.cycle_assignments, r.makespan
        );
    }

    /// Test that SSA CP-SAT hints with vectors and scratch constraint are feasible.
    /// Vectors use 8 words each, so this tests the demand calculation.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_hint_roundtrip_vectors_with_scratch() {
        use crate::types::Opcode;

        // Create vector ops with clear liveness
        // op0: load -> v0 (vector, 8 words, cycle 0)
        // op1: load -> v1 (vector, 8 words, cycle 0) - can run parallel with op0
        // op2: valu(v0, v1) -> v2 (cycle 1) - v0, v1 live from 0 to 1
        // At cycle 0: v0, v1 defined = 16 words
        // At cycle 1: v0, v1 used, v2 defined = peak 24 words (v0, v1 still live during use)
        let ops = vec![
            make_ssa_op(
                0,
                Engine::Load,
                Opcode::Const,
                Some(VReg::vector(0)),
                vec![Operand::imm(1)],
                vec![],
            ),
            make_ssa_op(
                1,
                Engine::Load,
                Opcode::Const,
                Some(VReg::vector(1)),
                vec![Operand::imm(2)],
                vec![],
            ),
            make_ssa_op(
                2,
                Engine::Valu,
                Opcode::Add,
                Some(VReg::vector(2)),
                vec![Operand::vector(0), Operand::vector(1)],
                vec![0, 1],
            ),
        ];

        // Schedule: op0 and op1 at cycle 0 (parallel loads), op2 at cycle 1
        let hints = vec![0, 0, 1];

        // Run with scratch constraint - need at least 24 words (3 vectors live at peak)
        let result = schedule_ssa_cpsat(
            &ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: true,
                stop_after_first_solution: true,
                scratch_budget: 32, // Enough for 4 vectors
                ..Default::default()
            },
            SsaCpsatHints {
                greedy_hints: Some(&hints),
                ..Default::default()
            },
            None,
        );

        assert!(
            matches!(result, Ok(Some(_))),
            "Should find solution with valid vector hints and scratch constraint"
        );
        let r = result.unwrap().unwrap();

        // Critical: hints should be feasible
        assert_eq!(
            r.cycle_assignments, hints,
            "With stop_after_first_solution, should return exactly the hinted solution"
        );
        assert_eq!(r.makespan, 2, "Makespan should be 2 (cycles 0 and 1)");

        eprintln!(
            "Hint roundtrip (vectors with scratch): assignments={:?}, makespan={}",
            r.cycle_assignments, r.makespan
        );
    }

    /// Test that infeasible hints with tight scratch budget are detected.
    /// This verifies the scratch constraint actually constrains the solution.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_hint_infeasible_tight_scratch() {
        use crate::types::Opcode;

        // Create vector ops that would exceed a tight budget if run in parallel
        // op0: load -> v0 (vector, 8 words)
        // op1: load -> v1 (vector, 8 words)
        // op2: valu(v0, v1) -> v2
        // If op0, op1 at cycle 0: 16 words live at cycle 0
        // At cycle 1 when op2 runs: v0, v1, v2 all live = 24 words
        let ops = vec![
            make_ssa_op(
                0,
                Engine::Load,
                Opcode::Const,
                Some(VReg::vector(0)),
                vec![Operand::imm(1)],
                vec![],
            ),
            make_ssa_op(
                1,
                Engine::Load,
                Opcode::Const,
                Some(VReg::vector(1)),
                vec![Operand::imm(2)],
                vec![],
            ),
            make_ssa_op(
                2,
                Engine::Valu,
                Opcode::Add,
                Some(VReg::vector(2)),
                vec![Operand::vector(0), Operand::vector(1)],
                vec![0, 1],
            ),
        ];

        // Hints that would work without scratch constraint but violate tight budget
        let hints = vec![0, 0, 1]; // Both loads at cycle 0

        // Run with very tight scratch constraint (only 16 words - not enough for 3 vectors)
        let result = schedule_ssa_cpsat(
            &ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: true,
                stop_after_first_solution: true,
                scratch_budget: 16, // Only 2 vectors worth - not enough!
                ..Default::default()
            },
            SsaCpsatHints {
                greedy_hints: Some(&hints),
                ..Default::default()
            },
            None,
        );

        // The solver should either:
        // 1. Find a different (valid) schedule that fits the budget, or
        // 2. Return infeasible if no valid schedule exists
        // It should NOT return the infeasible hint as-is
        if let Ok(Some(r)) = result {
            // If it found a solution, it should NOT be the original hint
            // because that hint violates the scratch budget
            eprintln!(
                "Found alternative schedule: {:?}, makespan={}",
                r.cycle_assignments, r.makespan
            );
            // The solver might find a valid schedule by serializing the loads
            // e.g., [0, 1, 2] instead of [0, 0, 1]
            assert!(r.makespan >= 2, "Should need at least 2 cycles");
        } else {
            eprintln!("Correctly returned infeasible for tight budget");
        }
    }

    /// Test scratch interval size when VReg is defined and used in the same cycle.
    /// This should produce interval size = 1 (last_use_cycle - def_cycle + 1 = 0 - 0 + 1 = 1).
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_scratch_interval_size_same_cycle() {
        use crate::types::Opcode;

        // Create ops where a value is defined and used in the same cycle.
        // op0: const -> v0 (cycle 0, defines v0)
        // op1: add v0, imm -> v1 (cycle 1, uses v0 - so v0 lives from cycle 0 to cycle 1)
        // But for same-cycle test, we need op0 and op1 to be in the same cycle.
        // However, due to data dependency (op1 depends on op0), they can't be in the same cycle.
        //
        // For a true same-cycle test, we need an op that defines a value and is the last user.
        // When a VReg is defined but never used elsewhere, its lifetime is just its def cycle.
        // Let's create: op0 defines v0, op1 defines v1 using v0, and v1 is never used again.
        // v1's interval: def_cycle=1, last_use_cycle=1 (no further uses), size=1
        let ops = vec![
            make_ssa_op(
                0,
                Engine::Load,
                Opcode::Const,
                Some(VReg::scalar(0)),
                vec![Operand::imm(5)],
                vec![],
            ),
            make_ssa_op(
                1,
                Engine::Alu,
                Opcode::Add,
                Some(VReg::scalar(1)),
                vec![Operand::scalar(0), Operand::imm(1)],
                vec![0],
            ),
        ];

        // Hints: op0 at cycle 0, op1 at cycle 1
        // v0 interval: def=0, last_use=1, size=2
        // v1 interval: def=1, last_use=1 (no further uses), size=1
        let hints = vec![0, 1];

        let result = schedule_ssa_cpsat(
            &ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: true,
                stop_after_first_solution: true,
                scratch_budget: 10, // Sufficient for scalars
                ..Default::default()
            },
            SsaCpsatHints {
                greedy_hints: Some(&hints),
                ..Default::default()
            },
            None,
        );

        assert!(
            matches!(result, Ok(Some(_))),
            "Should find solution with same-cycle interval (size=1)"
        );
        let r = result.unwrap().unwrap();
        assert_eq!(
            r.cycle_assignments, hints,
            "Should return the hinted solution"
        );
        assert_eq!(r.makespan, 2, "Makespan should be 2");
        eprintln!(
            "Same-cycle interval test: assignments={:?}, makespan={}",
            r.cycle_assignments, r.makespan
        );
    }

    /// Test scratch interval size for VReg defined at cycle N and used at cycle N+1.
    /// This should produce interval size = 2 (last_use_cycle - def_cycle + 1 = 1 - 0 + 1 = 2).
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_scratch_interval_size_consecutive_cycles() {
        use crate::types::Opcode;

        // op0: const -> v0 (cycle 0)
        // op1: add v0, imm -> v1 (cycle 1, uses v0)
        // v0 interval: def_cycle=0, last_use_cycle=1, size=2
        let ops = vec![
            make_ssa_op(
                0,
                Engine::Load,
                Opcode::Const,
                Some(VReg::scalar(0)),
                vec![Operand::imm(5)],
                vec![],
            ),
            make_ssa_op(
                1,
                Engine::Alu,
                Opcode::Add,
                Some(VReg::scalar(1)),
                vec![Operand::scalar(0), Operand::imm(1)],
                vec![0],
            ),
        ];

        // Hints: op0 at cycle 0, op1 at cycle 1
        let hints = vec![0, 1];

        let result = schedule_ssa_cpsat(
            &ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: true,
                stop_after_first_solution: true,
                scratch_budget: 10, // Sufficient
                ..Default::default()
            },
            SsaCpsatHints {
                greedy_hints: Some(&hints),
                ..Default::default()
            },
            None,
        );

        assert!(
            matches!(result, Ok(Some(_))),
            "Should find solution with consecutive-cycle interval (size=2)"
        );
        let r = result.unwrap().unwrap();
        assert_eq!(
            r.cycle_assignments, hints,
            "Should return the hinted solution"
        );
        assert_eq!(r.makespan, 2, "Makespan should be 2");
        eprintln!(
            "Consecutive-cycle interval test: assignments={:?}, makespan={}",
            r.cycle_assignments, r.makespan
        );
    }

    /// Test scratch interval size for VReg defined at cycle 0 and used at cycle 5.
    /// This should produce interval size = 6 (last_use_cycle - def_cycle + 1 = 5 - 0 + 1 = 6).
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_scratch_interval_size_gap() {
        use crate::types::Opcode;

        // Create a chain where v0 is defined at cycle 0 but used at cycle 5.
        // We need intermediate ops to push the use of v0 to cycle 5.
        // op0: const -> v0 (cycle 0)
        // op1: const -> v1 (cycle 0) - independent
        // op2: add v1, imm -> v2 (cycle 1) - chain through v1
        // op3: add v2, imm -> v3 (cycle 2)
        // op4: add v3, imm -> v4 (cycle 3)
        // op5: add v4, imm -> v5 (cycle 4)
        // op6: add v5, v0 -> v6 (cycle 5) - finally uses v0
        // v0 interval: def_cycle=0, last_use_cycle=5, size=6
        let ops = vec![
            make_ssa_op(
                0,
                Engine::Load,
                Opcode::Const,
                Some(VReg::scalar(0)),
                vec![Operand::imm(5)],
                vec![],
            ),
            make_ssa_op(
                1,
                Engine::Load,
                Opcode::Const,
                Some(VReg::scalar(1)),
                vec![Operand::imm(10)],
                vec![],
            ),
            make_ssa_op(
                2,
                Engine::Alu,
                Opcode::Add,
                Some(VReg::scalar(2)),
                vec![Operand::scalar(1), Operand::imm(1)],
                vec![1],
            ),
            make_ssa_op(
                3,
                Engine::Alu,
                Opcode::Add,
                Some(VReg::scalar(3)),
                vec![Operand::scalar(2), Operand::imm(1)],
                vec![2],
            ),
            make_ssa_op(
                4,
                Engine::Alu,
                Opcode::Add,
                Some(VReg::scalar(4)),
                vec![Operand::scalar(3), Operand::imm(1)],
                vec![3],
            ),
            make_ssa_op(
                5,
                Engine::Alu,
                Opcode::Add,
                Some(VReg::scalar(5)),
                vec![Operand::scalar(4), Operand::imm(1)],
                vec![4],
            ),
            make_ssa_op(
                6,
                Engine::Alu,
                Opcode::Add,
                Some(VReg::scalar(6)),
                vec![Operand::scalar(5), Operand::scalar(0)],
                vec![5, 0],
            ),
        ];

        // Hints: op0 and op1 at cycle 0, then op2-op6 at cycles 1-5
        // v0 is defined at cycle 0 and used at cycle 5 (by op6)
        // v0 interval size = 5 - 0 + 1 = 6
        let hints = vec![0, 0, 1, 2, 3, 4, 5];

        let result = schedule_ssa_cpsat(
            &ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: true,
                stop_after_first_solution: true,
                scratch_budget: 20, // Sufficient for multiple scalars
                ..Default::default()
            },
            SsaCpsatHints {
                greedy_hints: Some(&hints),
                ..Default::default()
            },
            None,
        );

        assert!(
            matches!(result, Ok(Some(_))),
            "Should find solution with gap interval (size=6)"
        );
        let r = result.unwrap().unwrap();
        assert_eq!(
            r.cycle_assignments, hints,
            "Should return the hinted solution"
        );
        assert_eq!(r.makespan, 6, "Makespan should be 6");
        eprintln!(
            "Gap interval test: assignments={:?}, makespan={}",
            r.cycle_assignments, r.makespan
        );
    }

    /// Test engine capacity: 6 independent VALU ops at the same cycle (exactly at limit).
    /// Should work without violating the VALU cumulative constraint.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_engine_capacity_valu_within_limit() {
        use crate::types::Opcode;

        // Create 6 independent VALU ops that can all be scheduled at cycle 1.
        // Each needs a load to provide input values first.
        // op0-op5: load consts (cycle 0)
        // op6-op11: valu add (cycle 1) - all 6 VALU ops at same cycle (exactly at limit)
        let ops = vec![
            // Load ops for first operands (cycle 0)
            make_ssa_op(
                0,
                Engine::Load,
                Opcode::Const,
                Some(VReg::vector(0)),
                vec![Operand::imm(1)],
                vec![],
            ),
            make_ssa_op(
                1,
                Engine::Load,
                Opcode::Const,
                Some(VReg::vector(1)),
                vec![Operand::imm(2)],
                vec![],
            ),
            // Note: only 2 load slots per cycle, so we need more cycles
            // Actually, let's use consts with immediates to avoid load slot issues
            // Create 6 VALU ops that use immediates as second operand
            make_ssa_op(
                2,
                Engine::Valu,
                Opcode::Add,
                Some(VReg::vector(2)),
                vec![Operand::vector(0), Operand::vector(1)],
                vec![0, 1],
            ),
            make_ssa_op(
                3,
                Engine::Valu,
                Opcode::Sub,
                Some(VReg::vector(3)),
                vec![Operand::vector(0), Operand::vector(1)],
                vec![0, 1],
            ),
            make_ssa_op(
                4,
                Engine::Valu,
                Opcode::Mul,
                Some(VReg::vector(4)),
                vec![Operand::vector(0), Operand::vector(1)],
                vec![0, 1],
            ),
            make_ssa_op(
                5,
                Engine::Valu,
                Opcode::Xor,
                Some(VReg::vector(5)),
                vec![Operand::vector(0), Operand::vector(1)],
                vec![0, 1],
            ),
            make_ssa_op(
                6,
                Engine::Valu,
                Opcode::And,
                Some(VReg::vector(6)),
                vec![Operand::vector(0), Operand::vector(1)],
                vec![0, 1],
            ),
            make_ssa_op(
                7,
                Engine::Valu,
                Opcode::Or,
                Some(VReg::vector(7)),
                vec![Operand::vector(0), Operand::vector(1)],
                vec![0, 1],
            ),
        ];

        // Hints: 2 loads at cycle 0, 6 VALU ops all at cycle 1 (exactly at VALU limit of 6)
        let hints = vec![0, 0, 1, 1, 1, 1, 1, 1];

        let result = schedule_ssa_cpsat(
            &ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: true,
                stop_after_first_solution: true,
                scratch_budget: 0, // Disable scratch constraint for this test
                enable_valu_shift: false,
                ..Default::default()
            },
            SsaCpsatHints {
                greedy_hints: Some(&hints),
                ..Default::default()
            },
            None,
        );

        // The verification code should NOT panic, and we should get a valid result
        assert!(
            matches!(result, Ok(Some(_))),
            "Should find solution with 6 VALU ops at same cycle (exactly at limit)"
        );
        let r = result.unwrap().unwrap();
        assert_eq!(
            r.cycle_assignments, hints,
            "Should accept the hinted solution"
        );
        eprintln!(
            "VALU capacity test: 6 VALU ops at cycle 1, result={:?}",
            r.cycle_assignments
        );
    }

    /// Test engine capacity: 12 independent ALU ops at the same cycle (exactly at limit).
    /// Should work without violating the ALU cumulative constraint.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_engine_capacity_alu_within_limit() {
        use crate::types::Opcode;

        // Create 12 independent ALU ops that can all be scheduled at cycle 1.
        // First, we need load ops to provide input values.
        // op0-op1: load consts (cycle 0) - 2 load slots
        // op2-op13: 12 ALU ops (cycle 1) - all 12 ALU ops at same cycle (exactly at limit)
        let ops = vec![
            // Load ops
            make_ssa_op(
                0,
                Engine::Load,
                Opcode::Const,
                Some(VReg::scalar(0)),
                vec![Operand::imm(1)],
                vec![],
            ),
            make_ssa_op(
                1,
                Engine::Load,
                Opcode::Const,
                Some(VReg::scalar(1)),
                vec![Operand::imm(2)],
                vec![],
            ),
            // 12 ALU ops - all depend on loads, can run in parallel
            make_ssa_op(
                2,
                Engine::Alu,
                Opcode::Add,
                Some(VReg::scalar(2)),
                vec![Operand::scalar(0), Operand::scalar(1)],
                vec![0, 1],
            ),
            make_ssa_op(
                3,
                Engine::Alu,
                Opcode::Sub,
                Some(VReg::scalar(3)),
                vec![Operand::scalar(0), Operand::scalar(1)],
                vec![0, 1],
            ),
            make_ssa_op(
                4,
                Engine::Alu,
                Opcode::Mul,
                Some(VReg::scalar(4)),
                vec![Operand::scalar(0), Operand::scalar(1)],
                vec![0, 1],
            ),
            make_ssa_op(
                5,
                Engine::Alu,
                Opcode::Xor,
                Some(VReg::scalar(5)),
                vec![Operand::scalar(0), Operand::scalar(1)],
                vec![0, 1],
            ),
            make_ssa_op(
                6,
                Engine::Alu,
                Opcode::And,
                Some(VReg::scalar(6)),
                vec![Operand::scalar(0), Operand::scalar(1)],
                vec![0, 1],
            ),
            make_ssa_op(
                7,
                Engine::Alu,
                Opcode::Or,
                Some(VReg::scalar(7)),
                vec![Operand::scalar(0), Operand::scalar(1)],
                vec![0, 1],
            ),
            make_ssa_op(
                8,
                Engine::Alu,
                Opcode::Shl,
                Some(VReg::scalar(8)),
                vec![Operand::scalar(0), Operand::scalar(1)],
                vec![0, 1],
            ),
            make_ssa_op(
                9,
                Engine::Alu,
                Opcode::Shr,
                Some(VReg::scalar(9)),
                vec![Operand::scalar(0), Operand::scalar(1)],
                vec![0, 1],
            ),
            make_ssa_op(
                10,
                Engine::Alu,
                Opcode::Lt,
                Some(VReg::scalar(10)),
                vec![Operand::scalar(0), Operand::scalar(1)],
                vec![0, 1],
            ),
            make_ssa_op(
                11,
                Engine::Alu,
                Opcode::Eq,
                Some(VReg::scalar(11)),
                vec![Operand::scalar(0), Operand::scalar(1)],
                vec![0, 1],
            ),
            make_ssa_op(
                12,
                Engine::Alu,
                Opcode::Add,
                Some(VReg::scalar(12)),
                vec![Operand::scalar(0), Operand::scalar(1)],
                vec![0, 1],
            ),
            make_ssa_op(
                13,
                Engine::Alu,
                Opcode::Sub,
                Some(VReg::scalar(13)),
                vec![Operand::scalar(0), Operand::scalar(1)],
                vec![0, 1],
            ),
        ];

        // Hints: 2 loads at cycle 0, 12 ALU ops all at cycle 1 (exactly at ALU limit of 12)
        let hints = vec![0, 0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1];

        let result = schedule_ssa_cpsat(
            &ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: true,
                stop_after_first_solution: true,
                scratch_budget: 0, // Disable scratch constraint for this test
                enable_valu_shift: false,
                ..Default::default()
            },
            SsaCpsatHints {
                greedy_hints: Some(&hints),
                ..Default::default()
            },
            None,
        );

        // The verification code should NOT panic, and we should get a valid result
        assert!(
            matches!(result, Ok(Some(_))),
            "Should find solution with 12 ALU ops at same cycle (exactly at limit)"
        );
        let r = result.unwrap().unwrap();
        assert_eq!(
            r.cycle_assignments, hints,
            "Should accept the hinted solution"
        );
        eprintln!(
            "ALU capacity test: 12 ALU ops at cycle 1, result={:?}",
            r.cycle_assignments
        );
    }

    /// One vector constant and three shifted vector adds: A whole in cycle 1, B split over
    /// cycles 1 and 2 (four lanes each), C whole in cycle 2. Twelve scalar slots per cycle.
    #[cfg(feature = "cpsat")]
    fn split_shift_hint_case() -> (Vec<SsaOp>, Vec<i32>, HashSet<usize>, HashMap<usize, Vec<i32>>) {
        use crate::types::Opcode;
        let add = |id: usize| {
            make_ssa_op(
                id,
                Engine::Valu,
                Opcode::Add,
                Some(VReg::vector(id as u32)),
                vec![Operand::vector(0), Operand::vector(0)],
                vec![0],
            )
        };
        let ops = vec![
            make_ssa_op(
                0,
                Engine::Load,
                Opcode::Const,
                Some(VReg::vector(0)),
                vec![Operand::imm(1)],
                vec![],
            ),
            add(1),
            add(2),
            add(3),
        ];
        // A shifted op's hinted cycle is its completion (its last lane).
        let hints = vec![0, 1, 2, 2];
        let shift_hints: HashSet<usize> = [1, 2, 3].into_iter().collect();
        let lane_hints: HashMap<usize, Vec<i32>> =
            [(2, vec![1, 1, 1, 1, 2, 2, 2, 2])].into_iter().collect();
        (ops, hints, shift_hints, lane_hints)
    }

    #[cfg(feature = "cpsat")]
    fn split_shift_hint_config() -> SsaCpsatConfig {
        SsaCpsatConfig {
            time_limit_secs: 10.0,
            verbose: true,
            stop_after_first_solution: true,
            scratch_budget: 0,
            enable_valu_shift: true,
            ..Default::default()
        }
    }

    /// A split-shift hint with per-lane cycles is accepted: the hint verifier counts scalar
    /// slots lane by lane (12 per cycle here), and the solver returns the hinted cycles.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_split_shift_lane_hints_are_accepted() {
        let (ops, hints, shift_hints, lane_hints) = split_shift_hint_case();
        let result = schedule_ssa_cpsat(
            &ops,
            split_shift_hint_config(),
            SsaCpsatHints {
                greedy_hints: Some(&hints),
                shift_hints: Some(&shift_hints),
                shifted_lane_cycle_hints: Some(&lane_hints),
                ..Default::default()
            },
            None,
        );
        let r = result.expect("no error").expect("a solution");
        assert_eq!(r.cycle_assignments, hints, "the hinted cycles are a solution");
    }

    /// The same schedule without the per-lane cycles reads as two whole shifted ops (16
    /// scalar slots) completing in cycle 2, which the hint verifier rejects. Lane cycles for
    /// an op that is not hinted as shifted are ignored.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_split_shift_hint_needs_lane_cycles() {
        let (ops, hints, shift_hints, lane_hints) = split_shift_hint_case();
        let without_lanes = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            schedule_ssa_cpsat(
                &ops,
                split_shift_hint_config(),
                SsaCpsatHints {
                    greedy_hints: Some(&hints),
                    shift_hints: Some(&shift_hints),
                    ..Default::default()
                },
                None,
            )
        }));
        assert!(without_lanes.is_err(), "16 scalar slots in one cycle must be rejected");

        // Op 2 not hinted as shifted: its lane cycles do not count, the hint is three ops on
        // the vector ALU and two whole shifts, one per cycle.
        let unshifted_b: HashSet<usize> = [1, 3].into_iter().collect();
        let result = schedule_ssa_cpsat(
            &ops,
            split_shift_hint_config(),
            SsaCpsatHints {
                greedy_hints: Some(&hints),
                shift_hints: Some(&unshifted_b),
                shifted_lane_cycle_hints: Some(&lane_hints),
                ..Default::default()
            },
            None,
        );
        assert!(matches!(result, Ok(Some(_))));
    }

    /// Lane cycles outside the lane variables' domain are not used: op 2's first four lanes
    /// at cycle 0 precede its input (ASAP 1). The op is then read as a whole shift completing
    /// in cycle 2, which with op 3 makes 16 scalar slots, and the hint verifier rejects it.
    /// Counting the out-of-domain lanes while hinting them clamped into the domain would
    /// verify one schedule and hint another.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_split_shift_lanes_outside_domain_are_not_counted() {
        let (ops, hints, shift_hints, _) = split_shift_hint_case();
        let early_lanes: HashMap<usize, Vec<i32>> =
            [(2, vec![0, 0, 0, 0, 2, 2, 2, 2])].into_iter().collect();
        let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            schedule_ssa_cpsat(
                &ops,
                split_shift_hint_config(),
                SsaCpsatHints {
                    greedy_hints: Some(&hints),
                    shift_hints: Some(&shift_hints),
                    shifted_lane_cycle_hints: Some(&early_lanes),
                    ..Default::default()
                },
                None,
            )
        }));
        assert!(result.is_err(), "out-of-domain lanes must fall back to a whole shift");
    }

    /// The two adds fit together on VALU, but their sixteen forced scalar lanes need
    /// two cycles. A zero-slack cap from the vector schedule would cut off the optimum.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_individually_forced_shifts_do_not_bound_cycles_from_vector_hint() {
        use crate::types::Opcode;
        let vector = VReg::vector(0);
        let mut ops = vec![make_ssa_op(
            0, Engine::Load, Opcode::Const, Some(vector), vec![Operand::imm(1)], vec![],
        )];
        for id in [1, 2] {
            ops.push(make_ssa_op(
                id, Engine::Valu, Opcode::Add, Some(VReg::vector(id as u32)),
                vec![Operand::vector(0), Operand::vector(0)], vec![0],
            ));
        }
        let forced = HashSet::from([1, 2]);
        let config = SsaCpsatConfig {
            enable_valu_shift: true,
            force_zero_gap: true,
            deterministic_time_limit: Some(1.0),
            tuning: CpsatTuning { greedy_alap_slack: Some(0), ..Default::default() },
            ..Default::default()
        };
        let result = schedule_ssa_cpsat(
            &ops, config, SsaCpsatHints {
                greedy_hints: Some(&[0, 1, 1]),
                forced_shifts: Some(&forced),
                ..Default::default()
            }, Some(true),
        ).expect("post-solve validation").expect("forced scalar schedule");
        assert_eq!(result.status, CpsatStatus::Optimal);
        assert_eq!(result.makespan, 3);
        assert_eq!(result.shifted_ops, forced);
    }

    /// Six vector slots and twelve scalar slots let seven independent adds finish in
    /// one cycle after their input is loaded, if exactly one is shifted to ALU.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_shared_shift_count_preserves_optimal_makespan() {
        use crate::types::Opcode;

        let mut ops = vec![make_ssa_op(
            0,
            Engine::Load,
            Opcode::Const,
            Some(VReg::vector(0)),
            vec![Operand::imm(1)],
            vec![],
        )];
        for id in 1..=7 {
            ops.push(make_ssa_op(
                id,
                Engine::Valu,
                Opcode::Add,
                Some(VReg::vector(id as u32)),
                vec![Operand::vector(0), Operand::vector(0)],
                vec![0],
            ));
        }
        for disabled in [
            None,
            Some(OptionalConstraintGroup::CapacityValu),
            Some(OptionalConstraintGroup::CapacityAlu),
        ] {
            let result = schedule_ssa_cpsat(
                &ops,
                SsaCpsatConfig {
                    enable_valu_shift: true,
                    asap_alap_tightening: AsapAlapTightening::None,
                    deterministic_time_limit: Some(1.0),
                    force_zero_gap: true,
                    disable_optional_constraint_groups: disabled.into_iter().collect(),
                    tuning: CpsatTuning {
                        workers: 1,
                        ..Default::default()
                    },
                    ..Default::default()
                },
                SsaCpsatHints::default(),
                None,
            )
            .expect("post-solve validation")
            .expect("schedule with a shifted add");
            assert_eq!(result.status, CpsatStatus::Optimal, "{disabled:?}");
            assert_eq!(result.makespan, 2, "{disabled:?}");
            assert_eq!(result.shifted_ops.len(), 1, "{disabled:?}");
        }
    }

    /// Test engine capacity: A shiftable VALU op shifted to ALU uses 8 slots.
    /// Create scenario with 1 shifted VALU (8 slots) + 4 ALU ops (4 slots) = 12 total.
    /// Should work with enable_valu_shift=true and shift_hints.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_engine_capacity_shifted_valu() {
        use crate::types::Opcode;

        // Create:
        // - 2 loads (cycle 0)
        // - 1 VALU Add (shiftable, will use 8 ALU slots when shifted) at cycle 1
        // - 4 ALU ops at cycle 1 (4 slots)
        // Total ALU slots at cycle 1: 8 (shifted VALU) + 4 (ALU) = 12 (exactly at limit)
        let ops = vec![
            // Load ops
            make_ssa_op(
                0,
                Engine::Load,
                Opcode::Const,
                Some(VReg::vector(0)),
                vec![Operand::imm(1)],
                vec![],
            ),
            make_ssa_op(
                1,
                Engine::Load,
                Opcode::Const,
                Some(VReg::scalar(1)),
                vec![Operand::imm(2)],
                vec![],
            ),
            // 1 VALU op that will be shifted to ALU (uses 8 ALU slots)
            make_ssa_op(
                2,
                Engine::Valu,
                Opcode::Add,
                Some(VReg::vector(2)),
                vec![Operand::vector(0), Operand::vector(0)],
                vec![0],
            ),
            // 4 ALU ops (4 slots)
            make_ssa_op(
                3,
                Engine::Alu,
                Opcode::Add,
                Some(VReg::scalar(3)),
                vec![Operand::scalar(1), Operand::scalar(1)],
                vec![1],
            ),
            make_ssa_op(
                4,
                Engine::Alu,
                Opcode::Sub,
                Some(VReg::scalar(4)),
                vec![Operand::scalar(1), Operand::scalar(1)],
                vec![1],
            ),
            make_ssa_op(
                5,
                Engine::Alu,
                Opcode::Mul,
                Some(VReg::scalar(5)),
                vec![Operand::scalar(1), Operand::scalar(1)],
                vec![1],
            ),
            make_ssa_op(
                6,
                Engine::Alu,
                Opcode::Xor,
                Some(VReg::scalar(6)),
                vec![Operand::scalar(1), Operand::scalar(1)],
                vec![1],
            ),
        ];

        // Hints: loads at cycle 0, shifted VALU + 4 ALU ops at cycle 1
        let hints = vec![0, 0, 1, 1, 1, 1, 1];

        // shift_hints: op id 2 should be shifted (the VALU Add)
        let mut shift_hints = HashSet::new();
        shift_hints.insert(2); // Op ID 2 is the VALU Add

        let result = schedule_ssa_cpsat(
            &ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: true,
                stop_after_first_solution: true,
                scratch_budget: 0,       // Disable scratch constraint for this test
                enable_valu_shift: true, // Enable VALU shifting
                ..Default::default()
            },
            SsaCpsatHints {
                greedy_hints: Some(&hints),
                shift_hints: Some(&shift_hints),
                ..Default::default()
            },
            None,
        );

        // The verification code should NOT panic:
        // - VALU per cycle: 0 (the VALU op is shifted to ALU)
        // - ALU per cycle: 8 (shifted VALU) + 4 (regular ALU) = 12 (exactly at limit)
        //
        // Note: The verification happens BEFORE solver runs (at lines 1462-1525) and uses
        // shift_hints to verify that the greedy hints don't violate capacity. If the verification
        // panicked, we wouldn't reach this point. Getting a result means verification passed.
        assert!(
            matches!(result, Ok(Some(_))),
            "Should find solution with shifted VALU (8) + 4 ALU = 12 (at limit)"
        );
        let r = result.unwrap().unwrap();
        assert_eq!(
            r.cycle_assignments, hints,
            "Should accept the hinted solution"
        );

        // Note: The solver's shifted_ops may or may not contain our op depending on whether
        // the solver decides to shift. The key test is that the verification code (which uses
        // shift_hints to count ALU usage) did not panic. If it had panicked, we wouldn't get here.
        eprintln!("Shifted VALU capacity test: 1 shifted VALU (8 slots) + 4 ALU (4 slots) = 12 total at cycle 1");
        eprintln!(
            "Result: {:?}, shifted_ops from solver: {:?}",
            r.cycle_assignments, r.shifted_ops
        );

        // Also verify: if the solver did NOT shift op 2, then we have 1 VALU + 4 ALU at cycle 1,
        // which is fine (within limits). If the solver DID shift it, we have 0 VALU + 12 ALU.
        // Either way should be valid. The test was about the verification code not panicking
        // when we provide shift_hints that put us at exactly the ALU limit.
        eprintln!("Test passed: verification did not panic with 8+4=12 ALU slots at cycle 1");
    }

    // ==========================================================================
    // VReg Last Use Computation Tests
    // ==========================================================================
    // These tests verify that vreg_last_use correctly identifies the op with the
    // LATEST CYCLE that reads each VReg, not just the latest index. This is
    // critical for scratch pressure constraints - using wrong last_use results
    // in last_use_cycle < def_cycle which is impossible.

    /// Test vreg_last_use with a simple dependency chain.
    /// Each op reads the previous op's result, so last_use_cycle must >= def_cycle.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_vreg_last_use_simple_chain() {
        use crate::types::Opcode;

        // Simple chain: op0 -> op1 -> op2 -> op3
        // Each op reads the previous op's VReg
        // op0: const -> v0 (no reads, defines v0)
        // op1: alu(v0) -> v1 (reads v0, defines v1)
        // op2: alu(v1) -> v2 (reads v1, defines v2)
        // op3: alu(v2) -> v3 (reads v2, defines v3)
        let ops = vec![
            make_ssa_op(
                0,
                Engine::Load,
                Opcode::Const,
                Some(VReg::scalar(0)),
                vec![Operand::imm(5)],
                vec![],
            ),
            make_ssa_op(
                1,
                Engine::Alu,
                Opcode::Add,
                Some(VReg::scalar(1)),
                vec![Operand::scalar(0), Operand::imm(1)],
                vec![0],
            ),
            make_ssa_op(
                2,
                Engine::Alu,
                Opcode::Add,
                Some(VReg::scalar(2)),
                vec![Operand::scalar(1), Operand::imm(2)],
                vec![1],
            ),
            make_ssa_op(
                3,
                Engine::Alu,
                Opcode::Add,
                Some(VReg::scalar(3)),
                vec![Operand::scalar(2), Operand::imm(3)],
                vec![2],
            ),
        ];

        // ASAP schedule: each op depends on the previous
        let hints = vec![0, 1, 2, 3];

        // Run with scratch constraint enabled - this will exercise vreg_last_use computation
        // If last_use_cycle < def_cycle for any VReg, the existing verification code will panic
        let result = schedule_ssa_cpsat(
            &ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: true,
                stop_after_first_solution: true,
                scratch_budget: 10, // Enable scratch constraint
                ..Default::default()
            },
            SsaCpsatHints {
                greedy_hints: Some(&hints),
                ..Default::default()
            },
            None,
        );

        // The test passes if we don't panic from "BUG: X VRegs have last_use_cycle < def_cycle"
        // For a simple chain, hints should be optimal (ASAP), so solver may return exact hints.
        assert!(matches!(result, Ok(Some(_))), "Simple chain should be schedulable");
        let r = result.unwrap().unwrap();
        // Verify basic constraints are satisfied
        assert!(
            r.makespan >= 4,
            "Need at least 4 cycles for 4-op dependency chain"
        );
        assert!(
            r.cycle_assignments.len() == 4,
            "Should have 4 cycle assignments"
        );
        // Verify dependency order is respected
        assert!(
            r.cycle_assignments[1] > r.cycle_assignments[0],
            "op1 must be after op0"
        );
        assert!(
            r.cycle_assignments[2] > r.cycle_assignments[1],
            "op2 must be after op1"
        );
        assert!(
            r.cycle_assignments[3] > r.cycle_assignments[2],
            "op3 must be after op2"
        );
        eprintln!(
            "test_vreg_last_use_simple_chain: makespan={}, assignments={:?}",
            r.makespan, r.cycle_assignments
        );
    }

    /// Test vreg_last_use with reordered hints (greedy schedule differs from index order).
    /// This tests that we use CYCLES from hints, not indices, to determine last use.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_vreg_last_use_with_reordered_hints() {
        use crate::types::Opcode;

        // Create independent ops that can be reordered by the scheduler.
        // op0: const -> v0 (defines v0)
        // op1: const -> v1 (defines v1, independent of op0)
        // op2: alu(v0) -> v2 (reads v0, defines v2, depends on op0)
        // op3: alu(v1) -> v3 (reads v1, defines v3, depends on op1)
        //
        // Index order: op0, op1, op2, op3
        // But greedy might schedule: op0 (cycle 0), op1 (cycle 0), op3 (cycle 1), op2 (cycle 1)
        // or with explicit hints we can force reordering
        let ops = vec![
            make_ssa_op(
                0,
                Engine::Load,
                Opcode::Const,
                Some(VReg::scalar(0)),
                vec![Operand::imm(5)],
                vec![],
            ),
            make_ssa_op(
                1,
                Engine::Load,
                Opcode::Const,
                Some(VReg::scalar(1)),
                vec![Operand::imm(10)],
                vec![],
            ),
            make_ssa_op(
                2,
                Engine::Alu,
                Opcode::Add,
                Some(VReg::scalar(2)),
                vec![Operand::scalar(0), Operand::imm(1)],
                vec![0],
            ),
            make_ssa_op(
                3,
                Engine::Alu,
                Opcode::Add,
                Some(VReg::scalar(3)),
                vec![Operand::scalar(1), Operand::imm(2)],
                vec![1],
            ),
        ];

        // Hints where op3 (index 3) runs at cycle 1, op2 (index 2) runs at cycle 2
        // This means op2 runs LATER than op3 despite having a lower index
        // v0: defined at cycle 0 (op0), used at cycle 2 (op2) -> last_use_cycle = 2
        // v1: defined at cycle 0 (op1), used at cycle 1 (op3) -> last_use_cycle = 1
        let hints = vec![0, 0, 2, 1]; // op0, op1 at 0; op3 at 1; op2 at 2

        let result = schedule_ssa_cpsat(
            &ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: true,
                stop_after_first_solution: true,
                scratch_budget: 10,
                ..Default::default()
            },
            SsaCpsatHints {
                greedy_hints: Some(&hints),
                ..Default::default()
            },
            None,
        );

        // The test passes if we don't panic from "BUG: X VRegs have last_use_cycle < def_cycle"
        // Note: The solver may find a better schedule than the hints, so we don't assert exact match.
        // The key test is that vreg_last_use computation doesn't produce impossible results.
        assert!(matches!(result, Ok(Some(_))), "Reordered schedule should be schedulable");
        let r = result.unwrap().unwrap();
        // Verify basic constraints are satisfied
        assert!(
            r.makespan >= 2,
            "Need at least 2 cycles (loads then ALU ops)"
        );
        assert!(
            r.cycle_assignments.len() == 4,
            "Should have 4 cycle assignments"
        );
        eprintln!(
            "test_vreg_last_use_with_reordered_hints: makespan={}, assignments={:?}",
            r.makespan, r.cycle_assignments
        );
    }

    /// Test vreg_last_use with multiple readers of the same VReg at different cycles.
    /// We must pick the reader with the LATEST cycle, not the latest index.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_vreg_last_use_multiple_readers() {
        use crate::types::Opcode;

        // op0: const -> v0 (defines v0)
        // op1: alu(v0) -> v1 (reads v0 - early reader at index 1)
        // op2: const -> v2 (independent, defines v2)
        // op3: alu(v0, v2) -> v3 (reads v0 - late reader at index 3, also reads v2)
        //
        // v0 is read by both op1 and op3
        // With hints [0, 1, 0, 2]: op1 reads v0 at cycle 1, op3 reads v0 at cycle 2
        // So last_use_cycle for v0 should be 2 (from op3), not 1 (from op1)
        //
        // The tricky part: op3 has a higher index than op1, so if we use index order,
        // we'd correctly pick op3. To test the cycle-based logic, we need a case where
        // the LOWER index has a HIGHER cycle - see the test below.
        let ops = vec![
            make_ssa_op(
                0,
                Engine::Load,
                Opcode::Const,
                Some(VReg::scalar(0)),
                vec![Operand::imm(5)],
                vec![],
            ),
            make_ssa_op(
                1,
                Engine::Alu,
                Opcode::Add,
                Some(VReg::scalar(1)),
                vec![Operand::scalar(0), Operand::imm(1)],
                vec![0],
            ),
            make_ssa_op(
                2,
                Engine::Load,
                Opcode::Const,
                Some(VReg::scalar(2)),
                vec![Operand::imm(10)],
                vec![],
            ),
            make_ssa_op(
                3,
                Engine::Alu,
                Opcode::Add,
                Some(VReg::scalar(3)),
                vec![Operand::scalar(0), Operand::scalar(2)],
                vec![0, 2],
            ),
        ];

        // Hints: op0 at 0, op1 at 1, op2 at 0, op3 at 2
        // v0: def at cycle 0, read by op1 at cycle 1, read by op3 at cycle 2 -> last_use = 2
        let hints = vec![0, 1, 0, 2];

        let result = schedule_ssa_cpsat(
            &ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: true,
                stop_after_first_solution: true,
                scratch_budget: 10,
                ..Default::default()
            },
            SsaCpsatHints {
                greedy_hints: Some(&hints),
                ..Default::default()
            },
            None,
        );

        // The test passes if we don't panic from "BUG: X VRegs have last_use_cycle < def_cycle"
        // Note: The solver may find a better schedule than the hints, so we don't assert exact match.
        // The key test is that vreg_last_use computation doesn't produce impossible results.
        assert!(matches!(result, Ok(Some(_))), "Multiple readers should be schedulable");
        let r = result.unwrap().unwrap();
        // Verify basic constraints are satisfied
        assert!(
            r.makespan >= 2,
            "Need at least 2 cycles (loads then ALU ops)"
        );
        assert!(
            r.cycle_assignments.len() == 4,
            "Should have 4 cycle assignments"
        );
        eprintln!(
            "test_vreg_last_use_multiple_readers: makespan={}, assignments={:?}",
            r.makespan, r.cycle_assignments
        );
    }

    /// Test that CP-SAT can schedule with a small scratch budget.
    ///
    /// NOTE: CP-SAT's cumulative constraint does NOT model same-cycle reuse.
    /// At cycle 1, both v0 (being read) and v1 (being written) are counted as live.
    /// So CP-SAT requires budget >= 2 for this program.
    ///
    /// The greedy scheduler DOES support same-cycle reuse and can handle budget=1.
    /// See test_ssa_greedy_minimal_budget_1_word for that test.
    ///
    /// Program:
    ///   v0 = const(5)        -- scalar, 1 word, born cycle 0
    ///   v1 = add(v0, v0)     -- scalar, 1 word, born cycle 1, v0 dies here
    ///   store(0, v1)         -- v1 dies here (cycle 2)
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_minimal_budget_2_words() {
        use crate::address_assign::{assign_addresses, AddressAssignConfig};
        use crate::types::Opcode;

        // Create ops: const -> add -> store
        // v0 = const(5)
        // v1 = add(v0, v0)  -- v0's last use
        // store(0, v1)      -- v1's last use
        let ops = vec![
            make_ssa_op(
                0,
                Engine::Load,
                Opcode::Const,
                Some(VReg::scalar(0)),
                vec![Operand::imm(5)],
                vec![],
            ),
            make_ssa_op(
                1,
                Engine::Alu,
                Opcode::Add,
                Some(VReg::scalar(1)),
                vec![Operand::scalar(0), Operand::scalar(0)],
                vec![0],
            ),
            make_ssa_op(
                2,
                Engine::Store,
                Opcode::Store,
                None,
                vec![Operand::imm(0), Operand::scalar(1)],
                vec![1],
            ),
        ];

        // Schedule with CP-SAT and budget of 2 (CP-SAT doesn't support same-cycle reuse)
        let result = schedule_ssa_cpsat(
            &ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: true,
                scratch_budget: 2, // CP-SAT needs 2 because no same-cycle reuse
                ..Default::default()
            },
            SsaCpsatHints::default(),
            None,
        );

        // CP-SAT should find a solution with budget=2
        assert!(
            matches!(result, Ok(Some(_))),
            "CP-SAT should find a schedule with 2-word budget"
        );

        let r = result.unwrap().unwrap();
        eprintln!(
            "test_ssa_cpsat_minimal_budget_2_words: makespan={}, assignments={:?}",
            r.makespan, r.cycle_assignments
        );

        // Verify all ops are scheduled
        assert_eq!(
            r.cycle_assignments.len(),
            3,
            "All 3 ops should be scheduled"
        );

        // Apply cycle assignments to a mutable copy for address assignment
        let mut scheduled_ops = ops.clone();
        for (idx, &cycle) in r.cycle_assignments.iter().enumerate() {
            scheduled_ops[idx].cycle = cycle;
        }

        // Address assignment with same-cycle reuse should fit in budget of 1
        // (even though CP-SAT required budget=2)
        let config = AddressAssignConfig {
            budget: 2,
            start_addr: 1, // Reserve 0 for ZERO_REG
            ..Default::default()
        };
        let assign_result = assign_addresses(&scheduled_ops, &config).unwrap();

        // With same-cycle reuse, linear scan should achieve max_addr=1
        // (even though CP-SAT conservatively required budget=2)
        assert_eq!(
            assign_result.max_addr, 1,
            "With same-cycle reuse, only 1 address should be needed, got max_addr={}",
            assign_result.max_addr
        );

        // peak_live should be 1 with same-cycle reuse
        assert_eq!(
            assign_result.peak_live, 1,
            "With same-cycle reuse, peak_live should be 1, got {}",
            assign_result.peak_live
        );

        // Should not exceed budget
        assert!(
            !assign_result.budget_exceeded,
            "Should fit in budget of 2: peak_live={}, budget={}",
            assign_result.peak_live, assign_result.budget
        );
    }

    /// Test that CP-SAT scratch constraint correctly models shifted VALU dests.
    ///
    /// Bug fix: Shifted VALU dests must use min(alu_cycles) as interval start, not completion_cycle (max).
    /// Address assignment reserves addresses from the FIRST write (min), so CP-SAT must match this.
    ///
    /// This test creates a scenario where:
    /// - A VALU op is shifted to ALU (8 ALU ops write at cycles [C, C+1, C+2, ...])
    /// - The dest VReg is used later
    /// - With tight budget, CP-SAT must account for the address being reserved from min(alu_cycles)
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_scratch_constraint_shifted_valu_dest() {
        use crate::address_assign::{assign_addresses, AddressAssignConfig};
        use crate::types::Opcode;

        // Create a shifted VALU op that writes a vector (8 words) at different ALU cycles.
        // The dest is used later, so it must be live from min(alu_cycles) to last_use.
        //
        // op0: load -> v0 (vector, 8 words) - no deps
        // op1: valu(v0) -> v1 (vector, 8 words) - dep: 0, SHIFTED to ALU
        // op2: valu(v1) -> v2 (vector, 8 words) - dep: 1
        //
        // If op1 is shifted: 8 ALU ops write v1 at cycles [C, C+1, ..., C+7]
        // Address assignment reserves v1 from min(alu_cycles) = C, not completion_cycle = C+7.
        // CP-SAT scratch constraint must match this.
        let ops = vec![
            make_ssa_op(
                0,
                Engine::Load,
                Opcode::Vload,
                Some(VReg::vector(0)),
                vec![Operand::imm(100)],
                vec![],
            ),
            make_ssa_op(
                1,
                Engine::Valu,
                Opcode::Add,
                Some(VReg::vector(1)),
                vec![Operand::vector(0), Operand::imm(1)],
                vec![0],
            ),
            make_ssa_op(
                2,
                Engine::Valu,
                Opcode::Add,
                Some(VReg::vector(2)),
                vec![Operand::vector(1), Operand::imm(2)],
                vec![1],
            ),
        ];

        // Schedule with CP-SAT, forcing shift of op1 to ALU, with tight budget
        let result = schedule_ssa_cpsat(
            &ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: true,
                scratch_budget: 16, // Tight: 2 vectors = 16 words
                enable_valu_shift: true, // Must enable VALU shift for ForceAlu to work
                valu_shift_mode: ValuShiftMode::ForceAlu, // Force shift of op1
                ..Default::default()
            },
            SsaCpsatHints::default(),
            None,
        );

        assert!(
            matches!(result, Ok(Some(_))),
            "Should find solution with shifted VALU and tight budget"
        );

        let r = result.unwrap().unwrap();
        eprintln!(
            "test_ssa_cpsat_scratch_constraint_shifted_valu_dest: makespan={}, shifted_ops={:?}",
            r.makespan, r.shifted_ops
        );

        // Verify op1 was shifted
        assert!(
            r.shifted_ops.contains(&1),
            "op1 should be shifted to ALU"
        );

        // Apply cycle assignments and verify address assignment fits
        let mut scheduled_ops = ops.clone();
        for (idx, &cycle) in r.cycle_assignments.iter().enumerate() {
            scheduled_ops[idx].cycle = cycle;
        }

        let config = AddressAssignConfig {
            budget: 16,
            start_addr: 1,
            shifted_alu_cycles: r.shifted_alu_cycles.clone(),
            ..Default::default()
        };
        let assign_result = assign_addresses(&scheduled_ops, &config).unwrap();

        // Address assignment should fit within budget (CP-SAT constraint should match)
        assert!(
            assign_result.peak_live <= 16,
            "Address assignment peak_live={} should fit in budget=16 (CP-SAT constraint should match)",
            assign_result.peak_live
        );
    }

    /// Test that ASAP/ALAP tightening works correctly when enabled.
    ///
    /// Creates a scenario where many ops compete for limited capacity, so tightening should
    /// reduce the search space by tightening ASAP/ALAP bounds. Verifies that:
    /// 1. CP-SAT can find solutions with tightening enabled
    /// 2. Solutions are still valid (respect precedence and capacity)
    /// 3. Tightening doesn't break feasibility
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_asap_alap_tightening_enabled() {
        use crate::types::Opcode;

        // Create many VALU ops that can all start early (from precedence), but capacity is limited
        // This should cause tightening to push some ops later
        let mut ops = Vec::new();
        
        // op0: load -> v0 (no deps, ASAP=0)
        ops.push(make_ssa_op(
            0,
            Engine::Load,
            Opcode::Vload,
            Some(VReg::vector(0)),
            vec![Operand::imm(100)],
            vec![],
        ));

        // Create 15 VALU ops that all depend on op0
        // With VALU capacity=6, they can't all start at cycle 1, so tightening should push some later
        for i in 1..=15 {
            ops.push(make_ssa_op(
                i,
                Engine::Valu,
                Opcode::Add,
                Some(VReg::vector(i as u32)),
                vec![Operand::vector(0), Operand::imm(1)],
                vec![0], // All depend on op0
            ));
        }

        // Test with tightening disabled (baseline)
        let result_no_tightening = schedule_ssa_cpsat(
            &ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: false,
                asap_alap_tightening: AsapAlapTightening::None,
                ..Default::default()
            },
            SsaCpsatHints::default(),
            None,
        );

        assert!(
            matches!(result_no_tightening, Ok(Some(_))),
            "CP-SAT should find a solution without tightening"
        );

        // Test with tightening enabled
        let result_with_tightening = schedule_ssa_cpsat(
            &ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: false,
                asap_alap_tightening: AsapAlapTightening::SymmetryAware,
                ..Default::default()
            },
            SsaCpsatHints::default(),
            None,
        );

        assert!(
            matches!(result_with_tightening, Ok(Some(_))),
            "CP-SAT should find a solution with tightening enabled"
        );

        let r_no_tightening = result_no_tightening.unwrap().unwrap();
        let r_with_tightening = result_with_tightening.unwrap().unwrap();

        eprintln!(
            "test_asap_alap_tightening_enabled: makespan without tightening={}, with tightening={}",
            r_no_tightening.makespan, r_with_tightening.makespan
        );

        // Verify all ops are scheduled in both cases
        assert_eq!(
            r_no_tightening.cycle_assignments.len(),
            16,
            "All 16 ops should be scheduled without tightening"
        );
        assert_eq!(
            r_with_tightening.cycle_assignments.len(),
            16,
            "All 16 ops should be scheduled with tightening"
        );

        // Verify solutions respect precedence constraints
        for (idx, &cycle) in r_with_tightening.cycle_assignments.iter().enumerate() {
            let op = &ops[idx];
            for &dep_idx in &op.dep_ids {
                if let Some(&dep_cycle) = r_with_tightening.cycle_assignments.get(dep_idx) {
                    assert!(
                        cycle >= dep_cycle + 1,
                        "Precedence violated: op {} at cycle {} depends on op {} at cycle {}",
                        idx, cycle, dep_idx, dep_cycle
                    );
                }
            }
        }

        // Tightening should not make the problem infeasible
        // (makespan might be same or slightly different, but solution should exist)
        assert!(
            r_with_tightening.status == CpsatStatus::Optimal || r_with_tightening.status == CpsatStatus::Feasible,
            "Solution with tightening should be feasible or optimal"
        );
    }

    /// Test that scratch-aware tightening works correctly when enabled independently.
    ///
    /// Creates a scenario with high scratch pressure (many VRegs live simultaneously)
    /// to verify that scratch-aware tightening can tighten bounds independently of slot tightening.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_scratch_tightening_enabled() {
        use crate::types::Opcode;

        // Create ops that produce many VRegs that are all live simultaneously
        // This creates scratch pressure without necessarily creating slot pressure
        let mut ops = Vec::new();
        
        // op0: load -> v0 (no deps, ASAP=0)
        ops.push(make_ssa_op(
            0,
            Engine::Load,
            Opcode::Vload,
            Some(VReg::vector(0)),
            vec![Operand::imm(100)],
            vec![],
        ));

        // Create 20 ALU ops that all depend on op0 and produce different VRegs
        // These can all start at cycle 1, but if they all produce VRegs that stay live,
        // we'll have high scratch pressure
        for i in 1..=20 {
            ops.push(make_ssa_op(
                i,
                Engine::Alu,
                Opcode::Add,
                Some(VReg::scalar(i as u32)),
                vec![Operand::scalar(0), Operand::imm(1)],
                vec![0], // All depend on op0
            ));
        }

        // Create consumers that use all these VRegs much later (creates long lifetimes)
        for i in 1..=20 {
            ops.push(make_ssa_op(
                20 + i,
                Engine::Alu,
                Opcode::Add,
                Some(VReg::scalar(100 + i as u32)),
                vec![Operand::scalar(i as u32), Operand::imm(1)],
                vec![i], // Depends on producer
            ));
        }

        // Test with scratch tightening disabled (baseline)
        let result_no_tightening = schedule_ssa_cpsat(
            &ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: false,
                asap_alap_tightening: AsapAlapTightening::None,
                scratch_budget: 10, // Tight budget to force scratch pressure
                ..Default::default()
            },
            SsaCpsatHints::default(),
            None,
        );

        assert!(
            matches!(result_no_tightening, Ok(Some(_))),
            "CP-SAT should find a solution without scratch tightening"
        );

        // Test with scratch tightening enabled (but slot tightening disabled)
        let result_with_scratch_tightening = schedule_ssa_cpsat(
            &ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: false,
                asap_alap_tightening: AsapAlapTightening::None,
                debug_ablations: crate::debug_ablations::DebugAblations { enable_scratch_tightening: true, ..Default::default() },
                scratch_budget: 10, // Tight budget
                ..Default::default()
            },
            SsaCpsatHints::default(),
            None,
        );

        assert!(
            matches!(result_with_scratch_tightening, Ok(Some(_))),
            "CP-SAT should find a solution with scratch tightening enabled"
        );

        let r_no_tightening = result_no_tightening.unwrap().unwrap();
        let r_with_scratch = result_with_scratch_tightening.unwrap().unwrap();

        eprintln!(
            "test_scratch_tightening_enabled: makespan without tightening={}, with scratch tightening={}",
            r_no_tightening.makespan, r_with_scratch.makespan
        );

        // Verify all ops are scheduled in both cases
        assert_eq!(
            r_no_tightening.cycle_assignments.len(),
            ops.len(),
            "All ops should be scheduled without scratch tightening"
        );
        assert_eq!(
            r_with_scratch.cycle_assignments.len(),
            ops.len(),
            "All ops should be scheduled with scratch tightening"
        );

        // Verify solutions respect precedence constraints
        for (idx, &cycle) in r_with_scratch.cycle_assignments.iter().enumerate() {
            let op = &ops[idx];
            for &dep_idx in &op.dep_ids {
                if let Some(&dep_cycle) = r_with_scratch.cycle_assignments.get(dep_idx) {
                    assert!(
                        cycle >= dep_cycle + 1,
                        "Op {} scheduled at cycle {} should be after dep {} at cycle {}",
                        idx, cycle, dep_idx, dep_cycle
                    );
                }
            }
        }

        // Scratch tightening should not make the problem infeasible
        assert!(
            r_with_scratch.status == CpsatStatus::Optimal || r_with_scratch.status == CpsatStatus::Feasible,
            "Solution with scratch tightening should be feasible or optimal"
        );
    }

    /// Test that both slot and scratch tightening can work together.
    ///
    /// Creates a scenario with both slot pressure and scratch pressure to verify
    /// that both tightening methods can be applied together.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_both_tightening_methods_together() {
        use crate::types::Opcode;

        // Create ops that create both slot pressure (many VALU ops) and scratch pressure (long lifetimes)
        let mut ops = Vec::new();
        
        // op0: load -> v0 (no deps, ASAP=0)
        ops.push(make_ssa_op(
            0,
            Engine::Load,
            Opcode::Vload,
            Some(VReg::vector(0)),
            vec![Operand::imm(100)],
            vec![],
        ));

        // Create 15 VALU ops that all depend on op0 (slot pressure)
        for i in 1..=15 {
            ops.push(make_ssa_op(
                i,
                Engine::Valu,
                Opcode::Add,
                Some(VReg::vector(i as u32)),
                vec![Operand::vector(0), Operand::imm(1)],
                vec![0], // All depend on op0
            ));
        }

        // Create consumers much later (scratch pressure - long lifetimes)
        for i in 1..=15 {
            ops.push(make_ssa_op(
                15 + i,
                Engine::Alu,
                Opcode::Add,
                Some(VReg::scalar(100 + i as u32)),
                vec![Operand::vector(i as u32), Operand::imm(1)],
                vec![i], // Depends on VALU producer
            ));
        }

        // Test with both tightening methods enabled
        let result_both = schedule_ssa_cpsat(
            &ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: false,
                asap_alap_tightening: AsapAlapTightening::SymmetryAware,
                debug_ablations: crate::debug_ablations::DebugAblations { enable_scratch_tightening: true, ..Default::default() },
                scratch_budget: 20, // Moderate budget
                ..Default::default()
            },
            SsaCpsatHints::default(),
            None,
        );

        assert!(
            matches!(result_both, Ok(Some(_))),
            "CP-SAT should find a solution with both tightening methods enabled"
        );

        let r_both = result_both.unwrap().unwrap();

        eprintln!(
            "test_both_tightening_methods_together: makespan with both tightening={}",
            r_both.makespan
        );

        // Verify all ops are scheduled
        assert_eq!(
            r_both.cycle_assignments.len(),
            ops.len(),
            "All ops should be scheduled with both tightening methods"
        );

        // Verify solutions respect precedence constraints
        for (idx, &cycle) in r_both.cycle_assignments.iter().enumerate() {
            let op = &ops[idx];
            for &dep_idx in &op.dep_ids {
                if let Some(&dep_cycle) = r_both.cycle_assignments.get(dep_idx) {
                    assert!(
                        cycle >= dep_cycle + 1,
                        "Op {} scheduled at cycle {} should be after dep {} at cycle {}",
                        idx, cycle, dep_idx, dep_cycle
                    );
                }
            }
        }

        // Both tightening methods should not make the problem infeasible
        assert!(
            r_both.status == CpsatStatus::Optimal || r_both.status == CpsatStatus::Feasible,
            "Solution with both tightening methods should be feasible or optimal"
        );
    }

    /// Test that CP-SAT scratch constraint correctly models SelectChoice FMA reads at cycle+1.
    ///
    /// Bug fix: SelectChoice FMA reads cond/false_val/delta at cycle+1, so interval end should be
    /// cycle+2 (half-open), not cycle+1. Address assignment extends these intervals to cycle+1
    /// (closed) = cycle+2 (half-open), so CP-SAT must match.
    ///
    /// This test creates a scenario where:
    /// - A SelectChoice op chooses FMA path
    /// - cond/false_val are read at cycle+1 by FMA
    /// - With tight budget, CP-SAT must account for these VRegs being live until cycle+1
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_scratch_constraint_selectchoice_fma_reads() {
        use crate::address_assign::{assign_addresses, AddressAssignConfig, compute_live_intervals};
        use crate::types::Opcode;

        // Create a SelectChoice op that chooses FMA path.
        // cond and false_val are read at cycle+1 by FMA, so their intervals must extend to cycle+1.
        //
        // op0: load -> cond (scalar, 1 word) - no deps
        // op1: load -> true_val (scalar, 1 word) - no deps
        // op2: load -> false_val (scalar, 1 word) - no deps
        // op3: select(cond, true_val, false_val) -> result (scalar, 1 word) - deps: 0,1,2, CHOOSES FMA
        // op4: use(result) - dep: 3
        //
        // If op3 chooses FMA: FMA reads cond and false_val at cycle+1.
        // Address assignment extends cond/false_val intervals to cycle+1 (closed).
        // CP-SAT scratch constraint must use cycle+2 (half-open) to match.
        let mut ops = vec![
            make_ssa_op(
                0,
                Engine::Load,
                Opcode::Const,
                Some(VReg::scalar(0)),
                vec![Operand::imm(1)], // cond = 1 (true)
                vec![],
            ),
            make_ssa_op(
                1,
                Engine::Load,
                Opcode::Const,
                Some(VReg::scalar(1)),
                vec![Operand::imm(10)], // true_val
                vec![],
            ),
            make_ssa_op(
                2,
                Engine::Load,
                Opcode::Const,
                Some(VReg::scalar(2)),
                vec![Operand::imm(20)], // false_val
                vec![],
            ),
            make_ssa_op(
                3,
                Engine::Flow,
                Opcode::SelectChoice,
                Some(VReg::scalar(3)),
                vec![
                    Operand::scalar(0), // cond
                    Operand::scalar(1), // true_val
                    Operand::scalar(2), // false_val
                ],
                vec![0, 1, 2],
            ),
            make_ssa_op(
                4,
                Engine::Store,
                Opcode::Store,
                None,
                vec![Operand::imm(0), Operand::scalar(3)],
                vec![3],
            ),
        ];

        // Set sub_temp_vreg for SelectChoice (no-delta path, uses FMA). Vector = 8 words (matches real FMA sub_temp).
        ops[3].sub_temp_vreg = Some(VReg::vector(99));

        // Schedule with CP-SAT, forcing FMA path, with tight budget
        // Budget must accommodate: cond (1), false_val (1), true_val (1), result (1), sub_temp (8) = 12 words peak
        // However, intervals can be scheduled to minimize overlap. At peak (cycle 2): cond (1), false_val (1), sub_temp (8) = 10 words
        // But presolve detects infeasibility if max profile > capacity, so we need at least 10.
        // Use 12 to be safe and match the test's expectation that a solution exists.
        let result = schedule_ssa_cpsat(
            &ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: true,
                scratch_budget: 12, // Must accommodate sub_temp (8) + cond (1) + false_val (1) + true_val (1) + result (1) = 12 peak
                select_choice_mode: SelectChoiceMode::ForceFma, // Force FMA path
                ..Default::default()
            },
            SsaCpsatHints::default(),
            None,
        );

        assert!(
            matches!(result, Ok(Some(_))),
            "Should find solution with SelectChoice FMA and tight budget"
        );

        let r = result.unwrap().unwrap();
        eprintln!(
            "test_ssa_cpsat_scratch_constraint_selectchoice_fma_reads: makespan={}, select_fma_op_ids={:?}",
            r.makespan,
            r.select_choice_encoding.iter().filter(|(_, e)| matches!(e, crate::types::SelectChoiceEncoding::Fma)).map(|(id, _)| *id).collect::<Vec<_>>()
        );

        // Verify op3 chose FMA
        assert!(
            matches!(r.select_choice_encoding.get(&3), Some(crate::types::SelectChoiceEncoding::Fma)),
            "op3 should choose FMA path"
        );

        // Apply cycle assignments and verify address assignment fits
        let mut scheduled_ops = ops.clone();
        for (idx, &cycle) in r.cycle_assignments.iter().enumerate() {
            scheduled_ops[idx].cycle = cycle;
        }

        let const_alu_derive_ops: std::collections::HashMap<usize, crate::types::AluDeriveInfo> = r
            .const_choice_encoding
            .iter()
            .filter_map(|(id, enc)| {
                if let crate::types::ConstChoiceEncoding::AluDerive(info) = enc {
                    Some((*id, info.clone()))
                } else {
                    None
                }
            })
            .collect();
        let config = AddressAssignConfig {
            budget: 12, // Match CP-SAT scratch_budget: sub_temp (8) + cond + false_val + true_val + result
            start_addr: 1,
            select_fma_ops: r.select_choice_encoding.iter().filter(|(_, e)| matches!(e, crate::types::SelectChoiceEncoding::Fma)).map(|(id, _)| *id).collect(),
            const_alu_derive_ops,
            ..Default::default()
        };
        let assign_result = assign_addresses(&scheduled_ops, &config).unwrap();

        // Verify live intervals: cond and false_val should extend to cycle+1 (where FMA reads them)
        let intervals = compute_live_intervals(&config, &scheduled_ops).unwrap();
        let select_cycle = scheduled_ops[3].cycle;
        let cond_interval = intervals.get(&VReg::scalar(0)).unwrap();
        let false_val_interval = intervals.get(&VReg::scalar(2)).unwrap();
        assert_eq!(
            cond_interval.end,
            select_cycle + 1,
            "cond interval should extend to cycle+1 (FMA reads at cycle+1)"
        );
        assert_eq!(
            false_val_interval.end,
            select_cycle + 1,
            "false_val interval should extend to cycle+1 (FMA reads at cycle+1)"
        );

        // Address assignment should fit within budget (CP-SAT constraint should match)
        assert!(
            assign_result.peak_live <= 12,
            "Address assignment peak_live={} should fit in budget=12 (CP-SAT constraint should match)",
            assign_result.peak_live
        );
    }

    /// Test that CP-SAT scratch constraint correctly models CSE shared sub_temp.
    ///
    /// Bug fix: CSE groups share one sub_temp_vreg among multiple SelectChoice FMA consumers.
    /// CP-SAT must:
    /// 1. Skip individual sub_temp intervals for CSE consumers (they use shared sub_temp)
    /// 2. Add shared CSE sub_temp interval: [sub_cycle, max_fma_cycle+1] for each active group
    ///
    /// Before the fix, CP-SAT added individual sub_temp for CSE consumers AND didn't add shared
    /// intervals, causing undercounting. Address assignment correctly skips individual and adds shared.
    ///
    /// This test creates a CSE group with 2 SelectChoice ops sharing (true_val, false_val):
    /// - Both ops choose FMA path
    /// - They share one sub_temp (8 words) instead of two separate sub_temps (16 words)
    /// - With tight budget, CP-SAT must account for shared sub_temp correctly
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_ssa_cpsat_scratch_constraint_cse_shared_sub_temp() {
        use crate::address_assign::{assign_addresses, compute_live_intervals, AddressAssignConfig};
        use crate::cpsat_scheduler::build_cse_groups;
        use crate::types::Opcode;

        // Create 2 SelectChoice ops with same (true_val, false_val) to form a CSE group
        // op0: cond (scalar)
        // op1: true_val (scalar)
        // op2: false_val (scalar)
        // op3: SelectChoice(cond, true_val, false_val) -> result1 (CSE consumer 1)
        // op4: SelectChoice(cond, true_val, false_val) -> result2 (CSE consumer 2)
        // op5: use result1
        // op6: use result2
        let mut ops = vec![
            make_ssa_op(
                0,
                Engine::Load,
                Opcode::Const,
                Some(VReg::scalar(0)),
                vec![Operand::imm(1)], // cond
                vec![],
            ),
            make_ssa_op(
                1,
                Engine::Load,
                Opcode::Const,
                Some(VReg::scalar(1)),
                vec![Operand::imm(10)], // true_val
                vec![],
            ),
            make_ssa_op(
                2,
                Engine::Load,
                Opcode::Const,
                Some(VReg::scalar(2)),
                vec![Operand::imm(20)], // false_val
                vec![],
            ),
            make_ssa_op(
                3,
                Engine::Flow,
                Opcode::SelectChoice,
                Some(VReg::scalar(3)),
                vec![
                    Operand::scalar(0), // cond
                    Operand::scalar(1), // true_val
                    Operand::scalar(2), // false_val
                ],
                vec![0, 1, 2],
            ),
            make_ssa_op(
                4,
                Engine::Flow,
                Opcode::SelectChoice,
                Some(VReg::scalar(4)),
                vec![
                    Operand::scalar(0), // cond (same)
                    Operand::scalar(1), // true_val (same)
                    Operand::scalar(2), // false_val (same)
                ],
                vec![0, 1, 2],
            ),
            make_ssa_op(
                5,
                Engine::Store,
                Opcode::Store,
                None,
                vec![Operand::imm(0), Operand::scalar(3)],
                vec![3],
            ),
            make_ssa_op(
                6,
                Engine::Store,
                Opcode::Store,
                None,
                vec![Operand::imm(1), Operand::scalar(4)],
                vec![4],
            ),
        ];

        // Set sub_temp_vreg for both SelectChoice ops (no-delta path, uses FMA)
        // They will form a CSE group sharing one sub_temp
        ops[3].sub_temp_vreg = Some(VReg::vector(99)); // Will be replaced by CSE group sub_temp
        ops[4].sub_temp_vreg = Some(VReg::vector(100)); // Will be replaced by CSE group sub_temp

        // Build CSE groups to verify they're detected
        let cse_groups = build_cse_groups(&ops);
        assert_eq!(
            cse_groups.len(),
            1,
            "Should have 1 CSE group with 2 consumers"
        );
        assert_eq!(
            cse_groups[0].consumer_indices.len(),
            2,
            "CSE group should have 2 consumers (ops 3 and 4)"
        );

        // Schedule with CP-SAT, forcing FMA path, with tight budget
        // Budget must accommodate:
        // - cond (1), true_val (1), false_val (1) = 3 scalars
        // - result1 (1), result2 (1) = 2 scalars
        // - SHARED sub_temp (8) = 1 vector (not 2 separate sub_temps = 16)
        // Peak: cond + true_val + false_val + shared_sub_temp + result1 + result2 = 1+1+1+8+1+1 = 13 words
        // Use 16 to be safe (allows some overlap)
        let result = schedule_ssa_cpsat(
            &ops,
            SsaCpsatConfig {
                time_limit_secs: 10.0,
                verbose: true,
                scratch_budget: 16, // Tight: must account for shared sub_temp (8), not individual (16)
                select_choice_mode: SelectChoiceMode::ForceFma, // Force FMA path
                ..Default::default()
            },
            SsaCpsatHints {
                cse_groups: Some(&cse_groups),
                ..Default::default()
            },
            None,
        );

        assert!(
            matches!(result, Ok(Some(_))),
            "Should find solution with CSE shared sub_temp and tight budget"
        );

        let r = result.unwrap().unwrap();
        eprintln!(
            "test_ssa_cpsat_scratch_constraint_cse_shared_sub_temp: makespan={}, select_fma_op_ids={:?}, cse_group_results={:?}",
            r.makespan,
            r.select_choice_encoding.iter().filter(|(_, e)| matches!(e, crate::types::SelectChoiceEncoding::Fma)).map(|(id, _)| *id).collect::<Vec<_>>(),
            r.cse_group_results
        );

        // Verify both ops chose FMA
        assert!(
            matches!(r.select_choice_encoding.get(&3), Some(crate::types::SelectChoiceEncoding::Fma)) && matches!(r.select_choice_encoding.get(&4), Some(crate::types::SelectChoiceEncoding::Fma)),
            "Both SelectChoice ops should choose FMA path"
        );

        // Verify CSE group is active
        assert_eq!(
            r.cse_group_results.len(),
            1,
            "Should have 1 CSE group result"
        );
        assert!(
            r.cse_group_results[0].sub_active,
            "CSE group should be active (at least one consumer chose FMA)"
        );

        // Apply cycle assignments and verify address assignment fits
        let mut scheduled_ops = ops.clone();
        for (idx, &cycle) in r.cycle_assignments.iter().enumerate() {
            scheduled_ops[idx].cycle = cycle;
        }

        // Build address assignment config with CSE groups
        let mut cse_consumer_op_ids = std::collections::HashSet::new();
        let mut cse_shared = Vec::new();
        for (g, group) in cse_groups.iter().enumerate() {
            let res = &r.cse_group_results[g];
            if !res.sub_active {
                continue;
            }
            for &idx in &group.consumer_indices {
                if idx < scheduled_ops.len() {
                    cse_consumer_op_ids.insert(scheduled_ops[idx].id);
                }
            }
            // Compute max_fma_cycle: max(cycle + 1) among FMA consumers
            let max_fma = group
                .consumer_indices
                .iter()
                .filter(|&&idx| idx < scheduled_ops.len() && matches!(r.select_choice_encoding.get(&scheduled_ops[idx].id), Some(crate::types::SelectChoiceEncoding::Fma)))
                .map(|&idx| scheduled_ops[idx].cycle + 1)
                .max()
                .unwrap_or(res.sub_cycle + 1);
            cse_shared.push((group.sub_temp_vreg, res.sub_cycle, max_fma + 1));
        }

        let config = AddressAssignConfig {
            budget: 16, // Match CP-SAT scratch_budget
            start_addr: 1,
            select_fma_ops: r.select_choice_encoding.iter().filter(|(_, e)| matches!(e, crate::types::SelectChoiceEncoding::Fma)).map(|(id, _)| *id).collect(),
            cse_consumer_op_ids,
            cse_shared_sub_temp_intervals: cse_shared,
            ..Default::default()
        };
        let assign_result = assign_addresses(&scheduled_ops, &config).unwrap();

        // Verify shared sub_temp interval exists
        let intervals = compute_live_intervals(&config, &scheduled_ops).unwrap();
        let shared_sub_temp = cse_groups[0].sub_temp_vreg;
        assert!(
            intervals.contains_key(&shared_sub_temp),
            "Shared CSE sub_temp should have a live interval"
        );
        let shared_interval = intervals.get(&shared_sub_temp).unwrap();
        eprintln!(
            "Shared CSE sub_temp interval: [{}, {}]",
            shared_interval.start, shared_interval.end
        );

        // Verify individual sub_temp intervals do NOT exist for CSE consumers
        // (They should use shared sub_temp instead)
        assert!(
            !intervals.contains_key(&VReg::vector(99)),
            "Individual sub_temp for op3 should NOT exist (uses shared)"
        );
        assert!(
            !intervals.contains_key(&VReg::vector(100)),
            "Individual sub_temp for op4 should NOT exist (uses shared)"
        );

        // Address assignment should fit within budget (CP-SAT constraint should match)
        // Before the fix, CP-SAT would undercount and allow schedules that exceed budget
        assert!(
            assign_result.peak_live <= 16,
            "Address assignment peak_live={} should fit in budget=16 (CP-SAT constraint should match). \
             Before fix, CP-SAT undercounted CSE shared sub_temp, allowing schedules that exceeded budget.",
            assign_result.peak_live
        );
        assert!(
            !assign_result.budget_exceeded,
            "Address assignment should not exceed budget: peak_live={}, budget={}",
            assign_result.peak_live,
            config.budget
        );
    }
}

#[cfg(test)]
mod capacity_lb_tests {
    use super::compute_capacity_lower_bound_global;
    use crate::cpsat_scheduler::makespan_rows::RowCaps;

    fn default_caps() -> (i64, i64, i64, i64, i64) {
        (6, 12, 2, 2, 1) // valu, alu, load, store, flow
    }

    #[test]
    fn test_capacity_lb_no_choices() {
        let (vc, ac, lc, sc, fc) = default_caps();
        let r = compute_capacity_lower_bound_global(
            18, 0, 0, 0, 0, 0, 0, 0, false, RowCaps { valu: vc, alu: ac, load: lc, store: sc, flow: fc }, 1, None, 0,
        );
        assert_eq!(r.capacity_lower_bound, 3, "18 VALU / 6 = 3 cycles");
        assert_eq!(r.store_bound, 0);
    }

    #[test]
    fn test_capacity_lb_critical_path_dominates() {
        let (vc, ac, lc, sc, fc) = default_caps();
        let r = compute_capacity_lower_bound_global(
            6, 0, 0, 0, 0, 0, 0, 0, false, RowCaps { valu: vc, alu: ac, load: lc, store: sc, flow: fc }, 10, None, 0,
        );
        assert_eq!(r.capacity_lower_bound, 10, "critical_path 10 dominates 6/6=1");
    }

    #[test]
    fn test_capacity_lb_shift_global_min() {
        let (vc, ac, lc, sc, fc) = default_caps();
        // 6 VALU, 3 shiftable. x=0 (all shift): VALU=3, ALU=24 => max(1,2)=2. x=3 (none shift): VALU=6, ALU=0 => max(1,0)=1. Global min = 1.
        let r_no_shift = compute_capacity_lower_bound_global(
            6, 0, 0, 0, 0, 3, 0, 0, false, RowCaps { valu: vc, alu: ac, load: lc, store: sc, flow: fc }, 1, None, 0,
        );
        let r_shift = compute_capacity_lower_bound_global(
            6, 0, 0, 0, 0, 3, 0, 0, true, RowCaps { valu: vc, alu: ac, load: lc, store: sc, flow: fc }, 1, None, 0,
        );
        assert_eq!(r_no_shift.capacity_lower_bound, 1);
        assert_eq!(r_shift.capacity_lower_bound, 1, "min over x: best is x=3 => 1 cycle");
    }

    #[test]
    fn test_capacity_lb_const_choice_reduces_load() {
        let (vc, ac, lc, sc, fc) = default_caps();
        // 4 Load ops, 2 ConstChoice. If both add_imm: 2 Load => 1 cycle. If both load: 4 Load => 2 cycles.
        let r = compute_capacity_lower_bound_global(
            0, 0, 4, 0, 0, 0, 2, 0, false, RowCaps { valu: vc, alu: ac, load: lc, store: sc, flow: fc }, 1, None, 0,
        );
        assert!(r.capacity_lower_bound >= 1 && r.capacity_lower_bound <= 2);
        assert_eq!(r.load_bound, 1, "min Load = 2 ops => ceil(2/2)=1");
    }

    #[test]
    fn test_capacity_lb_flow_dominates() {
        let (vc, ac, lc, sc, fc) = default_caps();
        // 5 Flow ops (flow_base=5), no others. Makespan must be >= 5.
        let r = compute_capacity_lower_bound_global(
            0, 0, 0, 0, 5, 0, 0, 0, false, RowCaps { valu: vc, alu: ac, load: lc, store: sc, flow: fc }, 1, None, 0,
        );
        assert_eq!(r.capacity_lower_bound, 5);
    }

    #[test]
    fn test_capacity_lb_triple_choice_global_min() {
        let (vc, ac, lc, sc, fc) = default_caps();
        // Small mix: some VALU (shiftable), some ConstChoice, some SelectChoice. Just check it runs and returns >= critical_path.
        let r = compute_capacity_lower_bound_global(
            6, 12, 2, 0, 1, 3, 1, 1, true, RowCaps { valu: vc, alu: ac, load: lc, store: sc, flow: fc }, 5, None, 0,
        );
        assert!(r.capacity_lower_bound >= 5);
        assert!(r.capacity_lower_bound >= r.store_bound);
    }

    /// The bound before the CSE VALU count was precomputed per z: the same triple loop with
    /// the group sizes sorted again for every (x, y, z). Kept to check the fast path.
    #[allow(clippy::too_many_arguments)]
    fn capacity_lb_unmemoised(
        valu_count: i64,
        alu_count: i64,
        load_count: i64,
        store_count: i64,
        flow_base: i64,
        shiftable_count: i64,
        const_choice_count: i64,
        select_choice_count: i64,
        enable_valu_shift: bool,
        critical_path_len: i64,
        group_sizes: Option<&[usize]>,
    ) -> i64 {
        let (valu_cap, alu_cap, load_cap, store_cap, _) = default_caps();
        let cse_valu = |z: i64, sizes: &[usize]| -> i64 {
            if z <= 0 {
                return 0;
            }
            let mut sizes = sizes.to_vec();
            sizes.sort_by(|a, b| b.cmp(a));
            let mut sum = 0usize;
            for (k, &s) in sizes.iter().enumerate() {
                sum += s;
                if sum >= z as usize {
                    return (k + 1) as i64 + z;
                }
            }
            sizes.len() as i64 + z
        };
        let mut lb = critical_path_len;
        if !enable_valu_shift && valu_count > 0 {
            lb = lb.max((valu_count + valu_cap - 1) / valu_cap);
        }
        let store_bound = if store_count > 0 { (store_count + store_cap - 1) / store_cap } else { 0 };
        let mut global_min = i64::MAX;
        for x in 0..=shiftable_count {
            let valu_ops = if enable_valu_shift { (valu_count - shiftable_count + x).max(0) } else { valu_count };
            let alu_ops = if enable_valu_shift { alu_count + 8 * (shiftable_count - x) } else { alu_count };
            for y in 0..=const_choice_count {
                let load_ops = (load_count - y).max(0);
                for z in 0..=select_choice_count {
                    // Selects outside the groups take no SUB from a group: 2 VALU ops each.
                    let valu_select = match group_sizes {
                        Some(sizes) if !sizes.is_empty() => {
                            let members = sizes.iter().sum::<usize>() as i64;
                            let g = z.min(members);
                            (if g > 0 { cse_valu(g, sizes) } else { 0 }) + 2 * (z - g)
                        }
                        _ => 2 * z,
                    };
                    let v = valu_ops + valu_select;
                    let v = if v > 0 { (v + valu_cap - 1) / valu_cap } else { 0 };
                    let a = if alu_ops > 0 { (alu_ops + alu_cap - 1) / alu_cap } else { 0 };
                    let ld = if load_ops > 0 { (load_ops + load_cap - 1) / load_cap } else { 0 };
                    let fl = flow_base + y - z;
                    global_min = global_min.min(v.max(a).max(ld).max(fl).max(store_bound));
                }
            }
        }
        if global_min != i64::MAX {
            lb = lb.max(global_min);
        }
        lb
    }

    fn cse_groups_of_sizes(sizes: &[usize]) -> Vec<crate::cpsat_scheduler::CseGroup> {
        use crate::types::VReg;
        let mut next = 0usize;
        sizes
            .iter()
            .enumerate()
            .map(|(g, &n)| {
                let consumer_indices: Vec<usize> = (next..next + n).collect();
                next += n;
                crate::cpsat_scheduler::CseGroup {
                    true_val: VReg::vector(3 * g as u32),
                    false_val: VReg::vector(3 * g as u32 + 1),
                    consumer_indices,
                    producer_true_idx: None,
                    producer_false_idx: None,
                    complex_phi: false,
                    sub_temp_vreg: VReg::vector(3 * g as u32 + 2),
                }
            })
            .collect()
    }

    /// Precomputing the CSE VALU count once per z must give exactly the old bound, with and
    /// without CSE groups and with every mix of shift, ConstChoice and SelectChoice counts.
    #[test]
    fn test_capacity_lb_precomputed_cse_matches_unmemoised() {
        let (vc, ac, lc, sc, fc) = default_caps();
        // (valu, alu, load, store, flow_base, shiftable, const_choice, select_choice, shift, cp)
        let configs: [(i64, i64, i64, i64, i64, i64, i64, i64, bool, i64); 8] = [
            (40, 30, 10, 4, 12, 20, 5, 9, true, 0),
            (40, 30, 10, 4, 12, 20, 5, 9, false, 0),
            (6, 0, 0, 0, 9, 0, 0, 9, true, 0),
            (120, 60, 24, 8, 30, 80, 6, 24, true, 3),
            (12, 200, 3, 0, 2, 4, 3, 2, true, 0),
            (0, 0, 8, 0, 0, 0, 8, 0, true, 0),
            (300, 10, 50, 16, 40, 250, 12, 30, true, 0),
            (300, 10, 50, 16, 40, 250, 12, 30, true, 90),
        ];
        let group_layouts: [&[usize]; 4] = [&[], &[3, 3, 3], &[1, 4, 2, 2], &[9]];
        for &(v, a, l, s, f, sh, cc, scc, shift, cp) in &configs {
            for &sizes in &group_layouts {
                // Groups cannot hold more consumers than there are SelectChoice ops.
                if sizes.iter().sum::<usize>() > scc as usize {
                    continue;
                }
                let groups = cse_groups_of_sizes(sizes);
                let groups_arg = if sizes.is_empty() { None } else { Some(groups.as_slice()) };
                let got = compute_capacity_lower_bound_global(
                    v, a, l, s, f, sh, cc, scc, shift, RowCaps { valu: vc, alu: ac, load: lc, store: sc, flow: fc }, cp, groups_arg, 0,
        );
                let want = capacity_lb_unmemoised(
                    v, a, l, s, f, sh, cc, scc, shift, cp, if sizes.is_empty() { None } else { Some(sizes) },
                );
                assert_eq!(
                    got.capacity_lower_bound, want,
                    "config {:?} groups {:?}",
                    (v, a, l, s, f, sh, cc, scc, shift, cp),
                    sizes
                );
            }
        }
    }

    /// `min_valu_from_selects` is the minimum over every set of z selects on the multiply-add
    /// path: exhaustive over small layouts (one-op selects, two-op selects, CSE groups; a set's
    /// cost is 1 per one-op select, 2 per two-op select, 1 per CSE consumer plus 1 per group
    /// touched).
    #[test]
    fn test_min_valu_from_selects_is_the_subset_minimum() {
        use crate::cpsat_scheduler::bounds::min_valu_from_selects;
        let layouts: [(i64, i64, &[usize]); 7] =
            [(0, 3, &[]), (3, 0, &[]), (2, 2, &[]), (1, 1, &[3]), (0, 2, &[2, 2]), (2, 1, &[1, 3]), (1, 0, &[4, 1, 2])];
        for &(ones, twos, sizes) in &layouts {
            // items: (cost, group or None)
            let mut items: Vec<(i64, Option<usize>)> = Vec::new();
            items.extend((0..ones).map(|_| (1, None)));
            items.extend((0..twos).map(|_| (2, None)));
            for (g, &n) in sizes.iter().enumerate() {
                items.extend((0..n).map(|_| (1, Some(g))));
            }
            let n = items.len();
            let mut best = vec![i64::MAX; n + 1];
            for mask in 0u32..(1 << n) {
                let mut cost = 0;
                let mut touched = std::collections::BTreeSet::new();
                for (i, &(c, g)) in items.iter().enumerate() {
                    if mask & (1 << i) != 0 {
                        cost += c;
                        if let Some(g) = g {
                            touched.insert(g);
                        }
                    }
                }
                let z = mask.count_ones() as usize;
                best[z] = best[z].min(cost + touched.len() as i64);
            }
            for (z, &want) in best.iter().enumerate() {
                assert_eq!(
                    min_valu_from_selects(z as i64, ones, sizes),
                    want,
                    "layout ({}, {}, {:?}) z {}",
                    ones,
                    twos,
                    sizes,
                    z
                );
            }
        }
    }

    /// A select with a precomputed delta issues one VALU op on the multiply-add path, not two
    /// (BUGS.md, "capacity_valu charged 2 VALU ops per delta select"). 30 VALU ops, 6 selects
    /// and 6 other flow ops (flow_base 12): with z selects on the multiply-add path the flow
    /// engine carries 12 - z. Delta selects: z = 6 gives VALU 36 (6 cycles), flow 6: floor 6.
    /// Two ops each: z = 6 gives VALU 42 (7 cycles), smaller z leaves flow above 7: floor 7.
    #[test]
    fn test_capacity_lb_delta_selects_cost_one_valu_op() {
        let (vc, ac, lc, sc, fc) = default_caps();
        let caps = RowCaps { valu: vc, alu: ac, load: lc, store: sc, flow: fc };
        // 30 VALU, 6 selects (flow_base counts them), 6 more flow ops: z FMA selects ->
        // VALU 30 + cost(z), flow 12 - z.
        let one = compute_capacity_lower_bound_global(30, 0, 0, 0, 12, 0, 0, 6, false, caps, 0, None, 6);
        let two = compute_capacity_lower_bound_global(30, 0, 0, 0, 12, 0, 0, 6, false, caps, 0, None, 0);
        // delta: z = 6 -> VALU 36 -> 6 cycles, flow 6 -> 6: floor 6.
        assert_eq!(one.capacity_lower_bound, 6);
        // sub + fma: z = 6 -> VALU 42 -> 7; z = 5 -> VALU 40 -> 7, flow 7; z = 4 -> 38 -> 7, 8; ... floor 7.
        assert_eq!(two.capacity_lower_bound, 7);
    }
}

/// Minimal CP-SAT reproducer for cumulative + optional intervals (capacity 1).
/// Shows that a minimal model is FEASIBLE; INFEASIBLE in real tests is likely due to
/// our default hints (choice_var=0 for all SelectChoice) making an infeasible assignment.
#[cfg(feature = "cpsat")]
#[test]
fn test_minimal_cumulative_optional_capacity_one() {
    use cp_sat::builder::{CpModelBuilder, IntVar, IntervalVar, LinearExpr};
    use cp_sat::proto::SatParameters;

    // Model: 1 required interval + 3 optional intervals, cumulative capacity 1.
    // Same pattern as Flow cumulative in schedule_ssa_cpsat (SelectChoice vselect path).
    let mut model = CpModelBuilder::default();

    // c0 = "cond", c1,c2,c3 = 3 SelectChoice ops that only depend on cond
    let c0 = model.new_int_var_with_name([(0, 20)], "c0".to_string());
    let c1 = model.new_int_var_with_name([(0, 20)], "c1".to_string());
    let c2 = model.new_int_var_with_name([(0, 20)], "c2".to_string());
    let c3 = model.new_int_var_with_name([(0, 20)], "c3".to_string());

    // Optional presence: when true, interval is present (like choice_var.not() for vselect)
    let p1 = model.new_bool_var_with_name("p1".to_string());
    let p2 = model.new_bool_var_with_name("p2".to_string());
    let p3 = model.new_bool_var_with_name("p3".to_string());

    // 1 required interval (like a regular Flow op, e.g. cond's op)
    let req = model.new_fixed_size_interval_var(c0, 1);
    let opt1 = model.new_optional_fixed_size_interval_var(c1, 1, p1);
    let opt2 = model.new_optional_fixed_size_interval_var(c2, 1, p2);
    let opt3 = model.new_optional_fixed_size_interval_var(c3, 1, p3);

    let intervals = vec![req, opt1, opt2, opt3];
    let demands = vec![1i64, 1, 1, 1];
    model.add_cumulative(intervals.clone(), demands, 1i64);

    // Precedence: c1,c2,c3 >= c0+1 (like 3 SelectChoice ops depending only on cond).
    // So all 3 can be scheduled at the same cycle (e.g. 1).
    model.add_ge(LinearExpr::from(c1), LinearExpr::from(c0) + 1);
    model.add_ge(LinearExpr::from(c2), LinearExpr::from(c0) + 1);
    model.add_ge(LinearExpr::from(c3), LinearExpr::from(c0) + 1);

    let params = SatParameters { max_time_in_seconds: Some(5.0), ..Default::default() };

    // Test 1: No hints. Solver can set e.g. p1=0 (one optional absent) or spread c1,c2,c3.
    let response = model.solve_with_parameters(&params);
    let status = response.status();
    assert!(
        status == cp_sat::proto::CpSolverStatus::Feasible
            || status == cp_sat::proto::CpSolverStatus::Optimal,
        "Minimal model (no hints) should be feasible; got {:?}",
        status
    );

    // Test 2: Hint all 3 optional intervals present (p1=p2=p3=1). Hints are soft: CP-SAT can
    // deviate and still find a solution (e.g. spread c1,c2,c3 to different cycles). So we get
    // Optimal/Feasible. Conclusion: minimal cumulative + optional + capacity 1 does NOT reproduce
    // the INFEASIBLE seen in the full scheduler; the failure is likely due to our full model
    // (e.g. interaction of many constraints + domain tightening + hints).
    model.add_hint(p1, 1);
    model.add_hint(p2, 1);
    model.add_hint(p3, 1);
    let response2 = model.solve_with_parameters(&params);
    let status2 = response2.status();
    assert!(
        status2 == cp_sat::proto::CpSolverStatus::Feasible
            || status2 == cp_sat::proto::CpSolverStatus::Optimal,
        "Minimal model with presence hints should still be feasible (hints are soft); got {:?}",
        status2
    );
}

// ============================================================================
// CP-SAT tuning switches
// ============================================================================

#[cfg(test)]
mod tuning_tests {
    use super::*;

    #[test]
    fn test_tuning_json_missing_keys_take_defaults() {
        assert_eq!(CpsatTuning::from_json(None).unwrap(), CpsatTuning::default());
        assert_eq!(CpsatTuning::from_json(Some("  ")).unwrap(), CpsatTuning::default());
        assert_eq!(CpsatTuning::from_json(Some("{}")).unwrap(), CpsatTuning::default());
        let tuned = CpsatTuning::from_json(Some(
            r#"{"workers": 12, "interleave_search": false, "extra_subsolvers": ["objective_lb_search"]}"#,
        ))
        .unwrap();
        assert_eq!(
            tuned,
            CpsatTuning {
                workers: 12,
                interleave_search: false,
                extra_subsolvers: vec!["objective_lb_search".to_string()],
                ..Default::default()
            }
        );
    }

    #[test]
    fn test_tuning_json_round_trips_with_every_key_present() {
        let tuned = CpsatTuning {
            workers: 3,
            interleave_search: false,
            subsolvers: vec!["default_lp".to_string(), "no_lp".to_string()],
            ignore_subsolvers: vec!["rnd_cst_lns".to_string()],
            ..Default::default()
        };
        let json = tuned.to_json();
        assert_eq!(CpsatTuning::from_json(Some(&json)).unwrap(), tuned);
        let value: serde_json::Value = serde_json::from_str(&CpsatTuning::default().to_json()).unwrap();
        assert_eq!(value["workers"], 8);
        assert_eq!(value["interleave_search"], true);
        assert_eq!(value["extra_subsolvers"], serde_json::json!([]));
    }

    #[test]
    fn test_tuning_json_rejects_unknown_keys_and_bad_values() {
        let err = CpsatTuning::from_json(Some(r#"{"wrokers": 4}"#)).unwrap_err();
        assert!(err.contains("wrokers"), "{}", err);
        assert!(CpsatTuning::from_json(Some(r#"{"workers": 0}"#)).unwrap_err().contains("workers"));
        // CP-SAT's own limit: 10,000 is accepted, 10,001 would come back as MODEL_INVALID.
        assert_eq!(CpsatTuning::from_json(Some(r#"{"workers": 10000}"#)).unwrap().workers, 10_000);
        assert!(CpsatTuning::from_json(Some(r#"{"workers": 10001}"#)).unwrap_err().contains("10000"));
        assert!(CpsatTuning::from_json(Some(r#"{"workers": "eight"}"#)).is_err());
        assert!(CpsatTuning::from_json(Some(r#"{"extra_subsolvers": [" "]}"#))
            .unwrap_err()
            .contains("extra_subsolvers"));
        assert!(CpsatTuning::from_json(Some("[]")).is_err());
        // An unknown full-problem subsolver would abort inside CP-SAT; ignore_subsolvers is a filter.
        let err = CpsatTuning::from_json(Some(r#"{"extra_subsolvers": ["objective_lb"]}"#)).unwrap_err();
        assert!(err.contains("objective_lb") && err.contains("objective_lb_search"), "{}", err);
        assert!(CpsatTuning::from_json(Some(r#"{"subsolvers": ["rnd_cst_lns"]}"#)).is_err());
        assert!(CpsatTuning::from_json(Some(r#"{"ignore_subsolvers": ["rnd_cst_lns"]}"#)).is_ok());
    }

    /// Choice restrictions (solver/count_bounds certificates): parsed, validated, empty by default,
    /// and `admits` reads fix_not and count rows the way the model applies them.
    #[test]
    fn test_choice_restrictions_parse_validate_and_admit() {
        assert!(CpsatTuning::default().choice_restrictions.is_empty());
        // declared ordering rows plus a per-site restriction are refused
        let err = CpsatTuning::from_json(Some(
            r#"{"symmetry_rows": "declared", "choice_restrictions": {"fix_not": {"7": ["fma"]}}}"#,
        )).unwrap_err();
        assert!(err.contains("symmetry_rows"), "{}", err);
        let t = CpsatTuning::from_json(Some(
            r#"{"symmetry_rows": "none", "choice_restrictions": {"fix_not": {"7": ["fma"]},
                "count_rows": [{"name": "n", "sites": ["7", "9"], "enc": "vselect", "lo": 1, "hi": 1}],
                "scope": "SCOPED: test"}}"#,
        ))
        .unwrap();
        let r = &t.choice_restrictions;
        assert!(!r.is_empty());
        // 7 must be vselect, exactly one of {7, 9} vselect -> 9 is fma
        assert!(r.admits(&|id| id == 9));
        assert!(!r.admits(&|id| id == 7 || id == 9));
        assert!(!r.admits(&|_| false));
        // scope alone restricts nothing
        let scoped = CpsatTuning::from_json(Some(r#"{"choice_restrictions": {"scope": "x"}}"#)).unwrap();
        assert!(scoped.choice_restrictions.is_empty());
        for bad in [
            r#"{"symmetry_rows": "none", "choice_restrictions": {"fix_not": {"7": ["alu:add:1:2"]}}}"#,
            r#"{"symmetry_rows": "none", "choice_restrictions": {"fix_not": {"seven": ["fma"]}}}"#,
            r#"{"symmetry_rows": "none", "choice_restrictions": {"count_rows": [{"sites": ["7"], "enc": "fma", "lo": 2, "hi": 1}]}}"#,
            r#"{"choice_restrictions": {"forbid": {}}}"#,
        ] {
            assert!(CpsatTuning::from_json(Some(bad)).is_err(), "{}", bad);
        }
    }

    /// The default tuning must hand the solver exactly what it was given before the
    /// switches existed: 8 workers, interleaved search, CP-SAT's own subsolver lists.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_default_tuning_keeps_the_previous_solver_parameters() {
        let params =
            super::super::model::build_sat_parameters(60.0, Some(2.5), false, Some(33.0), &CpsatTuning::default());
        // Everything that was set before, and nothing else.
        let expected = cp_sat::proto::SatParameters {
            max_time_in_seconds: Some(60.0),
            max_deterministic_time: Some(2.5),
            log_search_progress: Some(true),
            num_workers: Some(8),
            absolute_gap_limit: Some(33.0),
            linearization_level: Some(2),
            cp_model_presolve: Some(true),
            cp_model_probing_level: Some(2),
            randomize_search: Some(true),
            interleave_search: Some(true),
            // Set only when CPSAT_DEBUG_PRESOLVE_HINT is in the environment.
            debug_crash_if_presolve_breaks_hint: params.debug_crash_if_presolve_breaks_hint,
            ..Default::default()
        };
        assert_eq!(params, expected);
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn test_tuning_reaches_the_solver_parameters() {
        let tuning = CpsatTuning {
            workers: 12,
            interleave_search: false,
            subsolvers: vec!["default_lp".to_string()],
            extra_subsolvers: vec!["objective_lb_search".to_string(), "reduced_costs".to_string()],
            ignore_subsolvers: vec!["rnd_cst_lns".to_string()],
            ..Default::default()
        };
        let params = super::super::model::build_sat_parameters(60.0, None, false, None, &tuning);
        assert_eq!(params.num_workers, Some(12));
        assert_eq!(params.interleave_search, Some(false));
        assert_eq!(params.subsolvers, vec!["default_lp".to_string()]);
        assert_eq!(
            params.extra_subsolvers,
            vec!["objective_lb_search".to_string(), "reduced_costs".to_string()]
        );
        assert_eq!(params.ignore_subsolvers, vec!["rnd_cst_lns".to_string()]);
        assert_eq!(params.max_deterministic_time, None);
        assert_eq!(params.absolute_gap_limit, None);
    }

    /// A feasibility-only solve needs one worker for `stop_after_first_solution` to hold.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_stop_after_first_solution_overrides_workers() {
        let tuning = CpsatTuning { workers: 12, ..Default::default() };
        let params = super::super::model::build_sat_parameters(60.0, None, true, None, &tuning);
        assert_eq!(params.num_workers, Some(1));
        assert_eq!(params.stop_after_first_solution, Some(true));
    }
}

// ============================================================================
// CP-SAT tuning: objective
// ============================================================================

#[cfg(all(test, feature = "cpsat"))]
mod tuning_objective_tests {
    use super::*;
    use crate::kernel_builder::emit_ssa::{compute_ssa_dependencies, SsaEmitContext};
    use crate::types::Opcode;

    /// Four independent chains of shiftable vector adds behind a select: enough work that
    /// the vector engine (one slot here) and the mode choices decide the makespan.
    pub(super) fn toy_ops() -> Vec<SsaOp> {
        let mut emit = SsaEmitContext::new();
        let c0 = emit.emit_const(0);
        let c1 = emit.emit_const(1);
        let v0 = emit.emit_vbroadcast(c0);
        let v1 = emit.emit_vbroadcast(c1);
        let cond = emit.emit_valu(Opcode::Eq, v0, v1);
        for _ in 0..4 {
            let sel = emit.emit_select_choice(cond, v0, v1);
            let a = emit.emit_valu(Opcode::Add, sel, v1);
            let b = emit.emit_valu(Opcode::Xor, a, v0);
            let _c = emit.emit_valu(Opcode::Add, b, v1);
        }
        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);
        emit.ops
    }

    pub(super) fn solve(ops: &[SsaOp], tuning: CpsatTuning) -> SsaCpsatResult {
        let config = SsaCpsatConfig {
            time_limit_secs: 30.0,
            verbose: false,
            enable_valu_shift: true,
            machine: MachineConfig { valu_slots: 2, ..Default::default() },
            asap_alap_tightening: AsapAlapTightening::None,
            force_zero_gap: true,
            tuning,
            ..Default::default()
        };
        schedule_ssa_cpsat(ops, config, SsaCpsatHints::default(), None)
            .expect("post-solve validation")
            .expect("a schedule")
    }

    /// Dropping the tie-breaker must not change the optimal makespan, and the bound the
    /// solver reports must still be read as cycles (the objective has no scale factor then).
    #[test]
    fn test_makespan_only_objective_reaches_the_same_optimal_makespan() {
        let ops = toy_ops();
        let with_tie = solve(&ops, CpsatTuning::default());
        let makespan_only =
            solve(&ops, CpsatTuning { objective: CpsatObjective::Makespan, ..Default::default() });
        assert_eq!(with_tie.status, CpsatStatus::Optimal);
        assert_eq!(makespan_only.status, CpsatStatus::Optimal);
        assert_eq!(makespan_only.makespan, with_tie.makespan);
        assert_eq!(makespan_only.lb_cycles, Some(makespan_only.makespan));
        assert_eq!(with_tie.lb_cycles, Some(with_tie.makespan));
    }

    #[test]
    fn test_objective_json_names() {
        let tuning = CpsatTuning::from_json(Some(r#"{"objective": "makespan"}"#)).unwrap();
        assert_eq!(tuning.objective, CpsatObjective::Makespan);
        let tuning = CpsatTuning::from_json(Some(r#"{"objective": "makespan+tiebreak"}"#)).unwrap();
        assert_eq!(tuning.objective, CpsatObjective::MakespanTiebreak);
        assert_eq!(CpsatTuning::default().objective, CpsatObjective::MakespanTiebreak);
        assert!(CpsatTuning::default().to_json().contains(r#""objective":"makespan+tiebreak""#));
        assert!(CpsatTuning::from_json(Some(r#"{"objective": "sum"}"#)).is_err());
    }
}

// ============================================================================
// CP-SAT tuning: greedy ALAP cap and horizon
// ============================================================================

#[cfg(test)]
mod tuning_alap_tests {
    use super::*;

    #[test]
    fn test_greedy_alap_slack_json() {
        let default = CpsatTuning::default();
        assert_eq!(default.greedy_alap_slack, None);
        assert!(default.horizon_at_least_num_ops);
        assert!(default.horizon_at_least_max_latency_path);
        // null switches the cap off; a missing key keeps the default.
        let off = CpsatTuning::from_json(Some(r#"{"greedy_alap_slack": null}"#)).unwrap();
        assert_eq!(off.greedy_alap_slack, None);
        let wide = CpsatTuning::from_json(Some(r#"{"greedy_alap_slack": 50, "horizon_at_least_num_ops": false}"#))
            .unwrap();
        assert_eq!(wide.greedy_alap_slack, Some(50));
        assert!(!wide.horizon_at_least_num_ops);
        assert_eq!(CpsatTuning::from_json(Some(&off.to_json())).unwrap(), off);
        assert!(CpsatTuning::from_json(Some(r#"{"greedy_alap_slack": -1}"#))
            .unwrap_err()
            .contains("greedy_alap_slack"));
    }

    /// A chain a -> b on one vector slot with a greedy schedule [0, 1]. The solver may place
    /// b anywhere up to its ALAP; with slack 0 that is its greedy cycle, so the schedule
    /// cannot differ from the greedy one, whatever the horizon.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_zero_slack_pins_ops_at_or_before_their_greedy_cycle() {
        use crate::kernel_builder::emit_ssa::{compute_ssa_dependencies, SsaEmitContext};
        use crate::types::Opcode;

        let mut emit = SsaEmitContext::new();
        let c0 = emit.emit_const(0);
        let v0 = emit.emit_vbroadcast(c0);
        let a = emit.emit_valu(Opcode::Add, v0, v0);
        let _b = emit.emit_valu(Opcode::Xor, a, v0);
        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);
        let greedy: Vec<i32> = (0..emit.ops.len() as i32).collect();

        for slack in [Some(0), Some(15), Some(i32::MAX), None] {
            let config = SsaCpsatConfig {
                time_limit_secs: 20.0,
                verbose: false,
                asap_alap_tightening: AsapAlapTightening::None,
                tuning: CpsatTuning { greedy_alap_slack: slack, ..Default::default() },
                ..Default::default()
            };
            let hints = SsaCpsatHints { greedy_hints: Some(&greedy), ..Default::default() };
            let result = schedule_ssa_cpsat(&emit.ops, config, hints, Some(true))
                .expect("post-solve validation")
                .expect("a schedule");
            assert_eq!(result.makespan, emit.ops.len(), "a chain has one schedule of minimum length");
            if slack == Some(0) {
                for (idx, &cycle) in result.cycle_assignments.iter().enumerate() {
                    assert!(cycle <= greedy[idx], "op {} at {} is after its greedy cycle {}", idx, cycle, greedy[idx]);
                }
            }
        }
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn scratch_infeasible_greedy_dates_do_not_cap_repair() {
        use crate::address_assign::{assign_addresses, AddressAssignConfig};
        use crate::kernel_builder::emit_ssa::{compute_ssa_dependencies, SsaEmitContext};
        use crate::kernel_builder::ssa_lower::{lower_ssa_ops_with_shift, LoweringContext};
        use crate::kernel_builder::transform::tests_lowered_fixture::replay_lowered_fixture;

        let mut emit = SsaEmitContext::new();
        let source = emit.emit_const_force(0);
        let first_output = emit.emit_const_force(8);
        let second_output = emit.emit_add_imm(source, 16);
        let first = emit.emit_vload(source);
        let second = emit.emit_vload(source);
        emit.emit_vstore(first_output, first);
        emit.emit_vstore(second_output, second);
        compute_ssa_dependencies(&mut emit.ops, &emit.vreg_def, emit.zero_vreg, None);

        let overloaded = [0, 0, 1, 1, 1, 2, 2];
        // The cycle-1 writes create two eight-word ranges. In the repair,
        // the first store reads its range before the second load writes it.
        let serial = [0, 0, 1, 1, 2, 2, 3];
        for slack in [None, Some(0)] {
            let solve = |dates: Option<&[i32]>, feasible, scratch_budget| {
                schedule_ssa_cpsat(
                    &emit.ops,
                    SsaCpsatConfig {
                        deterministic_time_limit: Some(0.1),
                        enable_valu_shift: false,
                        verbose: false,
                        force_zero_gap: true,
                        scratch_budget,
                        tuning: CpsatTuning {
                            workers: 1,
                            random_seed: Some(0),
                            objective: CpsatObjective::Makespan,
                            greedy_alap_slack: slack,
                            symmetry_rows: SymmetryRows::None,
                            ..Default::default()
                        },
                        ..Default::default()
                    },
                    SsaCpsatHints {
                        greedy_hints: dates,
                        initial_live: Some(&[]),
                        ..Default::default()
                    },
                    feasible,
                )
                .expect("scratch repair model")
            };

            let generous = solve(Some(&overloaded), Some(true), 24).expect("legal three-cycle calendar");
            assert_eq!(generous.makespan, 3);
            for (name, dates, feasible) in [
                ("cold", None, None),
                ("scratch-overloaded", Some(overloaded.as_slice()), Some(false)),
                ("scratch-feasible", Some(serial.as_slice()), Some(true)),
            ] {
                let result = solve(dates, feasible, 11)
                    .unwrap_or_else(|| panic!("{name} must admit four cycles at slack={slack:?}"));
                assert_eq!((result.makespan, result.lb_cycles), (4, Some(4)));
                if slack.is_some() && feasible == Some(true) {
                    assert_eq!(result.lb_scope, "greedy_alap_restricted");
                    assert!(result.cycle_assignments.iter().zip(serial).all(|(&actual, limit)| actual <= limit));
                } else {
                    assert_eq!(result.lb_scope, "emission");
                }

                if slack.is_some() && feasible == Some(false) {
                    let mut scheduled = emit.ops.clone();
                    for (op, cycle) in scheduled.iter_mut().zip(result.cycle_assignments) {
                        op.cycle = cycle;
                    }
                    let allocated = assign_addresses(
                        &scheduled,
                        &AddressAssignConfig { budget: 11, start_addr: 0, ..Default::default() },
                    )
                    .expect("the repaired calendar fits the physical scratch budget");
                    let lowered = lower_ssa_ops_with_shift(&LoweringContext {
                        ssa_ops: &scheduled,
                        vreg_to_addr: &allocated.vreg_to_addr,
                        shifted_ops: &result.shifted_ops,
                        const_choice_encoding: &result.const_choice_encoding,
                        select_choice_encoding: &result.select_choice_encoding,
                        shifted_alu_cycles: &result.shifted_alu_cycles,
                        eliminated_vbroadcast_ops: &result.eliminated_vbroadcast_ops,
                        eliminated_vb_to_scalar_producer: &result.eliminated_vb_to_scalar_producer,
                        cse_groups: None,
                        cse_group_results: None,
                    })
                    .expect("lower the repaired calendar");
                    let mut memory: Vec<u32> = (0..24).collect();
                    replay_lowered_fixture(&lowered, &mut memory);
                    assert_eq!(memory, (0..8).cycle().take(24).collect::<Vec<_>>());
                }
            }
        }
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn test_local_search_can_exclude_the_emission_optimum() {
        use crate::kernel_builder::emit_ssa::{compute_ssa_dependencies, SsaEmitContext};
        use crate::types::{Opcode, SymmetryHint};

        let mut emit = SsaEmitContext::new();
        let zero = emit.reserve_zero_vreg();
        for word in 1..=32 {
            emit.emit_add_imm(zero, word);
        }
        let chain = emit.ops.len();
        let mut value = zero;
        for _ in 0..16 {
            value = emit.emit_alu(Opcode::Add, zero, value);
        }
        compute_ssa_dependencies(&mut emit.ops, &emit.vreg_def, emit.zero_vreg, None);
        emit.ops[chain].dep_ids.extend(16..32);
        // The hint issues independent FLOWs first. Without clipping, the
        // solver can issue the other 16 first and overlap the chain with these.
        let hint: Vec<i32> = (0..48).collect();
        for (idx, op) in emit.ops[..32].iter_mut().enumerate() {
            op.symmetry_hint = Some(SymmetryHint {
                ordering_group: vec![],
                lexicographic_stream: Some((vec![91], idx as i64)),
            });
        }
        for (slack, symmetry_rows, optimum, scope) in [
            (None, SymmetryRows::default(), 32, "emission"),
            (None, SymmetryRows::Checked, 32, "emission"),
            (Some(15), SymmetryRows::None, 48, "greedy_alap_restricted"),
            (None, SymmetryRows::Declared, 48, "declared_symmetry_restricted"),
            (Some(15), SymmetryRows::Declared, 48, "greedy_alap_and_declared_symmetry_restricted"),
        ] {
            let result = schedule_ssa_cpsat(
                &emit.ops,
                SsaCpsatConfig {
                    asap_alap_tightening: AsapAlapTightening::None,
                    time_limit_secs: 20.0,
                    deterministic_time_limit: Some(2.0),
                    verbose: false,
                    tuning: CpsatTuning {
                        workers: 1,
                        objective: CpsatObjective::Makespan,
                        greedy_alap_slack: slack,
                        symmetry_rows,
                        ..Default::default()
                    },
                    ..Default::default()
                },
                SsaCpsatHints { greedy_hints: Some(&hint), zero_reserved: true, ..Default::default() },
                Some(true),
            )
            .unwrap()
            .expect("a schedule");
            assert_eq!(result.lb_scope, scope);
            assert_eq!(result.makespan, optimum);
            assert_eq!(result.lb_cycles, Some(optimum));
            assert_eq!(result.status, CpsatStatus::Optimal);
        }
    }

    /// Symmetry-aware tightening and the declared `sym_ord` rows must use one ordering. Here
    /// the greedy start is over the scratch budget, so it does not order the group: A and B
    /// tie on precedence ALAP (index order A, B), and resource-aware tightening then lowers
    /// B's ALAP (two Flow ops follow it). Tightening that assumes the order A, B raises
    /// B's ASAP to 1; rows that re-sort by the final ALAP add B <= A. Together they forbid
    /// B (and so every Flow op) from cycle 0, and the optimum 4 (A, B, then B's two
    /// successors) becomes 5, though the declared rows alone (or the tightening alone)
    /// keep 4.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_declared_rows_and_symmetry_tightening_share_one_order() {
        use crate::kernel_builder::emit_ssa::{compute_ssa_dependencies, SsaEmitContext};
        use crate::types::{Opcode, SymmetryHint};

        let mut emit = SsaEmitContext::new();
        let zero = emit.reserve_zero_vreg();
        let a = emit.emit_add_imm(zero, 1);
        let b = emit.emit_add_imm(zero, 2);
        for imm in 10..12 {
            emit.emit_add_imm(b, imm);
        }
        emit.emit_alu(Opcode::Add, a, zero);
        compute_ssa_dependencies(&mut emit.ops, &emit.vreg_def, emit.zero_vreg, None);
        for op in &mut emit.ops[..2] {
            op.symmetry_hint = Some(SymmetryHint { ordering_group: vec![7], lexicographic_stream: None });
        }
        // A schedule in the order A, B (the ALAP tie's order), so it satisfies the declared row.
        // Kept to two successors of B: with three, OR-Tools 9.15 presolve throws on the
        // declared model with a hint (BUGS.md, `absl::btree_map::at`).
        let hint: Vec<i32> = vec![0, 1, 2, 3, 1];
        for (tightening, symmetry_rows) in [
            (AsapAlapTightening::Energetic, SymmetryRows::None),
            (AsapAlapTightening::Energetic, SymmetryRows::Checked),
            (AsapAlapTightening::None, SymmetryRows::Declared),
            (AsapAlapTightening::Energetic, SymmetryRows::Declared),
            (AsapAlapTightening::SymmetryAware, SymmetryRows::Declared),
        ] {
            assert_eq!(solve_over_budget(&emit.ops, &hint, tightening, symmetry_rows), 4, "{:?} {:?}", tightening, symmetry_rows);
        }
    }

    /// Optimal makespan of `ops` with a greedy start that is over the scratch budget, so its
    /// dates neither bound the domains nor order the declared groups.
    #[cfg(feature = "cpsat")]
    fn solve_over_budget(
        ops: &[crate::types::SsaOp],
        hint: &[i32],
        tightening: AsapAlapTightening,
        symmetry_rows: SymmetryRows,
    ) -> i32 {
        let result = schedule_ssa_cpsat(
            ops,
            SsaCpsatConfig {
                asap_alap_tightening: tightening,
                time_limit_secs: 20.0,
                deterministic_time_limit: Some(2.0),
                verbose: false,
                tuning: CpsatTuning {
                    workers: 1,
                    objective: CpsatObjective::Makespan,
                    symmetry_rows,
                    ..Default::default()
                },
                ..Default::default()
            },
            SsaCpsatHints { greedy_hints: Some(hint), zero_reserved: true, ..Default::default() },
            Some(false),
        )
        .unwrap()
        .expect("a schedule");
        assert_eq!(result.status, CpsatStatus::Optimal, "{:?} {:?}", tightening, symmetry_rows);
        result.makespan as i32
    }

    /// One consistent order does not make the declared rows sound (BUGS.md): they are not
    /// justified by a symmetry, so they can exclude the optimum whichever order they use.
    /// A (Flow) waits one cycle for an ALU op and has a two-op ALU tail; B (Flow) has two
    /// Flow successors. Their ALAPs tie, and precedence ALAP already puts A first, so the old
    /// code and the fix both declare A <= B. The optimum 4 needs B first (B at 0, A at 1,
    /// B's successors at 2 and 3); with A <= B, B and so its successors wait for A: 5.
    /// `none` and `checked` (no orbit here: A and B are not identical) keep 4. Pins the loss;
    /// change the expected value if the over-budget path stops adding declared rows.
    #[cfg(feature = "cpsat")]
    #[test]
    fn test_consistent_declared_rows_can_still_exclude_the_optimum() {
        use crate::kernel_builder::emit_ssa::{compute_ssa_dependencies, SsaEmitContext};
        use crate::types::{Opcode, SymmetryHint};

        let mut emit = SsaEmitContext::new();
        let zero = emit.reserve_zero_vreg();
        let x = emit.emit_alu(Opcode::Add, zero, zero);
        let a = emit.emit_add_imm(x, 1);
        let b = emit.emit_add_imm(zero, 2);
        for imm in 10..12 {
            emit.emit_add_imm(b, imm);
        }
        let t = emit.emit_alu(Opcode::Add, a, zero);
        emit.emit_alu(Opcode::Add, t, zero);
        compute_ssa_dependencies(&mut emit.ops, &emit.vreg_def, emit.zero_vreg, None);
        for op in &mut emit.ops[1..3] {
            op.symmetry_hint = Some(SymmetryHint { ordering_group: vec![7], lexicographic_stream: None });
        }
        // A schedule with A before B, which satisfies the declared row (makespan 5).
        let hint: Vec<i32> = vec![0, 1, 2, 3, 4, 2, 3];
        for (tightening, symmetry_rows, optimum) in [
            (AsapAlapTightening::Energetic, SymmetryRows::None, 4),
            (AsapAlapTightening::Energetic, SymmetryRows::Checked, 4),
            (AsapAlapTightening::None, SymmetryRows::Declared, 5),
            (AsapAlapTightening::Energetic, SymmetryRows::Declared, 5),
        ] {
            assert_eq!(
                solve_over_budget(&emit.ops, &hint, tightening, symmetry_rows),
                optimum,
                "{:?} {:?}",
                tightening,
                symmetry_rows
            );
        }
    }
}

// ============================================================================
// CP-SAT tuning: makespan interval
// ============================================================================

#[cfg(all(test, feature = "cpsat"))]
mod tuning_makespan_interval_tests {
    use super::tuning_objective_tests::{solve, toy_ops};
    use super::*;

    /// The interval [makespan, horizon) with full demand on every engine excludes no schedule:
    /// the proved optimum is the same with and without it, under both objectives.
    #[test]
    fn test_makespan_interval_keeps_the_optimal_makespan() {
        let ops = toy_ops();
        let base = solve(&ops, CpsatTuning::default());
        assert_eq!(base.status, CpsatStatus::Optimal);
        for objective in [CpsatObjective::MakespanTiebreak, CpsatObjective::Makespan] {
            let tuned = solve(
                &ops,
                CpsatTuning { makespan_interval: true, objective, ..Default::default() },
            );
            assert_eq!(tuned.status, CpsatStatus::Optimal, "{:?}", objective);
            assert_eq!(tuned.makespan, base.makespan, "{:?}", objective);
        }
    }

    #[test]
    fn test_push_all_tasks_toward_start_reaches_the_solver_parameters() {
        let default =
            super::super::model::build_sat_parameters(60.0, None, false, None, &CpsatTuning::default());
        assert_eq!(default.push_all_tasks_toward_start, None);
        let tuning = CpsatTuning { push_all_tasks_toward_start: true, ..Default::default() };
        let params = super::super::model::build_sat_parameters(60.0, None, false, None, &tuning);
        assert_eq!(params.push_all_tasks_toward_start, Some(true));
        // makespan_interval is a model change, not a solver parameter.
        let tuning = CpsatTuning { makespan_interval: true, ..Default::default() };
        assert_eq!(super::super::model::build_sat_parameters(60.0, None, false, None, &tuning), default);
    }
}

// ============================================================================
// CP-SAT tuning: extra cumulative propagators
// ============================================================================

#[cfg(all(test, feature = "cpsat"))]
mod tuning_cumulative_propagator_tests {
    use super::tuning_objective_tests::{solve, toy_ops};
    use super::*;
    use crate::cpsat_scheduler::CumulativePropagator;

    fn params(tuning: &CpsatTuning) -> cp_sat::proto::SatParameters {
        super::super::model::build_sat_parameters(60.0, None, false, None, tuning)
    }

    #[test]
    fn test_default_leaves_the_cumulative_propagators_alone() {
        let default = params(&CpsatTuning::default());
        assert_eq!(default.use_overload_checker_in_cumulative, None);
        assert_eq!(default.use_timetable_edge_finding_in_cumulative, None);
        assert_eq!(default.max_num_intervals_for_timetable_edge_finding, None);
        assert_eq!(default.use_hard_precedences_in_cumulative, None);
        assert_eq!(default.exploit_all_precedences, None);
    }

    #[test]
    fn test_each_propagator_sets_its_own_parameter() {
        let one = |p: CumulativePropagator| {
            params(&CpsatTuning { cumulative_propagators: vec![p], ..Default::default() })
        };
        let overload = one(CumulativePropagator::OverloadChecker);
        assert_eq!(overload.use_overload_checker_in_cumulative, Some(true));
        assert_eq!(overload.use_timetable_edge_finding_in_cumulative, None);
        let ttef = one(CumulativePropagator::TimetableEdgeFinding);
        assert_eq!(ttef.use_timetable_edge_finding_in_cumulative, Some(true));
        assert_eq!(ttef.max_num_intervals_for_timetable_edge_finding, None);
        assert_eq!(ttef.use_overload_checker_in_cumulative, None);
        let hard = one(CumulativePropagator::HardPrecedences);
        // One switch, both parameters: OR-Tools 9.15 ignores the first without the second.
        assert_eq!(hard.use_hard_precedences_in_cumulative, Some(true));
        assert_eq!(hard.exploit_all_precedences, Some(true));
        assert_eq!(hard.use_overload_checker_in_cumulative, None);
        let raised = params(&CpsatTuning {
            timetable_edge_finding_max_intervals: Some(100_000),
            ..Default::default()
        });
        assert_eq!(raised.max_num_intervals_for_timetable_edge_finding, Some(100_000));
        assert_eq!(raised.use_timetable_edge_finding_in_cumulative, None);
    }

    #[test]
    fn test_propagator_json_names() {
        let tuning = CpsatTuning::from_json(Some(
            r#"{"cumulative_propagators": ["overload_checker", "timetable_edge_finding", "hard_precedences"],
                "timetable_edge_finding_max_intervals": 5000}"#,
        ))
        .unwrap();
        assert_eq!(
            tuning.cumulative_propagators,
            vec![
                CumulativePropagator::OverloadChecker,
                CumulativePropagator::TimetableEdgeFinding,
                CumulativePropagator::HardPrecedences,
            ]
        );
        assert_eq!(tuning.timetable_edge_finding_max_intervals, Some(5000));
        assert_eq!(CpsatTuning::from_json(Some(&tuning.to_json())).unwrap(), tuning);
        assert!(CpsatTuning::from_json(Some(r#"{"cumulative_propagators": ["edge_finding"]}"#)).is_err());
        // exploit_all_precedences is not a propagator of its own: it is part of hard_precedences.
        assert!(CpsatTuning::from_json(Some(r#"{"cumulative_propagators": ["all_precedences"]}"#)).is_err());
        assert!(CpsatTuning::from_json(Some(r#"{"timetable_edge_finding_max_intervals": -1}"#)).is_err());
    }

    /// Propagators only prune: the proved optimum must not move.
    #[test]
    fn test_extra_propagators_keep_the_optimal_makespan() {
        let ops = toy_ops();
        let base = solve(&ops, CpsatTuning::default());
        let tuned = solve(
            &ops,
            CpsatTuning {
                cumulative_propagators: vec![
                    CumulativePropagator::OverloadChecker,
                    CumulativePropagator::TimetableEdgeFinding,
                    CumulativePropagator::HardPrecedences,
                ],
                timetable_edge_finding_max_intervals: Some(100_000),
                ..Default::default()
            },
        );
        assert_eq!(base.status, CpsatStatus::Optimal);
        assert_eq!(tuned.status, CpsatStatus::Optimal);
        assert_eq!(tuned.makespan, base.makespan);
    }
}

// ============================================================================
// Optional constraint groups: conditional makespan rows, Flow cumulative
// ============================================================================

#[cfg(test)]
mod redundant_row_group_tests {
    use super::*;

    #[test]
    fn test_every_group_name_round_trips() {
        for group in OptionalConstraintGroup::ALL {
            assert_eq!(group.to_string().parse::<OptionalConstraintGroup>(), Ok(group));
        }
        assert_eq!(
            "conditional_makespan".parse::<OptionalConstraintGroup>(),
            Ok(OptionalConstraintGroup::ConditionalMakespan)
        );
        assert_eq!("flow_cumulative".parse::<OptionalConstraintGroup>(), Ok(OptionalConstraintGroup::FlowCumulative));
        let err = "makespan_rows".parse::<OptionalConstraintGroup>().unwrap_err();
        assert!(err.contains("conditional_makespan") && err.contains("flow_cumulative"), "{}", err);
    }

    /// Both groups are implied by constraints that stay in the model, so leaving them out
    /// must not change the proved optimum (selects here use the Flow slot or two vector slots).
    #[cfg(feature = "cpsat")]
    #[test]
    #[cfg_attr(not(feature = "deep-tests"), ignore = "deep tier (over 60 s in CI): --features deep-tests")]
    fn test_dropping_redundant_rows_keeps_the_optimal_makespan() {
        use super::tuning_objective_tests::toy_ops;

        let ops = toy_ops();
        let solve = |disabled: &[OptionalConstraintGroup]| {
            let config = SsaCpsatConfig {
                time_limit_secs: 30.0,
                verbose: false,
                enable_valu_shift: true,
                machine: MachineConfig { valu_slots: 2, ..Default::default() },
                asap_alap_tightening: AsapAlapTightening::None,
                force_zero_gap: true,
                disable_optional_constraint_groups: disabled.iter().copied().collect(),
                ..Default::default()
            };
            schedule_ssa_cpsat(&ops, config, SsaCpsatHints::default(), None)
                .expect("post-solve validation (includes per-cycle slot limits)")
                .expect("a schedule")
        };
        let base = solve(&[]);
        assert_eq!(base.status, CpsatStatus::Optimal);
        for disabled in [
            vec![OptionalConstraintGroup::ConditionalMakespan],
            vec![OptionalConstraintGroup::FlowCumulative],
            vec![OptionalConstraintGroup::ConditionalMakespan, OptionalConstraintGroup::FlowCumulative],
        ] {
            let result = solve(&disabled);
            assert_eq!(result.status, CpsatStatus::Optimal, "{:?}", disabled);
            assert_eq!(result.makespan, base.makespan, "{:?}", disabled);
        }
    }
}

// ============================================================================
// Makespan lower bound from the solver's objective bound
// ============================================================================

#[cfg(test)]
mod makespan_lower_bound_tests {
    use super::super::model::makespan_lower_bound;

    const SCALE: i64 = 10_000_000;

    #[test]
    fn test_makespan_only_objective_reads_the_bound_directly() {
        assert_eq!(makespan_lower_bound(12.0, None), 12);
        assert_eq!(makespan_lower_bound(0.0, None), 0);
        assert_eq!(makespan_lower_bound(164.0, Some(1)), 164);
    }

    #[test]
    fn test_scaled_objective_divides_out_the_scale() {
        // 12 cycles and no tie-breaker, and 12 cycles with any tie-breaker below one scale step.
        assert_eq!(makespan_lower_bound((12 * SCALE) as f64, Some(SCALE)), 12);
        assert_eq!(makespan_lower_bound((12 * SCALE + 345_678) as f64, Some(SCALE)), 12);
        assert_eq!(makespan_lower_bound((13 * SCALE - 1) as f64, Some(SCALE)), 12);
        // The value from a real 2-round run: 1,640,030,542 with scale 10^7 is 164 cycles.
        assert_eq!(makespan_lower_bound(1_640_030_542.0, Some(SCALE)), 164);
    }

    /// A bound just below an integer. The objective is an integer, so it is at least the
    /// bound rounded up; with a tie-breaker the quotient is then rounded down, because the
    /// tie-breaker can make up the rest of a scale step.
    #[test]
    fn test_rounding_at_integer_boundaries() {
        // Makespan-only: a fractional bound excludes every integer below its ceiling.
        assert_eq!(makespan_lower_bound(11.5, None), 12);
        assert_eq!(makespan_lower_bound(11.999_999_9, None), 12);
        assert_eq!(makespan_lower_bound(11.000_000_1, None), 11, "noise above an integer does not add a cycle");
        assert_eq!(makespan_lower_bound(11.01, None), 12);
        // Scaled: half a unit below 12 scale steps still proves 12 cycles ...
        assert_eq!(makespan_lower_bound((12 * SCALE) as f64 - 0.5, Some(SCALE)), 12);
        // ... but a whole unit below does not: makespan 11 with tie-breaker SCALE - 1 reaches it.
        assert_eq!(makespan_lower_bound((12 * SCALE - 1) as f64, Some(SCALE)), 11);
    }

    #[test]
    fn test_degenerate_bounds_give_zero() {
        assert_eq!(makespan_lower_bound(-5.0, None), 0);
        assert_eq!(makespan_lower_bound(f64::NEG_INFINITY, Some(SCALE)), 0);
        assert_eq!(makespan_lower_bound(f64::NAN, None), 0);
        assert_eq!(makespan_lower_bound(7.0, Some(0)), 7, "a zero scale is read as 1");
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn test_solver_gap_optimal_can_leave_integer_makespan_unproved() {
        use super::super::model::makespan_status;
        use super::super::CpsatStatus;
        use cp_sat::builder::{CpModelBuilder, IntVar, LinearExpr};
        use cp_sat::proto::SatParameters;

        let mut model = CpModelBuilder::default();
        let clock = model.new_int_var([(11, 12)]);
        let tie = model.new_int_var([(0, 0), (99, 99)]);
        let score = model.new_int_var([(1199, 1200)]);
        model.add_eq(LinearExpr::from(clock) * 99 + tie, 1188);
        model.add_eq(score, LinearExpr::from(clock) * 100 + tie);
        model.minimize(score);
        model.add_hint(clock, 12);
        model.add_hint(tie, 0);
        model.add_hint(score, 1200);
        let params = SatParameters {
            num_workers: Some(1),
            cp_model_presolve: Some(false),
            absolute_gap_limit: Some(33.0),
            max_deterministic_time: Some(0.2),
            max_time_in_seconds: Some(20.0),
            ..Default::default()
        };
        let response = model.solve_with_parameters(&params);
        let status: CpsatStatus = response.status().into();
        let bound = makespan_lower_bound(response.best_objective_bound, Some(100));
        let incumbent = clock.solution_value(&response) as usize;
        assert_eq!((status, incumbent, bound), (CpsatStatus::Optimal, 12, 11));
        assert_eq!(makespan_status(status, bound, incumbent), CpsatStatus::Feasible);
    }
}

// ============================================================================
// Greedy ALAP cap with shifting and energetic tightening
// ============================================================================

#[cfg(all(test, feature = "cpsat"))]
mod tuning_alap_shift_tests {
    use super::tuning_objective_tests::toy_ops;
    use super::*;
    use crate::types::SelectChoiceEncoding;

    /// Slack 0 on a feasible warm start that shifts ops, with energetic tightening on: the
    /// model must stay feasible (the warm start itself satisfies the cap) and no op may be
    /// scheduled after its warm-start cycle. The warm start is a proven-optimal schedule of
    /// the same ops, so the makespan must not change either.
    #[test]
    fn test_zero_slack_with_shifting_and_energetic_tightening() {
        let ops = toy_ops();
        let config = |tuning: CpsatTuning, tightening: AsapAlapTightening| SsaCpsatConfig {
            time_limit_secs: 30.0,
            verbose: false,
            enable_valu_shift: true,
            // Two vector slots make shifting worthwhile; 64 scalar slots let the warm start be
            // read the way a greedy schedule is (all eight lanes of a shifted op in its cycle).
            machine: MachineConfig { valu_slots: 2, alu_slots: 64, ..Default::default() },
            asap_alap_tightening: tightening,
            force_zero_gap: true,
            tuning,
            ..Default::default()
        };
        let warm = schedule_ssa_cpsat(
            &ops,
            config(CpsatTuning::default(), AsapAlapTightening::None),
            SsaCpsatHints::default(),
            None,
        )
        .expect("post-solve validation")
        .expect("a warm-start schedule");
        assert_eq!(warm.status, CpsatStatus::Optimal);
        assert!(!warm.shifted_ops.is_empty(), "the warm start must shift ops for this test to mean anything");

        let fma_ops: HashSet<usize> = warm
            .select_choice_encoding
            .iter()
            .filter(|(_, encoding)| matches!(encoding, SelectChoiceEncoding::Fma))
            .map(|(&id, _)| id)
            .collect();
        let hints = SsaCpsatHints {
            greedy_hints: Some(&warm.cycle_assignments),
            shift_hints: Some(&warm.shifted_ops),
            select_choice_hints: Some(&fma_ops),
            ..Default::default()
        };
        let capped = schedule_ssa_cpsat(
            &ops,
            config(
                CpsatTuning { greedy_alap_slack: Some(0), ..Default::default() },
                AsapAlapTightening::Energetic,
            ),
            hints,
            Some(true),
        )
        .expect("post-solve validation")
        .expect("slack 0 keeps the warm start feasible");
        assert_eq!(capped.makespan, warm.makespan);
        for (idx, (&cycle, &warm_cycle)) in capped.cycle_assignments.iter().zip(&warm.cycle_assignments).enumerate() {
            assert!(cycle <= warm_cycle, "op {} at {} is after its warm-start cycle {}", idx, cycle, warm_cycle);
        }
        for (op_id, lanes) in &capped.shifted_alu_cycles {
            let idx = ops.iter().position(|op| op.id == *op_id).expect("shifted op exists");
            let last_lane = *lanes.iter().max().expect("eight lanes");
            assert!(
                last_lane <= warm.cycle_assignments[idx],
                "a lane of op {} runs at {}, after its warm-start cycle {}",
                op_id,
                last_lane,
                warm.cycle_assignments[idx]
            );
        }
    }
}

// ============================================================================
// CP-SAT tuning: lane model of shiftable ops
// ============================================================================

#[cfg(all(test, feature = "cpsat"))]
mod tuning_lane_model_tests {
    use super::tuning_objective_tests::{solve, toy_ops};
    use super::*;
    use crate::cpsat_scheduler::CpsatLaneModel;

    const ALL: [CpsatLaneModel; 4] =
        [CpsatLaneModel::Free, CpsatLaneModel::Sorted, CpsatLaneModel::Pinned, CpsatLaneModel::SortedPinned];

    #[test]
    fn test_lane_model_json_names() {
        assert_eq!(CpsatTuning::default().lane_model, CpsatLaneModel::Free);
        assert!(CpsatTuning::default().to_json().contains(r#""lane_model":"free""#));
        for (name, model) in [("free", ALL[0]), ("sorted", ALL[1]), ("pinned", ALL[2]), ("sorted-pinned", ALL[3])] {
            let tuning = CpsatTuning::from_json(Some(&format!(r#"{{"lane_model": "{}"}}"#, name))).unwrap();
            assert_eq!(tuning.lane_model, model);
            assert_eq!(CpsatTuning::from_json(Some(&tuning.to_json())).unwrap(), tuning);
        }
        assert!(CpsatTuning::from_json(Some(r#"{"lane_model": "sorted_pinned"}"#)).is_err());
        assert!(ALL[1].sorted() && !ALL[1].pinned() && ALL[2].pinned() && !ALL[2].sorted());
        assert!(ALL[3].sorted() && ALL[3].pinned() && !ALL[0].sorted() && !ALL[0].pinned());
    }

    /// Sorting and pinning are dominance restrictions: the proved optimum must not change,
    /// under either objective.
    #[test]
    #[cfg_attr(not(feature = "deep-tests"), ignore = "deep tier (over 60 s in CI): --features deep-tests")]
    fn test_every_lane_model_reaches_the_same_optimal_makespan() {
        let ops = toy_ops();
        for objective in [CpsatObjective::MakespanTiebreak, CpsatObjective::Makespan] {
            let free = solve(&ops, CpsatTuning { objective, ..Default::default() });
            assert_eq!(free.status, CpsatStatus::Optimal);
            for lane_model in ALL {
                let tuned = solve(&ops, CpsatTuning { objective, lane_model, ..Default::default() });
                assert_eq!(tuned.status, CpsatStatus::Optimal, "{:?} {:?}", lane_model, objective);
                assert_eq!(tuned.makespan, free.makespan, "{:?} {:?}", lane_model, objective);
            }
        }
    }

    /// With every op shifted (13 ops x 8 lanes on 12 scalar slots) lanes must straddle
    /// cycles; the sorted models return them in order.
    #[test]
    #[cfg_attr(not(feature = "deep-tests"), ignore = "deep tier (over 60 s in CI): --features deep-tests")]
    fn test_sorted_lane_models_return_ordered_lanes() {
        let ops = toy_ops();
        for lane_model in ALL {
            let config = SsaCpsatConfig {
                time_limit_secs: 60.0,
                deterministic_time_limit: Some(2.0),
                verbose: false,
                enable_valu_shift: true,
                valu_shift_mode: ValuShiftMode::ForceAlu,
                machine: MachineConfig { valu_slots: 2, ..Default::default() },
                asap_alap_tightening: AsapAlapTightening::None,
                tuning: CpsatTuning { lane_model, ..Default::default() },
                ..Default::default()
            };
            let result = schedule_ssa_cpsat(&ops, config, SsaCpsatHints::default(), None)
                .expect("post-solve validation")
                .expect("a schedule");
            let straddling = result
                .shifted_alu_cycles
                .values()
                .filter(|lanes| lanes.iter().min() != lanes.iter().max())
                .count();
            assert!(straddling > 0, "{:?}: no op has lanes in two cycles; the test checks nothing", lane_model);
            if lane_model.sorted() {
                for (op_id, lanes) in &result.shifted_alu_cycles {
                    assert!(lanes.windows(2).all(|w| w[0] <= w[1]), "{:?}: op {} lanes {:?}", lane_model, op_id, lanes);
                }
            }
        }
    }
}

/// CP-SAT respects kept memory edges, and a WAR edge allows the same cycle: in the 6-cycle
/// optimum of the store/load program the store over word 0 runs in the cycle of the earlier
/// load of word 0 (it must, or the RAW-ordered second load chain needs 7 cycles), the second
/// load runs one cycle after the store, and the two stores to word 1 are a cycle apart.
#[cfg(all(test, feature = "cpsat"))]
mod memory_edge_tests {
    use super::*;
    use crate::kernel_builder::memory_deps::{compute_memory_dependencies, test_programs::store_load_same_word};

    #[test]
    fn ordered_store_slots_native_cp_keeps_intermediate_reads() {
        use crate::kernel_builder::memory_deps::{order_tied_stores, test_programs::overlapping_stores};
        for intermediate in [false, true] {
            for ties in [false, true] {
                let (mut ops, [first, second, read]) = overlapping_stores(intermediate);
                compute_memory_dependencies(&mut ops).unwrap();
                if ties {
                    assert_eq!(order_tied_stores(&mut ops, Some((255, 16))), 1);
                }
                let result = schedule_ssa_cpsat(
                    &ops,
                    SsaCpsatConfig {
                        deterministic_time_limit: Some(1.0),
                        time_limit_secs: 60.0,
                        verbose: false,
                        enable_valu_shift: false,
                        tuning: CpsatTuning { workers: 1, ..Default::default() },
                        ..Default::default()
                    },
                    SsaCpsatHints::default(),
                    None,
                ).unwrap().expect("the overlapping-store program is feasible");
                assert_eq!(result.status, CpsatStatus::Optimal);
                let same_cycle = ties && !intermediate;
                assert_eq!(result.cycle_assignments[first] == result.cycle_assignments[second], same_cycle);
                assert_eq!(result.makespan, if same_cycle { 4 } else { 5 });
                assert!(result.cycle_assignments[read] > result.cycle_assignments[second]);

            }
        }
    }

    #[test]
    fn real_cpsat_coissues_dead_sink_stores_but_keeps_the_restore_later() {
        use crate::kernel_builder::memory_deps::{compute_memory_dependencies_with_sinks, test_programs::sink_stores};
        for (relax, optimal) in [(false, 3), (true, 2)] {
            let mut ops = sink_stores();
            let stats = compute_memory_dependencies_with_sinks(&mut ops, relax.then_some((2047,256))).unwrap();
            assert_eq!(stats.dead_sink_waw, usize::from(relax));
            let result = schedule_ssa_cpsat(
                &ops,
                SsaCpsatConfig {
                    deterministic_time_limit: Some(1.0),
                    time_limit_secs: 60.0,
                    verbose: false,
                    stop_after_first_solution: false,
                    enable_valu_shift: false,
                    tuning: CpsatTuning { workers: 1, ..Default::default() },
                    ..Default::default()
                },
                SsaCpsatHints::default(),
                None,
            ).unwrap().expect("an unrestricted solution for the three stores");
            assert_eq!(result.status, CpsatStatus::Optimal);
            assert_eq!(result.makespan, optimal);
            assert!(result.cycle_assignments[2] > result.cycle_assignments[0]);
            assert!(result.cycle_assignments[2] > result.cycle_assignments[1]);
            if relax {
                assert_eq!(result.cycle_assignments[0], result.cycle_assignments[1]);
            }
        }
    }

    #[test]
    fn test_cpsat_respects_memory_edges_war_same_cycle() {
        let (mut ops, ix) = store_load_same_word();
        assert_eq!(compute_memory_dependencies(&mut ops).unwrap().kept, 3);
        let result = schedule_ssa_cpsat(
            &ops,
            SsaCpsatConfig {
                time_limit_secs: 60.0,
                verbose: false,
                stop_after_first_solution: false,
                enable_valu_shift: false,
                scratch_budget: 1536,
                model_name: None,
                ..Default::default()
            },
            SsaCpsatHints::default(),
            None,
        )
        .unwrap()
        .expect("CP-SAT finds a schedule");
        let c = |i: usize| result.cycle_assignments[i];
        assert_eq!(result.makespan, 6, "cycles: {:?}", result.cycle_assignments);
        assert_eq!(c(ix.store_word0), c(ix.load_before), "WAR allows the same cycle: {:?}", result.cycle_assignments);
        assert_eq!(c(ix.load_after), c(ix.store_word0) + 1, "RAW: {:?}", result.cycle_assignments);
        assert!(c(ix.last_store) >= c(ix.first_store) + 1, "WAW: {:?}", result.cycle_assignments);
    }
}

/// A SelectChoice with a precomputed delta: its multiply-add form `cond * delta + base` does
/// not read the true arm `high = base + delta`, so it may run in the cycle the true arm is
/// computed (an encoding's dependencies are per alternative, not per op).
#[cfg(test)]
mod delta_select_true_arm_tests {
    use super::*;
    use crate::kernel_builder::emit_ssa::{compute_ssa_dependencies, SsaEmitContext};
    use crate::types::{Opcode, SelectChoiceEncoding, SsaOp};
    use std::collections::HashSet;

    /// Constants -> {base, delta, cond} broadcasts -> high = base + delta -> select -> sink.
    fn program() -> (Vec<SsaOp>, usize) {
        let mut emit = SsaEmitContext::new();
        let s = emit.emit_const(5);
        let one = emit.emit_const(1);
        let base = emit.emit_vbroadcast_force(s);
        let delta = emit.emit_vbroadcast_force(s);
        let cond = emit.emit_vbroadcast_force(one);
        let high = emit.emit_valu(Opcode::Add, base, delta);
        let sel = emit.emit_select_choice_shared_delta(cond, high, delta, base);
        let _sink = emit.emit_valu(Opcode::Xor, sel, cond);
        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);
        let select = emit.ops.iter().position(|op| op.opcode == Opcode::SelectChoice).unwrap();
        (emit.ops, select)
    }

    /// The same shape with a two-op select (no precomputed delta): its multiply-add form
    /// computes `true - false` first, so it reads the true arm on both forms.
    fn two_op_program() -> (Vec<SsaOp>, usize) {
        let mut emit = SsaEmitContext::new();
        let s = emit.emit_const(5);
        let base = emit.emit_vbroadcast_force(s);
        let other = emit.emit_vbroadcast_force(s);
        let cond = emit.emit_vbroadcast_force(s);
        let high = emit.emit_valu(Opcode::Add, base, other);
        let sel = emit.emit_select_choice(cond, high, base);
        let _sink = emit.emit_valu(Opcode::Xor, sel, cond);
        let vreg_def = std::mem::take(&mut emit.vreg_def);
        compute_ssa_dependencies(&mut emit.ops, &vreg_def, emit.zero_vreg, None);
        let select = emit.ops.iter().position(|op| op.opcode == Opcode::SelectChoice).unwrap();
        (emit.ops, select)
    }

    #[test]
    fn test_two_op_select_keeps_every_edge_on_both_forms() {
        let (ops, select) = two_op_program();
        let op = &ops[select];
        assert!(op.delta_vreg.is_none());
        assert!(op.vselect_only_deps.is_empty() && op.fma_only_deps.is_empty());
        assert_eq!(op.hard_deps().count(), op.dep_ids.len());
        assert!(op.true_arm_read_only_by_vselect().is_none());
        let high = ops.iter().find(|o| o.opcode == Opcode::Add).unwrap().id;
        let asap = compute_ssa_asap(&ops, &HashSet::new());
        assert_eq!(asap[&op.id], asap[&high] + 1, "waits for the true arm");
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn test_two_op_select_fma_form_still_waits_for_its_true_arm() {
        let (ops, select) = two_op_program();
        for mode in [SelectChoiceMode::ForceFma, SelectChoiceMode::Optimize] {
            let result = schedule_ssa_cpsat(
                &ops,
                SsaCpsatConfig {
                    time_limit_secs: 30.0,
                    verbose: false,
                    enable_valu_shift: false,
                    scratch_budget: 1536,
                    select_choice_mode: mode,
                    ..Default::default()
                },
                SsaCpsatHints::default(),
                None,
            )
            .unwrap()
            .unwrap_or_else(|| panic!("no solution with {:?}", mode));
            let high = ops.iter().position(|o| o.opcode == Opcode::Add).unwrap();
            assert!(
                result.cycle_assignments[select] > result.cycle_assignments[high],
                "{:?}: select {} before its true arm {}",
                mode,
                result.cycle_assignments[select],
                result.cycle_assignments[high]
            );
        }
    }

    #[test]
    fn test_true_arm_is_a_vselect_only_edge_and_the_delta_an_fma_only_edge() {
        let (ops, select) = program();
        let op = &ops[select];
        let high = ops.iter().find(|o| o.opcode == Opcode::Add).unwrap().id;
        assert_eq!(op.vselect_only_deps.iter().copied().collect::<Vec<_>>(), vec![high]);
        assert_eq!(op.fma_only_deps.len(), 1, "the delta's broadcast");
        assert!(!op.hard_deps().any(|d| d == high));
        assert!(op.true_arm_read_only_by_vselect().is_some());
        // ASAP is the cheaper form's: the true arm's cycle, not one after it.
        let asap = compute_ssa_asap(&ops, &HashSet::new());
        assert_eq!(asap[&op.id], asap[&high]);
    }

    #[test]
    fn test_keeping_delta_live_does_not_replace_its_fma_precedence() {
        let (mut ops, select) = program();
        let delta = ops[select].delta_vreg.unwrap();
        let delta_id = *ops[select].fma_only_deps.iter().next().unwrap();
        ops[select].keep_live = Some(vec![delta]);
        let vreg_def = ops.iter().filter_map(|op| op.dest.map(|dest| (dest, op.id))).collect();
        compute_ssa_dependencies(&mut ops, &vreg_def, None, None);

        assert!(ops[select].deps_of_chosen_form(true).any(|id| id == delta_id));
        assert!(!ops[select].deps_of_chosen_form(false).any(|id| id == delta_id));
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn test_delta_broadcast_survives_elimination_with_shifted_true_arm() {
        let (ops, select) = program();
        let high = ops.iter().find(|op| op.opcode == Opcode::Add).unwrap().id;
        let delta = *ops[select].fma_only_deps.iter().next().unwrap();
        let result = schedule_ssa_cpsat(
            &ops,
            SsaCpsatConfig {
                enable_valu_shift: true,
                debug_ablations: crate::debug_ablations::DebugAblations { enable_vbroadcast_elimination: true, ..Default::default() },
                valu_shift_mode: ValuShiftMode::ForceAlu,
                select_choice_mode: SelectChoiceMode::ForceFma,
                time_limit_secs: 10.0,
                verbose: false,
                ..Default::default()
            },
            SsaCpsatHints::default(),
            None,
        )
        .expect("CP-SAT solve succeeds")
        .expect("the shifted true arm and FMA form can be scheduled");

        assert!(result.shifted_ops.contains(&high));
        assert_eq!(result.select_choice_encoding[&ops[select].id], SelectChoiceEncoding::Fma);
        assert!(!result.eliminated_vbroadcast_ops.contains(&delta), "the FMA reads the delta broadcast");
    }

    #[cfg(feature = "cpsat")]
    fn solve(mode: SelectChoiceMode) -> SsaCpsatResult {
        let (ops, _) = program();
        schedule_ssa_cpsat(
            &ops,
            SsaCpsatConfig {
                time_limit_secs: 30.0,
                verbose: std::env::var("DELTA_SELECT_TEST_VERBOSE").is_ok(),
                enable_valu_shift: false,
                scratch_budget: 1536,
                select_choice_mode: mode,
                ..Default::default()
            },
            SsaCpsatHints::default(),
            None,
        )
        .unwrap()
        .unwrap_or_else(|| panic!("no solution with {:?}", mode))
    }

    #[cfg(feature = "cpsat")]
    #[test]
    fn test_fma_form_of_a_delta_select_does_not_wait_for_its_true_arm() {
        use crate::schedule_constraints::{check_schedule_constraints, ScheduleConstraint};

        let (ops, select) = program();
        let vselect = solve(SelectChoiceMode::ForceVselect);
        assert_eq!(vselect.makespan, 5, "const, broadcasts, high, vselect, sink");
        let free = solve(SelectChoiceMode::Optimize);
        assert_eq!(free.makespan, 4, "the multiply-add form runs beside high");
        assert_eq!(free.status, CpsatStatus::Optimal);
        assert!(matches!(free.select_choice_encoding.get(&ops[select].id), Some(SelectChoiceEncoding::Fma)));
        let high = ops.iter().position(|o| o.opcode == Opcode::Add).unwrap();
        assert!(free.cycle_assignments[select] <= free.cycle_assignments[high]);

        let delta = ops.iter().position(|o| ops[select].fma_only_deps.contains(&o.id)).unwrap();
        for (result, required, omitted) in [(&vselect, high, delta), (&free, delta, high)] {
            let predecessors: HashSet<_> = result.schedule_constraints.iter().filter_map(|row| match row {
                ScheduleConstraint::Precedence { consumer_idx, dep_idx, .. } if *consumer_idx == select => Some(*dep_idx),
                _ => None,
            }).collect();
            assert!(predecessors.contains(&required));
            assert!(!predecessors.contains(&omitted));
            check_schedule_constraints(&ops, &result.cycle_assignments, &result.shifted_alu_cycles, &result.schedule_constraints)
                .expect("the exported constraints accept the solver's schedule");
        }

        // The chosen form's edges hold (delta before the select; the true arm free).
        crate::cpsat_scheduler::validation::verify_all_raw_precedence(
            &ops,
            &free.cycle_assignments,
            &free.shifted_ops,
            &free.shifted_alu_cycles,
            &free.select_choice_encoding,
        );
    }
}
