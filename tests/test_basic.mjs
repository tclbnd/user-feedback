import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { test } from 'node:test';
import { layout } from '../src/index.mjs';

test('pixel tracks and gaps produce absolute coordinates', () => {
  const result = layout({
    id: 'page', type: 'grid', width: 154, columns: [40, '60px'], rows: [20, 30],
    gap: 4, children: [{ id: 'a' }, { id: 'b' }, { id: 'c' }],
  });
  assert.deepEqual(result.nodes, [
    { id: 'page', x: 0, y: 0, width: 154, height: 54 },
    { id: 'a', x: 0, y: 0, width: 40, height: 20 },
    { id: 'b', x: 44, y: 0, width: 60, height: 20 },
    { id: 'c', x: 0, y: 24, width: 40, height: 30 },
  ]);
  const geometry = result.nodes.map(({ id, x, y, width, height }) =>
    [id, x * 1e6, y * 1e6, width * 1e6, height * 1e6]);
  const digest = createHash('sha256').update(JSON.stringify(geometry)).digest('hex');
  assert.equal(result.digest, digest);
});

test('explicit single cells are independent of input order', () => {
  const { nodes } = layout({
    id: 'page', type: 'grid', width: 100, columns: [40, 50], rows: [30], gap: 2,
    children: [{ id: 'b', col: 2, row: 1, width: 20, height: 9 }, { id: 'a', col: 1, row: 1 }],
  });
  assert.deepEqual(nodes.map(({ id, x, width, height }) => [id, x, width, height]), [
    ['page', 0, 100, 30], ['b', 42, 20, 9], ['a', 0, 40, 30],
  ]);
});
