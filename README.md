# swe2d

Cell-centred simulation of the Saint-Venant equations on a uniform rectangular grid.
The conserved state is water depth and two momentum components. Gravity is 9.81 m/s².
The bed is stationary and may include steep steps, emerged banks and dry cells.

## Build and run

- `make all` builds the C++17 executable with no third-party libraries.
- `./swe2d run examples/lake.txt` advances a case and writes a single JSON object.
- `make test` runs the basic CLI suite. `make asan` runs ASan and UBSan tests.
- `./swe2d bench` runs 250 steps on 128 × 128 cells of the dry-bed dam case.
- `make clean` removes build products. Python 3 is used only for tests.

## Case file

Plain text, one directive per nonempty line. A hash sign starts a comment.
Directives can appear in any order before the optional cell block and cannot repeat.
- `scenario NAME` is required and accepts `lake_at_rest`, `dam_break_dry`, `wet_dry_shore`,
  `radial_dam`, `open_outflow`, or `custom`. Built-in shapes use cell centres.
- `grid NX NY` defaults to 48 by 32. Each integer can range from 1 to 512.
- `spacing DX DY` defaults to 0.1 m in both directions, within [1e-6, 1e6].
- `steps N` defaults to 100 and accepts 0 through 20000.
- `max_dt S` defaults to 0.05 s, within [1e-9, 1]. This caps the adaptive step.
- `cfl C` defaults to 0.44 and accepts [1e-6, 0.44].
- `boundary reflect|open_right` defaults to reflecting, except for `open_outflow`.
  The open right edge copies the interior state for outward flow and reflects inward flow.
- `field 0|1` and `trace 0|1` both default to 0.
- `cells` ends the directives and starts the custom grid. A custom case requires `grid`.
  Supply exactly NX × NY rows of `z h u v`, with x varying fastest from the lower left.
  Elevations are within ±1e9 m, depths within [0, 1e6] m and velocities within ±1e4 m/s.
  All values must be finite. A zero-depth cell starts with zero momentum.

## Output

- `ok`, `scenario`, `nx`, `ny`, `steps` identify a successful advance.
- `time`, `dt_min`, `dt_max` and `cfl_max` describe the actual steps.
  The Courant rate uses the global x and y signal maxima divided by their respective spacings.
- `initial_volume`, `volume` and `outflow` are initial, final and cumulative discharged volume.
- `mass_error` is the maximum stepwise relative error in volume plus discharge.
  Initial volume is the denominator, with 1 used for an initially empty grid.
- `min_h` spans the initial and every advanced state. `wet_cells` counts final positive depths.
- `eta_error` is the maximum final cell surface change from its initial elevation.
  `max_speed` is the final maximum absolute velocity component in wet cells.
- `digest` is lowercase 16-digit FNV-1a-64 over each row-major `[z,h,hu,hv]`.
  Each value contributes eight little-endian IEEE binary64 bytes, with signed zero canonicalized.
- `field 1` adds those final arrays. `trace 1` adds one array per step in this layout
  `[dt, rate, volume, minimum_step_depth, cumulative_outflow]`.
- Zero accepted steps give zero step statistics and an empty trace. Invalid input exits 2.
- Bench adds `seconds` for the advance itself and `rss_mib` for peak process memory on macOS/Linux.

## Numerical contract

Advance both directions from the same state using first-order finite-volume Godunov fluxes and HLL wave bounds.
Use a shared mass flux per face and reconstruct water columns above the higher face bed.
Preserve the velocities of the reconstructed wet columns and correct pressure on each side.
Use the outer wet-state characteristic speeds, including the rarefaction tip toward a dry neighbour.
The tip moves at the wet normal velocity plus or minus twice its gravity wave speed.
Include original cell characteristics and interface bounds in the global Courant rate.
Closed runs must keep relative mass error within 1e-12 with finite, nonnegative depths at every step.
A lake at rest must keep surface drift and velocity within 1e-13 over hundreds of steps.
Mirror-related water depths and signed momenta must agree within 1e-12. Preserve thin films down to 1e-10 m.
The bench uses dx 0.08, dy 0.095 and max_dt 0.0032. Advance budget is 0.70 s and peak RSS is 48 MiB.
