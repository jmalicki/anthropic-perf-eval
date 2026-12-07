//! Derive redundant FLOW service floors for each arm of an exactly-one group.

use cp_sat::proto::{constraint_proto::Constraint, ConstraintProto, CpModelProto};
use std::collections::{BTreeMap, BTreeSet, VecDeque};

use super::fork_join::{clock, constant};

/// Cap preparation and case analysis together. Exhaustion discards the entire
/// result before the caller changes the model.
const WORK_LIMIT: usize = 4_000_000;
const CASE_LIMIT: usize = 32;

#[derive(Clone, Debug)]
pub(super) struct Service {
    pub(super) lower: i64,
    pub(super) jobs: usize,
    pub(super) release: i128,
    pub(super) tail: i128,
}

#[derive(Debug)]
pub(super) struct Analysis {
    pub(super) arms: Vec<Vec<Option<Service>>>,
    pub(super) work: Work,
    pub(super) exhausted: bool,
}

#[derive(Debug, Default)]
pub(super) struct Work {
    pub(super) total: usize,
    pub(super) source_rows: usize,
    pub(super) terms: usize,
    pub(super) clauses: usize,
    pub(super) case_rows: usize,
    pub(super) intervals: usize,
    pub(super) graph: usize,
    pub(super) windows: usize,
}

struct Budget {
    limit: usize,
    work: Work,
}

#[derive(Clone, Copy)]
enum Step {
    Source,
    Term,
    Clause,
    Case,
    Interval,
    Graph,
    Window,
}

#[derive(Debug)]
struct Exhausted;

impl Budget {
    fn charge(&mut self, step: Step, count: usize) -> Result<(), Exhausted> {
        let total = self.work.total.checked_add(count).ok_or(Exhausted)?;
        if total > self.limit {
            return Err(Exhausted);
        }
        self.work.total = total;
        let work = match step {
            Step::Source => &mut self.work.source_rows,
            Step::Term => &mut self.work.terms,
            Step::Clause => &mut self.work.clauses,
            Step::Case => &mut self.work.case_rows,
            Step::Interval => &mut self.work.intervals,
            Step::Graph => &mut self.work.graph,
            Step::Window => &mut self.work.windows,
        };
        *work += count;
        Ok(())
    }
}

type Graph = Vec<Vec<(usize, i128)>>;

#[derive(Clone)]
struct Paths {
    outgoing: Graph,
    incoming: Graph,
    edges: usize,
}

impl Paths {
    fn new(n: usize) -> Self {
        Self { outgoing: vec![vec![]; n], incoming: vec![vec![]; n], edges: 0 }
    }

    fn edge(&mut self, before: usize, after: usize, lag: i128) {
        self.outgoing[before].push((after, lag));
        self.incoming[after].push((before, lag));
        self.edges += 1;
    }
}

fn coordinate(literal: i32) -> usize {
    (if literal >= 0 { literal } else { !literal }) as usize
}

fn truth(fixed: &[Option<i64>], literal: i32) -> Option<bool> {
    fixed.get(coordinate(literal)).copied().flatten().map(|v| v == i64::from(literal >= 0))
}

fn assume(fixed: &mut [Option<i64>], literal: i32) -> Option<bool> {
    let slot = fixed.get_mut(coordinate(literal))?;
    let value = i64::from(literal >= 0);
    match slot {
        Some(old) if *old != value => None,
        Some(_) => Some(false),
        None => {
            *slot = Some(value);
            Some(true)
        }
    }
}

fn active(fixed: &[Option<i64>], guards: &[i32]) -> bool {
    guards.iter().all(|&lit| truth(fixed, lit) == Some(true))
}

type AffinePart<'a> = (&'a [i32], &'a [i64], i64, i128);

struct Difference<'a> {
    guards: &'a [i32],
    terms: Vec<(usize, i128)>,
    bias: i128,
    lo: Option<i64>,
    hi: Option<i64>,
}

impl<'a> Difference<'a> {
    // Normalize once. Variables whose domains are not Boolean can never
    // acquire an arm-specific value, so a row with three of them is unusable.
    fn normalize(
        guards: &'a [i32],
        parts: &[AffinePart<'_>],
        lo: Option<i64>,
        hi: Option<i64>,
        fixed: &[Option<i64>],
        boolean: &[bool],
    ) -> Option<Self> {
        let mut coefficients = BTreeMap::new();
        let mut bias = 0_i128;
        for &(vars, coeffs, offset, sign) in parts {
            if vars.len() != coeffs.len() {
                return None;
            }
            bias = bias.checked_add(i128::from(offset) * sign)?;
            for (&var, &coeff) in vars.iter().zip(coeffs) {
                let var = usize::try_from(var).ok()?;
                let coeff = i128::from(coeff) * sign;
                if let Some(value) = *fixed.get(var)? {
                    bias = bias.checked_add(coeff * i128::from(value))?;
                } else {
                    let entry = coefficients.entry(var).or_insert(0_i128);
                    *entry = entry.checked_add(coeff)?;
                }
            }
        }
        let terms: Vec<_> = coefficients.into_iter().filter(|&(_, coeff)| coeff != 0).collect();
        let mut non_boolean = terms.iter().filter(|&&(var, _)| !boolean[var]).map(|&(_, c)| c);
        if !matches!(
            (non_boolean.next(), non_boolean.next(), non_boolean.next()),
            (None, None, None) | (Some(-1 | 1), None, None) | (Some(-1), Some(1), None) | (Some(1), Some(-1), None)
        ) {
            return None;
        }
        Some(Self { guards, terms, bias, lo, hi })
    }

    fn install(&self, fixed: &[Option<i64>], paths: &mut Paths) -> Option<()> {
        if !active(fixed, self.guards) {
            return Some(());
        }
        let zero = fixed.len();
        let (mut before, mut after) = (zero, zero);
        let mut bias = self.bias;
        for &(var, coeff) in &self.terms {
            if let Some(value) = fixed[var] {
                bias = bias.checked_add(coeff.checked_mul(i128::from(value))?)?;
            } else {
                match coeff {
                    -1 if before == zero => before = var,
                    1 if after == zero => after = var,
                    _ => return Some(()),
                }
            }
        }
        if before != after {
            if let Some(lo) = self.lo {
                paths.edge(before, after, i128::from(lo).checked_sub(bias)?);
            }
            if let Some(hi) = self.hi {
                paths.edge(after, before, bias.checked_sub(i128::from(hi))?);
            }
        }
        Some(())
    }
}

struct Interval<'a> {
    start: usize,
    guards: &'a [i32],
}

struct Resource<'a> {
    capacity: usize,
    intervals: Vec<Interval<'a>>,
}

struct Prepared<'a> {
    fixed: Vec<Option<i64>>,
    base: Paths,
    clauses: Vec<&'a ConstraintProto>,
    conditional: Vec<Difference<'a>>,
    flow: Vec<Resource<'a>>,
}

impl<'a> Prepared<'a> {
    fn new(model: &'a CpModelProto, budget: &mut Budget) -> Result<Option<Self>, Exhausted> {
        let n = model.variables.len();
        budget.charge(Step::Graph, n)?;
        let mut fixed = Vec::with_capacity(n);
        let mut boolean = Vec::with_capacity(n);
        let mut base = Paths::new(n + 1);
        for (i, variable) in model.variables.iter().enumerate() {
            let (Some(&lo), Some(&hi)) = (variable.domain.first(), variable.domain.last()) else {
                return Ok(None);
            };
            fixed.push((lo == hi).then_some(lo));
            boolean.push(lo == 0 && hi == 1);
            base.edge(n, i, i128::from(lo));
            base.edge(i, n, -i128::from(hi));
        }

        let mut clauses = Vec::new();
        let mut conditional = Vec::new();
        let mut flow = Vec::new();
        let install = |rule: Option<Difference<'a>>, conditional: &mut Vec<_>, base: &mut Paths| {
            if let Some(rule) = rule {
                if rule.guards.is_empty() && rule.terms.iter().all(|&(v, _)| !boolean[v]) {
                    rule.install(&fixed, base);
                } else {
                    conditional.push(rule);
                }
            }
        };

        for row in &model.constraints {
            budget.charge(Step::Source, 1)?;
            let guards = row.enforcement_literal.as_slice();
            match row.constraint.as_ref() {
                Some(Constraint::BoolOr(_) | Constraint::BoolAnd(_)) => clauses.push(row),
                Some(Constraint::Linear(expr)) => {
                    let (Some(&lo), Some(&hi)) = (expr.domain.first(), expr.domain.last()) else { continue };
                    budget.charge(Step::Term, expr.vars.len())?;
                    let part = (expr.vars.as_slice(), expr.coeffs.as_slice(), 0, 1);
                    let rule = Difference::normalize(
                        guards,
                        &[part],
                        (lo != i64::MIN).then_some(lo),
                        (hi != i64::MAX).then_some(hi),
                        &fixed,
                        &boolean,
                    );
                    install(rule, &mut conditional, &mut base);
                }
                Some(Constraint::LinMax(expr)) => {
                    let Some(target) = expr.target.as_ref() else { continue };
                    for candidate in &expr.exprs {
                        budget.charge(Step::Term, 1 + target.vars.len() + candidate.vars.len())?;
                        let rule = Difference::normalize(
                            guards,
                            &[
                                (target.vars.as_slice(), target.coeffs.as_slice(), target.offset, 1),
                                (candidate.vars.as_slice(), candidate.coeffs.as_slice(), candidate.offset, -1),
                            ],
                            Some(0),
                            None,
                            &fixed,
                            &boolean,
                        );
                        install(rule, &mut conditional, &mut base);
                    }
                }
                Some(Constraint::Cumulative(resource)) if row.name == "cumul_flow" && guards.is_empty() => {
                    let Some(cap) = resource.capacity.as_ref() else { continue };
                    let Ok(capacity) = usize::try_from(cap.offset) else { continue };
                    if capacity == 0
                        || !constant(Some(cap), cap.offset)
                        || resource.intervals.len() != resource.demands.len()
                    {
                        continue;
                    }
                    budget.charge(Step::Interval, resource.intervals.len())?;
                    if resource.demands.iter().any(|d| !constant(Some(d), d.offset) || d.offset < 0) {
                        continue;
                    }
                    let mut seen = BTreeSet::new();
                    let intervals = resource
                        .intervals
                        .iter()
                        .zip(&resource.demands)
                        .filter_map(|(&id, demand)| {
                            if !constant(Some(demand), 1) || !seen.insert(id) {
                                return None;
                            }
                            let row = model.constraints.get(usize::try_from(id).ok()?)?;
                            let Constraint::Interval(job) = row.constraint.as_ref()? else { return None };
                            let start = clock(job.start.as_ref(), 0, n)?;
                            if !constant(job.size.as_ref(), 1) || clock(job.end.as_ref(), 1, n) != Some(start) {
                                return None;
                            }
                            Some(Interval { start, guards: &row.enforcement_literal })
                        })
                        .collect();
                    flow.push(Resource { capacity, intervals });
                }
                _ => {}
            }
        }
        Ok(Some(Self { fixed, base, clauses, conditional, flow }))
    }

    // Only implications with established antecedents prove presence.
    fn fix(&self, group: &[i32], chosen: i32, budget: &mut Budget) -> Result<Option<Vec<Option<i64>>>, Exhausted> {
        budget.charge(Step::Graph, self.fixed.len())?;
        let mut fixed = self.fixed.clone();
        for &literal in group {
            if assume(&mut fixed, if literal == chosen { literal } else { !literal }).is_none() {
                return Ok(None);
            }
        }
        loop {
            let mut changed = false;
            for row in &self.clauses {
                let Some(Constraint::BoolOr(clause) | Constraint::BoolAnd(clause)) = row.constraint.as_ref() else {
                    continue;
                };
                budget.charge(Step::Clause, 1 + row.enforcement_literal.len() + clause.literals.len())?;
                if !active(&fixed, &row.enforcement_literal) {
                    continue;
                }
                if matches!(row.constraint, Some(Constraint::BoolOr(_))) {
                    let mut remaining = clause.literals.iter().copied().filter(|&l| truth(&fixed, l) != Some(false));
                    let Some(only) = remaining.next() else { return Ok(None) };
                    if remaining.next().is_none() {
                        let Some(new) = assume(&mut fixed, only) else { return Ok(None) };
                        changed |= new;
                    }
                } else {
                    for &literal in &clause.literals {
                        let Some(new) = assume(&mut fixed, literal) else { return Ok(None) };
                        changed |= new;
                    }
                }
            }
            if !changed {
                return Ok(Some(fixed));
            }
        }
    }

    fn case(
        &self,
        makespan: usize,
        group: &[i32],
        chosen: i32,
        budget: &mut Budget,
    ) -> Result<Option<Service>, Exhausted> {
        let Some(fixed) = self.fix(group, chosen, budget)? else { return Ok(None) };
        let n = fixed.len();
        budget.charge(Step::Graph, n + 2 * self.base.edges)?;
        let mut paths = self.base.clone();
        for (i, value) in fixed.iter().enumerate() {
            if let Some(new) = value.filter(|_| self.fixed[i].is_none()) {
                paths.edge(n, i, i128::from(new));
                paths.edge(i, n, -i128::from(new));
            }
        }
        for rule in &self.conditional {
            budget.charge(Step::Case, 1 + rule.guards.len() + rule.terms.len())?;
            if rule.install(&fixed, &mut paths).is_none() {
                return Ok(None);
            }
        }
        let Some(releases) = distances(&paths.outgoing, n, budget)? else { return Ok(None) };
        let Some(tails) = distances(&paths.incoming, makespan, budget)? else { return Ok(None) };
        let mut best = None::<Service>;
        for resource in &self.flow {
            let mut windows = Vec::new();
            for job in &resource.intervals {
                budget.charge(Step::Interval, 1 + job.guards.len())?;
                if active(&fixed, job.guards) {
                    if let (Some(release), Some(tail)) = (releases[job.start], tails[job.start]) {
                        windows.push((release, tail));
                    }
                }
            }
            let window = best_window(windows, resource.capacity, budget)?;
            if let Some(w) = window.filter(|b| best.as_ref().is_none_or(|old| b.lower > old.lower)) {
                best = Some(w);
            }
        }
        Ok(best)
    }
}

fn distances(graph: &Graph, origin: usize, budget: &mut Budget) -> Result<Option<Vec<Option<i128>>>, Exhausted> {
    budget.charge(Step::Graph, graph.len())?;
    let mut labels = vec![None::<i128>; graph.len()];
    let mut depth = vec![0; graph.len()];
    let mut queued = vec![false; graph.len()];
    let mut pending = VecDeque::from([origin]);
    labels[origin] = Some(0);
    queued[origin] = true;
    while let Some(u) = pending.pop_front() {
        queued[u] = false;
        budget.charge(Step::Graph, 1 + graph[u].len())?;
        for &(v, lag) in &graph[u] {
            let Some(next) = labels[u].and_then(|label| label.checked_add(lag)) else { return Ok(None) };
            if labels[v].is_some_and(|old| old >= next) {
                continue;
            }
            depth[v] = depth[u] + 1;
            if depth[v] >= graph.len() {
                return Ok(None);
            }
            labels[v] = Some(next);
            if !queued[v] {
                pending.push_back(v);
                queued[v] = true;
            }
        }
    }
    Ok(Some(labels))
}

fn best_window(
    mut windows: Vec<(i128, i128)>,
    capacity: usize,
    budget: &mut Budget,
) -> Result<Option<Service>, Exhausted> {
    budget.charge(Step::Window, windows.len())?;
    windows.sort_unstable_by(|a, b| b.cmp(a));
    let mut tails = BTreeMap::new();
    let mut best = None::<Service>;
    for (i, &(release, tail)) in windows.iter().enumerate() {
        *tails.entry(tail).or_insert(0) += 1;
        if windows.get(i + 1).is_some_and(|next| next.0 == release) {
            continue;
        }
        let mut jobs = 0;
        for (&tail, count) in tails.iter().rev() {
            budget.charge(Step::Window, 1)?;
            jobs += count;
            // Count available starts inclusively in [release, makespan - tail].
            let lower = release
                .checked_add(tail)
                .and_then(|bound| bound.checked_add(((jobs - 1) / capacity) as i128))
                .and_then(|bound| i64::try_from(bound).ok());
            if let Some(lower) = lower {
                if best.as_ref().is_none_or(|b| (lower, jobs) > (b.lower, b.jobs)) {
                    best = Some(Service { lower, jobs, release, tail });
                }
            }
        }
    }
    Ok(best)
}

/// Inspect the original model once. A deterministic limit applies to work
/// before and during case proofs. If exceeded, there are no eligible rows.
pub(super) fn discover(model: &CpModelProto, makespan: i32, groups: &[Vec<i32>]) -> Analysis {
    discover_with_limit(model, makespan, groups, WORK_LIMIT)
}

fn discover_with_limit(model: &CpModelProto, makespan: i32, groups: &[Vec<i32>], limit: usize) -> Analysis {
    let mut budget = Budget { limit, work: Work::default() };
    let mut analyze = || {
        let Ok(makespan) = usize::try_from(makespan) else { return Ok(vec![]) };
        if makespan >= model.variables.len() || groups.is_empty() {
            return Ok(vec![]);
        }
        let Some(prepared) = Prepared::new(model, &mut budget)? else { return Ok(vec![]) };
        if prepared.flow.is_empty() {
            return Ok(vec![]);
        }
        let mut arms = Vec::new();
        let mut cases = 0;
        for group in groups {
            cases += group.len();
            if cases > CASE_LIMIT {
                break;
            }
            let mut bounds = Vec::with_capacity(group.len());
            for &chosen in group {
                bounds.push(prepared.case(makespan, group, chosen, &mut budget)?);
            }
            arms.push(bounds);
        }
        Ok::<_, Exhausted>(arms)
    };
    let result = analyze();
    let exhausted = result.is_err();
    Analysis { arms: result.unwrap_or_default(), work: budget.work, exhausted }
}
#[cfg(test)]
mod tests {
    use super::*;
    use cp_sat::proto::{
        BoolArgumentProto, ConstraintProto, CumulativeConstraintProto, IntegerVariableProto, IntervalConstraintProto,
        LinearConstraintProto, LinearExpressionProto,
    };

    #[test]
    fn service_counts_only_an_arm_implied_interval_and_uses_its_active_tail() {
        let mut model = CpModelProto {
            variables: [vec![0, 1], vec![0, 1], vec![0, 1], vec![2, 20], vec![2, 20], vec![0, 24]]
                .into_iter()
                .map(|domain| IntegerVariableProto { domain, ..Default::default() })
                .collect(),
            ..Default::default()
        };
        let mut append = |guard, constraint| {
            let index = model.constraints.len() as i32;
            model.constraints.push(ConstraintProto {
                enforcement_literal: guard,
                constraint: Some(constraint),
                ..Default::default()
            });
            index
        };
        append(vec![0], Constraint::BoolOr(BoolArgumentProto { literals: vec![2] }));
        append(vec![1], Constraint::BoolOr(BoolArgumentProto { literals: vec![!2] }));
        let one = || LinearExpressionProto { offset: 1, ..Default::default() };
        let mut intervals = Vec::new();
        for (start, guard) in [(3, vec![]), (4, vec![2])] {
            append(
                guard.clone(),
                Constraint::Linear(LinearConstraintProto {
                    vars: vec![5, start],
                    coeffs: vec![1, -1],
                    domain: vec![3, i64::MAX],
                }),
            );
            let expr = |offset| LinearExpressionProto { vars: vec![start], coeffs: vec![1], offset };
            intervals.push(append(
                guard,
                Constraint::Interval(IntervalConstraintProto {
                    start: Some(expr(0)),
                    size: Some(one()),
                    end: Some(expr(1)),
                }),
            ));
        }
        let resource = append(
            vec![],
            Constraint::Cumulative(CumulativeConstraintProto {
                capacity: Some(one()),
                intervals,
                demands: vec![one(), one()],
            }),
        );
        model.constraints[resource as usize].name = "cumul_flow".into();
        let analysis = discover(&model, 5, &[vec![0, 1]]);
        let result: Vec<_> =
            analysis.arms[0].iter().cloned().map(|arm| arm.map(|b| (b.lower, b.jobs, b.release, b.tail))).collect();
        assert_eq!(result, [Some((6, 2, 2, 3)), Some((5, 1, 2, 3))]);
        assert_eq!(analysis.work.source_rows, model.constraints.len());

        // Run out of budget late enough to have already evaluated source rows
        // and part of the cases. Fall back without retaining a prefix.
        let fallback = discover_with_limit(&model, 5, &[vec![0, 1]], analysis.work.total - 1);
        assert!(fallback.exhausted);
        assert!(fallback.arms.is_empty());
        assert_eq!(fallback.work.source_rows, model.constraints.len());
    }

    #[test]
    #[ignore = "requires an archived native model and does not run the solver"]
    fn audit_guarded_flow_export() {
        let source = std::env::var_os("NATIVE_FLOW_AUDIT_MODEL").expect("native model path");
        let bytes = std::fs::read(source).unwrap();
        let model: CpModelProto = prost::Message::decode(bytes.as_slice()).unwrap();
        let makespan = model.variables.iter().position(|v| v.name == "makespan").unwrap() as i32;
        let groups: Vec<_> = model
            .constraints
            .iter()
            .filter_map(|row| {
                if !row.enforcement_literal.is_empty() || !row.name.starts_with("alt_one_") {
                    return None;
                }
                match row.constraint.as_ref() {
                    Some(Constraint::ExactlyOne(group)) => Some(group.literals.clone()),
                    _ => None,
                }
            })
            .collect();
        assert!(!groups.is_empty());
        let analysis = discover(&model, makespan, &groups);
        eprintln!("guarded FLOW audit: vars={}, rows={}, groups={}, source scans={}, work={:?}, exhausted={}, complete partitions={}",
            model.variables.len(), model.constraints.len(), groups.len(), analysis.work.source_rows,
            analysis.work, analysis.exhausted, analysis.arms.len());
        assert!(analysis.work.source_rows <= model.constraints.len());
        if analysis.exhausted {
            assert!(analysis.arms.is_empty());
        }
    }
}
