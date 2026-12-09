import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import test from 'node:test';

function run(...args) {
  return JSON.parse(execFileSync(process.execPath, ['notifshield.mjs', ...args], { encoding: 'utf8' }));
}

test('keeps an ordinary notice and its site path', () => {
  const output = run('clean', 'examples/feed.json');
  assert.equal(output.config.cards[0].title, '维护完成');
  assert.equal(output.config.cards[0].actions[0].url, '/inbox');
  assert.deepEqual(output.blocked, { urls: 0, keys: 0, richText: 0 });
});

test('checks an empty publication', () => {
  assert.deepEqual(run('audit', 'examples/publish', 'examples/release.json'),
    { missing: [], integrity: [], orphans: [], cycles: [], locations: [] });
});
