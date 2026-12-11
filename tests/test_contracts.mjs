import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { computeStyles } from '../src/index.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const BIN = path.join(ROOT, 'bin', 'cssspec.mjs');

function calc(doc) {
  const res = computeStyles(doc);
  assert.ok(res, 'computeStyles should return a result for a valid document');
  assert.equal(res.ok, true);
  return res;
}

function node(doc, id) {
  const res = calc(doc);
  assert.ok(res.computed[id], `expected output node ${id}`);
  return res.computed[id];
}

function cli(args, input) {
  return spawnSync(process.execPath, [BIN, ...args], {
    cwd: ROOT,
    encoding: 'utf8',
    timeout: 20000,
    input,
  });
}

const HEX16 = /^[0-9a-f]{16}$/;

/* ---------------- Selector specificity & matching ---------------- */

test('basic tag/class/id specificity and source order', () => {
  const c = node({
    rules: [
      { selector: 'div', decls: [{ prop: 'color', value: 'tag' }] },
      { selector: '.card', decls: [{ prop: 'color', value: 'class' }] },
      { selector: '#hero', decls: [{ prop: 'color', value: 'id' }] },
    ],
    tree: { tag: 'div', id: 'hero', classes: ['card'] },
  }, 'hero');
  assert.equal(c.color, 'id');

  // Equal specificity -> later declaration wins.
  const c2 = node({
    rules: [
      { selector: '.a', decls: [{ prop: 'color', value: 'first' }] },
      { selector: '.b', decls: [{ prop: 'color', value: 'second' }] },
    ],
    tree: { tag: 'div', id: 'x', classes: ['a', 'b'] },
  }, 'x');
  assert.equal(c2.color, 'second');
});

test(':where() always has zero specificity and cannot inflate a selector', () => {
  // :where(#target) would carry (1,0,0) if its arguments were counted; it must be
  // (0,0,0), so the plain class rule (0,1,0) wins.
  const c = node({
    rules: [
      { selector: ':where(#target)', decls: [{ prop: 'color', value: 'where-wins' }] },
      { selector: '.target', decls: [{ prop: 'color', value: 'class-wins' }] },
    ],
    tree: { tag: 'div', id: 'target', classes: ['target'] },
  }, 'target');
  assert.equal(c.color, 'class-wins');

  // Even an id inside :where() stays zero when combined with a real tag selector.
  const c2 = node({
    rules: [
      { selector: 'span:where(#t2)', decls: [{ prop: 'font-weight', value: '700' }] },
      { selector: 'span', decls: [{ prop: 'font-weight', value: '500' }] },
    ],
    tree: { tag: 'div', id: 't2', children: [{ tag: 'span', id: 's2' }] },
  }, 's2');
  assert.equal(c2['font-weight'], '500');
});

test(':is() takes the highest branch specificity instead of summing branches', () => {
  // .a.b is (0,2,0); :is(.a, .b) must be max((0,1,0),(0,1,0)) = (0,1,0), so the
  // earlier double-class rule wins despite the :is rule being declared later.
  const c = node({
    rules: [
      { selector: '.a.b', decls: [{ prop: 'color', value: 'double-class' }] },
      { selector: ':is(.a, .b)', decls: [{ prop: 'color', value: 'is-summed' }] },
    ],
    tree: { tag: 'div', id: 'x', classes: ['a', 'b'] },
  }, 'x');
  assert.equal(c.color, 'double-class');

  // The id branch dominates the class branch inside :is().
  const c2 = node({
    rules: [
      { selector: '.c', decls: [{ prop: 'color', value: 'class-only' }] },
      { selector: ':is(.c, #y)', decls: [{ prop: 'color', value: 'is-id' }] },
    ],
    tree: { tag: 'div', id: 'y', classes: ['c'] },
  }, 'y');
  assert.equal(c2.color, 'is-id');
});

test(':not() takes the highest argument branch for specificity', () => {
  // #z.z is (1,1,0); :not(#nope, .missing) must be max((1,0,0),(0,1,0)) = (1,0,0),
  // so the earlier id+class rule wins. Summing would tie (1,1,0) and let the later
  // :not rule win.
  const c = node({
    rules: [
      { selector: '#z.z', decls: [{ prop: 'color', value: 'id-class' }] },
      { selector: ':not(#nope, .missing)', decls: [{ prop: 'color', value: 'not-rule' }] },
    ],
    tree: { tag: 'div', id: 'z', classes: ['z'] },
  }, 'z');
  assert.equal(c.color, 'id-class');

  // Matching semantics of :not() with a list.
  const doc = {
    rules: [
      { selector: ':not(.muted, #gone)', decls: [{ prop: 'opacity', value: '0.7' }] },
    ],
    tree: {
      tag: 'div', children: [
        { tag: 'p', id: 'ok', classes: [] },
        { tag: 'p', id: 'm', classes: ['muted'] },
      ],
    },
  };
  assert.equal(node(doc, 'ok').opacity, '0.7');
  assert.equal(node(doc, 'm').opacity, '1'); // no winning declaration -> initial
});

test('comma selector list uses the highest matching selector specificity', () => {
  const c = node({
    rules: [
      { selector: '.nope, #hit', decls: [{ prop: 'color', value: 'list-win' }] },
    ],
    tree: { tag: 'div', id: 'hit' },
  }, 'hit');
  assert.equal(c.color, 'list-win');
});

test('combinators and structural pseudos match correctly', () => {
  const doc = {
    rules: [
      { selector: 'section > p.first', decls: [{ prop: 'color', value: 'child' }] },
      { selector: 'h2 + p', decls: [{ prop: 'font-weight', value: '700' }] },
      { selector: 'h2 ~ p', decls: [{ prop: 'text-align', value: 'right' }] },
      { selector: 'li:first-child', decls: [{ prop: 'margin', value: '1px' }] },
      { selector: 'li:last-child', decls: [{ prop: 'padding', value: '2px' }] },
      { selector: 'div:empty', decls: [{ prop: 'border', value: '1px solid red' }] },
      { selector: '[data-role="nav"]', decls: [{ prop: 'display', value: 'flex' }] },
      { selector: '[data-role^="na"]', decls: [{ prop: 'opacity', value: '0.9' }] },
    ],
    tree: {
      tag: 'section', id: 'sec', children: [
        { tag: 'h2', id: 'h' },
        { tag: 'p', id: 'adj', classes: ['first'] },
        { tag: 'p', id: 'sib' },
        {
          tag: 'ul', id: 'list', children: [
            { tag: 'li', id: 'li0' },
            { tag: 'li', id: 'li1' },
          ],
        },
        { tag: 'div', id: 'empty' },
        { tag: 'nav', id: 'nav', attrs: { 'data-role': 'nav' }, classes: ['btn-primary'] },
      ],
    },
  };
  assert.equal(node(doc, 'adj').color, 'child');
  assert.equal(node(doc, 'adj')['font-weight'], '700'); // h2 + p
  assert.equal(node(doc, 'sib')['text-align'], 'right'); // h2 ~ p
  assert.equal(node(doc, 'li0').margin, '1px');
  assert.equal(node(doc, 'li1').padding, '2px');
  assert.equal(node(doc, 'empty').border, '1px solid red');
  assert.equal(node(doc, 'nav').display, 'flex');
  assert.equal(node(doc, 'nav').opacity, '0.9');
});

/* ---------------- Cascade layers & importance ---------------- */

test('normal declarations: unlayered > later named layer > earlier named layer', () => {
  const c = node({
    layerOrder: ['low', 'high'],
    rules: [
      { layer: 'low', selector: '#x', decls: [{ prop: 'color', value: 'low-layer' }] },
      { layer: 'high', selector: '.x', decls: [{ prop: 'color', value: 'high-layer' }] },
      { layer: null, selector: '#x', decls: [{ prop: 'color', value: 'unlayered' }] },
    ],
    tree: { tag: 'div', id: 'x', classes: ['x'] },
  }, 'x');
  assert.equal(c.color, 'unlayered');

  const c2 = node({
    layerOrder: ['low', 'high'],
    rules: [
      { layer: 'low', selector: '#x', decls: [{ prop: 'color', value: 'low-layer' }] },
      { layer: 'high', selector: '.x', decls: [{ prop: 'color', value: 'high-layer' }] },
    ],
    tree: { tag: 'div', id: 'x', classes: ['x'] },
  }, 'x');
  // Layer rank beats specificity for normal declarations.
  assert.equal(c2.color, 'high-layer');
});

test('important declarations reverse layer order: first low layer wins', () => {
  const c = node({
    layerOrder: ['reset', 'overrides'],
    rules: [
      { layer: 'reset', selector: '#x', decls: [{ prop: 'color', value: 'reset-crimson', important: true }] },
      { layer: 'overrides', selector: '#x.hi', decls: [{ prop: 'color', value: 'overrides-navy', important: true }] },
      { layer: null, selector: '#x.hi', decls: [{ prop: 'color', value: 'unlayered-green', important: true }] },
    ],
    tree: { tag: 'div', id: 'x', classes: ['hi'] },
  }, 'x');
  assert.equal(c.color, 'reset-crimson');
});

test('inline important beats stylesheet important; inline normal beats sheet normal', () => {
  const c = node({
    rules: [
      { selector: '#x', decls: [{ prop: 'color', value: 'sheet-imp', important: true }] },
      { selector: '#x', decls: [{ prop: 'margin', value: '9px' }] },
    ],
    tree: {
      tag: 'div', id: 'x',
      inline: [
        { prop: 'color', value: 'inline-imp', important: true },
        { prop: 'margin', value: '3px' },
      ],
    },
  }, 'x');
  assert.equal(c.color, 'inline-imp');
  assert.equal(c.margin, '3px');
});

test('all important declarations beat all normal declarations', () => {
  const c = node({
    layerOrder: ['low'],
    rules: [
      { selector: '#x', decls: [{ prop: 'color', value: 'normal-id' }] },
      { layer: 'low', selector: '.x', decls: [{ prop: 'color', value: 'important-class', important: true }] },
    ],
    tree: { tag: 'div', id: 'x', classes: ['x'] },
  }, 'x');
  assert.equal(c.color, 'important-class');
});

test('new named layers first seen in rules append after layerOrder', () => {
  const res = calc({
    layerOrder: ['a'],
    rules: [
      { layer: 'b', selector: 'div', decls: [{ prop: 'color', value: 'b' }] },
      { layer: 'a', selector: 'div', decls: [{ prop: 'color', value: 'a' }] },
    ],
    tree: { tag: 'div', id: 'x' },
  });
  assert.equal(res.computed.x.color, 'b'); // b rank 1 > a rank 0 for normal
  assert.equal(res.rule_count, 2);
});

/* ---------------- Custom properties & var() ---------------- */

test('simple custom property and inheritance through the tree', () => {
  const res = calc({
    rules: [
      { selector: 'div', decls: [{ prop: '--brand', value: 'navy' }, { prop: 'color', value: 'gray' }] },
      { selector: '.card p', decls: [{ prop: 'color', value: 'var(--brand)' }] },
    ],
    tree: { tag: 'div', id: 'hero', classes: ['card'], children: [{ tag: 'p', id: 'lead' }] },
  });
  assert.equal(res.computed.hero.color, 'gray');
  assert.equal(res.computed.lead.color, 'navy');
});

test('arbitrary nested fallbacks and multiple var() per value', () => {
  const c = node({
    rules: [{
      selector: '#n',
      decls: [
        { prop: 'color', value: 'var(--a, var(--b, var(--c, 9px)))' },
        { prop: 'background', value: 'var(--a, X) var(--b, Y)' },
        { prop: 'border', value: 'var(--a, rgb(1, 2, 3))' },
      ],
    }],
    tree: { tag: 'div', id: 'n' },
  }, 'n');
  assert.equal(c.color, '9px');
  assert.equal(c.background, 'X Y');
  assert.equal(c.border, 'rgb(1, 2, 3)');
});

test('defined primary value ignores fallback (even a broken fallback)', () => {
  const c = node({
    rules: [{
      selector: '#n',
      decls: [
        { prop: '--a', value: 'primaryA' },
        { prop: 'color', value: 'var(--a, var(--missing))' },
      ],
    }],
    tree: { tag: 'div', id: 'n' },
  }, 'n');
  assert.equal(c.color, 'primaryA');
});

test('2-variable cycle is detected, ring members invalid, fallback still works', () => {
  const res = calc({
    rules: [{
      selector: '#v',
      decls: [
        { prop: '--cycA', value: 'var(--cycB)' },
        { prop: '--cycB', value: 'var(--cycA)' },
        { prop: 'color', value: 'var(--cycA, var(--missing, teal))' },
        { prop: 'background', value: 'var(--cycA)' },
      ],
    }],
    tree: { tag: 'div', id: 'v' },
  });
  assert.equal(res.cycles_detected, 1);
  assert.equal(res.computed.v.color, 'teal'); // nested fallback
  assert.equal(res.computed.v.background, 'transparent'); // IACVT non-inherited -> initial
});

test('cycle ring members stay invalid even when their declarations contain fallbacks', () => {
  const res = calc({
    rules: [{
      selector: '#v',
      decls: [
        { prop: '--a', value: 'var(--b, fbA)' },
        { prop: '--b', value: 'var(--a)' },
        { prop: 'color', value: 'var(--a)' },
        { prop: 'opacity', value: 'var(--a, 0.4)' },
      ],
    }],
    tree: { tag: 'div', id: 'v' },
  });
  assert.equal(res.cycles_detected, 1);
  assert.equal(res.computed.v.color, 'black'); // IACVT inherited at root -> initial black
  assert.equal(res.computed.v.opacity, '0.4'); // fallback used
});

test('self-reference cycle with fallback', () => {
  const res = calc({
    rules: [{
      selector: '#s',
      decls: [
        { prop: '--self', value: 'var(--self)' },
        { prop: 'color', value: 'var(--self, selfFb)' },
      ],
    }],
    tree: { tag: 'div', id: 's' },
  });
  assert.equal(res.cycles_detected, 1);
  assert.equal(res.computed.s.color, 'selfFb');
});

test('long custom-property reference chain resolves without stack overflow', () => {
  const N = 1500;
  const decls = [];
  for (let i = 0; i < N; i++) {
    decls.push({ prop: `--v${i}`, value: i === N - 1 ? 'chain-leaf' : `var(--v${i + 1})` });
  }
  decls.push({ prop: 'color', value: 'var(--v0)' });
  const res = calc({ rules: [{ selector: '#d', decls }], tree: { tag: 'div', id: 'd' } });
  assert.equal(res.computed.d.color, 'chain-leaf');
});

test('deeply nested fallback chain resolves without stack overflow', () => {
  let deep = 'deep-leaf';
  for (let i = 0; i < 300; i++) deep = `var(--m${i}, ${deep})`;
  const c = node({
    rules: [{ selector: '#n', decls: [{ prop: 'color', value: deep }] }],
    tree: { tag: 'div', id: 'n' },
  }, 'n');
  assert.equal(c.color, 'deep-leaf');
});

test('failed var() without fallback triggers IACVT with inheritance semantics', () => {
  const res = calc({
    rules: [
      { selector: '#parent', decls: [{ prop: 'color', value: 'red' }, { prop: 'display', value: 'flex' }] },
      { selector: '#child-inh', decls: [{ prop: 'color', value: 'var(--nope)' }] },
      { selector: '#child-non', decls: [{ prop: 'display', value: 'var(--nope)' }] },
      { selector: '#root-fail', decls: [{ prop: 'color', value: 'var(--nope)' }] },
    ],
    tree: {
      tag: 'div', id: 'parent',
      children: [
        { tag: 'p', id: 'child-inh' },
        { tag: 'span', id: 'child-non' },
        { tag: 'div', id: 'root-fail' },
      ],
    },
  });
  // Root node is #parent; #root-fail is its child, so inherited IACVT uses red.
  assert.equal(res.computed['child-inh'].color, 'red');
  assert.equal(res.computed['child-non'].display, 'block');
  assert.equal(res.computed['root-fail'].color, 'red');
});

test('IACVT at the actual document root uses initial value', () => {
  const c = node({
    rules: [{ selector: '#root', decls: [{ prop: 'color', value: 'var(--nope)' }] }],
    tree: { tag: 'div', id: 'root' },
  }, 'root');
  assert.equal(c.color, 'black');
});

/* ---------------- Inheritance & global keywords ---------------- */

test('inherited properties propagate; non-inherited stay at initial', () => {
  const res = calc({
    rules: [{
      selector: '#p',
      decls: [
        { prop: 'color', value: 'red' },
        { prop: 'font-size', value: '20px' },
        { prop: 'line-height', value: '2' },
        { prop: 'font-weight', value: '700' },
        { prop: 'text-align', value: 'center' },
        { prop: 'visibility', value: 'hidden' },
        { prop: 'background', value: 'red' },
        { prop: 'display', value: 'flex' },
        { prop: 'margin', value: '3px' },
        { prop: 'padding', value: '4px' },
        { prop: 'border', value: '1px solid black' },
        { prop: 'opacity', value: '0.2' },
        { prop: 'z-index', value: '10' },
      ],
    }],
    tree: { tag: 'div', id: 'p', children: [{ tag: 'span', id: 'c' }] },
  });
  const child = res.computed.c;
  assert.equal(child.color, 'red');
  assert.equal(child['font-size'], '20px');
  assert.equal(child['line-height'], '2');
  assert.equal(child['font-weight'], '700');
  assert.equal(child['text-align'], 'center');
  assert.equal(child.visibility, 'hidden');
  // Non-inherited reset to initial on the child.
  assert.equal(child.background, 'transparent');
  assert.equal(child.display, 'block');
  assert.equal(child.margin, '0px');
  assert.equal(child.padding, '0px');
  assert.equal(child.border, 'none');
  assert.equal(child.opacity, '1');
  assert.equal(child['z-index'], 'auto');
});

test('initial keyword restores the table initial value', () => {
  const c = node({
    rules: [{
      selector: '#x',
      decls: [
        { prop: 'color', value: 'initial' },
        { prop: 'font-size', value: 'initial' },
        { prop: 'display', value: 'initial' },
        { prop: 'margin', value: 'initial' },
        { prop: 'z-index', value: 'initial' },
      ],
    }],
    tree: { tag: 'div', id: 'x' },
  }, 'x');
  assert.equal(c.color, 'black');
  assert.equal(c['font-size'], '16px');
  assert.equal(c.display, 'block');
  assert.equal(c.margin, '0px');
  assert.equal(c['z-index'], 'auto');
});

test('inherit keyword takes parent computed value for every property', () => {
  const res = calc({
    rules: [
      { selector: '#p', decls: [{ prop: 'color', value: 'red' }, { prop: 'display', value: 'flex' }, { prop: 'margin', value: '5px' }] },
      { selector: '#c', decls: [{ prop: 'color', value: 'inherit' }, { prop: 'display', value: 'inherit' }, { prop: 'margin', value: 'inherit' }] },
    ],
    tree: { tag: 'div', id: 'p', children: [{ tag: 'span', id: 'c' }] },
  });
  assert.equal(res.computed.c.color, 'red');
  assert.equal(res.computed.c.display, 'flex'); // explicit inherit works even for non-inherited
  assert.equal(res.computed.c.margin, '5px');
});

test('unset follows node semantics: inherit for inherited, initial otherwise', () => {
  const res = calc({
    rules: [
      { selector: '#p', decls: [{ prop: 'color', value: 'red' }, { prop: 'display', value: 'flex' }, { prop: 'margin', value: '5px' }] },
      { selector: '#c', decls: [{ prop: 'color', value: 'unset' }, { prop: 'display', value: 'unset' }, { prop: 'margin', value: 'unset' }] },
      { selector: '#rootu', decls: [{ prop: 'color', value: 'unset' }, { prop: 'display', value: 'unset' }] },
    ],
    tree: {
      tag: 'div', id: 'p',
      children: [
        { tag: 'span', id: 'c' },
        { tag: 'div', id: 'rootu' },
      ],
    },
  });
  assert.equal(res.computed.c.color, 'red'); // inherited -> parent
  assert.equal(res.computed.c.display, 'block'); // non-inherited -> initial
  assert.equal(res.computed.c.margin, '0px'); // non-inherited -> initial
  // rootu is a child of #p whose color is red; unset on inherited color -> red.
  assert.equal(res.computed['rootu'].color, 'red');
  assert.equal(res.computed['rootu'].display, 'block');
});

test('global keywords are matched case-insensitively', () => {
  const c = node({
    rules: [{ selector: '#x', decls: [{ prop: 'color', value: ' InHeRiT ' }] }],
    tree: { tag: 'div', id: 'p', children: [{ tag: 'div', id: 'x' }] },
  }, 'x');
  // #x's parent is #p which has no color rule -> #p inherits root initial black.
  assert.equal(c.color, 'black');
});

/* ---------------- Output shape & determinism ---------------- */

test('output mapping, counts and 16-hex checksum are deterministic', () => {
  const doc = {
    rules: [{ selector: 'div', decls: [{ prop: 'color', value: 'red' }] }],
    tree: { tag: 'div', id: 'root', children: [{ tag: 'span', id: 's' }] },
  };
  const a = calc(doc);
  const b = calc(doc);
  assert.equal(a.node_count, 2);
  assert.equal(a.rule_count, 1);
  assert.equal(a.cycles_detected, 0);
  assert.match(a.checksum, HEX16);
  assert.equal(a.checksum, b.checksum);
  assert.equal(a.computed.root.color, 'red');
  assert.equal(a.computed.s.color, 'red'); // inherited
});

/* ---------------- CLI protocol ---------------- */

test('CLI compute success emits one JSON line with the canonical envelope', () => {
  const r = cli(['compute', '/dev/stdin'], JSON.stringify({
    rules: [{ selector: '#a', decls: [{ prop: 'color', value: 'red' }] }],
    tree: { tag: 'div', id: 'a' },
  }));
  assert.equal(r.status, 0, r.stderr);
  const lines = r.stdout.trim().split('\n');
  assert.equal(lines.length, 1);
  const j = JSON.parse(lines[0]);
  assert.equal(j.op, 'compute');
  assert.equal(j.ok, true);
  assert.equal(j.node_count, 1);
  assert.equal(j.rule_count, 1);
  assert.match(j.checksum, HEX16);
  assert.equal(j.computed.a.color, 'red');
});

test('CLI error protocol for bad arguments, missing file, bad JSON and bad selector', () => {
  const badArg = cli(['nope']);
  assert.equal(badArg.status, 1);
  assert.deepEqual(JSON.parse(badArg.stdout.trim()), { ok: false, error: 'INVALID' });

  const missingPath = path.join(os.tmpdir(), `cssspec-missing-${process.pid}-${Date.now()}.json`);
  assert.ok(!fs.existsSync(missingPath));
  const missing = cli(['compute', missingPath]);
  assert.equal(missing.status, 1);
  assert.deepEqual(JSON.parse(missing.stdout.trim()), { ok: false, error: 'INVALID' });

  const badJson = cli(['compute', '/dev/stdin'], '{not json');
  assert.equal(badJson.status, 1);
  assert.deepEqual(JSON.parse(badJson.stdout.trim()), { ok: false, error: 'INVALID' });

  const badSelector = cli(['compute', '/dev/stdin'], JSON.stringify({
    rules: [{ selector: ':::bad', decls: [] }],
    tree: { tag: 'div' },
  }));
  assert.equal(badSelector.status, 1);
  assert.deepEqual(JSON.parse(badSelector.stdout.trim()), { ok: false, error: 'INVALID' });

  const brokenTree = cli(['compute', '/dev/stdin'], JSON.stringify({
    rules: [],
    tree: { tag: 'div', children: [{ tag: '' }] },
  }));
  assert.equal(brokenTree.status, 1);
  assert.deepEqual(JSON.parse(brokenTree.stdout.trim()), { ok: false, error: 'INVALID' });

  const brokenInline = cli(['compute', '/dev/stdin'], JSON.stringify({
    rules: [],
    tree: { tag: 'div', inline: [{ prop: 'color' }] },
  }));
  assert.equal(brokenInline.status, 1);
  assert.deepEqual(JSON.parse(brokenInline.stdout.trim()), { ok: false, error: 'INVALID' });
});

test('built-in bench meets invariants, budget and cross-run checksum stability', () => {
  const r1 = cli(['bench']);
  assert.equal(r1.status, 0, r1.stderr);
  const b1 = JSON.parse(r1.stdout.trim());
  assert.equal(b1.ok, true);
  assert.equal(b1.invariants_ok, true);
  assert.equal(b1.nodes, 2000);
  assert.equal(b1.rules, 300);
  assert.match(b1.checksum, HEX16);
  assert.ok(b1.seconds <= 0.45, `bench seconds ${b1.seconds} exceeds 0.45`);
  assert.ok(b1.peak_rss_bytes <= 128 * 1024 * 1024, `RSS ${b1.peak_rss_bytes} exceeds 128 MiB`);

  const r2 = cli(['bench']);
  assert.equal(r2.status, 0, r2.stderr);
  const b2 = JSON.parse(r2.stdout.trim());
  assert.equal(b2.checksum, b1.checksum, 'consecutive bench runs must share a checksum');
  assert.equal(b2.invariants_ok, true);
});
