import { test } from 'node:test'
import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'

const root = new URL('../', import.meta.url)
const cli = (...args) => JSON.parse(execFileSync(process.execPath, ['hazguard.mjs', ...args], { cwd: root }))

test('unloading guide retains its site path', () => {
  const { gateConfig } = cli('clean', 'examples/permits.json')
  assert.equal(gateConfig.gatePermits[0].loadingGuideUrl, '/yard/briefing')
})

test('release identifies the listed unloading bundle', () => {
  const result = cli('audit', 'examples/gate-release')
  assert.equal(result.bundle_count, 1)
  assert.ok(Array.isArray(result.sri_issues))
})
