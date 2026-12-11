import test, { after } from 'node:test';
import assert from 'node:assert/strict';
import path from 'node:path';
import fs from 'node:fs';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

import {
  parseDocumentOrigin,
  parsePolicies,
  evaluateRequest,
  auditPolicies,
  runBench,
  checksum16,
  sha256Base64,
  sha384Base64,
  runCuratedChecks,
} from '../src/index.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const BIN = path.join(ROOT, 'bin', 'cspaudit.mjs');
const ORIGIN = parseDocumentOrigin('https://portal.example.com');
// Hermetic temp area inside the checkout so spawned CLI children can read the
// fixtures even under restrictive sandboxes.
const TEST_TMP = path.join(ROOT, '.test-tmp');
fs.mkdirSync(TEST_TMP, { recursive: true });

function decide(headers, req, origin = ORIGIN) {
  return evaluateRequest(parsePolicies(headers), req, origin);
}

function writeTempJson(obj) {
  const file = path.join(TEST_TMP, `cspaudit-test-${process.pid}-${Math.random().toString(36).slice(2)}.json`);
  fs.writeFileSync(file, JSON.stringify(obj), 'utf8');
  return file;
}

function runCli(args) {
  return spawnSync(process.execPath, [BIN, ...args], { cwd: ROOT, encoding: 'utf8', timeout: 30000 });
}

test('curated adversarial conformance suite is fully green', () => {
  const r = runCuratedChecks();
  assert.equal(r.ok, true, JSON.stringify(r.failures, null, 2));
  assert.ok(r.total >= 13);
});

test('SHA-256 / SHA-384 vectors match standard digests', () => {
  assert.equal(checksum16('abc').length, 16);
  assert.match(checksum16('abc'), /^[0-9a-f]{16}$/);
  assert.equal(sha256Base64('abc'), 'ungWv48Bz+pBQUDeXa4iI7ADYaOWF3qctBD/YfIAFa0=');
  assert.equal(
    sha384Base64('abc'),
    'ywB1P0WjXou1oD1pmsZQBycsMqsO3tFjGotgWkP/W+2AhgcroefMI1i67KE0yCWn',
  );
});

test('duplicate directive within one header: first declaration wins', () => {
  const headers = ["script-src 'self' https://first-cdn.example; script-src https://evil-cdn.example"];
  let r = decide(headers, { id: 'a', kind: 'script', url: 'https://evil-cdn.example/x.js' });
  assert.equal(r.allowed, false);
  assert.deepEqual(r.blocked_by, { policy_index: 0, directive: 'script-src' });
  r = decide(headers, { id: 'b', kind: 'script', url: 'https://first-cdn.example/a.js' });
  assert.equal(r.allowed, true);
  r = decide(['Script-Src \'self\'; SCRIPT-SRC https://evil.example'], {
    id: 'c', kind: 'script', url: 'https://evil.example/x.js',
  });
  assert.equal(r.allowed, false);
  assert.equal(r.blocked_by.directive, 'script-src');
});

test('multi-policy intersection reports first rejecting policy index', () => {
  const headers = ['script-src https://a.example', 'script-src https://b.example'];
  let r = decide(headers, { id: 'a', kind: 'script', url: 'https://b.example/x' });
  assert.deepEqual(r.blocked_by, { policy_index: 0, directive: 'script-src' });
  r = decide(headers, { id: 'b', kind: 'script', url: 'https://a.example/x' });
  assert.deepEqual(r.blocked_by, { policy_index: 1, directive: 'script-src' });
  r = decide(['script-src https://a.example', 'script-src https://a.example'], {
    id: 'c', kind: 'script', url: 'https://a.example/x',
  });
  assert.equal(r.allowed, true);
});

test('wildcard host never matches bare domain but matches strict subdomains', () => {
  const h = ['script-src https://*.cdn.example'];
  assert.equal(decide(h, { id: '1', kind: 'script', url: 'https://cdn.example/x' }).allowed, false);
  assert.equal(decide(h, { id: '2', kind: 'script', url: 'https://a.cdn.example/x' }).allowed, true);
  assert.equal(decide(h, { id: '3', kind: 'script', url: 'https://x.y.cdn.example/x' }).allowed, true);
  assert.equal(decide(h, { id: '4', kind: 'script', url: 'https://cdn.example.evil.com/x' }).allowed, false);
  assert.equal(decide(['script-src *'], { id: '5', kind: 'script', url: 'https://any.host/x' }).allowed, true);
});

test('path prefix boundary and exact path matching', () => {
  const prefix = ['script-src https://cdn.example/static/'];
  assert.equal(decide(prefix, { id: '1', kind: 'script', url: 'https://cdn.example/static/app.js' }).allowed, true);
  assert.equal(decide(prefix, { id: '2', kind: 'script', url: 'https://cdn.example/static2/app.js' }).allowed, false);
  assert.equal(decide(prefix, { id: '3', kind: 'script', url: 'https://cdn.example/static' }).allowed, false);
  const exact = ['script-src https://cdn.example/js/a.js'];
  assert.equal(decide(exact, { id: '4', kind: 'script', url: 'https://cdn.example/js/a.js' }).allowed, true);
  assert.equal(decide(exact, { id: '5', kind: 'script', url: 'https://cdn.example/js/a.js.bak' }).allowed, false);
  assert.equal(decide(exact, { id: '6', kind: 'script', url: 'https://cdn.example/js/b.js' }).allowed, false);
});

test('default ports, explicit ports and :* matching', () => {
  const noPort = ['script-src https://portal.example.com'];
  assert.equal(decide(noPort, { id: '1', kind: 'script', url: 'https://portal.example.com/a' }).allowed, true);
  assert.equal(decide(noPort, { id: '2', kind: 'script', url: 'https://portal.example.com:443/a' }).allowed, true);
  assert.equal(decide(noPort, { id: '3', kind: 'script', url: 'https://portal.example.com:8443/a' }).allowed, false);
  assert.equal(
    decide(['script-src https://portal.example.com:8443'], { id: '4', kind: 'script', url: 'https://portal.example.com:8443/a' }).allowed,
    true,
  );
  assert.equal(
    decide(['script-src https://portal.example.com:*'], { id: '5', kind: 'script', url: 'https://portal.example.com:9999/a' }).allowed,
    true,
  );
  const httpOrigin = parseDocumentOrigin('http://legacy.example.com');
  const sl = ['script-src legacy.example.com'];
  assert.equal(decide(sl, { id: '6', kind: 'script', url: 'http://legacy.example.com/a' }, httpOrigin).allowed, true);
  assert.equal(decide(sl, { id: '7', kind: 'script', url: 'https://legacy.example.com/a' }, httpOrigin).allowed, true);
  assert.equal(decide(sl, { id: '8', kind: 'script', url: 'http://portal.example.com/a' }, ORIGIN).allowed, false);
});

test('nonce/hash markers void unsafe-inline and matching tokens authorize', () => {
  const p = ["script-src 'nonce-n1' 'unsafe-inline'"];
  assert.equal(decide(p, { id: '1', kind: 'script', inline: true }).allowed, false);
  assert.equal(decide(p, { id: '2', kind: 'script', inline: true, nonce: 'n1' }).allowed, true);
  assert.equal(decide(p, { id: '3', kind: 'script', inline: true, nonce: 'n2' }).allowed, false);
  assert.equal(decide(["script-src 'unsafe-inline'"], { id: '4', kind: 'script', inline: true }).allowed, true);
  const content = 'console.log("hi")';
  const hp = [`script-src 'sha256-${sha256Base64(content)}' 'unsafe-inline'`];
  assert.equal(decide(hp, { id: '5', kind: 'script', inline: true, content }).allowed, true);
  assert.equal(decide(hp, { id: '6', kind: 'script', inline: true, content: 'nope' }).allowed, false);
  const hp384 = [`script-src 'sha384-${sha384Base64(content)}'`];
  assert.equal(decide(hp384, { id: '7', kind: 'script', inline: true, content }).allowed, true);
});

test('strict-dynamic ignores hosts and propagates only trusted non-parser scripts', () => {
  const sd = ["script-src 'strict-dynamic' https://whitelist.example 'self'"];
  assert.equal(decide(sd, { id: '1', kind: 'script-elem', url: 'https://whitelist.example/a.js' }).allowed, false);
  assert.equal(
    decide(sd, {
      id: '2', kind: 'script-elem', url: 'https://whitelist.example/a.js',
      parserInserted: false, createdByTrusted: true,
    }).allowed,
    true,
  );
  assert.equal(
    decide(sd, { id: '3', kind: 'script', url: 'https://whitelist.example/a.js', createdByTrusted: true }).allowed,
    false,
  );
  assert.equal(
    decide(["script-src 'strict-dynamic' 'nonce-sd' https://whitelist.example"], {
      id: '4', kind: 'script', url: 'https://whitelist.example/a.js', nonce: 'sd',
    }).allowed,
    true,
  );
});

test('fallback chains for worker, style-elem and frame resolve in order', () => {
  const worker = ['worker-src https://worker.example; child-src https://child.example; script-src https://script.example; default-src https://default.example'];
  assert.equal(decide(worker, { id: '1', kind: 'worker', url: 'https://worker.example/w' }).allowed, true);
  let r = decide(worker, { id: '2', kind: 'worker', url: 'https://other.example/w' });
  assert.equal(r.blocked_by.directive, 'worker-src');
  assert.equal(decide(['child-src https://child.example'], { id: '3', kind: 'worker', url: 'https://child.example/w' }).allowed, true);
  assert.equal(decide(['script-src https://script.example'], { id: '4', kind: 'worker', url: 'https://script.example/w' }).allowed, true);
  assert.equal(decide(['default-src https://default.example'], { id: '5', kind: 'worker', url: 'https://default.example/w' }).allowed, true);

  const style = ['style-src-elem https://elem.example; style-src https://style.example; default-src https://def.example'];
  assert.equal(decide(style, { id: '6', kind: 'style-elem', url: 'https://elem.example/s.css' }).allowed, true);
  r = decide(style, { id: '7', kind: 'style-elem', url: 'https://style.example/s.css' });
  assert.equal(r.blocked_by.directive, 'style-src-elem');
  assert.equal(decide(['style-src https://style.example'], { id: '8', kind: 'style-elem', url: 'https://style.example/s.css' }).allowed, true);

  const frame = ['frame-src https://frame.example; child-src https://child.example'];
  assert.equal(decide(frame, { id: '9', kind: 'frame', url: 'https://frame.example/f' }).allowed, true);
  r = decide(frame, { id: '10', kind: 'frame', url: 'https://child.example/f' });
  assert.equal(r.blocked_by.directive, 'frame-src');
  assert.equal(decide(['child-src https://child.example'], { id: '11', kind: 'frame', url: 'https://child.example/f' }).allowed, true);
});

test('non-fetch directives never fall back to default-src; own directive is enforced', () => {
  const none = ["default-src 'none'"];
  assert.equal(decide(none, { id: '1', kind: 'base-uri', url: 'https://evil.example/b' }).allowed, true);
  assert.equal(decide(none, { id: '2', kind: 'form-action', url: 'https://evil.example/f' }).allowed, true);
  assert.equal(decide(none, { id: '3', kind: 'frame-ancestors', url: 'https://evil.example/p' }).allowed, true);
  const r = decide(["base-uri 'none'"], { id: '4', kind: 'base-uri', url: 'https://evil.example/b' });
  assert.deepEqual(r.blocked_by, { policy_index: 0, directive: 'base-uri' });
  const fa = ["form-action 'self'; default-src https://default.example"];
  assert.equal(decide(fa, { id: '5', kind: 'form-action', url: 'https://portal.example.com/submit' }).allowed, true);
  assert.equal(decide(fa, { id: '6', kind: 'form-action', url: 'https://default.example/submit' }).allowed, false);
});

test('audit produces exact sorted tag sets', () => {
  const audit = (h) => auditPolicies(parsePolicies(h));
  assert.deepEqual(audit(["default-src 'none'", "base-uri 'self'"]), []);
  assert.deepEqual(audit(["script-src 'unsafe-inline'"]), [
    'MISSING_BASE_URI', 'MISSING_OBJECT_SRC', 'UNSAFE_INLINE_SCRIPT',
  ]);
  assert.deepEqual(audit(["script-src 'strict-dynamic' https://*.x.example"]), [
    'MISSING_BASE_URI', 'MISSING_OBJECT_SRC',
  ]);
  assert.deepEqual(audit(['script-src https://*.x.example']), [
    'MISSING_BASE_URI', 'MISSING_OBJECT_SRC', 'WILDCARD_SCRIPT_HOST',
  ]);
  assert.deepEqual(audit(["script-src 'nonce-a'; script-src 'unsafe-inline'"]), [
    'MISSING_BASE_URI', 'MISSING_OBJECT_SRC',
  ]);
  assert.ok(audit(['script-src http:']).includes('WILDCARD_SCRIPT_HOST'));
  assert.ok(!audit(['script-src https://specific.example']).includes('WILDCARD_SCRIPT_HOST'));
});

test('benchmark meets scale, invariants, checksum stability and budget', { timeout: 60000 }, () => {
  const b = runBench();
  assert.equal(b.ok, true, JSON.stringify(b._diagnostics.failures));
  assert.equal(b.decisions, 5000);
  assert.equal(b.policies, 500);
  assert.equal(b.invariants_ok, true);
  assert.match(b.checksum, /^[0-9a-f]{16}$/);
  assert.ok(b.seconds <= 0.45, `seconds ${b.seconds}`);
  assert.ok(b.peak_rss_bytes <= 128 * 1024 * 1024, `rss ${b.peak_rss_bytes}`);
  assert.equal(b.allowed + b.blocked, 5000);
  const b2 = runBench();
  assert.equal(b2.checksum, b.checksum);
});

test('CLI evaluate end-to-end outputs the documented schema', () => {
  const file = writeTempJson({
    documentOrigin: 'https://portal.example.com',
    policies: ["script-src 'self'; script-src https://evil.example"],
    requests: [
      { id: 'ok1', kind: 'script', url: 'https://portal.example.com/a.js' },
      { id: 'bad1', kind: 'script', url: 'https://evil.example/x.js' },
    ],
  });
  const r = runCli(['evaluate', file]);
  assert.equal(r.status, 0, r.stderr);
  const out = JSON.parse(r.stdout.trim());
  assert.equal(out.op, 'evaluate');
  assert.equal(out.ok, true);
  assert.equal(out.policy_count, 1);
  assert.equal(out.results.length, 2);
  assert.deepEqual(out.results[0], { id: 'ok1', allowed: true, blocked_by: null });
  assert.equal(out.results[1].allowed, false);
  assert.deepEqual(out.results[1].blocked_by, { policy_index: 0, directive: 'script-src' });
  assert.deepEqual(out.audit, ['MISSING_BASE_URI', 'MISSING_OBJECT_SRC']);
  assert.match(out.checksum, /^[0-9a-f]{16}$/);
  fs.rmSync(file, { force: true });
});

test('CLI error protocol returns exit 1 with INVALID', () => {
  const cases = [
    ['evaluate'],
    ['evaluate', path.join(TEST_TMP, `does-not-exist-${Date.now()}.json`)],
  ];
  for (const args of cases) {
    const r = runCli(args);
    assert.equal(r.status, 1, JSON.stringify(args));
    assert.deepEqual(JSON.parse(r.stdout.trim()), { ok: false, error: 'INVALID' });
  }
  const badJson = path.join(TEST_TMP, `csp-bad-${process.pid}.json`);
  fs.writeFileSync(badJson, '{not json', 'utf8');
  let r = runCli(['evaluate', badJson]);
  assert.equal(r.status, 1);
  assert.deepEqual(JSON.parse(r.stdout.trim()), { ok: false, error: 'INVALID' });

  const invalidOrigin = writeTempJson({ documentOrigin: 'ftp://x', policies: ["default-src 'self'"], requests: [] });
  r = runCli(['evaluate', invalidOrigin]);
  assert.equal(r.status, 1);
  assert.deepEqual(JSON.parse(r.stdout.trim()), { ok: false, error: 'INVALID' });

  const emptyPolicies = writeTempJson({ documentOrigin: 'https://a.example', policies: [], requests: [] });
  r = runCli(['evaluate', emptyPolicies]);
  assert.equal(r.status, 1);
  assert.deepEqual(JSON.parse(r.stdout.trim()), { ok: false, error: 'INVALID' });

  const badKind = writeTempJson({
    documentOrigin: 'https://a.example',
    policies: ["default-src 'self'"],
    requests: [{ id: 'x', kind: 'not-a-kind' }],
  });
  r = runCli(['evaluate', badKind]);
  assert.equal(r.status, 1);
  assert.deepEqual(JSON.parse(r.stdout.trim()), { ok: false, error: 'INVALID' });

  const emptyId = writeTempJson({
    documentOrigin: 'https://a.example',
    policies: ["default-src 'self'"],
    requests: [{ id: '', kind: 'img' }],
  });
  r = runCli(['evaluate', emptyId]);
  assert.equal(r.status, 1);
  assert.deepEqual(JSON.parse(r.stdout.trim()), { ok: false, error: 'INVALID' });

  for (const f of [badJson, invalidOrigin, emptyPolicies, badKind, emptyId]) {
    fs.rmSync(f, { force: true });
  }
});

test('CLI bench reports the documented JSON and stable checksum across processes', { timeout: 60000 }, () => {
  const r1 = runCli(['bench']);
  assert.equal(r1.status, 0, r1.stderr);
  const b1 = JSON.parse(r1.stdout.trim());
  assert.equal(b1.op, 'bench');
  assert.equal(b1.ok, true);
  assert.equal(b1.policies, 500);
  assert.equal(b1.decisions, 5000);
  assert.equal(b1.invariants_ok, true);
  assert.match(b1.checksum, /^[0-9a-f]{16}$/);
  assert.ok(b1.seconds <= 0.45);
  assert.ok(b1.peak_rss_bytes <= 128 * 1024 * 1024);
  const r2 = runCli(['bench']);
  const b2 = JSON.parse(r2.stdout.trim());
  assert.equal(b2.checksum, b1.checksum);
});

after(() => {
  fs.rmSync(TEST_TMP, { recursive: true, force: true });
});
