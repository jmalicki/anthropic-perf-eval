//! Memory contract: which input regions a kernel may leave overwritten (docs/EXECUTION_CONTRACT.md).
//!
//! The Python side (`solver/memory_contract.py`) owns parsing, recording and the validator's
//! final-memory check; this module is the emission (Stage 1) side. [`check_store_legality`]
//! rejects, before scheduling, a store that can change a region the contract preserves, unless
//! it is a *borrow*: the location is constant, every store that can touch it has exactly that
//! location, and replaying those stores in program order (values read through loads of the
//! location and XORs) ends with the entry value: a save/restore, or the XOR involution of the
//! in-place encoded gather. A borrow leaves the entry value in memory at exit on every path (the
//! program is straight-line and memory edges keep program order between aliasing accesses),
//! which is what `preserved` means. Transforms and emitters ask [`MemoryContract::may_write`] before choosing a variant
//! that overwrites input.

use std::collections::{BTreeSet, HashMap};

use serde::Deserialize;

use crate::types::{MemLocation, MemOffset, MemRegion, Opcode, Operand, SsaOp, VReg};

/// A region of the memory image as the contract names it (the output `values` included).
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub enum ContractRegion {
    Header,
    Tree,
    Indices,
    Values,
    ExtraRoom,
}

impl ContractRegion {
    pub fn as_str(self) -> &'static str {
        match self {
            ContractRegion::Header => "header",
            ContractRegion::Tree => "tree",
            ContractRegion::Indices => "indices",
            ContractRegion::Values => "values",
            ContractRegion::ExtraRoom => "extra_room",
        }
    }
}

/// `preserved` or `may-overwrite`.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Deserialize)]
pub enum RegionMode {
    #[serde(rename = "preserved")]
    Preserved,
    #[serde(rename = "may-overwrite")]
    MayOverwrite,
}

#[derive(Clone, Debug, PartialEq, Eq, Deserialize)]
#[serde(deny_unknown_fields)]
struct RegionModes {
    header: RegionMode,
    tree: RegionMode,
    indices: RegionMode,
    extra_room: RegionMode,
}

/// The `to_json()` record of `solver.memory_contract.MemoryContract`.
#[derive(Deserialize)]
struct Record {
    name: String,
    regions: RegionModes,
    #[allow(dead_code)]
    #[serde(default)]
    preset: Option<String>,
    #[allow(dead_code)]
    #[serde(default)]
    layouts: Vec<String>,
}

/// Per-region input-overwrite permission. Default: `frame-preserving` (header and tree
/// preserved; indices and extra room may change; values are the output).
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct MemoryContract {
    /// The contract's name as Python prints it (for error messages).
    pub name: String,
    pub header: RegionMode,
    pub tree: RegionMode,
    pub indices: RegionMode,
    pub extra_room: RegionMode,
}

impl Default for MemoryContract {
    fn default() -> Self {
        Self::frame_preserving()
    }
}

impl MemoryContract {
    pub fn frame_preserving() -> Self {
        use RegionMode::*;
        Self { name: "frame-preserving".into(), header: Preserved, tree: Preserved, indices: MayOverwrite,
               extra_room: MayOverwrite }
    }

    pub fn graded() -> Self {
        use RegionMode::*;
        Self { name: "graded".into(), header: MayOverwrite, tree: MayOverwrite, indices: MayOverwrite,
               extra_room: MayOverwrite }
    }

    /// Parse the JSON record Python writes (`MemoryContract.to_json()`).
    pub fn from_json(text: &str) -> Result<Self, String> {
        let record: Record = serde_json::from_str(text).map_err(|e| format!("invalid memory_contract: {e}"))?;
        let r = record.regions;
        Ok(Self { name: record.name, header: r.header, tree: r.tree, indices: r.indices, extra_room: r.extra_room })
    }

    /// May a kernel under this contract leave `region` changed at exit? The output values
    /// always; the index array whenever it is an output (`values_only` false). A borrow
    /// (restored on every path) is allowed in any region; this asks about lasting changes.
    pub fn may_write(&self, region: ContractRegion, values_only: bool) -> bool {
        match region {
            ContractRegion::Values => true,
            ContractRegion::Indices if !values_only => true,
            ContractRegion::Indices => self.indices == RegionMode::MayOverwrite,
            ContractRegion::Header => self.header == RegionMode::MayOverwrite,
            ContractRegion::Tree => self.tree == RegionMode::MayOverwrite,
            ContractRegion::ExtraRoom => self.extra_room == RegionMode::MayOverwrite,
        }
    }
}

/// Contract regions a location can touch. Every input region except the header is placed on
/// one axis with the index base at 0 (tree `[-n_nodes, 0)`, indices `[0, b)`, values `[b, 2b)`,
/// extra room from `2b`), the layout under both header sizes.
pub fn regions_of(loc: &MemLocation, n_nodes: usize, batch_size: usize) -> Vec<ContractRegion> {
    let (n, b) = (n_nodes as i64, batch_size as i64);
    let shift = match loc.region {
        MemRegion::Header => return vec![ContractRegion::Header],
        MemRegion::ExtraRoom => 2 * b,
        MemRegion::Tree => -n,
        MemRegion::Values => b,
        MemRegion::Indices | MemRegion::InputStorage { .. } | MemRegion::TreeAndIndexTail
        | MemRegion::SplitPacket { .. } => 0,
    };
    let (lo, hi) = loc.word_range();
    let (lo, hi) = (lo + shift, hi + shift);
    let mut out = Vec::new();
    for (region, start, end) in [
        (ContractRegion::Header, i64::MIN, -n),
        (ContractRegion::Tree, -n, 0),
        (ContractRegion::Indices, 0, b),
        (ContractRegion::Values, b, 2 * b),
        (ContractRegion::ExtraRoom, 2 * b, i64::MAX),
    ] {
        if lo < end && start < hi {
            out.push(region);
        }
    }
    if matches!(loc.region, MemRegion::SplitPacket { .. }) && !out.contains(&ContractRegion::Tree) {
        out.push(ContractRegion::Tree); // its tree starts share the width
        out.sort();
    }
    out
}

/// Symbolic word content: the XOR of a set of atoms (`None` = the entry value, `Some(v)` = the
/// value of VReg `v`, opaque). XOR is the symmetric difference.
type Content = BTreeSet<Option<VReg>>;

fn xor(a: &Content, b: &Content) -> Content {
    a.symmetric_difference(b).cloned().collect()
}

/// Whether `loc` holds its entry value at exit: every store that can touch it has exactly this
/// location, and replaying them in program order, with each value read through loads of `loc`
/// (which see the content left by the last earlier store) and XORs, ends with the entry value.
/// Covers a save/restore (store, then the value loaded before the first store) and an XOR
/// involution (`x ^ m` stored, later reloaded, `^ m` stored back).
fn restores_entry(ops: &[SsaOp], def: &HashMap<VReg, usize>, loc: MemLocation) -> bool {
    if !matches!(loc.offset, MemOffset::Const(_)) {
        return false;
    }
    let mut stores = Vec::new();
    for (i, op) in ops.iter().enumerate() {
        if op.writes_memory() && op.mem_loc.is_some_and(|l| l.may_alias(&loc)) {
            if op.mem_loc != Some(loc) {
                return false;
            }
            stores.push(i);
        }
    }
    // Content left by the stores before position `p`.
    fn content_before(ops: &[SsaOp], def: &HashMap<VReg, usize>, loc: MemLocation, stores: &[usize],
                      p: usize, depth: usize) -> Content {
        match stores.iter().rev().find(|&&s| s < p) {
            None => BTreeSet::from([None]),
            Some(&s) => match ops[s].srcs.get(1) {
                Some(Operand::VReg(v)) => value(ops, def, loc, stores, *v, depth),
                _ => BTreeSet::from([Some(VReg::scalar(u32::MAX))]),
            },
        }
    }
    fn value(ops: &[SsaOp], def: &HashMap<VReg, usize>, loc: MemLocation, stores: &[usize], v: VReg,
             depth: usize) -> Content {
        let opaque = || BTreeSet::from([Some(v)]);
        let Some(&i) = def.get(&v) else { return opaque() };
        let op = &ops[i];
        if depth > 64 || op.dest != Some(v) {
            return opaque();
        }
        match op.opcode {
            Opcode::Load | Opcode::Vload if op.mem_loc == Some(loc) => {
                content_before(ops, def, loc, stores, i, depth + 1)
            }
            Opcode::Xor => match op.srcs.as_slice() {
                [Operand::VReg(a), Operand::VReg(b)] => xor(&value(ops, def, loc, stores, *a, depth + 1),
                                                            &value(ops, def, loc, stores, *b, depth + 1)),
                _ => opaque(),
            },
            _ => opaque(),
        }
    }
    content_before(ops, def, loc, &stores, ops.len(), 0) == BTreeSet::from([None])
}

/// Reject a store that can leave a preserved region changed. Run on the finished program
/// (after transforms), in program order.
pub fn check_store_legality(
    ops: &[SsaOp],
    contract: &MemoryContract,
    values_only: bool,
    n_nodes: usize,
    batch_size: usize,
) -> Result<(), String> {
    let mut def: Option<HashMap<VReg, usize>> = None;
    for op in ops.iter() {
        if !op.writes_memory() {
            continue;
        }
        let Some(loc) = op.mem_loc else { continue }; // compute_memory_dependencies reports it
        let protected: Vec<&str> = regions_of(&loc, n_nodes, batch_size).into_iter()
            .filter(|&r| !contract.may_write(r, values_only))
            .map(ContractRegion::as_str)
            .collect();
        if protected.is_empty() {
            continue;
        }
        if def.is_none() {
            def = Some(ops.iter().enumerate().filter_map(|(i, o)| o.dest.map(|d| (d, i))).collect());
        }
        if restores_entry(ops, def.as_ref().unwrap(), loc) {
            continue;
        }
        return Err(format!(
            "store op id={} ({}, {:?}) can overwrite the {} region, which memory contract '{}' preserves, \
             and is not a save/restore borrow; build with --memory-contract graded (or '{},{}=may-overwrite') \
             to allow it (source: {:?})",
            op.id, op.opcode.as_str(), loc, protected.join(" and "), contract.name,
            contract.name.split(',').next().unwrap_or("frame-preserving"), protected[0], op.source
        ));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::types::{Engine, VReg};

    fn op(id: usize, opcode: Opcode, dest: Option<VReg>, srcs: Vec<Operand>, loc: MemLocation) -> SsaOp {
        let engine = if matches!(opcode, Opcode::Store | Opcode::Vstore) { Engine::Store } else { Engine::Load };
        let mut o = SsaOp::new(id, engine, opcode, dest, srcs);
        o.mem_loc = Some(loc);
        o
    }

    fn v(i: u32) -> VReg {
        VReg::scalar(i)
    }

    const N: usize = 2047;
    const B: usize = 256;

    #[test]
    fn regions_follow_the_image_order() {
        let r = |loc| regions_of(&loc, N, B);
        use ContractRegion::*;
        assert_eq!(r(MemLocation::word(MemRegion::Header, 3)), vec![Header]);
        assert_eq!(r(MemLocation::block(MemRegion::Tree, 2040, 8)), vec![Tree]);
        assert_eq!(r(MemLocation::block(MemRegion::Tree, 2044, 8)), vec![Tree, Indices]);
        assert_eq!(r(MemLocation::block(MemRegion::InputStorage { batch_size: B }, 252, 8)), vec![Indices, Values]);
        assert_eq!(r(MemLocation::word(MemRegion::ExtraRoom, 0)), vec![ExtraRoom]);
        assert_eq!(r(MemLocation::block(MemRegion::TreeAndIndexTail, -7, 8)), vec![Tree, Indices]);
        assert_eq!(r(MemLocation::word_in(MemRegion::Values, 0, 256)), vec![Values]);
    }

    #[test]
    fn header_store_is_rejected_under_frame_preserving_and_allowed_under_graded() {
        let header = MemLocation::word(MemRegion::Header, 3);
        let ops = vec![op(0, Opcode::Store, None, vec![Operand::VReg(v(1)), Operand::VReg(v(2))], header)];
        let err = check_store_legality(&ops, &MemoryContract::frame_preserving(), true, N, B).unwrap_err();
        assert!(err.contains("header region") && err.contains("'frame-preserving'"), "{err}");
        check_store_legality(&ops, &MemoryContract::graded(), true, N, B).unwrap();
    }

    #[test]
    fn restored_borrow_passes_preserved() {
        let block = MemLocation::block(MemRegion::Tree, 64, 8);
        let (addr, saved, data) = (|| Operand::VReg(v(1)), VReg::vector(2), VReg::vector(3));
        let mut ops = vec![
            op(0, Opcode::Vload, Some(saved), vec![addr()], block),
            op(1, Opcode::Vstore, None, vec![addr(), Operand::VReg(data)], block),
            op(2, Opcode::Vload, Some(VReg::vector(4)), vec![addr()], block),
            op(3, Opcode::Vstore, None, vec![addr(), Operand::VReg(saved)], block),
        ];
        check_store_legality(&ops, &MemoryContract::frame_preserving(), true, N, B).unwrap();
        // Without the restore the staging store is a lasting overwrite.
        ops.pop();
        assert!(check_store_legality(&ops, &MemoryContract::frame_preserving(), true, N, B).is_err());
        // A save taken after the first store does not hold the entry value.
        let late = vec![
            op(0, Opcode::Vstore, None, vec![addr(), Operand::VReg(data)], block),
            op(1, Opcode::Vload, Some(saved), vec![addr()], block),
            op(2, Opcode::Vstore, None, vec![addr(), Operand::VReg(saved)], block),
        ];
        assert!(check_store_legality(&late, &MemoryContract::frame_preserving(), true, N, B).is_err());
    }

    #[test]
    fn xor_involution_restores_the_entry_value() {
        let block = MemLocation::block(MemRegion::Tree, 64, 8);
        let (addr, mask) = (|| Operand::VReg(v(1)), VReg::vector(9));
        let xor_op = |id, dest, a| {
            let mut o = SsaOp::new(id, Engine::Valu, Opcode::Xor, Some(dest), vec![Operand::VReg(a), Operand::VReg(mask)]);
            o.mem_loc = None;
            o
        };
        let mut ops = vec![
            op(0, Opcode::Vload, Some(VReg::vector(2)), vec![addr()], block),
            xor_op(1, VReg::vector(3), VReg::vector(2)),
            op(2, Opcode::Vstore, None, vec![addr(), Operand::VReg(VReg::vector(3))], block),
            op(3, Opcode::Vload, Some(VReg::vector(4)), vec![addr()], block),
            xor_op(4, VReg::vector(5), VReg::vector(4)),
            op(5, Opcode::Vstore, None, vec![addr(), Operand::VReg(VReg::vector(5))], block),
        ];
        check_store_legality(&ops, &MemoryContract::frame_preserving(), true, N, B).unwrap();
        // One application only: the tree keeps the encoded words.
        ops.truncate(3);
        assert!(check_store_legality(&ops, &MemoryContract::frame_preserving(), true, N, B).is_err());
    }

    #[test]
    fn index_stores_depend_on_the_output_contract() {
        let idx = MemLocation::block(MemRegion::Indices, 0, 8);
        let ops = vec![op(0, Opcode::Vstore, None, vec![Operand::VReg(v(1)), Operand::VReg(VReg::vector(2))], idx)];
        let mut strict = MemoryContract::frame_preserving();
        strict.indices = RegionMode::Preserved;
        assert!(check_store_legality(&ops, &strict, true, N, B).is_err());
        check_store_legality(&ops, &strict, false, N, B).unwrap(); // full output: the indices are an output
        check_store_legality(&ops, &MemoryContract::frame_preserving(), true, N, B).unwrap();
    }

    #[test]
    fn parses_the_python_record() {
        let text = r#"{"preset": "frame-preserving", "name": "frame-preserving,tree=may-overwrite",
            "regions": {"header": "preserved", "tree": "may-overwrite", "indices": "may-overwrite",
            "extra_room": "may-overwrite"}, "layouts": ["frozen7", "local8"]}"#;
        let c = MemoryContract::from_json(text).unwrap();
        assert!(c.may_write(ContractRegion::Tree, true) && !c.may_write(ContractRegion::Header, true));
        assert_eq!(c.name, "frame-preserving,tree=may-overwrite");
        assert!(MemoryContract::from_json(r#"{"name": "x", "regions": {}}"#).is_err());
    }
}
