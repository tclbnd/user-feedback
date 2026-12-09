import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';

const run = (...args) => JSON.parse(execFileSync(process.execPath, ['scadaguard.mjs', ...args], { encoding: 'utf8' }));

test('保留单条可用的安全巡检规则', () => {
  const scratch = mkdtempSync(join(tmpdir(), 'scada-basic-'));
  try {
    const file = join(scratch, 'alarms.json');
    const config = { alarmRules: [{ plant: 'Bay-07', alarmId: 'DRAIN-LOW', runbookUrl: '/sops/drain' }] };
    writeFileSync(file, JSON.stringify(config));
    const result = run('clean', file);
    assert.deepEqual(result.alarmConfig, config);
    assert.equal(result.removed.endpoints, 0);
  } finally {
    rmSync(scratch, { recursive: true, force: true });
  }
});

test('单分片状态面板目录无断链', () => {
  const result = run('audit', 'examples/hmi-dist');
  assert.deepEqual(result.broken_refs, []);
  assert.deepEqual(result.unlisted_panel_files, []);
});
