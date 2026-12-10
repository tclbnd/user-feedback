# bvhray

Cast rays against an indexed three-dimensional triangle mesh.
A scene can mix queries and vertex updates in the same stream.

## Build and run

```sh
make
./bvhray run examples/ordinary.scene
./bvhray bench
make test
make asan
```

The build requires a C++17 compiler on macOS or Linux and Python 3 for the tests.
The sanitizer target covers address and undefined behavior checks.

## Scene format

A scene is a case-sensitive sequence of whitespace-delimited tokens.
Numbers use finite binary64 values and may be written in scientific notation.
The header contains vertices followed by triangles, both in input order.

```text
BVHRAY 1
VERTICES 3
0 0 0
4 0 0
0 4 0
TRIANGLES 1
0 1 2
CLOSEST_HIT 1 1 2 0 0 -1 0 4
```

Vertex indices and triangle IDs are zero-based. Triangle IDs follow input order.
After the header, repeat any of the following commands in order.

- `CLOSEST_HIT ox oy oz dx dy dz t_min t_max`
- `ANY_HIT ox oy oz dx dy dz t_min t_max`
- `COUNT_HITS ox oy oz dx dy dz t_min t_max`
- `REFIT k` followed by `k` records of `vertex_id x y z`

Ray positions are `origin + t * direction`. Direction is nonzero and keeps its input scale.
Both endpoints are included and are allowed to be equal. Negative parameters are supported.
Updates replace absolute vertex coordinates and affect all incident triangles in later queries.
The last occurrence of a vertex in an update wins. Updates produce no output.

## Output

- `HIT tri_id t u v` or `MISS`. Equal distances select the lowest triangle ID.
- `ANY 1` for an occluder in the interval, or `ANY 0` for a clear segment.
- `COUNT n` for the number of crossings, with half-open ownership on shared boundaries.

Barycentric weights on vertices in input order are `(1-u-v, u, v)`. Both sides are visible.
Degenerate triangles and coplanar overlaps supply no discrete crossing.
Counting uses the limit of a transverse offset in the dominant-axis projection.
The offset points toward the first cyclic transverse axis, then the second by an infinitesimal of smaller order.
On closed meshes a tangential contact contributes an even count. Endpoint tests use the original ray.
Invalid input exits with status 2 and a diagnostic on stderr.

The benchmark reports JSON over 100,000 triangles, three updates and 150,000 mixed queries.
The budget is 0.70 s and 80 MiB peak RSS, with zero sampled differences and zero seam misses.
