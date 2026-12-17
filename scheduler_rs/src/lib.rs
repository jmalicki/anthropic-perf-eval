//! Kernel builder and scheduler for the performance evaluation kernel.
//!
//! This crate emits the kernel as SSA ops and schedules them:
//! - A shaped greedy list scheduler with VALU→ALU shifting (`kernel_builder/ssa_greedy`)
//! - A CP-SAT model for per-section repair and whole-program solves (`cpsat_scheduler`)
//! - SSA-based virtual registers, assigned to scratch addresses after scheduling
//!
//! ## Module Organization
//!
//! - `types` - Core types: Op, SsaOp, VReg, SlotVal, slot limits
//! - `address_assign` - SSA address assignment (two-pass allocation over live intervals)
//! - `cpsat_scheduler/` - CP-SAT model (config, bounds, validation, model, legacy)
//! - `kernel_builder/` - Native Rust kernel generation (tick_tock_ssa, ssa_greedy, emit)
//! - `schedule_output` - Scheduler output JSON for SSA builds
//! - `python` - PyO3 bindings and Python interface

use pyo3::prelude::*;

pub mod address_assign;
pub mod architecture;
pub mod cpsat_scheduler;
pub mod debug_ablations;
pub mod kernel_builder;
pub mod python;
pub mod schedule_constraints;
pub mod schedule_output;
mod speculative_build;
pub mod types;

/// Python module registration
#[pymodule]
fn scheduler_rs(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(python::cpsat_available, m)?)?;
    // SSA kernel building functions
    m.add_function(wrap_pyfunction!(python::build_tick_tock_kernel_ssa, m)?)?;
    m.add("ScratchBudgetExceeded", m.py().get_type::<python::ScratchBudgetExceeded>())?;
    m.add("ScratchAllocationFailed", m.py().get_type::<python::ScratchAllocationFailed>())?;
    m.add_function(wrap_pyfunction!(python::optional_constraint_group_names, m)?)?;
    m.add_function(wrap_pyfunction!(python::resolve_cpsat_tuning, m)?)?;
    #[cfg(feature = "cpsat")]
    m.add_function(wrap_pyfunction!(python::lane_compaction_removable_rows, m)?)?;
    m.add_function(wrap_pyfunction!(python::ordinary_packet_layouts, m)?)?;
    m.add_function(wrap_pyfunction!(python::derive_tree_access_cost_table, m)?)?;
    m.add_class::<python::OptionalConstraintGroupPy>()?;
    // Expose each variant as a class attribute for Python (e.g. OptionalConstraintGroup.redundant_linear_bounds).
    let py = m.py();
    let cls = m.getattr("OptionalConstraintGroup")?;
    use crate::cpsat_scheduler::OptionalConstraintGroup;
    let set_attr = |name: &str, inner: OptionalConstraintGroup| -> PyResult<()> {
        let val = python::OptionalConstraintGroupPy { inner };
        cls.setattr(name, Py::new(py, val)?)
    };
    for group in OptionalConstraintGroup::ALL {
        set_attr(&group.to_string(), group)?;
    }
    m.add_function(wrap_pyfunction!(python::run_bulk_move_simulator_from_json, m)?)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    /// Optional/slow tests run only when `ci-tests` feature is enabled.
    /// Local (fast): `cargo test --features cpsat`
    /// Full (CI): `cargo test --features "cpsat ci-tests"`
    #[cfg(feature = "ci-tests")]
    #[test]
    fn test_ci_tests_feature_included() {
        assert!(true);
    }
}
