import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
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

test('拒绝站内回调与越界路径但保留安全站内规程', () => {
  const scratch = mkdtempSync(join(tmpdir(), 'scada-guard-'));
  try {
    const file = join(scratch, 'alarms.json');
    const config = { alarmRules: [{
      plant: 'Bay-07', alarmId: 'PUMP-HI',
      dispatchWebhookUrl: '/maintenance/page',
      runbookUrl: '/sops/pumps?revision=4',
      panelLinkUrl: '/%2e%2e/secret',
    }] };
    writeFileSync(file, JSON.stringify(config));
    const result = run('clean', file);
    const rule = result.alarmConfig.alarmRules[0];
    assert.equal(rule.dispatchWebhookUrl, undefined);
    assert.equal(rule.runbookUrl, '/sops/pumps?revision=4');
    assert.equal(rule.panelLinkUrl, undefined);
    assert.equal(result.removed.endpoints, 2);
  } finally {
    rmSync(scratch, { recursive: true, force: true });
  }
});

test('净化策略字段并按去重计数', () => {
  const scratch = mkdtempSync(join(tmpdir(), 'scada-policy-'));
  try {
    const file = join(scratch, 'alarms.json');
    const config = { alarmRules: [{
      plant: 'Bay-07', alarmId: 'PUMP-HI',
      allowedSeverities: [' warn ', 'WARN', 'urgent', 'CRITICAL'],
      authAlg: ' AUTH_MD5 ',
      plcHeaders: { 'X-Site': 'North', 'x-site': 'South', 'Bad Name': 'x', 'X-Ok': 'y', 'X-CR': 'a\rb' },
    }] };
    writeFileSync(file, JSON.stringify(config));
    const result = run('clean', file);
    assert.deepEqual(result.alarmConfig.alarmRules[0].allowedSeverities, ['WARN', 'CRITICAL']);
    assert.equal(result.alarmConfig.alarmRules[0].authAlg, undefined);
    assert.deepEqual(result.alarmConfig.alarmRules[0].plcHeaders, { 'X-Ok': 'y' });
    assert.equal(result.removed.severities, 1);
    assert.equal(result.removed.policies, 1);
    assert.equal(result.removed.headers, 4);
  } finally {
    rmSync(scratch, { recursive: true, force: true });
  }
});

test('HTML 与 CSS 只保留安全外观内容', () => {
  const scratch = mkdtempSync(join(tmpdir(), 'scada-markup-'));
  try {
    const file = join(scratch, 'alarms.json');
    const config = { alarmRules: [{
      plant: 'Bay-07', alarmId: 'PUMP-HI',
      ticketBodyHtml: "<p onclick='x()' style='display:none'>巡检 <a href='/sops/pumps'>步骤</a><script>alert(1)</script></p>",
      alarmCss: 'color: #842; opacity: .9; position: fixed; background: url(http://x/y.png)',
    }] };
    writeFileSync(file, JSON.stringify(config));
    const result = run('clean', file);
    assert.equal(result.alarmConfig.alarmRules[0].ticketBodyHtml, '<p>巡检 <a href="/sops/pumps">步骤</a></p>');
    assert.equal(result.alarmConfig.alarmRules[0].alarmCss, 'color: #842; opacity: .9');
  } finally {
    rmSync(scratch, { recursive: true, force: true });
  }
});

test('同厂区重复测点与独立升级环', () => {
  const scratch = mkdtempSync(join(tmpdir(), 'scada-topology-'));
  try {
    const file = join(scratch, 'alarms.json');
    const config = { alarmRules: [
      { plant: 'Bay-07', alarmId: 'PUMP-HI', tagCode: ' pt 703 ', escalatesTo: ['DUTY-PAGE'] },
      { plant: 'Bay-07', alarmId: 'DUTY-PAGE', tagCode: 'PT--703', escalatesTo: ['PUMP-HI'] },
      { plant: 'Bay-07', alarmId: 'DRAIN-LOW', tagCode: 'LT-1', escalatesTo: 'DRAIN-LOW' },
      { plant: 'Bay-08', alarmId: 'PUMP-HI', tagCode: 'PT 703', escalatesTo: ['PUMP-HI'] },
    ] };
    writeFileSync(file, JSON.stringify(config));
    const result = run('clean', file);
    assert.deepEqual(result.duplicate_tag_codes, [
      { plant: 'Bay-07', tagCode: 'PT-703', alarmIds: ['DUTY-PAGE', 'PUMP-HI'] },
    ]);
    assert.deepEqual(result.escalation_cycles, [
      { plant: 'Bay-07', alarmPath: ['DRAIN-LOW', 'DRAIN-LOW'] },
      { plant: 'Bay-07', alarmPath: ['DUTY-PAGE', 'PUMP-HI', 'DUTY-PAGE'] },
      { plant: 'Bay-08', alarmPath: ['PUMP-HI', 'PUMP-HI'] },
    ]);
  } finally {
    rmSync(scratch, { recursive: true, force: true });
  }
});

test('发布目录的分片摘要、断链、未挂载与模块环', () => {
  const scratch = mkdtempSync(join(tmpdir(), 'scada-dist-'));
  try {
    const dist = join(scratch, 'dist');
    mkdirSync(dist, { recursive: true });
    const shard = 'export const panel = 1;\n';
    writeFileSync(join(dist, 'panel.mjs'), shard);
    const digest = createHash('sha384').update(shard).digest('base64');
    writeFileSync(join(dist, 'extra.map'), '{}');
    writeFileSync(join(dist, 'orphan.png'), 'x');
    writeFileSync(join(dist, 'scada-ui-manifest.json'), JSON.stringify({ modules: {
      a: { bundlePath: 'panel.mjs', bundleSri: `sha384-${digest}`, loadsModules: ['b'], panelAssets: ['missing.png'] },
      b: { loadsModules: ['a'] },
      c: { bundlePath: 'gone.mjs', bundleSri: `sha1-${digest}` },
    } }));
    const result = run('audit', dist);
    assert.deepEqual(result.broken_refs, [
      { moduleId: 'a', path: 'missing.png' },
      { moduleId: 'c', path: 'gone.mjs' },
    ]);
    assert.deepEqual(result.sri_issues, []);
    assert.deepEqual(result.unlisted_panel_files, ['orphan.png']);
    assert.deepEqual(result.module_cycles, [['a', 'b', 'a']]);
  } finally {
    rmSync(scratch, { recursive: true, force: true });
  }
});

test('缺摘要只报完整性缺失并排除 .map', () => {
  const scratch = mkdtempSync(join(tmpdir(), 'scada-sri-'));
  try {
    const dist = join(scratch, 'dist');
    mkdirSync(dist, { recursive: true });
    writeFileSync(join(dist, 'a.mjs'), 'a');
    writeFileSync(join(dist, 'b.mjs'), 'b');
    writeFileSync(join(dist, 'a.mjs.map'), '{}');
    writeFileSync(join(dist, 'scada-ui-manifest.json'), JSON.stringify({ modules: {
      a: { bundlePath: 'a.mjs' },
      b: { bundlePath: 'b.mjs', bundleSri: 'md5-abc' },
    } }));
    const result = run('audit', dist);
    assert.deepEqual(result.sri_issues.map(issue => issue.reason), ['missing', 'weak_algorithm']);
    assert.deepEqual(result.unlisted_panel_files, []);
  } finally {
    rmSync(scratch, { recursive: true, force: true });
  }
});

test('凭据只报位置并核对 SourceMap 原文', () => {
  const scratch = mkdtempSync(join(tmpdir(), 'scada-key-'));
  try {
    const dist = join(scratch, 'dist');
    mkdirSync(dist, { recursive: true });
    const key = 'SCADA_KEY_ABCDEFGHIJKLMNOPQRST';
    const bundle = `const a = "${key}";\nconst b = "value";`;
    writeFileSync(join(dist, 'panel.mjs'), `${bundle}\n//# sourceMappingURL=panel.mjs.map\n`);
    writeFileSync(join(dist, 'panel.mjs.map'), JSON.stringify({
      version: 3,
      sources: ['../src/panel.ts'],
      sourcesContent: [`export const a = "${key}";\n`],
      names: [],
      mappings: 'WAAkB;',
    }));
    writeFileSync(join(dist, 'scada-ui-manifest.json'), JSON.stringify({ modules: { panel: { bundlePath: 'panel.mjs' } } }));
    const result = run('audit', dist);
    assert.equal(result.scada_key_locations.length, 1);
    const finding = result.scada_key_locations[0];
    assert.equal(finding.bundle, 'panel.mjs');
    assert.equal(finding.generatedLine, 1);
    assert.equal(finding.generatedColumn, 12);
    assert.equal(finding.sourcePath, '../src/panel.ts');
    assert.equal(finding.originalLine, 1);
    assert.equal(finding.originalColumn, 19);
    assert.equal(finding.confirmedInSource, true);
  } finally {
    rmSync(scratch, { recursive: true, force: true });
  }
});

test('4000 条规则与 40 个分片的基准限额', () => {
  const scratch = mkdtempSync(join(tmpdir(), 'scada-bench-'));
  try {
    const dist = join(scratch, 'dist');
    mkdirSync(dist, { recursive: true });
    const rules = [];
    for (let index = 0; index < 4000; index++) {
      rules.push({
        plant: `P${index % 8}`, alarmId: `A${index}`, tagCode: ` T ${index % 900} `,
        escalatesTo: [`A${(index + 1) % 4000}`],
        dispatchWebhookUrl: index % 2 ? 'https://ops.example.com/page' : '/relay/x',
        runbookUrl: '/sops/pumps?revision=4',
        allowedSeverities: [' warn ', 'WARN', 'urgent', 'CRITICAL'],
        authAlg: index % 4 ? ' ES256 ' : 'md5',
        plcHeaders: { 'X-Site': 'North', 'x-site': 'South', 'X-Ok': 'v' },
        ticketBodyHtml: "<p onclick='x()'>巡检 <a href='/sops/pumps'>步骤</a><script>x</script></p>",
        alarmCss: 'color: #842; opacity: .9; background: url(http://x/y.png)',
      });
    }
    const configFile = join(scratch, 'alarms.json');
    writeFileSync(configFile, JSON.stringify({ alarmRules: rules }));
    const modules = {};
    for (let index = 0; index < 40; index++) {
      const name = `shard-${String(index).padStart(2, '0')}.mjs`;
      const body = `export const shard = ${index};\nconst key = "SCADA_KEY_ABCDEFGHIJKLMNOPQRST";\n//# sourceMappingURL=${name}.map\n`;
      writeFileSync(join(dist, name), body);
      writeFileSync(join(dist, `${name}.map`), JSON.stringify({
        version: 3, sources: [`../src/shard-${index}.ts`],
        sourcesContent: ['export const value = "SCADA_KEY_ABCDEFGHIJKLMNOPQRST";\n'], mappings: 'AAAA',
      }));
      modules[`mod-${index}`] = {
        bundlePath: name,
        bundleSri: `sha384-${createHash('sha384').update(body).digest('base64')}`,
        loadsModules: index > 0 ? [`mod-${index - 1}`] : [],
        panelAssets: [`panel-${index}.png`],
      };
    }
    writeFileSync(join(dist, 'scada-ui-manifest.json'), JSON.stringify({ modules }));
    for (let index = 0; index < 40; index++) writeFileSync(join(dist, `panel-${index}.png`), 'x');
    const result = run('bench', configFile, dist);
    assert.equal(result.alarmRuleCount, 4000);
    assert.equal(result.keyFindingCount, 40);
    assert.equal(result.brokenModuleRefs, 0);
    assert.ok(result.elapsedSeconds < 0.35, `elapsed ${result.elapsedSeconds}`);
    assert.ok(result.peakRssBytes < 128 * 1024 * 1024, `rss ${result.peakRssBytes}`);
  } finally {
    rmSync(scratch, { recursive: true, force: true });
  }
});
