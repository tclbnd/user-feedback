import test from 'node:test';
import assert from 'node:assert/strict';
import { runCase } from '../src/index.mjs';

test('basic class, id, attribute and descendant cascade', () => {
  const res = runCase({
    css: `
      div { color: gray; margin: 4px; }
      .card { color: blue; }
      #main .card[data-kind="vip"] { color: gold; padding: 8px; }
      .card.active { border: 1px solid red; }
    `,
    dom: {
      id: 'root',
      tag: 'section',
      domId: 'main',
      classes: [],
      attrs: {},
      children: [
        { id: 'c1', tag: 'div', classes: ['card'], attrs: { 'data-kind': 'vip' }, children: [] },
        { id: 'c2', tag: 'div', classes: ['card'], attrs: {}, children: [] },
      ],
    },
    mutations: [
      { op: 'addClass', target: 'c1', value: 'active' },
      { op: 'setAttr', target: 'c2', name: 'data-kind', value: 'vip' },
    ],
    queries: ['c1', 'c2'],
  });

  assert.equal(res.initial_styles.c1.color, 'gold');
  assert.equal(res.initial_styles.c2.color, 'blue');
  assert.equal(res.final_styles.c1.border, '1px solid red');
  assert.equal(res.final_styles.c2.color, 'gold');
  assert.equal(res.mutation_steps.length, 2);
});
