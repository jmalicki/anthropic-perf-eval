//! Primary issue clocks that can be charged to the shorter FLOW calendar.

use std::collections::HashSet;

use super::super::alt_groups::{Expansion, Optional};
use super::super::makespan_rows::StaticPaths;
use super::super::op_times::OpTimes;
use super::FLOW_TAIL;
use crate::types::Engine;

/// The caller intersects these clocks with the actual FLOW intervals. In particular
/// an alternate route only consumes capacity when its interval is present.
pub(super) fn deadlines(times: &[OpTimes], paths: &StaticPaths, expansion: Option<&Expansion>) -> HashSet<i32> {
    times
        .iter()
        .enumerate()
        .filter(|&(i, _)| paths.tail[i] >= FLOW_TAIL || expansion.is_some_and(|e| producer_fits(e, paths, i)))
        .map(|(_, time)| time.issue().index())
        .collect()
}

// projected_paths omits optional producers. Outside joint vector-constant
// rewrites, AltVars::add_producer_constraints requires at least one of these
// readers to be present whenever the producer is present. A hard RAW edge
// from FLOW gives that reader at least one tick of latency. Every possible
// reader must establish the deadline, even if just one arm uses the producer.
fn producer_fits(exp: &Expansion, paths: &StaticPaths, i: usize) -> bool {
    let Some(Optional::Producer { readers }) = &exp.optional[i] else { return false };
    let op = &exp.ops[i];
    op.engine == Engine::Flow
        && !readers.is_empty()
        && readers.iter().all(|&r| paths.tail[r] >= FLOW_TAIL - 1 && exp.ops[r].hard_deps().any(|id| id == op.id))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::types::{Opcode, SsaOp};

    #[test]
    fn every_reader_must_prove_the_tail_on_every_encoding() {
        let producer = SsaOp::new(42, Engine::Flow, Opcode::Vselect, None, vec![]);
        let mut reader = SsaOp::new(43, Engine::Valu, Opcode::MultiplyAdd, None, vec![]);
        reader.dep_ids.insert(producer.id);
        let mut other = reader.clone();
        other.id = 44;
        let mut exp = Expansion {
            ops: vec![producer, reader, other],
            optional: vec![
                Some(Optional::Producer { readers: vec![1, 2] }),
                Some(Optional::Impl { g: 0, k: 0 }),
                Some(Optional::Impl { g: 0, k: 1 }),
            ],
            ..Default::default()
        };
        let mut paths = StaticPaths { head: vec![0; 3], tail: vec![0, FLOW_TAIL - 1, FLOW_TAIL + 2] };
        assert!(producer_fits(&exp, &paths, 0));
        paths.tail[1] -= 1;
        assert!(!producer_fits(&exp, &paths, 0));
        paths.tail[1] += 1;
        exp.ops[2].vselect_only_deps.insert(42);
        assert!(!producer_fits(&exp, &paths, 0));
        exp.ops[2].dep_ids.clear();
        exp.ops[2].vselect_only_deps.clear();
        assert!(!producer_fits(&exp, &paths, 0));
    }
}
