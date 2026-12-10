# accname

W3C AccName 1.2 accessible name/role computation and HTML Shadow DOM / `<slot>` / `inert` focus-order engine (Zero-Dependency Node.js ESM).

## CLI

- `node src/accname.mjs run <ops.jsonl>`: execute JSONL commands and print one JSON response per query command (`NAME`, `ROLE`, `FOCUS`, `STATS`).
- `node src/accname.mjs bench`: run the built-in 12,000-node Shadow DOM + `aria-labelledby` + 4,000-mutation incremental benchmark and print timing/digest JSON.

## Document Model & Commands

Each line of `<ops.jsonl>` is a JSON object:
- `{"op": "LOAD", "doc": {"root": "<id>", "nodes": { "<id>": { "id", "tag", "attrs"?, "style"?, "inert"?, "text"?, "children"?, "shadowRoot"?: { "mode"?, "delegatesFocus"?, "children": [...] } } }}}`
- `{"op": "SET_ATTR", "id": "<nodeId>", "key": "<attr>", "value": <val|null>}`
- `{"op": "SET_STYLE", "id": "<nodeId>", "key": "display|visibility|before|after", "value": <val|null>}`
- `{"op": "SET_TEXT", "id": "<nodeId>", "text": "<str>"}`
- `{"op": "SET_VALUE", "id": "<nodeId>", "value": "<str>"}` (sets `attrs.value`)
- `{"op": "SET_INERT", "id": "<nodeId>", "inert": true|false}`
- `{"op": "NAME", "id": "<nodeId>"}` -> `{"op": "name", "id": "<nodeId>", "name": "<str>"}`
- `{"op": "ROLE", "id": "<nodeId>"}` -> `{"op": "role", "id": "<nodeId>", "role": "<str>"}`
- `{"op": "FOCUS"}` -> `{"op": "focus", "order": ["<nodeId>", ...]}`
- `{"op": "STATS"}` -> `{"op": "stats", "nodes": <int>, "name_computes": <int>, "focus_rebuilds": <int>}`

## Core Semantics

1. **Flat Tree & `<slot>` Distribution**:
   - Elements with `shadowRoot` render `shadowRoot.children` instead of their light children.
   - A `<slot>` (matching `attrs.name || ""`) distributes the host's direct light children whose `attrs.slot || ""` matches that slot name, preserving light-child order; if none match, the slot falls back to its own `children`. Nested slots re-project assigned nodes through inner shadow roots.
   - Inherited `display:none`, `hidden`, `aria-hidden="true"`, `visibility`, and `inert` follow the **flat tree**. `visibility:visible` overrides an ancestor's `visibility:hidden`, but never overrides `display:none`, `hidden`, `aria-hidden="true"`, or `inert`.

2. **W3C AccName 1.2 (`NAME`)**:
   - **Step 2A (Hidden & Direct `aria-labelledby` Traversal)**: Hidden nodes normally compute `""`. When a node is directly referenced as a target of `aria-labelledby`, traversal enters that target even if it or its ancestors are hidden; however, any descendant inside that target that explicitly sets `hidden`, `display:none`, `aria-hidden="true"`, or `visibility:hidden` (without a deeper `visibility:visible`) is still skipped.
   - **Step 2B (`aria-labelledby`)**: Only evaluated when not already inside an `aria-labelledby` traversal (no chained `aria-labelledby`). IDs resolve within the **same tree scope** (document light tree vs. a specific `shadowRoot`). Duplicate IDs in one `aria-labelledby` list only contribute once; cycles are guarded. Self-reference (`id="x" aria-labelledby="p x s"`) skips Step 2B on the self entry and falls through to Step 2C–2I for `x`. Non-empty referenced names join with single ASCII spaces.
   - **Step 2C (`aria-label`)**: Non-empty trimmed `aria-label` wins when not suppressed by Step 2B or embedded-control value rules.
   - **Step 2D (Host Language Labels)**: Form controls (`input`, `select`, `textarea`, `button`, `meter`, `output`, `progress`) collect all same-scope `<label for="domId">` elements in document order plus any enclosing `<label>` (without a conflicting `for`), skipping the control itself while evaluating each label. `<img>` uses `alt`; `<fieldset>` uses its first direct `<legend>`'s name; `<table>` uses its first direct `<caption>`'s name; `<input type="button|submit|reset">` falls back to `value` (or `"Submit"` / `"Reset"`).
   - **Step 2E (Embedded Controls)**: Inside a `<label>` or `aria-labelledby` traversal, an embedded control (not the root being named) contributes its current value: text-like `<input>` -> `value`; `<select>` -> selected `<option>` text (or first `<option>` if none explicitly selected); `role="spinbutton"|"slider"|"combobox"` -> `aria-valuetext` else `aria-valuenow` else `value`.
   - **Step 2F (Name From Contents & Pseudo-Elements)**: Allowed roles (`button`, `link`, `menuitem`, `tab`, `checkbox`, `radio`, `option`, `heading`, `cell`, `columnheader`, `rowheader`, `tooltip`, `treeitem`, `switch`, `label`, `legend`, `caption`, `summary`) or active `aria-labelledby` / `<label>` traversal walks flat-tree children wrapped with `style.before` and `style.after`. Inline elements concatenate without forcing extra spaces; block-level elements (`div`, `p`, `section`, `article`, `header`, `footer`, `main`, `nav`, `aside`, `ul`, `ol`, `li`, `table`, `tr`, `td`, `th`, `h1`-`h6`, `br`, `hr`, `fieldset`, `legend`, `caption`, or `style.display` in `block|flex|grid|list-item`) separate with spaces. Final flat string collapses all consecutive whitespace to a single ASCII space and trims ends.
   - **Step 2I (Tooltip Fallback)**: `attrs.title`, or for text inputs `attrs.placeholder`.

3. **Role Computation & Presentational Conflict Resolution (`ROLE`)**:
   - Explicit `attrs.role` uses the first recognized WAI-ARIA role token; otherwise implicit role from HTML tag/attributes.
   - If explicit role is `none` or `presentation`, conflict resolution restores the implicit native role whenever the node is focusable (native focusable and not disabled/hidden/inert, or has any valid integer `tabindex`) OR carries any global ARIA attribute (`aria-label`, `aria-labelledby`, `aria-describedby`, `aria-live`, `aria-roledescription`, `aria-atomic`, `aria-busy`, `aria-controls`, `aria-current`, `aria-details`, `aria-errormessage`, `aria-flowto`, `aria-haspopup`, `aria-invalid`, `aria-keyshortcuts`, `aria-owns`, `aria-relevant`).
   - When a `<table>` validly resolves to `none`/`presentation`, its owned `<tr>`/`<td>`/`<th>` (stopping at any nested `<table>`) cascade to `none` unless that cell itself triggers conflict resolution. Similarly, a `<ul>`/`<ol>` validly resolving to `none`/`presentation` cascades its owned direct `<li>` items to `none`.

4. **Focus Navigation Scope (`FOCUS`)**:
   - Nodes that are hidden, in an `inert` flat-tree subtree, or `disabled` (on form controls) are excluded.
   - Document root and each `shadowRoot` form independent focus navigation scopes. Within a scope, positive `tabindex` (> 0) entries sort ascending (ties by flat-tree order), followed by `tabindex === 0` / natively focusable entries in flat-tree order.
   - Shadow host behavior (when visible and not inert):
     - `tabindex >= 0` & `delegatesFocus === false`: emit host, then immediately emit its shadow scope's focus order.
     - `tabindex >= 0` & `delegatesFocus === true`: skip host itself, emit its shadow scope's focus order at the host's slot in the outer scope.
     - `tabindex < 0` & `delegatesFocus === true`: skip both host and its shadow scope completely.
     - No `tabindex` (or `tabindex < 0` & `delegatesFocus === false`): host itself is skipped, and its shadow scope is emitted at the host's flat-tree position in the `tabindex === 0` group.

5. **Performance & Memory Envelope**:
   - Built-in `bench` (12,000 nodes + 4,000 mutations & queries) must complete in `<= 1.20s` and `<= 160 MiB` peak RSS via targeted dependency-based cache invalidation rather than full-tree recomputation.

## Implementation & Checks

- `src/engine.mjs` contains the scope-aware name/role/focus engine and built-in benchmark workload.
- `src/accname.mjs` is the zero-dependency Node ESM CLI and also re-exports `AccEngine` and `benchmark`.
- `node tests/test_basic.mjs` runs the original CLI smoke test.
- `node tests/verify.mjs` runs additional regressions for hidden/chained/self `aria-labelledby`, scope isolation, embedded controls and pseudo text, whitespace/block separation, role conflict and table/list cascade, shadow/slot focus delegation, inert projection, and cache invalidation.
- `make verify` runs the extended regression suite; `make all` syntax-checks both ESM entrypoints.
