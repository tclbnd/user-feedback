import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { test } from 'node:test';

const call = (...args) => JSON.parse(execFileSync(process.execPath, ['agroguard.mjs', ...args], {
  cwd: new URL('../', import.meta.url),
  encoding: 'utf8',
}));

test('read the flight-plan envelope', () => {
  const { airfieldPolicy } = call('clean', 'examples/flight-plans.json');
  assert.equal(airfieldPolicy.flightPlans[0].weatherTileUrl, '/wind/tiles/2');
  assert.equal(airfieldPolicy.flightPlans.length, 2);
});

test('read the flight-console inventory', () => {
  assert.equal(call('audit', 'examples/flight-deck').moduleCount, 1);
});
