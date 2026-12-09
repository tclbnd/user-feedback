import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { test } from 'node:test';

function withRelease(t) {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'login-test-'));
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }));
  return directory;
}

function writeRows(file, rows) {
  fs.writeFileSync(file, rows.map((row) => JSON.stringify(row)).join('\n') + '\n');
}

function cli(command, file) {
  return JSON.parse(execFileSync(process.execPath, ['oidcshield.mjs', command, file], { encoding: 'utf8' }));
}

test('a code-only client retains its registered callback', (t) => {
  const file = path.join(withRelease(t), 'registry.ndjson');
  const issuer = 'https://accounts.example/login';
  const redirect = 'https://client.example/complete';
  const state = 'sample_return_state';
  writeRows(file, [
    { record: 'registration', tenant: 'north', client_id: 'catalog', metadata: {
      issuer, redirect_uris: [redirect], response_types: ['code'], grant_types: ['authorization_code'],
      require_pkce: true, pkce_method: 'S256', id_token_signed_response_alg: 'RS256',
    }},
    { record: 'callback', tenant: 'north', client_id: 'catalog', request_id: 'login-1', phase: 'login',
      redirect_uri: redirect, issuer, state, expected_state: state },
  ]);
  const result = cli('clean', file);
  assert.equal(result.ok, true);
  assert.equal(result.config.registrations[0].enabled, true);
  assert.deepEqual(result.config.accepted_callbacks, [
    { request_id: 'login-1', tenant: 'north', client_id: 'catalog', phase: 'login', redirect_uri: redirect },
  ]);
});

test('an ordinary component points to an existing package asset', (t) => {
  const directory = withRelease(t);
  fs.mkdirSync(path.join(directory, 'worker'));
  fs.writeFileSync(path.join(directory, 'worker/callback.js'), 'export const endpoint = "/complete";\n');
  writeRows(path.join(directory, 'sdk-release.ndjson'), [
    { record: 'piece', label: 'callback', artifact: 'worker/callback.js', requires: [] },
  ]);
  const result = cli('audit', directory);
  assert.equal(result.ok, true);
  assert.deepEqual(result.broken_refs, []);
  assert.deepEqual(result.orphan_assets, []);
  assert.deepEqual(result.import_cycles, []);
});
