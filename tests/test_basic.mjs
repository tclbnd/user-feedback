import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { test } from 'node:test';

const report = (...args) => JSON.parse(execFileSync(process.execPath, ['wxguard.mjs', ...args]));
test('读取台站策略与雷达图层', () => {
  const { weather_config } = report('clean', 'examples/warning-board.json');
  assert.equal(weather_config.alertPolicies[0].bureauCode, 'COAST');
  assert.equal(weather_config.alertPolicies[0].radarOverlayUrl, '/radar/coastal');
});
test('发布审计输出结构', () => {
  const result = report('audit', 'examples/coastal-publish');
  assert.ok(Array.isArray(result.broken_refs));
  assert.ok(Array.isArray(result.orphan_assets));
});
