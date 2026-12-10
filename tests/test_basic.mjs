import test from 'node:test';
import assert from 'node:assert/strict';
import { runScenario } from '../src/index.mjs';

test('basic synchronous tree state update', () => {
  const res = runScenario({
    initialTree: {
      id: 'root',
      type: 'div',
      props: { title: 'init' },
      state: { count: 1 },
      children: [{ id: 'c1', type: 'span', key: 'a', props: {}, state: {}, children: [] }],
    },
    events: [
      { op: 'enqueue', target: 'root', priority: 'SYNC', patch: { inc: { count: 2 }, setProps: { title: 'done' } } },
      { op: 'flush' },
    ],
  });
  assert.equal(res.ok, true);
  assert.equal(res.dom.state.count, 3);
  assert.equal(res.dom.props.title, 'done');
});
