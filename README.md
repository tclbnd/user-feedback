# polyclip

Exact regularized Boolean operations on finite collections of closed planar walks.
The engine uses the C++17 standard library. The tests use Python 3.

## Build and run

    make
    ./polyclip run examples/touch.case
    ./polyclip bench
    make test
    make asan

## Input

A case is a whitespace-separated text stream with the following fields.

    OP RULE_A RULE_B
    walk_count_A
    vertex_count x1 y1 x2 y2 ... xn yn       (for each walk in A)
    walk_count_B
    vertex_count x1 y1 x2 y2 ... xn yn       (for each walk in B)

- `OP` is `UNION`, `INTERSECT`, `DIFF` (A minus B), or `XOR`.
- Each rule independently accepts `EVEN_ODD` or `NON_ZERO`.
- A walk has at least three listed vertices and closes implicitly.
- Coordinates are decimal integers or fractions `numerator/denominator`. Each
  integer may have a sign, and the denominator must be nonzero. Use arbitrary precision.
- Empty operands, self-intersecting walks, repeated vertices and retraced edges are valid.
- The interior under `EVEN_ODD` has odd winding. Under `NON_ZERO` it has nonzero
  total signed winding across all walks of that operand.
- Boolean operations use the planar interiors and return their closures.
  A point or straight segment with no interior contributes no output.

## Output

Print one JSON object with string `area` and an array `polygons`.
Each polygon has an `outer` ring and a `holes` array of rings.
A ring is an array of points, with each point an array of two coordinate strings.
All numbers are reduced fractions with positive denominators. Integers omit the denominator.

- Each ring is simple, implicitly closed and has no repeated or collinear vertices.
- Outer rings are counterclockwise and hole rings are clockwise.
- Distinct rings may touch at isolated points. They do not cross or share subsegments.
- Attach each hole to its nearest enclosing outer. Islands are separate polygons.
- Start every ring at its lexicographically least point by numeric x then y.
- Sort polygons by outer ring and holes by ring using lexicographic numeric order.
- `area` is the exact sum of signed ring areas. An empty result has area `"0"`.
- Invalid input returns exit status 2, reports to stderr, and leaves stdout empty.

## Benchmark

`bench` exercises 60 deterministic groups with over 20,000 nonzero input edges in total.
It reports `ok`, `cases`, `input_edges`, `area_checks`, `topology_errors`, `polygons`
(the total across the four operations), and elapsed `seconds` in a single JSON object.
Count a group as conserved when U + I = A + B, XOR = U − I and DIFF = A − I exactly.
All groups must conserve area, all four outputs must be canonical, and release runs
must take at most 0.65 seconds with an externally measured peak RSS of at most 64 MiB.
`make asan` runs the address and undefined behavior checks.
