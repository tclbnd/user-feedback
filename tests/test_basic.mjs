import test from 'node:test';
import assert from 'node:assert/strict';
import { runScenario, runSyncReference, runBench, InvalidInputError } from '../src/index.mjs';

function strip(node) {
  return {
    id: node.id,
    type: node.type,
    key: node.key,
    props: node.props,
    state: node.state,
    effect: node.effect,
    children: node.children.map(strip),
  };
}

function keyedTree(n, withEffects = false) {
  return {
    id: 'root',
    type: 'div',
    props: {},
    state: {},
    children: [
      {
        id: 'list',
        type: 'ul',
        props: {},
        state: {},
        children: Array.from({ length: n }, (_, i) => ({
          id: 'list:' + i,
          type: 'item',
          key: String(i),
          props: { label: i },
          state: { score: i },
          effect: withEffects && i % 2 === 0 ? { id: 'fx-' + i, deps: [i] } : null,
          children: [],
        })),
      },
    ],
  };
}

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

test('multi-priority lanes commit in SYNC > USER > TRANSITION order', () => {
  const res = runScenario({
    initialTree: keyedTree(3),
    events: [
      { op: 'enqueue', target: 'root', priority: 'TRANSITION', patch: { setProps: { lane: 'T' } } },
      { op: 'enqueue', target: 'root', priority: 'USER', patch: { setProps: { lane: 'U' } } },
      { op: 'enqueue', target: 'root', priority: 'SYNC', patch: { setProps: { lane: 'S' } } },
      { op: 'flush' },
    ],
  });
  // SYNC commits first but later lower-priority commits land afterwards; the
  // final committed state reflects every update with the last writer winning.
  assert.equal(res.dom.props.lane, 'T');
  assert.equal(res.interrupts, 0);
});

test('high-priority interaction preempts parked low-priority WIP without losing updates', () => {
  const res = runScenario({
    initialTree: keyedTree(5),
    events: [
      // two low-priority updates; the expensive reorder parks the lane
      { op: 'enqueue', target: 'list', priority: 'TRANSITION', patch: { reorderKeys: ['4', '3', '2', '1', '0'] } },
      { op: 'enqueue', target: 'list', priority: 'TRANSITION', patch: { setProps: { ordered: true } } },
      { op: 'work', budget: 2 }, // reorder consumed, WIP parked before second update
      { op: 'enqueue', target: 'root', priority: 'SYNC', patch: { setProps: { alert: true } } },
      { op: 'flush' },
    ],
  });
  assert.ok(res.interrupts >= 1, 'the parked WIP must be interrupted');
  // no submitted change is lost: both the reorder and the prop update converge
  assert.deepEqual(
    res.dom.children[0].children.map((c) => c.key),
    ['4', '3', '2', '1', '0']
  );
  assert.equal(res.dom.children[0].props.ordered, true);
  assert.equal(res.dom.props.alert, true);
});

test('preempted reorder keeps stable handleIds and local component state', () => {
  const before = runScenario({ initialTree: keyedTree(6), events: [] });
  const handlesBefore = new Map(before.dom.children[0].children.map((c) => [c.key, c.handleId]));

  const res = runScenario({
    initialTree: keyedTree(6),
    events: [
      { op: 'enqueue', target: 'list', priority: 'TRANSITION', patch: { reorderKeys: ['5', '2', '0', '4', '1', '3'] } },
      { op: 'enqueue', target: 'root', priority: 'TRANSITION', patch: { setProps: { keep: true } } },
      { op: 'work', budget: 1 },
      { op: 'enqueue', target: 'root', priority: 'SYNC', patch: { setProps: { ping: 1 } } },
      { op: 'work', budget: 1 },
      { op: 'flush' },
    ],
  });
  for (const child of res.dom.children[0].children) {
    assert.equal(child.handleId, handlesBefore.get(child.key), 'handle must be reused for key ' + child.key);
    assert.equal(child.state.score, Number(child.key), 'in-row state must survive reorder');
  }
});

test('LIS yields the strict minimum move count', () => {
  const res = runScenario({
    initialTree: keyedTree(5),
    events: [{ op: 'enqueue', target: 'list', priority: 'SYNC', patch: { reorderKeys: ['0', '2', '1', '3', '4'] } }],
  });
  // permutation 0,2,1,3,4 -> LIS length 4 -> exactly 1 move for 5 reused rows
  assert.equal(res.reused, 5);
  assert.equal(res.moves, 1);

  const rev = runScenario({
    initialTree: keyedTree(5),
    events: [{ op: 'enqueue', target: 'list', priority: 'SYNC', patch: { reorderKeys: ['4', '3', '2', '1', '0'] } }],
  });
  // reversed -> LIS length 1 -> 4 moves; every row is reused (no removes),
  // created counts the initial mount only
  assert.equal(rev.moves, 4);
  assert.equal(rev.removed, 0);
  assert.ok(rev.reused >= 5);
});

test('duplicate keys raise DUPLICATE_KEY and allocate independent handles', () => {
  const res = runScenario({
    initialTree: keyedTree(3),
    events: [
      {
        op: 'enqueue',
        target: 'list',
        priority: 'SYNC',
        patch: { reorderKeys: ['0', '0', '1'] },
      },
    ],
  });
  assert.ok(res.warnings.some((w) => w.code === 'DUPLICATE_KEY' && w.key === '0'));
  const rows = res.dom.children[0].children;
  assert.equal(rows.length, 3);
  assert.equal(rows[0].key, '0');
  assert.equal(rows[1].key, '0');
  assert.notEqual(rows[0].handleId, rows[1].handleId, 'duplicate rows need distinct handles');
});

test('cross-type replacement unmounts the old subtree and mounts the new one', () => {
  const res = runScenario({
    initialTree: {
      id: 'root',
      type: 'div',
      props: {},
      state: {},
      children: [
        {
          id: 'wrap',
          type: 'ul',
          props: {},
          state: {},
          children: [
            { id: 'k1', type: 'item', key: 'x', props: {}, state: {}, effect: { id: 'old-fx', deps: [1] }, children: [] },
          ],
        },
      ],
    },
    events: [
      {
        op: 'enqueue',
        target: 'wrap',
        priority: 'SYNC',
        patch: {
          replaceChildren: [
            { id: 'k2', type: 'card', key: 'x', props: {}, state: {}, effect: { id: 'new-fx', deps: [2] }, children: [] },
          ],
        },
      },
      { op: 'flush' },
    ],
  });
  const child = res.dom.children[0].children[0];
  assert.equal(child.type, 'card');
  assert.equal(child.effect.id, 'new-fx');
  assert.ok(res.effects.log.includes('cleanup:old-fx'));
  assert.ok(res.effects.log.includes('mount:new-fx'));
  // cleanup happens before mount in the commit log
  assert.ok(res.effects.log.indexOf('cleanup:old-fx') < res.effects.log.indexOf('mount:new-fx'));
  assert.equal(res.effects.leaks, 0);
});

test('effect dependency changes pair cleanup then mount with zero leaks', () => {
  const res = runScenario({
    initialTree: {
      id: 'root',
      type: 'div',
      props: {},
      state: {},
      effect: { id: 'fx', deps: [1] },
      children: [],
    },
    events: [
      // each change gets its own commit so the lifecycle ordering is observable
      { op: 'enqueue', target: 'root', priority: 'SYNC', patch: { setEffect: { id: 'fx', deps: [2] } } },
      { op: 'flush' },
      { op: 'enqueue', target: 'root', priority: 'SYNC', patch: { setEffect: { id: 'fx', deps: [2] } } },
      { op: 'flush' },
      { op: 'enqueue', target: 'root', priority: 'SYNC', patch: { setEffect: null } },
      { op: 'flush' },
      { op: 'enqueue', target: 'root', priority: 'SYNC', patch: { setEffect: { id: 'fx2', deps: [9] } } },
      { op: 'flush' },
    ],
  });
  // initial mount; dep change (cleanup+mount); identical deps (no re-run);
  // removal (cleanup only); re-add (mount)
  assert.deepEqual(res.effects.log, [
    'mount:fx',
    'cleanup:fx',
    'mount:fx',
    'cleanup:fx',
    'mount:fx2',
  ]);
  assert.equal(res.effects.mounts, 3);
  assert.equal(res.effects.cleanups, 2);
  assert.equal(res.effects.active, 1);
  assert.equal(res.effects.leaks, 0);
});

test('render phase never runs side effects: interrupted WIP leaves no orphan handles', () => {
  const res = runScenario({
    initialTree: keyedTree(8, true),
    events: [
      // cheap update first so a 1-unit slice parks the lane *before* the
      // structural replacement is rendered
      { op: 'enqueue', target: 'root', priority: 'TRANSITION', patch: { setProps: { phase: 1 } } },
      {
        op: 'enqueue',
        target: 'root',
        priority: 'TRANSITION',
        patch: {
          replaceChildren: [
            {
              id: 'wrap',
              type: 'section',
              props: {},
              state: {},
              effect: { id: 'wrap-fx', deps: [1] },
              children: Array.from({ length: 4 }, (_, i) => ({
                id: 'fresh:' + i,
                type: 'item',
                key: 'n' + i,
                props: {},
                state: {},
                effect: { id: 'fresh-fx-' + i, deps: [i] },
                children: [],
              })),
            },
          ],
        },
      },
      { op: 'work', budget: 1 }, // first update consumed, WIP parked
      { op: 'enqueue', target: 'root', priority: 'SYNC', patch: { setProps: { urgent: true } } },
      { op: 'flush' },
    ],
  });
  assert.ok(res.interrupts >= 1);
  // the replacement is eventually committed and each effect mounts exactly
  // once (the discarded render never mounted anything)
  const freshMounts = res.effects.log.filter((l) => l.startsWith('mount:fresh-fx-')).length;
  assert.equal(freshMounts, 4);
  assert.equal(res.effects.log.filter((l) => l === 'mount:wrap-fx').length, 1);
  // the original keyed subtree unmounts and every original effect is paired
  const originalCleanups = res.effects.log.filter((l) => /^cleanup:fx-[0-9]+$/.test(l)).length;
  const originalMounts = res.effects.log.filter((l) => /^mount:fx-[0-9]+$/.test(l)).length;
  assert.equal(originalCleanups, originalMounts);
  assert.equal(res.effects.leaks, 0);
  assert.equal(res.effects.active, res.effects.mounts - res.effects.cleanups);
  assert.equal(res.dom.props.urgent, true);
  assert.equal(res.dom.props.phase, 1);
});

test('single-lane time-sliced run converges exactly to the synchronous reference', () => {
  const rnd = (() => {
    let a = 42;
    return () => {
      a = (a * 1103515245 + 12345) & 0x7fffffff;
      return a / 0x7fffffff;
    };
  })();
  const N = 40;
  const initial = keyedTree(N, true);
  const events = [];
  for (let s = 0; s < 60; s++) {
    const r = rnd();
    if (r < 0.4) {
      events.push({ op: 'enqueue', target: 'list:' + Math.floor(rnd() * N), priority: 'USER', patch: { inc: { score: 1 } } });
    } else if (r < 0.7) {
      const perm = Array.from({ length: N }, (_, i) => String(i));
      for (let i = N - 1; i > 0; i--) {
        const j = Math.floor(rnd() * (i + 1));
        const t = perm[i];
        perm[i] = perm[j];
        perm[j] = t;
      }
      events.push({ op: 'enqueue', target: 'list', priority: 'USER', patch: { reorderKeys: perm } });
    } else {
      events.push({ op: 'enqueue', target: 'root', priority: 'USER', patch: { inc: { ver: 1 } } });
    }
    if (rnd() < 0.6) events.push({ op: 'work', budget: 1 + Math.floor(rnd() * 20) });
  }
  events.push({ op: 'flush' });
  const fiber = runScenario({ initialTree: initial, events });
  const sync = runSyncReference({ initialTree: initial, events });
  assert.deepEqual(strip(fiber.dom), strip(sync.dom));
  assert.equal(fiber.effects.leaks, 0);
});

test('unkeyed replaceChildren detaches trailing nodes and cleans nested effects', () => {
  const res = runScenario({
    initialTree: {
      id: 'root',
      type: 'div',
      props: {},
      state: {},
      children: [
        {
          id: 'box',
          type: 'section',
          props: {},
          state: {},
          effect: { id: 'box-fx', deps: [0] },
          children: [
            {
              id: 'inner',
              type: 'div',
              props: {},
              state: {},
              effect: { id: 'inner-fx', deps: [0] },
              children: [
                { id: 'leaf', type: 'span', props: {}, state: {}, effect: { id: 'leaf-fx', deps: [0] }, children: [] },
              ],
            },
          ],
        },
      ],
    },
    events: [
      { op: 'enqueue', target: 'box', priority: 'SYNC', patch: { replaceChildren: [] } },
      { op: 'flush' },
    ],
  });
  assert.deepEqual(res.dom.children[0].children, []);
  assert.ok(res.effects.log.includes('cleanup:inner-fx'));
  assert.ok(res.effects.log.includes('cleanup:leaf-fx'));
  assert.ok(!res.effects.log.includes('cleanup:box-fx'), 'the surviving parent effect stays mounted');
  assert.equal(res.effects.active, 1);
  assert.equal(res.effects.leaks, 0);
});

test('flush drains every lane and guarantees final convergence', () => {
  const res = runScenario({
    initialTree: keyedTree(4),
    events: [
      { op: 'enqueue', target: 'root', priority: 'TRANSITION', patch: { setProps: { a: 1 } } },
      { op: 'enqueue', target: 'root', priority: 'USER', patch: { setProps: { b: 2 } } },
      { op: 'enqueue', target: 'root', priority: 'SYNC', patch: { setProps: { c: 3 } } },
      { op: 'flush' },
    ],
  });
  assert.deepEqual(res.dom.props, { a: 1, b: 2, c: 3 });
});

test('invalid input is rejected with InvalidInputError', () => {
  assert.throws(() => runScenario(null), InvalidInputError);
  assert.throws(() => runScenario({ initialTree: {}, events: [] }), InvalidInputError);
  assert.throws(
    () =>
      runScenario({
        initialTree: { id: 'r', type: 'div', children: [] },
        events: [{ op: 'enqueue', target: 'ghost', priority: 'SYNC', patch: {} }],
      }),
    InvalidInputError
  );
  assert.throws(
    () =>
      runScenario({
        initialTree: { id: 'r', type: 'div', children: [] },
        events: [{ op: 'enqueue', target: 'r', priority: 'WAT', patch: {} }],
      }),
    InvalidInputError
  );
  assert.throws(
    () =>
      runScenario({
        initialTree: { id: 'r', type: 'div', children: [] },
        events: [{ op: 'work', budget: 0 }],
      }),
    InvalidInputError
  );
  assert.throws(
    () =>
      runScenario({
        initialTree: { id: 'r', type: 'div', children: [] },
        events: [{ op: 'frobnicate' }],
      }),
    InvalidInputError
  );
});

test('benchmark meets the 2000-node, 0.6s, 96MiB and correctness gates', () => {
  const rep = runBench();
  assert.equal(rep.ok, true, JSON.stringify(rep));
  assert.equal(rep.nodes, 2012);
  assert.equal(rep.domEqual, true);
  assert.equal(rep.movesMinimal, true);
  assert.equal(rep.moves, rep.movesLowerBound);
  assert.equal(rep.leaks, 0);
  assert.ok(rep.seconds <= 0.6, 'seconds ' + rep.seconds);
  assert.ok(rep.peakMiB <= 96, 'peakMiB ' + rep.peakMiB);
});

