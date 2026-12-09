"""High-precision reference implementation of weighted isotonic regression.

Uses Fraction arithmetic so expected statistics can be compared against
the double-precision C kernel without inheriting its rounding.
"""
from decimal import Decimal, getcontext
from fractions import Fraction

getcontext().prec = 60


def reference(rows):
    """rows: flat (x, y, w) sequence. Returns the five-stat dict or None."""
    pts = sorted(((rows[3 * i], rows[3 * i + 1], rows[3 * i + 2])
                  for i in range(len(rows) // 3) if rows[3 * i + 2] > 0),
                 key=lambda p: (p[0], p[1], p[2]))
    if not pts:
        return None

    # aggregate same-x atoms, remembering how many sorted points each spans
    atoms = []          # [weight, weighted-y]
    atom_sizes = []
    i = 0
    while i < len(pts):
        x = pts[i][0]
        w = wy = Fraction(0)
        c = 0
        while i < len(pts) and pts[i][0] == x:
            ww = Fraction(pts[i][2])
            w += ww
            wy += ww * Fraction(pts[i][1])
            c += 1
            i += 1
        atoms.append([w, wy])
        atom_sizes.append(c)

    # PAV over atoms; each stack entry is (first atom idx, [weight, wy])
    stack = []
    for ai, a in enumerate(atoms):
        cur = list(a)
        lo = ai
        while stack and stack[-1][1][1] * cur[0] > cur[1] * stack[-1][1][0]:
            lo, prev = stack.pop()
            cur[0] += prev[0]
            cur[1] += prev[1]
        stack.append((lo, cur))

    means = [b[1] / b[0] for _, b in stack]
    blocks = 1 + sum(1 for k in range(1, len(means)) if means[k] != means[k - 1])

    # spans of sorted points covered by each PAV block
    starts = [lo for lo, _ in stack]
    ends = starts[1:] + [len(atoms)]
    offsets = [0]
    for c in atom_sizes:
        offsets.append(offsets[-1] + c)

    W = sum((Fraction(p[2]) for p in pts), Fraction(0))
    ybar = sum((Fraction(p[2]) * Fraction(p[1]) for p in pts), Fraction(0)) / W

    sse = sst = Fraction(0)
    for bi, (_, blk) in enumerate(stack):
        mean = blk[1] / blk[0]
        for q in range(offsets[starts[bi]], offsets[ends[bi]]):
            ww = Fraction(pts[q][2])
            sse += ww * (Fraction(pts[q][1]) - mean) ** 2
            sst += ww * (Fraction(pts[q][1]) - ybar) ** 2

    def frac_sqrt(fr):
        return float((Decimal(fr.numerator) / Decimal(fr.denominator)).sqrt())

    rmse = frac_sqrt(sse / W)
    r2 = None
    if sst != 0:
        r2 = float(Decimal(1) - Decimal((sse / sst).numerator)
                   / Decimal((sse / sst).denominator))
    return dict(blocks=blocks, rmse=rmse, r2=r2,
                fit_min=float(means[0]), fit_max=float(means[-1]))
