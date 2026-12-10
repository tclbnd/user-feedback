# lbm2d

A two-dimensional low-Mach flow solver in lattice units with double precision.
The executable uses only the C++17 standard library. Python 3 runs the tests.

## Commands

- `make` builds the release executable. `make test` runs the basic tests.
- `make asan` builds and runs with address and undefined behavior diagnostics.
- `./lbm2d run <case.txt>` advances the supplied case and prints one JSON object.
- `./lbm2d bench` prints a benchmark report. `make clean` removes build outputs.
- Invalid invocations or case files exit 2 with a diagnostic on stderr.

## Case format

Place one key and its value on each line. Whitespace separates tokens.
Blank lines and text after `#` are ignored. Keys are lowercase and unique
except for `circle`, which takes three values and can appear up to 64 times.

| Key | Values and defaults |
| --- | --- |
| `scenario` | `rest` (default), `shear`, `cavity`, `channel`, `cylinder` |
| `nx`, `ny` | Integers 4–1024. Defaults 32 and 16 |
| `steps`, `field` | 0–100000 time steps (100) and 0 or 1 (0) |
| `collision`, `tau` | `trt` or `bgk`. Relaxation time 0.55–2 (0.9) |
| `magic`, `rho0` | TRT parameter 0.01–1 (0.1875) and initial density 0.8–1.2 (1) |
| `amplitude`, `lid`, `inlet` | Signed speeds of magnitude at most 0.12. Defaults 0.035, 0.05, 0.03 |
| `force`, `outlet` | Signed channel acceleration of magnitude at most 0.01 (0.0001), outlet density 0.8–1.2 (1) |
| `circle` | Cylinder-only center x, center y, positive radius. Circles lie strictly within boundary rows and columns |

The origin is at the lower left cell center. The x and y coordinates increase right and up.
A cell center on or inside any circle is solid. With no circles specified, a cylinder case
uses one centered at (nx div 3, ny div 2) with radius max(0.5, min(nx−3, ny−3)/6).
Rest and shear wrap both axes. Shear starts with x velocity amplitude × sin(2πy/ny).
Cavity walls are halfway beyond the outer cells. The top moves in x, with stationary corner cells on the lid.
Channel wraps x and has stationary walls at y=−0.5 and y=ny−0.5. Its predicted peak speed must be at most 0.15.
Cylinder has stationary walls on y, a prescribed x velocity on the left and prescribed density on the right.
The transverse velocity at both open faces is zero. At their corners the wall keeps its reflected links.
Apart from shear, cases start at rest with uniform density. The open faces take effect on the first step.

## Output

- `nx`, `ny`, `steps`, `fluid`, `solid` describe the grid and completed steps.
- `mass0` and `mass` sum density over fluid cells. `mass_error` is absolute mass change.
- `flux_in` and `flux_out` are signed net cumulative mass entering the left and leaving the right.
- `mass_balance_error` is absolute mass change minus net open-face transport, in magnitude.
- `wall_links` counts directed fluid-to-wall links. `wall_leak` is the largest reflected-link mass residual after wall motion.
- `momentum_x` and `momentum_y` sum fluid momentum. `max_speed` is peak speed.
- `max_density_delta` is peak absolute departure from the initial density.
- `profile_error` is the maximum cellwise absolute x velocity error against the steady channel prediction.
  That prediction is force × h × (ny−h) / (2ν), with h=y+0.5 and ν=(tau−0.5)/3. Other scenarios return null.
- `cells` is emitted with field=1. It contains [density, ux, uy] triples or null for solids, in y-major order.

The benchmark times 1200 steps of a 160×80 four-obstacle cylinder flow and 1200 steps
of a 40×12 periodic channel together. The grids are prepared before timing.
The report contains `seconds`, `obstacles`, `open`, `channel`, and `ok`.
It exits 1 when time exceeds 0.70 s, either mass balance exceeds 1e−12,
or channel profile error exceeds 1e−4. Process peak RSS is measured externally (48 MiB limit).
