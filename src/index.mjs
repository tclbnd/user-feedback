import { createHash } from 'node:crypto';

const EPS = 1e-9;
const TRACK_LIMIT = 4096;
const AUTO = { unit: 'auto', value: 0 };
const AUTO_TRACK = { min: AUTO, max: AUTO };
const WIDTH = 0;
const HEIGHT = 1;
const clamp = (value, min, max) => Math.max(min, Math.min(max, value));
const prop = (input, camel, dashed) => input[camel] ?? input[dashed];

function length(value, label) {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0) {
    throw new TypeError(label + ' must be a finite nonnegative number');
  }
  return value;
}

function trackIndex(value, label, fallback) {
  if (value == null) return fallback;
  if (!Number.isInteger(value) || value < 1 || value > TRACK_LIMIT) {
    throw new RangeError(label + ' must be an integer in 1..4096');
  }
  return value;
}

function tokenList(value, separator) {
  const parts = [];
  let depth = 0;
  let start = 0;
  for (let i = 0; i < value.length; i++) {
    const char = value[i];
    if (char === '(') depth++;
    if (char === ')') depth--;
    if (depth < 0) throw new TypeError('unbalanced track list');
    if (depth === 0 && separator.test(char)) {
      const part = value.slice(start, i).trim();
      if (part || separator.source === ',') parts.push(part);
      start = i + 1;
    }
  }
  if (depth !== 0) throw new TypeError('unbalanced track list');
  const last = value.slice(start).trim();
  if (last || separator.source === ',') parts.push(last);
  return parts;
}

function breadth(value) {
  if (typeof value === 'number') return { unit: 'px', value: length(value, 'track') };
  if (value === 'auto') return AUTO;
  const match = /^(\d+(?:\.\d+)?|\.\d+)(px|%|fr)?$/.exec(value);
  if (!match) throw new TypeError('invalid track breadth: ' + value);
  return { unit: match[2] ?? 'px', value: length(Number(match[1]), 'track') };
}

function track(value, cache) {
  if (cache.has(value)) return cache.get(value);
  let min;
  let max;
  if (typeof value === 'string' && value.startsWith('minmax(') && value.endsWith(')')) {
    const args = tokenList(value.slice(7, -1), /,/);
    if (args.length !== 2) throw new TypeError('minmax requires two breadths');
    [min, max] = args.map(breadth);
    if (min.unit === 'fr') throw new TypeError('a track minimum cannot use fr');
  } else {
    max = breadth(value);
    min = max.unit === 'fr' ? AUTO : max;
  }
  const result = { min, max };
  cache.set(value, result);
  return result;
}

function template(value, cache) {
  if (value == null) return [];
  const tokens = Array.isArray(value) ? value : tokenList(value, /\s/);
  let autoRepeat = false;
  return tokens.map(token => {
    if (typeof token === 'string' && token.startsWith('repeat(') && token.endsWith(')')) {
      const args = tokenList(token.slice(7, -1), /,/);
      if (args.length !== 2) throw new TypeError('repeat requires a count and a track list');
      const pattern = tokenList(args[1], /\s/).map(entry => track(entry, cache));
      if (!pattern.length) throw new TypeError('empty repeat pattern');
      const mode = args[0];
      if (mode === 'auto-fit' || mode === 'auto-fill') {
        if (autoRepeat || pattern.some(spec => !['px', '%'].includes(spec.min.unit) &&
            !['px', '%'].includes(spec.max.unit))) {
          throw new TypeError('automatic repeat requires one group with definite track bounds');
        }
        autoRepeat = true;
        return { pattern, mode };
      }
      return { pattern, count: trackIndex(Number(mode), 'repeat count') };
    }
    return { pattern: [track(typeof token === 'string' ? token.trim() : token, cache)], count: 1 };
  });
}

function resolved(breadth, size) {
  if (breadth.unit === 'px') return breadth.value;
  if (breadth.unit === '%' && size !== undefined) return size * (breadth.value / 100);
  return undefined;
}

function repeatBreadth(specs, size, floor) {
  let total = 0;
  for (const spec of specs) {
    const min = resolved(spec.min, size);
    const max = resolved(spec.max, size);
    total += Math.max(floor, min ?? 0, max ?? 0);
  }
  return total;
}

function expand(groups, size, gap) {
  let otherCount = 0;
  let otherSize = 0;
  for (const group of groups) {
    if (group.count !== undefined) {
      otherCount += group.count * group.pattern.length;
      otherSize += group.count * repeatBreadth(group.pattern, size, 0);
    }
  }
  const tracks = [];
  for (const { pattern, mode, count } of groups) {
    let copies = count ?? 1;
    if (mode && size !== undefined) {
      const available = size - otherSize - (otherCount - 1) * gap;
      const perCopy = repeatBreadth(pattern, size, 1) + pattern.length * gap;
      copies = Math.max(1, Math.floor((available + EPS) / perCopy));
    }
    if (tracks.length + copies * pattern.length > TRACK_LIMIT) throw new RangeError('too many tracks');
    for (let i = 0; i < copies; i++) {
      for (const spec of pattern) tracks.push({ spec, fit: mode === 'auto-fit' });
    }
  }
  return tracks;
}

function prepare(root) {
  const ids = new Set();
  const cache = new Map();

  function visit(input, parentType) {
    if (!input || typeof input.id !== 'string' || !input.id || ids.has(input.id)) {
      throw new TypeError('each node needs a unique nonempty id');
    }
    const slot = ids.size;
    ids.add(input.id);
    const type = input.type ?? 'leaf';
    if (!['leaf', 'grid', 'flex'].includes(type) || !Array.isArray(input.children ?? []) ||
        (type === 'leaf' && input.children?.length)) throw new TypeError('invalid node type or children');
    const minWidth = prop(input, 'minWidth', 'min-width') ?? (parentType === 'flex' ? 'auto' : 0);
    const gap = length(input.gap ?? 0, 'gap');
    const node = {
      id: input.id, slot, type,
      width: input.width == null ? undefined : length(input.width, 'width'),
      height: input.height == null ? undefined : length(input.height, 'height'),
      contentWidth: length(input.minContentWidth ?? 0, 'minContentWidth'),
      contentHeight: length(input.minContentHeight ?? 0, 'minContentHeight'),
      minWidth: minWidth === 'auto' ? undefined : length(minWidth ?? 0, 'minWidth'),
      maxWidth: prop(input, 'maxWidth', 'max-width'),
      col: trackIndex(input.col, 'col'), row: trackIndex(input.row, 'row'),
      colSpan: trackIndex(input.colSpan, 'colSpan', 1), rowSpan: trackIndex(input.rowSpan, 'rowSpan', 1),
      order: input.order ?? 0,
      colGap: length(input.columnGap ?? gap, 'columnGap'),
      rowGap: length(input.rowGap ?? gap, 'rowGap'),
      grow: length(prop(input, 'flexGrow', 'flex-grow') ?? 0, 'flexGrow'),
      shrink: length(prop(input, 'flexShrink', 'flex-shrink') ?? 1, 'flexShrink'),
      basis: prop(input, 'flexBasis', 'flex-basis'),
      baseline: input.baseline == null ? undefined : length(input.baseline, 'baseline'),
      children: (input.children ?? []).map(child => visit(child, type)),
    };
    if (!Number.isInteger(node.order)) throw new TypeError('order must be an integer');
    if (node.maxWidth != null) node.maxWidth = length(node.maxWidth, 'maxWidth');
    if (node.basis != null) node.basis = length(node.basis, 'flexBasis');
    if (node.children.length) node.ordered = ordered(node.children);
    if (type === 'grid') {
      node.colTracks = [];
      node.rowTracks = [];
      node.colOffsets = [];
      node.rowOffsets = [];
      node.columns = template(input.columns, cache);
      node.rows = template(input.rows, cache);
      if (!node.columns.some(group => group.mode)) node.staticCols = expand(node.columns);
      if (!node.rows.some(group => group.mode)) node.staticRows = expand(node.rows);
      node.autoColumns = input.autoColumns == null ? AUTO_TRACK : track(input.autoColumns, cache);
      node.autoRows = input.autoRows == null ? AUTO_TRACK : track(input.autoRows, cache);
      const rowSpecs = node.rows.flatMap(group => group.pattern).concat(node.autoRows);
      node.heightSensitive = node.rows.some(group => group.mode) ||
        rowSpecs.some(spec => spec.min.unit === '%' || spec.max.unit === '%' || spec.max.unit === 'fr' ||
          (spec.max.unit === 'px' && spec.min !== spec.max));
      const flow = prop(input, 'gridAutoFlow', 'grid-auto-flow') ?? 'row';
      if (!['row', 'column', 'dense', 'row dense', 'column dense'].includes(flow)) {
        throw new TypeError('invalid gridAutoFlow');
      }
      node.columnFlow = flow.startsWith('column');
      node.dense = flow.endsWith('dense');
    }
    if (type === 'flex') {
      const wrap = prop(input, 'flexWrap', 'flex-wrap') ?? input.wrap ?? false;
      if (![true, false, 'wrap', 'nowrap'].includes(wrap)) throw new TypeError('invalid wrap');
      node.wrap = wrap === true || wrap === 'wrap';
      node.align = prop(input, 'alignItems', 'align-items') ?? 'start';
      if (!['start', 'baseline'].includes(node.align)) throw new TypeError('invalid alignItems');
    }
    return node;
  }

  const node = visit(root);
  if (node.width === undefined) throw new TypeError('root width is required');
  return { node, count: ids.size };
}

function ordered(children) {
  return [...children].sort((a, b) => a.order - b.order);
}

function place(node, colCount, rowCount) {
  const transpose = node.columnFlow;
  let majorCount = transpose ? colCount : rowCount;
  let minorCount = transpose ? rowCount : colCount;
  const items = (node.ordered ?? []).map(child => {
    const major = (transpose ? child.col : child.row);
    const minor = (transpose ? child.row : child.col);
    return {
      child, major: major == null ? -1 : major - 1, minor: minor == null ? -1 : minor - 1,
      majorSpan: transpose ? child.colSpan : child.rowSpan,
      minorSpan: transpose ? child.rowSpan : child.colSpan,
    };
  });

  const occupied = [];
  function collision(item, major, minor) {
    const bounds = occupied.map(other => [
      other.major, other.major + other.majorSpan, other.minor, other.minor + other.minorSpan - 1,
    ]);
    const row = bounds.filter(([top, bottom]) => major >= top && major < bottom);
    let end = -1;
    for (const [, , left, right] of row) {
      if (minor >= left && minor <= right) end = Math.max(end, right);
    }
    return end;
  }

  function reserve(item, major, minor) {
    const endMajor = major + item.majorSpan;
    const endMinor = minor + item.minorSpan;
    if (endMajor > TRACK_LIMIT || endMinor > TRACK_LIMIT) throw new RangeError('too many tracks');
    item.major = major;
    item.minor = minor;
    majorCount = Math.max(majorCount, endMajor);
    minorCount = Math.max(minorCount, endMinor);
    occupied.push(item);
  }

  const majorLocked = [];
  const automatic = [];
  for (const item of items) {
    if (item.major >= 0 && item.minor >= 0) {
      if (collision(item, item.major, item.minor) >= 0) throw new RangeError('overlapping explicit items');
      reserve(item, item.major, item.minor);
    } else if (item.major >= 0) {
      majorLocked.push(item);
    } else {
      automatic.push(item);
    }
  }

  const lockedEnds = [];
  for (const item of majorLocked) {
    let minor = 0;
    if (!node.dense) {
      for (let major = item.major; major < item.major + item.majorSpan; major++) {
        minor = Math.max(minor, lockedEnds[major] ?? 0);
      }
    }
    for (let hit = collision(item, item.major, minor); hit >= 0; hit = collision(item, item.major, minor)) {
      minor = hit + 1;
    }
    reserve(item, item.major, minor);
    for (let major = item.major; major < item.major + item.majorSpan; major++) {
      lockedEnds[major] = item.minor + item.minorSpan;
    }
  }

  for (const item of automatic) {
    minorCount = Math.max(minorCount, Math.max(0, item.minor) + item.minorSpan);
  }

  let cursorMajor = 0;
  let cursorMinor = 0;
  for (const item of automatic) {
    const { minorSpan } = item;
    let major = node.dense ? 0 : cursorMajor;
    let minor = node.dense ? 0 : cursorMinor;
    if (item.minor >= 0) {
      if (item.minor < minor) major++;
      minor = item.minor;
      while (collision(item, major, minor) >= 0) major++;
    } else {
      for (;;) {
        if (minor + minorSpan > minorCount) {
          major++;
          minor = 0;
        }
        const hit = collision(item, major, minor);
        if (hit < 0) break;
        minor = Math.max(hit + 1, minor + (node.dense ? minorSpan : 1));
      }
    }
    reserve(item, major, minor);
    cursorMajor = major;
    cursorMinor = minor;
  }

  return {
    colCount: transpose ? majorCount : minorCount,
    rowCount: transpose ? minorCount : majorCount,
    items: items.map(({ child, major, minor, majorSpan, minorSpan }) => ({
      child, col: transpose ? major : minor, row: transpose ? minor : major,
      colSpan: transpose ? majorSpan : minorSpan, rowSpan: transpose ? minorSpan : majorSpan,
    })),
  };
}

function axisTracks(tracks, explicit, implicit, count, size, gap, items, axis) {
  const start = axis === WIDTH ? 'col' : 'row';
  const span = axis === WIDTH ? 'colSpan' : 'rowSpan';
  let used;
  if (explicit.some(entry => entry.fit)) {
    used = new Uint8Array(count);
    for (const item of items) used.fill(1, item[start], item[start] + item[span]);
  }
  for (let i = 0; i < count; i++) {
    const collapsed = Boolean(explicit[i]?.fit && !used[i]);
    const spec = explicit[i]?.spec ?? implicit;
    const min = resolved(spec.min, size);
    const max = resolved(spec.max, size);
    const base = collapsed ? 0 : (min ?? 0);
    const limit = collapsed ? 0 : Math.max(base, max ?? Infinity);
    const fr = collapsed || spec.max.unit !== 'fr' ? 0 : spec.max.value;
    const entry = tracks[i] ?? (tracks[i] = { base: 0, limit: 0, fr: 0, intrinsicMin: false,
      collapsed: false, after: 0 });
    entry.base = base;
    entry.limit = limit;
    entry.fr = fr;
    entry.intrinsicMin = !collapsed && min === undefined;
    entry.collapsed = collapsed;
    entry.after = 0;
    if (i && !collapsed && !tracks[i - 1].collapsed) tracks[i - 1].after = gap;
  }
  tracks.length = count;
  return tracks;
}

function spanSize(tracks, start, span) {
  let total = 0;
  const end = start + span;
  for (let i = start; i < end; i++) {
    total += tracks[i].base;
    if (i + 1 < end) total += tracks[i].after;
  }
  return total;
}

function growForContent(tracks, contributions) {
  for (const { start, span, size } of contributions) {
    const share = (size - spanSize(tracks, start, span)) / span;
    if (share <= EPS) continue;
    for (let i = start; i < start + span; i++) {
      const entry = tracks[i];
      entry.base = Math.min(entry.limit, entry.base + share);
    }
  }
}

function distributeSpace(tracks, size) {
  const fractions = tracks.filter(entry => entry.fr > 0);
  if (size === undefined) {
    let unit = 0;
    for (const entry of fractions) unit = Math.max(unit, entry.base / Math.max(1, entry.fr));
    for (const entry of fractions) entry.base = Math.max(entry.base, unit * entry.fr);
    return;
  }

  let remaining = size - tracks.reduce((sum, entry) => sum + entry.base + entry.after, 0);
  const bounded = tracks.filter(entry => Number.isFinite(entry.limit) && entry.limit > entry.base);
  const share = Math.max(0, remaining) / bounded.length;
  for (const entry of bounded) {
    const added = Math.min(share, entry.limit - entry.base);
    entry.base += added;
    remaining -= added;
  }
  const weight = fractions.reduce((sum, entry) => sum + entry.fr, 0);
  for (const entry of fractions) remaining += entry.base;
  if (weight > 0) {
    for (const entry of fractions) entry.base = clamp(remaining * entry.fr / weight, entry.base, entry.limit);
  }
}

function trackExtent(tracks, starts) {
  let extent = 0;
  for (let i = 0; i < tracks.length; i++) {
    if (starts) starts[i] = extent;
    const entry = tracks[i];
    extent += entry.base + entry.after;
  }
  return extent;
}

function widthBounds(node) {
  if (!node.bounds) {
    const min = node.minWidth ?? intrinsicWidth(node, true);
    node.bounds = { min, max: Math.max(min, node.maxWidth ?? Infinity) };
  }
  return node.bounds;
}

function usedWidth(node, suggestion) {
  const { min, max } = widthBounds(node);
  return clamp(node.width ?? suggestion, min, max);
}

function gridFrame(node, width, height) {
  const cols = node.staticCols ?? expand(node.columns, width, node.colGap);
  const rows = node.staticRows ?? expand(node.rows, height, node.rowGap);
  if (node.lastCols !== cols.length || node.lastRows !== rows.length) {
    node.lastCols = cols.length;
    node.lastRows = rows.length;
    node.placement = place(node, cols.length, rows.length);
  }
  node.placement.cols = cols;
  node.placement.rows = rows;
  return node.placement;
}

function columnTracks(node, frame, width, minimum = true) {
  const tracks = axisTracks(node.colTracks, frame.cols, node.autoColumns, frame.colCount, width, node.colGap, frame.items, WIDTH);
  if (tracks.some(entry => entry.limit > entry.base && (entry.fr === 0 || entry.intrinsicMin))) {
    const contributions = frame.items.map(({ child, col, colSpan }) => {
      const { min, max } = widthBounds(child);
      const content = child.width ?? intrinsicWidth(child, minimum);
      return { start: col, span: colSpan, size: clamp(content, min, max) };
    });
    growForContent(tracks, contributions);
  }
  distributeSpace(tracks, width);
  return tracks;
}

function intrinsicWidth(node, minimum) {
  const key = minimum ? 'minimum' : 'preferred';
  if (node[key] !== undefined) return node[key];
  let result = node.contentWidth;
  if (node.type === 'flex' && node.children.length) {
    let widths = 0;
    for (const child of node.children) {
      const { min, max } = widthBounds(child);
      const size = minimum ? Math.max(min, intrinsicWidth(child, true)) :
        (child.basis ?? child.width ?? intrinsicWidth(child, false));
      const value = clamp(size, min, max);
      widths = minimum && node.wrap ? Math.max(widths, value) : widths + value;
    }
    if (!minimum || !node.wrap) widths += (node.children.length - 1) * node.colGap;
    result = Math.max(result, widths);
  } else if (node.type === 'grid') {
    const frame = gridFrame(node, undefined, node.height);
    result = Math.max(result, trackExtent(columnTracks(node, frame, undefined, minimum)));
  }
  node[key] = result;
  return result;
}

function flexWidths(line, room, hypothetical) {
  const growing = hypothetical < room;
  let weights = 0;
  let free = room;
  for (const item of line) {
    free -= item.base;
    weights += growing ? item.grow : item.shrink * item.base;
  }
  for (const item of line) {
    const factor = growing ? item.grow : item.shrink * item.base;
    const share = weights ? free * factor / weights : 0;
    item.target = clamp(item.base + share, item.min, item.max);
  }
}

function flexLayout(node, width, placements) {
  const items = node.flexItems ?? (node.flexItems = (node.ordered ?? []).map(child => {
    const { min, max } = widthBounds(child);
    const base = child.basis ?? child.width ?? intrinsicWidth(child, false);
    return { child, base, min, max, hypothetical: clamp(base, min, max),
      grow: child.grow, shrink: child.shrink, target: 0, violation: 0, layout: undefined };
  }));
  let y = 0;
  let firstBaseline;
  const line = node.line ?? (node.line = []);
  let hypothetical = 0;

  function finishLine() {
    if (!line.length) return;
    flexWidths(line, width - (line.length - 1) * node.colGap, hypothetical);
    let ascent = 0;
    let descent = 0;
    let tallest = 0;
    for (const item of line) {
      item.layout = arrange(item.child, item.target, item.child.height);
      ascent = Math.max(ascent, item.layout.baseline);
      descent = Math.max(descent, item.layout.height - item.layout.baseline);
      tallest = Math.max(tallest, item.layout.height);
    }
    let x = 0;
    for (const item of line) {
      const top = node.align === 'baseline' ? ascent - item.layout.baseline : 0;
      item.layout.x = x;
      item.layout.y = y + top;
      placements.push(item.layout);
      x += item.target + node.colGap;
    }
    firstBaseline ??= node.align === 'baseline' ? ascent : line[0].layout.baseline;
    y += (node.align === 'baseline' ? ascent + descent : tallest) + node.rowGap;
    line.length = 0;
    hypothetical = 0;
  }

  for (const item of items) {
    const size = item.hypothetical;
    if (node.wrap && line.length && hypothetical + line.length * node.colGap + size > width + EPS) finishLine();
    line.push(item);
    hypothetical += size;
  }
  finishLine();
  return { contentHeight: placements.length ? y - node.rowGap : 0, firstBaseline };
}

function gridLayout(node, width, height, placements) {
  const frame = gridFrame(node, width, height);
  const columns = columnTracks(node, frame, width);
  const col = node.colOffsets;
  trackExtent(columns, col);
  const contributions = frame.vertical ?? (frame.vertical = frame.items.map(
    item => ({ start: item.row, span: item.rowSpan, size: 0 }),
  ));
  for (let index = 0; index < frame.items.length; index++) {
    const { child, col: start, colSpan } = frame.items[index];
    const available = spanSize(columns, start, colSpan);
    const box = arrange(child, usedWidth(child, available), child.height);
    const contribution = contributions[index];
    contribution.size = child.type === 'flex' && child.height === undefined
      ? child.children.reduce((tallest, item) => Math.max(tallest, item.height ?? item.contentHeight), 0)
      : box.height;
  }
  const rows = axisTracks(node.rowTracks, frame.rows, node.autoRows, frame.rowCount, height, node.rowGap, frame.items, HEIGHT);
  growForContent(rows, contributions);
  distributeSpace(rows, height);
  const row = node.rowOffsets;
  const contentHeight = trackExtent(rows, row);
  let first;
  for (const item of frame.items) {
    const child = item.child;
    let box = child.box;
    const childHeight = child.height ?? spanSize(rows, item.row, item.rowSpan);
    if (child.height === undefined) {
      if (child.type === 'grid' && child.heightSensitive) {
        box = arrange(child, box.width, childHeight);
      } else {
        box.height = childHeight;
        box.baseline = baseline(child, childHeight, box.firstBaseline);
      }
    }
    box.x = col[item.col];
    box.y = row[item.row];
    placements.push(box);
    if (!first || box.y < first.y || (box.y === first.y && box.x < first.x)) first = box;
  }
  return { contentHeight, firstBaseline: first && first.y + first.baseline };
}

function baseline(node, height, firstBaseline) {
  return Math.min(height, node.baseline ?? firstBaseline ?? height);
}

function arrange(node, width, height) {
  const box = node.box ?? (node.box = { node, width: 0, height: 0, placements: [], firstBaseline: undefined,
    baseline: 0, x: 0, y: 0 });
  box.placements.length = 0;
  let contentHeight = 0;
  let firstBaseline;
  if (node.type === 'grid') ({ contentHeight, firstBaseline } = gridLayout(node, width, height, box.placements));
  if (node.type === 'flex') ({ contentHeight, firstBaseline } = flexLayout(node, width, box.placements));
  box.width = width;
  box.height = height ?? Math.max(node.contentHeight, contentHeight);
  box.firstBaseline = firstBaseline;
  box.baseline = baseline(node, box.height, firstBaseline);
  return box;
}

export function createLayout(tree, { digestOnly = false } = {}) {
  const { node, count } = prepare(tree);
  const { min, max } = widthBounds(node);
  const coordinates = new Array(count);
  return (viewport = node.width) => {
    const width = clamp(length(viewport, 'viewport width'), min, max);
    const box = arrange(node, width, node.height);

    function emit(current, x, y) {
      const { node, width, height } = current;
      const qx = Math.round(x * 1e6);
      const qy = Math.round(y * 1e6);
      const qw = Math.round(width * 1e6);
      const qh = Math.round(height * 1e6);
      const row = coordinates[node.slot] ?? (coordinates[node.slot] = [node.id, 0, 0, 0, 0]);
      row[1] = qx;
      row[2] = qy;
      row[3] = qw;
      row[4] = qh;
      for (const child of current.placements) emit(child, x + child.x, y + child.y);
    }

    emit(box, 0, 0);
    const digest = createHash('sha256').update(JSON.stringify(coordinates)).digest('hex');
    if (digestOnly) return { count, digest };
    const nodes = coordinates.map(([id, x, y, width, height]) => ({
      id, x: x / 1e6, y: y / 1e6, width: width / 1e6, height: height / 1e6,
    }));
    return { nodes, digest };
  };
}

export function layout(tree) {
  return createLayout(tree)();
}
