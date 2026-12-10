# admmqp

A C++17 command-line engine for convex quadratic allocation and scheduling.
It minimizes `0.5 * x' P x + q' x` subject to `l <= A x <= u`.
The quadratic matrix is symmetric positive semidefinite and may be zero.

## Build and run

```sh
make
./admmqp run examples/allocation.qp
./admmqp bench
make test
make asan
```

The build needs a C++17 compiler and Python 3 for the test drivers.
AddressSanitizer and UndefinedBehaviorSanitizer are used by `make asan`.

## Input

Whitespace separates tokens. The first four integers are `n m nnzP nnzA`.
The dimensions allow 1 to 1,000,000 variables and up to 1,000,000 rows.
Each triplet count is at most 10,000,000.
Then supply `nnzP` triples `row col value` for the upper triangle of P.
Supply `nnzA` triples in the same format for the entire m-by-n matrix A.
Indices are zero-based. Triples may be unordered and duplicates are summed.
Supply n coefficients of q, then m lower bounds and m upper bounds.
All coefficients are finite decimal doubles. Bounds accept `-inf`, `inf`, and `+inf`.
Equal finite bounds are equalities. A row may also be unbounded on both sides.
Zero constraint rows and an empty constraint matrix are supported.
An optional `updates k` trailer gives k more q/l/u triples of vectors.
A sequence shares P and A and uses the preceding solution as a warm start.
Bounds must be ordered. Malformed input exits with code 2 and a diagnostic.

## Output

A single solve writes one JSON object to stdout. The `status` values are
`SOLVED`, `PRIMAL_INFEASIBLE`, `DUAL_INFEASIBLE`, and `MAX_ITER`.
A solved record includes `x`, `z`, `y`, `objective`, `iterations`,
`primal_residual`, `dual_residual`, and `complementarity`.
The residuals are the infinity norms of Ax − z and Px + q + Aᵀy.
Both must be at most 1e-7 on the original data. z is in [l,u].
The sign convention is y ≥ 0 at an upper bound and y ≤ 0 at a lower bound.
The multiplier is zero in the interior and unrestricted on equality rows.
Complementarity is the largest absolute product of a signed multiplier
with its corresponding slack, using z. It is zero for a solved record.
A classified infeasibility record includes `certificate` and `iterations`.
A primal certificate v has unit infinity norm, Aᵀv ≈ 0 and uᵀv₊ + lᵀv₋ < 0.
A dual certificate d has unit infinity norm, Pd ≈ 0 and qᵀd < 0.
Ad is zero on two-sided rows, nonnegative on lower-only rows and
nonpositive on upper-only rows, and unrestricted on free rows.
The certificate equality and recession checks use an absolute 1e-7 tolerance.
A sequence writes `solutions` in order plus counters `factorizations`,
`symbolic_analyses` and `warm_reuses` from its shared solver.
`MAX_ITER` reports an exhausted solve without an optimality claim.

## Benchmark

`bench` runs one initial solve and ten updates at n=4000 and m=6000.
It reports dimensions, solve count, overall status and worst residuals.
It also reports `seconds`, `peak_rss_bytes` and the sequence counters.
The counters report numeric factorizations, symbolic analyses and warm reuses.
The limits are 0.70 s and 80 MiB, with the same tolerances on every solve.
