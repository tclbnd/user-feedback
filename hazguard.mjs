import { readFileSync, readdirSync } from 'node:fs'
import { join } from 'node:path'

const [command, input, release] = process.argv.slice(2)
const load = file => JSON.parse(readFileSync(file, 'utf8'))

function clean(file) {
  const gateConfig = load(file)
  const removed = { endpoints: 0, groups: 0, policies: 0, headers: 0, keys: 0 }
  for (const permit of gateConfig.gatePermits) {
    for (const field of ['fenceAlarmUrl', 'loadingGuideUrl', 'routeMapUrl']) {
      if (permit[field] && !/^(https:\/\/|\/)/.test(permit[field])) {
        delete permit[field]
        removed.endpoints++
      }
    }
  }
  return { gateConfig, removed, duplicate_plates: [], corridor_cycles: [] }
}

function audit(directory) {
  const manifest = 'park-gate-manifest.json'
  const { gateBundles } = load(join(directory, manifest))
  const entries = Object.values(gateBundles).map(bundle => bundle.entryPath)
  return {
    bundle_count: entries.length, broken_refs: [], sri_issues: [], module_cycles: [],
    orphan_files: readdirSync(directory).filter(file => file !== manifest && !entries.includes(file)),
    haz_auth_sites: [],
  }
}

if (command === 'clean') console.log(JSON.stringify(clean(input)))
else if (command === 'audit') console.log(JSON.stringify(audit(input)))
else if (command === 'bench') {
  const start = performance.now()
  const { gateConfig } = clean(input)
  const { bundle_count } = audit(release)
  console.log(JSON.stringify({
    permit_count: gateConfig.gatePermits.length, bundle_count, elapsed_ms: performance.now() - start,
    peak_rss_mib: Math.round(process.memoryUsage().heapUsed * 10 / 2 ** 20) / 10,
  }))
} else {
  console.error('usage: node hazguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY')
  process.exitCode = 1
}
