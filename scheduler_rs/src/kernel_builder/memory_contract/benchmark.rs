//! This benchmark as an instance of the memory contract (`solver/memory_contract/benchmark.py`).
//!
//! The only place in Rust that names the benchmark's regions: `header`, `tree` (forest values),
//! `indices`, `values`, `extra_room` (every word after the values), and its presets.

use std::collections::BTreeMap;

use super::{FinalRule, MemoryContract, RegionMap, RegionRule};
use crate::types::{MemLocation, MemRegion};

pub const PROBLEM: &str = "tree-hash";
pub const HEADER: &str = "header";
pub const TREE: &str = "tree";
pub const INDICES: &str = "indices";
pub const VALUES: &str = "values";
pub const EXTRA_ROOM: &str = "extra_room";

/// Precondition: header words 0-3 equal the build's rounds, n_nodes, batch_size, forest_height.
pub const HEADER_MATCHES_SHAPE: &str = "header-matches-shape";

/// The value of [`HEADER_MATCHES_SHAPE`]: the header a kernel is specialised to.
#[derive(Clone, Copy, Debug, PartialEq, Eq, serde::Deserialize)]
#[serde(deny_unknown_fields)]
pub struct HeaderShape {
    pub rounds: usize,
    pub n_nodes: usize,
    pub batch_size: usize,
    pub forest_height: usize,
}

/// The header shape the contract declares (None unless it declares [`HEADER_MATCHES_SHAPE`]).
/// Emitters that derive values from header words are off when this is None.
pub fn header_shape(contract: &MemoryContract) -> Option<HeaderShape> {
    declared_header_shape(contract).ok().flatten()
}

/// The declared header shape, or an error when the declared value is malformed (never read as
/// "not declared").
pub fn declared_header_shape(contract: &MemoryContract) -> Result<Option<HeaderShape>, String> {
    if contract.problem != PROBLEM {
        return Ok(None);
    }
    contract
        .precondition(HEADER_MATCHES_SHAPE)
        .map(|v| serde_json::from_value(v.clone())
            .map_err(|e| format!("memory contract '{}': malformed {HEADER_MATCHES_SHAPE} value {v}: {e}", contract.name)))
        .transpose()
}

/// For an emitter about to specialise on the header values: the declared shape, which must be
/// this build's own. A build that uses such a derivation without declaring the precondition (or
/// declaring another shape) is an error, never a silent specialisation.
pub fn require_header_shape(contract: &MemoryContract, build: HeaderShape, what: &str) -> Result<HeaderShape, String> {
    match declared_header_shape(contract)? {
        Some(declared) if declared == build => Ok(declared),
        Some(declared) => Err(format!(
            "{what}: memory contract '{}' declares {HEADER_MATCHES_SHAPE} {declared:?}, but this build is {build:?}",
            contract.name)),
        None => Err(format!(
            "{what} specialises on the header values, which memory contract '{}' does not declare; build with \
             --memory-contract {},pre={HEADER_MATCHES_SHAPE}", contract.name,
            contract.name.split(',').next().unwrap_or("frame-preserving"))),
    }
}

/// Check a contract against the build it is passed to: a declared header shape must be the
/// build's own (Python resolves it from the build parameters; this catches a mismatched record).
pub fn check_declared_shape(contract: &MemoryContract, build: HeaderShape) -> Result<(), String> {
    if contract.problem == PROBLEM {
        if let Some(name) = contract.preconditions.keys().find(|n| n.as_str() != HEADER_MATCHES_SHAPE) {
            return Err(format!("memory contract '{}': precondition '{name}' is not enforced for {PROBLEM} \
                                (enforced: {HEADER_MATCHES_SHAPE})", contract.name));
        }
    }
    if contract.precondition(HEADER_MATCHES_SHAPE).is_some() {
        require_header_shape(contract, build, "memory contract")?;
    }
    Ok(())
}

const PRESERVED: RegionRule = RegionRule::new(FinalRule::Preserved, true);
const MAY_OVERWRITE: RegionRule = RegionRule::new(FinalRule::MayOverwrite, true);
const MUST_EQUAL: RegionRule = RegionRule::new(FinalRule::MustEqual, true);

/// The benchmark's layouts: the upstream 7-word image and `problem.py`'s 8-word one.
pub const FROZEN7: &str = "frozen7";
pub const LOCAL8: &str = "local8";

/// Regions with no words on some of `layouts` (region -> those layouts). Upstream's
/// `build_mem_image` assigns `mem[inp_values_p:] = values`, which truncates the image at the end
/// of the values, so the extra room exists only on `local8` (`solver/memory_contract/benchmark.py`
/// `region_exists`).
pub fn absent_regions(layouts: &[String]) -> BTreeMap<String, Vec<String>> {
    let on_frozen = layouts.iter().any(|l| l == FROZEN7);
    let mut out = BTreeMap::new();
    if on_frozen {
        out.insert(EXTRA_ROOM.to_string(), vec![FROZEN7.to_string()]);
    }
    out
}

fn preset(name: &str, rules: &[(&str, RegionRule)]) -> MemoryContract {
    let mut c = MemoryContract::new(PROBLEM, name, rules);
    c.layouts = vec![FROZEN7.into(), LOCAL8.into()];
    c.absent = absent_regions(&c.layouts);
    c
}

/// Default: header and tree preserved (restored borrows allowed), indices and extra room may
/// change, values are the output. On both layouts, so the extra room is absent (frozen7).
pub fn frame_preserving() -> MemoryContract {
    preset("frame-preserving", &[
        (HEADER, PRESERVED), (TREE, PRESERVED), (INDICES, MAY_OVERWRITE), (VALUES, MUST_EQUAL),
        (EXTRA_ROOM, MAY_OVERWRITE),
    ])
}

/// Only the output values are observed.
pub fn graded() -> MemoryContract {
    preset("graded", &[
        (HEADER, MAY_OVERWRITE), (TREE, MAY_OVERWRITE), (INDICES, MAY_OVERWRITE), (VALUES, MUST_EQUAL),
        (EXTRA_ROOM, MAY_OVERWRITE),
    ])
}

/// A benchmark record from Python must agree with this instance: known layouts, and the absent
/// regions this instance derives for them.
pub fn check_record(contract: &MemoryContract) -> Result<(), String> {
    if contract.problem != PROBLEM {
        return Ok(());
    }
    if contract.layouts.is_empty() || contract.layouts.iter().any(|l| l != FROZEN7 && l != LOCAL8) {
        return Err(format!("memory contract '{}': layouts {:?}; expected a nonempty subset of [{FROZEN7}, {LOCAL8}]",
                           contract.name, contract.layouts));
    }
    let expected = absent_regions(&contract.layouts);
    if contract.absent != expected {
        return Err(format!("memory contract '{}': absent regions {:?} do not match {:?} for layouts {:?}",
                           contract.name, contract.absent, expected, contract.layouts));
    }
    Ok(())
}

/// The benchmark's region map for one problem size. Every region except the header is placed on
/// one axis with the index base at 0 (tree `[-n_nodes, 0)`, indices `[0, b)`, values `[b, 2b)`,
/// extra room from `2b`), the layout under both header sizes, so a window crossing a boundary is
/// classified exactly. The extra room has words only on `local8`; on `frozen7` the image ends at
/// `2b` and the contract's absent regions ([`absent_regions`]) reject any access past it.
#[derive(Clone, Copy, Debug)]
pub struct BenchmarkRegions {
    pub n_nodes: usize,
    pub batch_size: usize,
}

impl RegionMap for BenchmarkRegions {
    fn problem(&self) -> &str {
        PROBLEM
    }

    fn regions_of(&self, loc: &MemLocation) -> Vec<&'static str> {
        let (n, b) = (self.n_nodes as i64, self.batch_size as i64);
        let shift = match loc.region {
            MemRegion::Header => return vec![HEADER],
            MemRegion::ExtraRoom => 2 * b,
            MemRegion::Tree => -n,
            MemRegion::Values => b,
            MemRegion::Indices | MemRegion::InputStorage { .. } | MemRegion::TreeAndIndexTail
            | MemRegion::SplitPacket { .. } => 0,
        };
        let (lo, hi) = loc.word_range();
        let (lo, hi) = (lo + shift, hi + shift);
        let mut out: Vec<&'static str> = [
            (HEADER, i64::MIN, -n),
            (TREE, -n, 0),
            (INDICES, 0, b),
            (VALUES, b, 2 * b),
            (EXTRA_ROOM, 2 * b, i64::MAX),
        ]
        .into_iter()
        .filter(|&(_, start, end)| lo < end && start < hi)
        .map(|(name, _, _)| name)
        .collect();
        if matches!(loc.region, MemRegion::SplitPacket { .. }) && !out.contains(&TREE) {
            out.insert(out.iter().position(|&r| r != HEADER).unwrap_or(out.len()), TREE); // its tree starts
        }
        out
    }
}

#[cfg(test)]
mod tests {
    use super::super::check_store_legality;
    use super::super::test_ops::op;
    use super::*;
    use crate::types::{Opcode, Operand, VReg};

    const MAP: BenchmarkRegions = BenchmarkRegions { n_nodes: 2047, batch_size: 256 };

    #[test]
    fn regions_follow_the_image_order() {
        let r = |loc| MAP.regions_of(&loc);
        assert_eq!(r(MemLocation::word(MemRegion::Header, 3)), vec![HEADER]);
        assert_eq!(r(MemLocation::block(MemRegion::Tree, 2039, 8)), vec![TREE]);
        assert_eq!(r(MemLocation::block(MemRegion::Tree, 2044, 8)), vec![TREE, INDICES]);
        assert_eq!(r(MemLocation::block(MemRegion::InputStorage { batch_size: 256 }, 252, 8)), vec![INDICES, VALUES]);
        assert_eq!(r(MemLocation::word(MemRegion::ExtraRoom, 0)), vec![EXTRA_ROOM]);
        assert_eq!(r(MemLocation::block(MemRegion::TreeAndIndexTail, -7, 8)), vec![TREE, INDICES]);
        assert_eq!(r(MemLocation::word_in(MemRegion::Values, 0, 256)), vec![VALUES]);
    }

    #[test]
    fn header_store_is_rejected_under_frame_preserving_and_allowed_under_graded() {
        let ops = vec![op(0, Opcode::Store, None,
                          vec![Operand::VReg(VReg::scalar(1)), Operand::VReg(VReg::scalar(2))],
                          MemLocation::word(MemRegion::Header, 3))];
        let err = check_store_legality(&ops, &frame_preserving(), &MAP).unwrap_err();
        assert!(err.contains("header region") && err.contains("'frame-preserving' of tree-hash"), "{err}");
        check_store_legality(&ops, &graded(), &MAP).unwrap();
        assert!(graded().may_write(TREE) && !frame_preserving().may_write(TREE) && frame_preserving().may_write(INDICES));
    }

    const SHAPE: HeaderShape = HeaderShape { rounds: 16, n_nodes: 2047, batch_size: 256, forest_height: 10 };

    fn declaring(shape: serde_json::Value) -> MemoryContract {
        let mut c = frame_preserving();
        c.name = "frame-preserving,pre=header-matches-shape".into();
        c.preconditions.insert(HEADER_MATCHES_SHAPE.into(), shape);
        c
    }

    #[test]
    fn header_shape_is_only_usable_when_declared_for_this_build() {
        let shape = serde_json::json!({"rounds": 16, "n_nodes": 2047, "batch_size": 256, "forest_height": 10});
        assert_eq!(header_shape(&frame_preserving()), None);
        let err = require_header_shape(&frame_preserving(), SHAPE, "header-lane constant").unwrap_err();
        assert!(err.contains("does not declare") && err.contains("pre=header-matches-shape"), "{err}");
        let c = declaring(shape);
        assert_eq!(header_shape(&c), Some(SHAPE));
        assert_eq!(require_header_shape(&c, SHAPE, "x"), Ok(SHAPE));
        let reduced = HeaderShape { batch_size: 32, ..SHAPE };
        assert!(require_header_shape(&c, reduced, "x").unwrap_err().contains("but this build is"));
        assert!(check_declared_shape(&c, reduced).is_err());
        check_declared_shape(&frame_preserving(), reduced).unwrap();
        let malformed = declaring(serde_json::json!({"rounds": 16}));
        assert!(require_header_shape(&malformed, SHAPE, "x").unwrap_err().contains("malformed"));
        assert!(check_declared_shape(&malformed, SHAPE).unwrap_err().contains("malformed"));
        let mut typo = frame_preserving();
        typo.preconditions.insert("header-matches-shap".into(), serde_json::json!({}));
        assert!(check_declared_shape(&typo, SHAPE).unwrap_err().contains("not enforced"));
        let text = r#"{"problem": "tree-hash", "name": "p", "regions": {}, "preconditions": {"header-matches-shape": null}}"#;
        assert!(super::super::MemoryContract::from_json(text).unwrap_err().contains("without a value"));
    }

    #[test]
    fn extra_room_is_absent_on_frozen7_and_usable_on_local8() {
        let store = vec![op(0, Opcode::Vstore, None,
                            vec![Operand::VReg(VReg::scalar(1)), Operand::VReg(VReg::vector(2))],
                            MemLocation::block(MemRegion::ExtraRoom, 0, 8))];
        for c in [frame_preserving(), graded()] {
            assert!(!c.may_write(EXTRA_ROOM) && !c.may_borrow(EXTRA_ROOM));
            let err = check_store_legality(&store, &c, &MAP).unwrap_err();
            assert!(err.contains("extra_room region, which has no words on layout frozen7"), "{err}");
        }
        // a values window running past the end of the values reaches the extra room too
        let past = vec![op(0, Opcode::Vload, Some(VReg::vector(3)), vec![Operand::VReg(VReg::scalar(1))],
                           MemLocation::block(MemRegion::Values, 252, 8))];
        assert!(check_store_legality(&past, &frame_preserving(), &MAP).is_err());
        let mut local = frame_preserving();
        local.layouts = vec![LOCAL8.into()];
        local.absent = absent_regions(&local.layouts);
        assert!(local.may_write(EXTRA_ROOM));
        check_store_legality(&store, &local, &MAP).unwrap();
        check_record(&local).unwrap();
        let mut stale = local.clone();
        stale.layouts = vec![FROZEN7.into()];
        assert!(check_record(&stale).unwrap_err().contains("absent regions"));
    }

    #[test]
    fn parses_the_python_benchmark_record() {
        let text = r#"{"problem": "tree-hash", "preset": "frame-preserving", "name": "frame-preserving",
            "regions": {"header": {"final": "preserved", "restore_allowed": true},
                        "tree": {"final": "preserved", "restore_allowed": true},
                        "indices": {"final": "may-overwrite", "restore_allowed": true},
                        "values": {"final": "must-equal", "restore_allowed": true},
                        "extra_room": {"final": "may-overwrite", "restore_allowed": true}},
            "layouts": ["frozen7", "local8"], "observation": "final+yields",
            "absent_regions": {"extra_room": ["frozen7"]}}"#;
        assert_eq!(super::super::MemoryContract::from_json(text).unwrap(), frame_preserving());
    }
}
