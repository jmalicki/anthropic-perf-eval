//! Named experiments, separate from ordinary optimization settings.
//! Keep compiler controls out of CP-SAT tuning JSON. In particular a tuning file
//! must never disable allocator checks or relax the machine scratch contract.

use crate::cpsat_scheduler::ScratchTime;
use serde::{Deserialize, Serialize};

/// Shared by the kernel builder, its passes and the full-kernel solver.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct DebugAblations {
    /// Post-solve compaction can introduce same-cycle scratch conflicts.
    pub enable_bulk_move: bool,
    /// Scalar liveness may be too short for shifted readers.
    pub enable_vbroadcast_elimination: bool,
    /// Experimental tightening based on maximum live intervals.
    pub enable_scratch_tightening: bool,
    pub precedence_neutral_horizon: bool,
    pub greedy_use_full_bounds: bool,
    pub force_broadcast_reload: bool,
    pub skip_scratch_conflict_check: bool,
    /// Analysis only. The allocator still uses the configured scratch size.
    pub disable_scratch_constraint: bool,
    /// Cycle reproduces the former overcount. Phase is the normal machine timeline.
    pub scratch_time: ScratchTime,
}

/// Full-model controls. Flattened into CpsatTuning to preserve the public JSON keys.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct CpsatDebugAblations {
    /// False keeps implied difference rows for a comparison or section solve.
    pub compact_precedence: bool,
    #[serde(rename = "debug_ablation")]
    pub bounds: BoundAblations,
}

impl Default for CpsatDebugAblations {
    fn default() -> Self {
        Self { compact_precedence: true, bounds: BoundAblations::default() }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default, Serialize, Deserialize)]
#[serde(try_from = "Option<Selection>", into = "Option<Selection>")]
pub struct BoundAblations {
    pub disable_makespan_floor: bool,
    pub disable_pooled_issue: bool,
    pub disable_issue_windows: bool,
    pub disable_issue_flow: bool,
    pub disable_launch_bound: bool,
}

// Archived inputs use null or a single string. Accept a list for combinations.
// The two historical compound names are shorthands only at the JSON boundary.
#[derive(Serialize, Deserialize)]
#[serde(untagged)]
enum Selection {
    One(String),
    Many(Vec<String>),
}

impl TryFrom<Option<Selection>> for BoundAblations {
    type Error = String;

    fn try_from(selection: Option<Selection>) -> Result<Self, Self::Error> {
        let mut flags = Self::default();
        let names = match selection {
            None => return Ok(flags),
            Some(Selection::One(name)) => vec![name],
            Some(Selection::Many(names)) => names,
        };
        for name in names {
            match name.as_str() {
                "disable-makespan-floor" => flags.disable_makespan_floor = true,
                "disable-pooled-issue" => flags.disable_pooled_issue = true,
                "disable-issue-windows" => flags.disable_issue_windows = true,
                "disable-issue-flow" => flags.disable_issue_flow = true,
                "disable-launch-bound" => flags.disable_launch_bound = true,
                "disable-makespan-bounds" => {
                    flags.disable_makespan_floor = true;
                    flags.disable_pooled_issue = true;
                }
                "disable-issue-windows-and-flow" => {
                    flags.disable_issue_windows = true;
                    flags.disable_issue_flow = true;
                }
                _ => return Err(format!("unknown debug_ablation {name:?}")),
            }
        }
        Ok(flags)
    }
}

impl From<BoundAblations> for Option<Selection> {
    fn from(flags: BoundAblations) -> Self {
        let mut names = Vec::new();
        match (flags.disable_makespan_floor, flags.disable_pooled_issue) {
            (true, true) => names.push("disable-makespan-bounds".into()),
            (true, false) => names.push("disable-makespan-floor".into()),
            (false, true) => names.push("disable-pooled-issue".into()),
            _ => {}
        }
        match (flags.disable_issue_windows, flags.disable_issue_flow) {
            (true, true) => names.push("disable-issue-windows-and-flow".into()),
            (true, false) => names.push("disable-issue-windows".into()),
            (false, true) => names.push("disable-issue-flow".into()),
            _ => {}
        }
        if flags.disable_launch_bound {
            names.push("disable-launch-bound".into());
        }
        match names.len() {
            0 => None,
            1 => names.pop().map(Selection::One),
            _ => Some(Selection::Many(names)),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::cpsat_scheduler::CpsatTuning;

    #[test]
    fn every_bound_subset_round_trips_with_both_precedence_modes() {
        for mask in 0..64 {
            let debug_ablations = CpsatDebugAblations {
                compact_precedence: mask & 16 == 0,
                bounds: BoundAblations {
                    disable_makespan_floor: mask & 1 != 0,
                    disable_pooled_issue: mask & 2 != 0,
                    disable_issue_windows: mask & 4 != 0,
                    disable_issue_flow: mask & 8 != 0,
                    disable_launch_bound: mask & 32 != 0,
                },
            };
            let tuning = CpsatTuning { debug_ablations, ..Default::default() };
            let json = tuning.to_json();
            assert_eq!(CpsatTuning::from_json(Some(&json)).unwrap(), tuning, "{json}");
        }
    }

    #[test]
    fn legacy_names_compose_and_repeated_names_are_idempotent() {
        let tuning = CpsatTuning::from_json(Some(
            r#"{"debug_ablation":["disable-issue-windows-and-flow","disable-makespan-floor","disable-issue-flow"]}"#,
        ))
        .unwrap();
        assert_eq!(
            tuning.debug_ablations.bounds,
            BoundAblations {
                disable_makespan_floor: true,
                disable_issue_flow: true,
                disable_issue_windows: true,
                ..Default::default()
            }
        );
        assert!(tuning.debug_ablations.compact_precedence);
    }

    #[test]
    fn tuning_rejects_malformed_or_out_of_scope_controls() {
        for json in [
            r#"{"debug_ablation":["disable-pooled-issue","typo"]}"#,
            r#"{"debug_ablation":["disable-pooled-issue",false]}"#,
            r#"{"debug_ablation":"no-scratch-constraint"}"#,
            r#"{"skip_scratch_conflict_check":true}"#,
            r#"{"compact_precedence":"no"}"#,
        ] {
            assert!(CpsatTuning::from_json(Some(json)).is_err(), "{json}");
        }
    }
}
