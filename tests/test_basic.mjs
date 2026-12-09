import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import test from 'node:test';

const cwd = fileURLToPath(new URL('..', import.meta.url));
const cli = (command, path) => JSON.parse(execFileSync(process.execPath, ['widgetshield.mjs', command, path], { cwd }));

test('retains a registered checkout and its scoped engagement channel', () => {
  const report = cli('clean', 'examples/merchant.json');
  assert.equal(report.ok, true);
  const [widget] = report.widgets;
  assert.equal(widget.id, 'order-assistance');
  assert.ok(widget.hosts.includes('https://store.example.test'));
  assert.ok(widget.sandbox.includes('allow-scripts'));
  assert.deepEqual(widget.telemetry.find(row => row.event === 'engagement'), {
    event: 'engagement', url: 'https://events.example.test/support', host: 'https://store.example.test',
  });
});

test('reports a missing theme and an unused packaged stylesheet', () => {
  const report = cli('audit', 'examples/release');
  assert.deepEqual(report.orphan_assets, ['dist/retired.css']);
  assert.deepEqual(report.broken_refs, [{ id: 'theme/help/midnight', ref: 'dist/midnight.css', reason: 'missing_file' }]);
  assert.deepEqual(report.sri_failures, []);
});
