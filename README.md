# cssgrid

A zero-dependency geometry engine for nested dashboard layouts. Use Node.js 18 or newer.

## Commands

- Run a tree with `node bin/cssgrid.mjs layout examples/dashboard-narrow.json`.
- Run the responsive workload with `node bin/cssgrid.mjs bench`.
- Run the included tests with `node --test tests/test_basic.mjs`.
- Both commands emit one JSON object on stdout. Invalid input is reported on stderr with exit status 1.

## Input

- The root requires a numeric `width`. Every node has a unique nonempty string `id`.
- `type` is `grid`, `flex`, or `leaf` (default). Containers accept an ordered `children` array.
- `width` and `height` are optional pixel sizes on descendants. `minContentWidth` and `minContentHeight` are optional intrinsic pixel sizes, with zero as the default.
- `minWidth` is a nonnegative length or `auto`. It defaults to `auto` for Flex children and zero elsewhere. `auto` uses the child's intrinsic minimum.
- `maxWidth` is an optional length. A minimum above its maximum takes precedence.
- Numeric box sizes, gaps and Flex factors are finite and nonnegative. Track indices and spans are in the range 1 through 4096.
- `gap` supplies both gaps. `columnGap` and `rowGap` override the corresponding axis. `order` is an integer and ties preserve input order.
- The dashed spellings of `gridAutoFlow`, `flexWrap`, `alignItems`, `flexBasis`, `flexGrow`, `flexShrink`, `minWidth` and `maxWidth` also work. The camel-case value takes precedence.

## Grid

- `columns` and `rows` accept a track array or a whitespace-separated string. An empty template starts with zero explicit tracks.
- A track can be a pixel number or string, percentage, `fr`, `auto`, or `minmax(min, max)`. A minimum cannot use `fr` and raises a lower maximum.
- `repeat(count, pattern)`, `repeat(auto-fill, pattern)` and `repeat(auto-fit, pattern)` work on either axis. Each axis allows one automatic group with a definite bound on each repeated track.
- Reserve the size of surrounding tracks when fitting repeats. Use the larger resolved bound per repeated track with a one-pixel floor. Use one repetition for an indefinite axis.
- `auto-fit` collapses each empty repeated track and its two adjoining gaps. An item spanning a track keeps it occupied.
- `autoColumns` and `autoRows` set the breadth of implicit tracks and default to `auto`.
- `col` and `row` are one-based starts. `colSpan` and `rowSpan` default to one. Reserve fully specified rectangles first and reject intersections between them.
- `gridAutoFlow` is `row` (default), `column`, `dense`, `row dense` or `column dense`. Place items locked to the major axis before automatic scanning. Dense scanning revisits earlier holes.
- Definite percentages use the whole container dimension before gaps. During indefinite measurement a percentage breadth acts as `auto`.
- Start from each track's resolved lower bound. Apply nonflexible content contributions in ascending span order. Each stage keeps the largest proposed increase per track.
- Distribute each spanning deficit evenly among eligible tracks, subtracting internal gaps and redistributing when a track reaches its cap. Spans crossing fractional tracks only grow fractional tracks with automatic minima, weighted by their factors.
- With remaining definite space, fill bounded ranges evenly up to their caps before allocating fractional tracks. Recompute the fractional unit after reserving any bases it cannot satisfy. Divide by at least one.
- On an indefinite axis use the largest fractional base divided by its factor floored at one, while preserving existing bases. Keep unused space at the trailing edge.
- Columns set the width used to measure each child for row sizing. Lay out height-dependent descendant grids at their assigned heights. An unspecified child size stretches to its assigned grid area.
- Explicit child sizes and width limits take precedence over stretch. Overflow can extend past a track or container.

## Flex

- Flex containers use horizontal lines. `wrap` or `flexWrap` enables wrapping and defaults to false. String forms are `wrap` and `nowrap`.
- `flexBasis` overrides preferred width. `flexGrow` and `flexShrink` default to zero and one. Wrap using widths clamped to the item limits and include the intervening gaps.
- Resolve each line independently from its bases. Shrink weights multiply the shrink factor by the basis. Freeze limits and redistribute free space until the line settles.
- `alignItems` accepts `start` (default) and `baseline`. `baseline` on a node is its offset from the top, capped at its height.
- A container without an override uses the baseline of its first visual item. An empty box or leaf defaults to its bottom edge. A baseline line uses the greatest ascent plus the greatest descent.

## Output

- `layout(tree)` returns `{ nodes, digest }`. Each entry in `nodes` has `id`, `x`, `y`, `width` and `height`, in input preorder.
- All box coordinates are absolute pixels from the root. Quantize each final value with `Math.round(value * 1e6)` and divide by one million for display.
- `digest` is lowercase SHA-256 of UTF-8 compact JSON for the preorder array of `[id, x, y, width, height]` tuples with integer microunits.
- `createLayout(tree)` returns a function accepting an optional new viewport width. Existing result objects and the input tree retain their values between calls.
- `createLayout(tree, { digestOnly: true })` returns the same geometry digest and node `count` without building display objects.

## Workload

- The CLI measures 16 consecutive viewport layouts of a 2,500-node nested dashboard, including wraps, spans and dense placement.
- Its JSON contains `nodes`, `rounds`, elapsed `seconds`, and a SHA-256 `digest` of the 16 layout digests, each followed by a newline.
- The elapsed time limit is 0.60 seconds. Whole-process peak RSS from `/usr/bin/time -l` on macOS must be at most 96 MiB.
