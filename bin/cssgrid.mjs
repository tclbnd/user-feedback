#!/usr/bin/env node
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { performance } from 'node:perf_hooks';
import { createLayout, layout } from '../src/index.mjs';

const viewports = [860, 1216, 744, 1096, 1320, 976, 1424, 808, 872, 1228, 756, 1108, 1332, 988, 1436, 820];

function makeDashboard() {
  const children = Array.from({ length: 357 }, (_, i) => {
    const id = 'card-' + i;
    const blocks = Array.from({ length: 3 }, (_, j) => ({
      id: id + '-metric-' + j,
      flexBasis: 25 + (i * 7 + j * 13) % 37,
      flexGrow: [0.35, 1, 0.65][j],
      flexShrink: [1.5, 1, 0.5][j],
      minContentWidth: 12 + (i + j) % 10,
      maxWidth: 55 + (i + j) % 22,
      height: 8 + (i * 3 + j * 5) % 12,
      baseline: 5 + (i + j) % 4,
      order: (i + j) % 3 - 1,
    }));
    return {
      id, type: 'grid', columns: [22 + i % 5, 'minmax(24, 1fr)'], rows: ['auto', 'auto'],
      columnGap: 3, rowGap: 2, gridAutoFlow: 'dense',
      colSpan: i % 9 === 0 ? 3 : (i % 4 === 0 ? 2 : 1),
      rowSpan: i % 13 === 0 ? 2 : 1,
      ...(i === 0 ? { row: 1, col: 2 } : {}),
      order: (i % 7) - 3,
      children: [
        { id: id + '-header', row: 1, col: 1, colSpan: 2, height: 12 + i % 7 },
        { id: id + '-metrics', type: 'flex', row: 2, col: 2, wrap: true,
          alignItems: 'baseline', columnGap: 4, rowGap: 3, children: blocks },
        { id: id + '-footer', height: 6 + i % 8 },
      ],
    };
  });
  return {
    id: 'dashboard', type: 'grid', width: viewports[0], columns: 'repeat(auto-fit, minmax(104px, 1fr))',
    autoRows: 'auto', gridAutoFlow: 'dense', gap: 6, children,
  };
}

function bench() {
  const relayout = createLayout(makeDashboard(), { digestOnly: true });
  const checksum = createHash('sha256');
  let nodes = 0;
  const started = performance.now();
  for (const width of viewports) {
    const result = relayout(width);
    nodes = result.count;
    checksum.update(result.digest + '\n');
  }
  const digest = checksum.digest('hex');
  const seconds = (performance.now() - started) / 1000;
  return { nodes, rounds: viewports.length, seconds, digest };
}

try {
  const [command, path, ...extra] = process.argv.slice(2);
  let result;
  if (command === 'layout' && path && !extra.length) {
    result = layout(JSON.parse(readFileSync(path, 'utf8')));
  } else if (command === 'bench' && path === undefined) {
    result = bench();
  } else {
    throw new Error('usage: cssgrid layout <tree.json> | cssgrid bench');
  }
  console.log(JSON.stringify(result));
} catch (error) {
  console.error(error.message);
  process.exitCode = 1;
}
