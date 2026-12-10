# elasto2d

C++17 two-dimensional steady conduction and small-strain elasticity on linear triangles.
The mesh is conforming, may have holes or separate components, and has unit out-of-plane thickness.

## Commands

- `make` builds the executable, using the compiler selected by `CXX`.
- `./elasto2d run <mesh_case.txt>` reads a case and emits one JSON object.
- `./elasto2d bench` solves the deterministic two-field stress case and emits one JSON object.
- `make test` runs the public unit tests. `make asan` runs AddressSanitizer and UBSan tests.

## Input

Use whitespace-separated tokens in the following order. Indices are zero based and implicit.
Every count is mandatory, including zero. Coordinates, loads and all coefficients must be finite.
HEAT enables T, ELASTIC enables X and Y, and THERMO enables all three in the stated solve order.

| Header | Subsequent records |
|---|---|
| ELASTO2D 1 HEAT (or ELASTIC or THERMO) | — |
| NODES n | x y |
| MATERIALS m | kxx kxy kyy lambda mu alpha tref |
| TRIANGLES t | node_a node_b node_c material heat_source force_x force_y |
| DIRICHLET d | node component value |
| NEUMANN e | node_a node_b component load_a load_b |
| ROBIN r | node_a node_b component coefficient target_a target_b |
| END | — |

Each triangle uses a constant symmetric positive-definite conductivity tensor with off-diagonal kxy.
Lamé coefficients require mu > 0 and 3 lambda + 2 mu > 0, even for an unused elastic field.
In THERMO, the mean nodal temperature drives isotropic expansion. In-plane stress is
lambda tr(epsilon) I + 2 mu epsilon − (3 lambda + 2 mu) alpha (T − tref) I.
Plane strain uses zero out-of-plane strain. ELASTIC omits the thermal term.

Either triangle winding is accepted. Reject zero area, isolated vertices, non-manifold edges or fans,
shared edges with overlapping incident triangles, interior load edges and conflicting prescribed values.
Supply a geometrically embedded mesh. Nonadjacent geometric intersections are outside the format.
The limits are 3–200000 nodes, 1–200000 materials, 1–400000 triangles and up to 1200000 records per boundary section.

Neumann load is inward heat input, i.e. n·K grad(T), or the component of outward traction sigma n.
Robin load is h times (target minus field), with finite h >= 0. Every endpoint value follows its node.
Unlisted edges have zero load. Multiple edge records add, and loads on held degrees enter their reactions.
Every connected heat region needs a temperature restraint. Each elastic region must restrain both
translations and in-plane rotation. Positive edge coefficients restrain their indicated trace component.

## Output

The run object has `nodes`, `triangles` and the active `heat` and/or `elastic` objects.
Each object has `values`, `reactions`, `iterations`, `residual` and `balance`.
Values and reactions follow input order, with interleaved X and Y for elasticity.
A reaction is the internal weak force minus applied volume and edge loads on a held degree, zero elsewhere.
`residual` is the free-equation Euclidean residual divided by the reduced load norm, or zero for zero reduced load.
`balance` contains the absolute net heat or net forces divided by the sum of absolute applied loads and reactions
per component. A component whose total load is within the floating-point recovery roundoff reports zero balance.
Invalid input or solver breakdown exits 2 with a stderr diagnostic.

Affine patch cases require maximum absolute nodal error <= 1e-12. The relative balance target is <= 1e-11.
The bench uses 34987 vertices and 68672 triangles, with both windings, varied diagonals and perturbed interior positions.
It couples the two fields in a plate with 1e6 material contrast and all three boundary types.
Keep the bench case and original node numbering. Bench emits `seconds` including mesh generation, assembly,
preconditioning and solves, and `samples` in place of arrays for nodes 7113, 17321, 24789 and 34563.
The bench targets residual <= 1e-10 in both fields, seconds <= 0.70, and process peak RSS <= 80 MiB.
