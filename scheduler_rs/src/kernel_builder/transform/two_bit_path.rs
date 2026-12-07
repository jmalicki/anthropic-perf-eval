//! Replace a live two-bit path update by two vector selects on the flow engine.
//! The original destination retains its exact value and all of its readers.

use std::collections::{BTreeMap, HashSet};

use crate::types::{Engine, Opcode, Operand, RegionKind, SsaOp, VReg, VecConstEncoding};

use super::super::SsaProgram;
use super::affine_packet_address::check_path_facts;
use super::graph::SsaGraph;
use super::report::{counts_of, dce_counts, sub, RuleReport};
use super::select_bits::{BitForm, BitPaths};
use super::surgery::{Finished, Stamp, Surgery};
use super::values::{safe_literals, MemoryLayout, ValueFacts};

const RULE: &str = "two-bit-path";
const SITE_KIND: &str = "two-bit path update";

struct Site {
    round: u32,
    index: usize,
    dest: VReg,
    first: VReg,
    two: VReg,
    second: VReg,
}

fn match_site(graph: &SsaGraph, values: &ValueFacts, paths: &BitPaths, index: usize) -> Option<Site> {
    let op = &graph.ops[index];
    let region = op.region?;
    let round = region.round?;
    let dest = op.dest?;
    if region.kind != RegionKind::IndexStep
        || op.engine != Engine::Valu
        || op.opcode != Opcode::MultiplyAdd
        || op.trace_id.is_some()
        || op.keep_live.as_ref().is_some_and(|inputs| !inputs.is_empty())
        || graph.is_kept_live(dest)
    {
        return None;
    }
    let [Operand::VReg(first), Operand::VReg(two), Operand::VReg(second)] = op.srcs.as_slice() else {
        return None;
    };
    let BitForm::Pos(bits) = paths.form(graph, values, dest)? else {
        return None;
    };
    if bits.as_slice() != [*first, *second]
        || values.value(graph, *two) != Some(2)
        || values.relies_on_assumption(graph, *two)
        || paths.assumed(index)
    {
        return None;
    }
    Some(Site { round, index, dest, first: *first, two: *two, second: *second })
}

fn select(dest: VReg, condition: VReg, yes: VReg, no: VReg) -> SsaOp {
    SsaOp::new(
        0,
        Engine::Flow,
        Opcode::Vselect,
        Some(dest),
        vec![Operand::VReg(condition), Operand::VReg(yes), Operand::VReg(no)],
    )
}

/// On Boolean lanes `2*first + second = select(first, select(second, 3, 2), second)`.
/// The per-round caps apply to eligible sites in emission order. Discover all
/// candidates even when the plan requests zero rewrites.
pub(crate) fn apply_two_bit_path(
    program: SsaProgram,
    layout: MemoryLayout,
    prefix: Option<&[usize]>,
) -> Result<(SsaProgram, RuleReport, Vec<(u32, usize)>), String> {
    let mut report = RuleReport { rule: RULE, ..Default::default() };
    if let Err(why) = check_path_facts(&program, true) {
        report.refused = Some(why);
        return Ok((program, report, Vec::new()));
    }
    let (sites, candidates) = {
        let graph = SsaGraph::new(&program.ops, &program.vector_group_lanes);
        let zero = program.zero_vreg;
        let (literals, _) = safe_literals(&graph, zero.is_some(), &HashSet::new());
        let words = ValueFacts::uniform_words(&graph, zero);
        if graph.ops.iter().any(|op| {
            op.vector_const_alternatives
                .as_ref()
                .is_some_and(|menu| menu.iter().any(|encoding| *encoding != VecConstEncoding::Broadcast))
                || (matches!(op.opcode, Opcode::Const | Opcode::ConstChoice)
                    && op.dest.is_none_or(|dest| !literals.contains_key(&dest)))
                // A rewrite may remove the first supplier of a numeric tag.
                // Every later definition of that tag must supply the same word.
                || op.produces_constant.is_some_and(|tag| {
                    op.dest.and_then(|dest| words.value(&graph, dest)).map(|value| value as u32) != Some(tag as u32)
                })
        }) {
            report.refused = Some("two-bit path requires proved constant encodings".into());
            return Ok((program, report, Vec::new()));
        }
        let values = ValueFacts::compute(&graph, zero, &layout, &[]);
        let paths = BitPaths::compute(&graph, &values, &layout, &[]);
        let live = graph.live();
        let mut candidates = BTreeMap::new();
        let sites = (0..graph.ops.len())
            .filter(|&i| live[i])
            .filter_map(|i| match_site(&graph, &values, &paths, i))
            .filter(|site| {
                let count = candidates.entry(site.round).or_insert(0);
                *count += 1;
                prefix.is_none_or(|p| p.get(site.round as usize).is_some_and(|cap| *count <= *cap))
            })
            .collect::<Vec<_>>();
        (sites, candidates.into_iter().collect())
    };
    let Some(first) = sites.first() else {
        return Ok((program, report, candidates));
    };

    let before = dce_counts(&program);
    let mut surgery = Surgery::new(program)?;
    // The first site has three proven, already-defined vector operands, so
    // there is an insertion point before it. Later sites reuse this broadcast.
    let three = surgery.vector_constant(3, first.index - 1, &Stamp::default(), &Stamp::default());
    for site in sites {
        let mut stamp = Stamp::of(&surgery.ops()[site.index]);
        stamp.symmetry_hint = None;
        let hi = surgery.fresh(true);
        let replacement = [select(hi, site.second, three, site.two), select(site.dest, site.first, hi, site.second)];
        if let (Ok(old), Ok(new)) = (counts_of([&surgery.ops()[site.index]]), counts_of(&replacement)) {
            *report.site_classes.entry((SITE_KIND, sub(&new, &old))).or_default() += 1;
        }
        for op in replacement {
            surgery.insert_before(site.index, op, &stamp);
        }
        surgery.remove(site.index);
        *report.sites.entry(SITE_KIND).or_default() += 1;
    }
    match surgery.finish_or_refuse()? {
        Finished::Done(program, edits) => {
            report.surgery = edits;
            match (before, dce_counts(&program)) {
                (Ok(before), Ok(after)) => report.close(&before, &after),
                (Err(why), _) | (_, Err(why)) => report.cost_error = Some(why),
            }
            Ok((program, report, candidates))
        }
        Finished::Refused(program, why) => {
            report.refused = Some(why);
            Ok((program, report, candidates))
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::kernel_builder::config::{CachedSelect, IndexForm, ProblemSpec, SelectBitSource};
    use crate::kernel_builder::transform::tests::{canonical_ops, clone_program, raw_program};
    use crate::types::ConstEncoding;

    fn fixture() -> SsaProgram {
        let mut program = raw_program(&ProblemSpec {
            forest_height: 5,
            n_nodes: 63,
            rounds: 5,
            batch_size: 32,
            index_form: IndexForm::Mirrored,
            cached_select: CachedSelect::BitsFlow,
            select_bit_source: SelectBitSource::Path,
            shallow_packet_groups: vec![2],
            values_only: true,
            ..Default::default()
        });
        let zero = program.zero_vreg.unwrap();
        let fresh = VReg::vector(program.vreg_count);
        program.vreg_count += 1;
        program.ops.insert(0, SsaOp::new(0, Engine::Valu, Opcode::Eq, Some(fresh), vec![Operand::VReg(zero); 2]));
        for (index, op) in program.ops.iter_mut().enumerate() {
            op.id = index;
        }
        program
    }

    #[test]
    fn canonical_zero_equality_preserves_two_bit_discovery() {
        let program = fixture();
        let (_, report, sites) = apply_two_bit_path(program, MemoryLayout::problem_with_tree(63, 32), None).unwrap();
        assert!(report.refused.is_none(), "{report:?}");
        assert_eq!(sites, [(1, 4)]);
        assert_eq!(report.n_sites(), 4);
    }

    #[test]
    fn rejects_a_written_zero_and_an_incorrect_constant_menu() {
        let canonical = fixture();
        let zero = canonical.zero_vreg.unwrap();
        let mut written_zero = clone_program(&canonical);
        written_zero.ops.insert(0, SsaOp::new(0, Engine::Load, Opcode::Const, Some(zero), vec![Operand::Imm(7)]));
        for (index, op) in written_zero.ops.iter_mut().enumerate() {
            op.id = index;
        }
        let mut bad_menu = canonical;
        let literal = bad_menu.ops.iter_mut().find(|op| op.opcode == Opcode::ConstChoice).unwrap();
        let [Operand::Imm(word)] = literal.srcs[..] else { panic!("nonliteral const choice") };
        literal.const_alternatives = Some(vec![ConstEncoding::Load, ConstEncoding::AddImm { value: word ^ 1 }]);

        for (program, reason) in [(written_zero, "reserved zero"), (bad_menu, "proved constant encodings")] {
            let before = canonical_ops(&program);
            let (returned, report, sites) =
                apply_two_bit_path(program, MemoryLayout::problem_with_tree(63, 32), None).unwrap();
            assert!(sites.is_empty());
            assert!(report.refused.as_deref().is_some_and(|why| why.contains(reason)), "{report:?}");
            assert_eq!(canonical_ops(&returned), before);
        }
    }
}
