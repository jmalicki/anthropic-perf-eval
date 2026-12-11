//! Prove redundant difference constraints against rows that will survive compaction.
//!
//! Recognize two-variable unit-coefficient linear rows with a single domain interval.
//! A proof probes the smaller endpoint neighborhood using ordered-map lookups and
//! scans each matching pair's parallel edges for its strongest usable lag.
//! Physical removal remaps interval row indices in cumulative and both no-overlap forms.

use cp_sat::proto::{constraint_proto::Constraint, ConstraintProto, CpModelProto, IntegerVariableProto};
use std::collections::BTreeMap;

#[derive(Clone, Copy)]
struct Edge {
    row: usize,
    lag: i128,
}

type Neighbors = BTreeMap<usize, Vec<Edge>>;

#[derive(Clone, Copy, PartialEq, Eq)]
enum RowState {
    Available,
    Retained,
    Removed,
}

/// Find the graph edges (d[target] - d[source] >= lag) encoded by a linear row.
/// A bounded row may support a proof in either direction, but remains in the model.
fn difference_row(row: &ConstraintProto, variables: &[IntegerVariableProto]) -> Option<(usize, usize, i64, i64)> {
    let Constraint::Linear(linear) = row.constraint.as_ref()? else {
        return None;
    };
    let [first, second] = linear.vars[..] else {
        return None;
    };
    let (source, target) = match linear.coeffs.as_slice() {
        [1, -1] => (second, first),
        [-1, 1] => (first, second),
        _ => return None,
    };
    let source = usize::try_from(source).ok()?;
    let target = usize::try_from(target).ok()?;
    let [lower, upper] = linear.domain[..] else {
        return None;
    };
    if source == target
        || source >= variables.len()
        || target >= variables.len()
        || lower > upper
        || row.enforcement_literal.iter().any(|&literal| {
            let var = if literal < 0 { !literal } else { literal } as usize;
            !variables.get(var).is_some_and(
                |var| matches!(var.domain.first().zip(var.domain.last()), Some((&lo, &hi)) if lo >= 0 && hi <= 1),
            )
        })
    {
        return None;
    }
    Some((source, target, lower, upper))
}

fn best_support(edges: &[Edge], candidate: Edge, states: &[RowState], rows: &[ConstraintProto]) -> Option<Edge> {
    let guards = &rows[candidate.row].enforcement_literal;
    edges
        .iter()
        .copied()
        .filter(|edge| {
            edge.row != candidate.row
                && states[edge.row] != RowState::Removed
                && rows[edge.row].enforcement_literal.iter().all(|guard| guards.contains(guard))
        })
        .max_by_key(|edge| edge.lag)
}

fn find_redundant_rows(model: &CpModelProto) -> Vec<RowState> {
    let mut outgoing = vec![Neighbors::new(); model.variables.len()];
    let mut incoming = vec![Neighbors::new(); model.variables.len()];
    let mut candidates = Vec::new();
    let mut add_edge = |source: usize, target: usize, edge| {
        outgoing[source].entry(target).or_default().push(edge);
        incoming[target].entry(source).or_default().push(edge);
    };
    for (row, constraint) in model.constraints.iter().enumerate() {
        let Some((source, target, lower, upper)) = difference_row(constraint, &model.variables) else {
            continue;
        };
        if lower != i64::MIN {
            let edge = Edge { row, lag: i128::from(lower) };
            add_edge(source, target, edge);
            if upper == i64::MAX {
                candidates.push((source, target, edge));
            }
        }
        if upper != i64::MAX {
            let edge = Edge { row, lag: -i128::from(upper) };
            add_edge(target, source, edge);
            if lower == i64::MIN {
                candidates.push((target, source, edge));
            }
        }
    }

    let mut states = vec![RowState::Available; model.constraints.len()];
    for (source, target, candidate) in candidates {
        if states[candidate.row] != RowState::Available {
            continue;
        }
        let starts = &outgoing[source];
        let ends = &incoming[target];
        let best = |edges: &[Edge]| best_support(edges, candidate, &states, &model.constraints);

        if let Some(direct) = best(&starts[&target]).filter(|other| other.lag >= candidate.lag) {
            states[candidate.row] = RowState::Removed;
            states[direct.row] = RowState::Retained;
            continue;
        }

        // Probe only the smaller neighborhood, even when either endpoint is a hub.
        let smaller = if starts.len() <= ends.len() { starts } else { ends };
        let path = smaller.keys().find_map(|middle| {
            let first = best(starts.get(middle)?)?;
            let second = best(ends.get(middle)?)?;
            // Edges have distinct endpoints, so these legs cannot come from the
            // same row when source and target are also distinct. Use widened lags
            // so adding the inequalities is exact, even near the proto limits.
            (first.lag + second.lag >= candidate.lag).then_some((first.row, second.row))
        });
        if let Some((first, second)) = path {
            // A support row can never later be removed. Each removed row is
            // therefore implied directly by constraints in the final model.
            states[candidate.row] = RowState::Removed;
            states[first] = RowState::Retained;
            states[second] = RowState::Retained;
        }
    }
    states
}

fn interval_references(constraint: Option<&mut Constraint>) -> [&mut [i32]; 2] {
    match constraint {
        Some(Constraint::Cumulative(row)) => [&mut row.intervals, &mut []],
        Some(Constraint::NoOverlap(row)) => [&mut row.intervals, &mut []],
        Some(Constraint::NoOverlap2d(row)) => [&mut row.x_intervals, &mut row.y_intervals],
        _ => [&mut [], &mut []],
    }
}

/// Remove implied rows in place and repair the proto fields that index constraint rows.
/// Call after the last use of any builder handles that refer to constraints.
pub(super) fn compact_precedence(model: &mut CpModelProto) -> usize {
    let states = find_redundant_rows(model);
    let removed: Vec<bool> = states.iter().map(|&state| state == RowState::Removed).collect();
    remove_rows(model, &removed)
}

/// Delete the rows marked in `removed` (indexed like `model.constraints`) and remap every
/// interval reference of the rows kept. Removing an interval row that a kept row references
/// is a caller error and leaves the model untouched, as does any malformed reference.
///
/// # Returns
/// The number of rows deleted (0 when the model was left untouched).
pub(super) fn remove_rows(model: &mut CpModelProto, removed: &[bool]) -> usize {
    let count = removed.iter().filter(|&&r| r).count();
    if count == 0 || removed.len() != model.constraints.len() {
        return 0;
    }

    let mut next = 0;
    let interval_indices: Vec<_> = model
        .constraints
        .iter()
        .zip(removed)
        .map(|(row, &gone)| {
            let index = match row.constraint {
                Some(Constraint::Interval(_)) if !gone => Some(next),
                _ => None,
            };
            if !gone {
                next += 1;
            }
            index
        })
        .collect();
    let remap = |index: i32| interval_indices.get(index as usize).copied().flatten();
    // Keep any malformed references intact for OR-Tools' validator to diagnose.
    for row in &mut model.constraints {
        if interval_references(row.constraint.as_mut()).into_iter().flatten().any(|index| remap(*index).is_none()) {
            return 0;
        }
    }

    let mut gone = removed.iter();
    model.constraints.retain_mut(|row| {
        if gone.next() == Some(&true) {
            return false;
        }
        for index in interval_references(row.constraint.as_mut()).into_iter().flatten() {
            *index = remap(*index).expect("validated interval reference");
        }
        true
    });
    count
}

#[cfg(test)]
mod tests {
    use super::*;
    use cp_sat::proto::{
        CumulativeConstraintProto, IntervalConstraintProto, LinearConstraintProto, NoOverlap2DConstraintProto,
        NoOverlapConstraintProto,
    };

    fn row(name: &str, constraint: Constraint) -> ConstraintProto {
        ConstraintProto { name: name.into(), constraint: Some(constraint), ..Default::default() }
    }

    fn difference(name: &str, source: i32, target: i32, domain: [i64; 2], guards: &[i32]) -> ConstraintProto {
        let mut constraint = row(
            name,
            Constraint::Linear(LinearConstraintProto {
                vars: vec![source, target],
                coeffs: vec![-1, 1],
                domain: domain.to_vec(),
            }),
        );
        constraint.enforcement_literal = guards.to_vec();
        constraint
    }

    fn variable(domain: [i64; 2]) -> IntegerVariableProto {
        IntegerVariableProto { domain: domain.to_vec(), ..Default::default() }
    }

    #[test]
    fn uses_only_retained_rows_with_compatible_guards_and_lags() {
        let mut model = CpModelProto {
            variables: [vec![variable([0, 10]); 4], vec![variable([0, 1]); 3]].concat(),
            constraints: vec![
                difference("redundant", 0, 2, [4, i64::MAX], &[4, -6]),
                difference("weak alternative", 0, 1, [1, i64::MAX], &[4]),
                difference("first leg", 0, 1, [2, i64::MAX], &[4, 4]),
                difference("second leg upper bound", 2, 1, [i64::MIN, -2], &[-6]),
                difference("alternative duplicate", 0, 1, [2, i64::MAX], &[4]),
                difference("too strong", 0, 2, [5, i64::MAX], &[4, -6, 6]),
                difference("missing negative guard", 0, 2, [3, i64::MAX], &[4]),
                difference("opposite guard", 0, 2, [4, i64::MAX], &[4, 5]),
                difference("bounded", 0, 3, [4, 6], &[4, -6]),
                difference("direct via bounded", 0, 3, [3, i64::MAX], &[4, -6]),
                difference("malformed guard", 0, 3, [2, i64::MAX], &[0]),
            ],
            ..Default::default()
        };
        assert_eq!(compact_precedence(&mut model), 4);
        let names: Vec<_> = model.constraints.iter().map(|row| row.name.as_str()).collect();
        assert_eq!(
            names,
            [
                "second leg upper bound",
                "alternative duplicate",
                "too strong",
                "missing negative guard",
                "opposite guard",
                "bounded",
                "malformed guard",
            ],
        );
        assert_eq!(compact_precedence(&mut model), 0);
    }

    #[test]
    fn remaps_every_interval_reference_without_reordering_rows() {
        let interval = || Constraint::Interval(IntervalConstraintProto::default());
        let mut model = CpModelProto {
            variables: vec![variable([0, 10]); 2],
            constraints: vec![
                row("a", interval()),
                difference("duplicate", 0, 1, [1, i64::MAX], &[]),
                row("b", interval()),
                difference("retained", 0, 1, [1, i64::MAX], &[]),
                row(
                    "cumulative",
                    Constraint::Cumulative(CumulativeConstraintProto {
                        intervals: vec![2, 0, 2],
                        ..Default::default()
                    }),
                ),
                row("no overlap", Constraint::NoOverlap(NoOverlapConstraintProto { intervals: vec![2, 0] })),
                row(
                    "no overlap 2d",
                    Constraint::NoOverlap2d(NoOverlap2DConstraintProto {
                        x_intervals: vec![0, 2],
                        y_intervals: vec![2, 0],
                    }),
                ),
            ],
            ..Default::default()
        };
        let mut expected = model.clone();
        expected.constraints.remove(1);
        for (row, references) in expected.constraints[3..].iter_mut().zip([
            [vec![1, 0, 1], vec![]],
            [vec![1, 0], vec![]],
            [vec![0, 1], vec![1, 0]],
        ]) {
            for (field, expected) in interval_references(row.constraint.as_mut()).into_iter().zip(references) {
                field.copy_from_slice(&expected);
            }
        }
        assert_eq!(compact_precedence(&mut model), 1);
        assert_eq!(model, expected);
    }

    #[test]
    fn leaves_model_untouched_if_any_interval_reference_is_invalid() {
        // Row 0 would be removed, moving the valid interval from index 1 to index 0.
        // Each bad reference is checked before any deletion or index repair.
        for invalid in [-1, 5, 0] {
            let mut model = CpModelProto {
                variables: vec![variable([0, 10]); 2],
                constraints: vec![
                    difference("duplicate", 0, 1, [1, i64::MAX], &[]),
                    row("interval", Constraint::Interval(IntervalConstraintProto::default())),
                    difference("retained", 0, 1, [1, i64::MAX], &[]),
                    row("valid", Constraint::NoOverlap(NoOverlapConstraintProto { intervals: vec![1] })),
                    row(
                        "invalid",
                        Constraint::NoOverlap2d(NoOverlap2DConstraintProto {
                            x_intervals: vec![1],
                            y_intervals: vec![invalid],
                        }),
                    ),
                ],
                ..Default::default()
            };
            let original = model.clone();
            assert_eq!(compact_precedence(&mut model), 0, "index {invalid}");
            assert_eq!(model, original, "index {invalid}");
        }
    }

    #[test]
    #[ignore = "requires CPSAT_COMPACTION_INPUT and CPSAT_COMPACTION_OUTPUT"]
    fn replay_exported_model() {
        use prost::Message;
        use std::io::Write;

        let input = std::env::var_os("CPSAT_COMPACTION_INPUT").expect("set the input protobuf path");
        let output = std::env::var_os("CPSAT_COMPACTION_OUTPUT").expect("set a new output path");
        let data = std::fs::read(input).expect("read the model protobuf");
        let mut model = CpModelProto::decode(data.as_slice()).expect("decode the model protobuf");
        let before = model.constraints.len();
        let started = std::time::Instant::now();
        let removed = compact_precedence(&mut model);
        let elapsed = started.elapsed();

        std::fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(output)
            .expect("create a new output protobuf")
            .write_all(&model.encode_to_vec())
            .expect("write the compact model protobuf");
        eprintln!(
            "{before} -> {} constraints ({removed} removed) in {:.6}s",
            model.constraints.len(),
            elapsed.as_secs_f64(),
        );
    }

    #[test]
    fn sums_lags_without_overflow() {
        let mut model = CpModelProto {
            variables: vec![variable([0, 10]); 3],
            constraints: vec![
                difference("redundant", 0, 2, [i64::MAX - 1, i64::MAX], &[]),
                difference("first", 0, 1, [i64::MAX - 1, i64::MAX], &[]),
                difference("second", 1, 2, [2, i64::MAX], &[]),
            ],
            ..Default::default()
        };
        assert_eq!(compact_precedence(&mut model), 1);
        assert_eq!(model.constraints[0].name, "first");
    }
}
