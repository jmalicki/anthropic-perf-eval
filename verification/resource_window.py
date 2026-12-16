"""K1 preserves every feasible assignment of the source CP-SAT model.

Fix an unguarded cumulative with constant capacity C and a window [a,b).
Select distinct members of that cumulative. Each selected interval has
constant nonnegative demand d, integer start s, size one, end s+1, and
presence p (true, a Boolean variable or its complement). Omitted members
have nonnegative demand. The cut is

    sum(d * [p]) <= C * (b-a).

The following argument composes the symbolic checks for any number of
members, ticks and resources.

* For s = k*x+c check both images of the domain endpoints. This covers
  negative k, constant starts (k=0) and domains with holes. If the model
  was restricted to a target before computing those domains, the proof
  applies only in that restricted model.
* The charge accumulated strictly before t is F(t) = d*[p and s<t].
  For each integer tick, F(t+1)-F(t) equals the actual occupancy of the
  member. F(a)=0 and F(b)=d*[p] by containment. Sum the differences over
  members. Omitting other nonnegative occupancy undercounts the load, so
  each increment lies in [0,C]. RBC1-count-step (resource_bounds_class.py)
  now gives the cut by induction on ticks from a to b.
* For each Boolean x, collect all demands P for x and N for its complement.
  They contribute N+(P-N)*x, including when x is fixed. Mandatory members
  add constants. This counts each interval once, even for shared producers.
  Split lanes and extra implementation slots get their own containment tests.
* Nonnegative integer combinations of valid rows remain valid, including
  when the rows use different windows or share literals. Iterate the sum
  step of CE1-interval-energy (count_energy.py) from zero. After moving
  constants to the right, factor any positive common divisor g out of the
  coefficients. The remaining left side is an integer, so floor division
  of the right side by g is exact even for negative bounds. Each signed
  term lies between zero and its coefficient (in either order). If the sum
  of these minima exceeds the upper bound, the row is a contradiction.

These are local arithmetic proofs. The extractor must check the source
structure and use exact integer arithmetic before serializing a row.
"""

from z3 import And, Bool, If, Implies, Int, Ints, Not, Or

from .rewrites import _refute


def check_window(ctx=None):
    a, b, lo, hi, k, c, x = Ints("a b lo hi k c x", ctx)
    affine_escape = And(
        lo <= x,
        x <= hi,
        a <= k * lo + c,
        k * lo + c < b,
        a <= k * hi + c,
        k * hi + c < b,
        Or(k * x + c < a, k * x + c >= b),
    )

    p = Bool("present", ctx)
    d, s, t, skipped = Ints("d s t skipped", ctx)

    def before(tick):
        return If(And(p, s < tick), d, 0)

    occupancy = If(And(p, s <= t, t < s + 1), d, 0)
    increment = before(t + 1) - before(t)
    wrong_charge = And(
        d >= 0,
        skipped >= 0,
        a <= s,
        s < b,
        Or(
            before(a) != 0,
            before(b) != If(p, d, 0),
            increment != occupancy,
            increment < 0,
            increment > occupancy + skipped,
        ),
    )
    pos, neg = Ints("pos neg", ctx)
    wrong_sign = If(p, pos, 0) + If(Not(p), neg, 0) != neg + (pos - neg) * If(p, 1, 0)
    weight, lhs, rhs, g = Ints("weight lhs rhs g", ctx)
    value = c * If(p, 1, 0)
    wrong_extrema = Or(value < If(c < 0, c, 0), value > If(c > 0, c, 0))
    wrong_weight = And(weight >= 0, lhs <= rhs, weight * lhs > weight * rhs)
    wrong_rounding = And(g > 0, (g * lhs <= rhs) != (lhs <= rhs / g))
    return _refute(
        "K1-window", affine_escape, wrong_charge, wrong_sign, wrong_extrema, wrong_weight, wrong_rounding, ctx=ctx
    )


def check_guards(ctx=None):
    """Every conjunct must admit a witness. Independent symbols keep the controls separate."""
    # A capacity-one resource already has a mandatory unit job at tick 0.
    # Another job whose domain intersects [0,1) can legally run at tick 1.
    s = Int("second_start", ctx)
    partial = And(0 <= s, s <= 1, 1 + If(s == 0, 1, 0) <= 1, 1 + If(s <= 1, 1, 0) > 1)
    # A source with two mandatory jobs at 0 is feasible if the resource is off.
    enabled = Bool("enabled", ctx)
    jobs = Int("jobs", ctx)
    disabled = And(Implies(enabled, jobs <= 1), jobs == 2)
    # Even at a contained start, charging just one conjunct or flipping
    # polarity can charge an absent interval on top of the mandatory job.
    p, q, r = Bool("p", ctx), Bool("q", ctx), Bool("r", ctx)
    conjunction = And(1 + If(And(p, q), 1, 0) <= 1, 1 + If(p, 1, 0) > 1)
    polarity = And(1 + If(Not(r), 1, 0) <= 1, 1 + If(r, 1, 0) > 1)
    # An empty interval occupies no tick. A shared producer counts once.
    size, readers, demand = Ints("size readers demand", ctx)
    empty = And(size >= 0, demand > 0, 1 + If(0 < size, demand, 0) <= 1, 1 + demand > 1)
    shared = And(readers >= 1, If(readers > 0, 1, 0) <= 1, readers > 1)
    # Dropping a negative demand or using a negative multiplier can reverse
    # an inequality. The former is an arithmetic control outside CP-SAT.
    omitted, weight = Ints("omitted weight", ctx)
    negative = And(2 + omitted <= 1, weight < 0, weight * 0 > weight * 1)
    return _refute("K1-guards", And(partial, disabled, conjunction, polarity, empty, shared, negative), ctx=ctx)


def check_counts(ctx=None):
    """Fold one more bit into an identical signed column, including the objective.

    Apply the step to each projected row and the objective, starting with
    zero bits. Relaxing any omitted variable to its cheaper box endpoint
    can only decrease an upper-side LHS. Iterating covers all omitted
    variables. Regroup after every cut. Counts need only contain the image
    of each feasible source assignment for both endpoint bounds to hold.
    """
    n, count, c, x, low, high = Ints("n count c x low high", ctx)
    bit = If(Bool("bit", ctx), 1, 0)
    bad_sum = And(
        0 <= count,
        count <= n,
        Or(count + bit < 0, count + bit > n + 1, c * (count + bit) != c * count + c * bit),
    )
    bad_box = And(low <= x, x <= high, c * If(c >= 0, low, high) > c * x)
    return _refute("K1-counts", bad_sum, bad_box, ctx=ctx)


def check_different_columns(ctx=None):
    """Same whole-horizon work need not imply equal coefficients in a subwindow."""
    x, y = Ints("x y", ctx)
    # The first job must run at zero. Only the second fits after a mandatory job at zero.
    wrong_merge = And(0 <= x, x <= 1, 0 <= y, y <= 1, 1 + x <= 1, 1 + x + y > 1)
    return _refute("K1-unequal", wrong_merge, ctx=ctx)


RESOURCE_WINDOW_CHECKS = [
    ("K1-counts", "Equal columns and projection onto Boolean guards", check_counts),
    ("K1-unequal", "Whole-horizon equality alone cannot justify merging columns", check_different_columns),
    ("K1-window", "Contained unit demands and signed resource rows preserve every assignment", check_window),
    ("K1-guards", "Dropping K1 preconditions can exclude a feasible assignment", check_guards),
]
EXPECT_SAT = {"K1-guards", "K1-unequal"}
