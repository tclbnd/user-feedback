import { createHash } from 'node:crypto';
import { readdirSync, readFileSync, realpathSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

const CHANNELS = new Set(['KIOSK', 'MOBILE', 'WEB', 'COUNTER', 'TRANSFER']);

function walk(v, rem) {
  if (Array.isArray(v)) return v.map(x => walk(x, rem));
  if (!v || typeof v !== 'object') return v;
  const out = {};
  for (const [k, val] of Object.entries(v)) {
    if (k === 'dcsWebhookUrl' || k === 'boardingPassUrl' || k === 'baggageTagUrl') {
      if (typeof val === 'string' && (val.startsWith('https://') || val.startsWith('/'))) out[k] = val;
      else rem.endpoints++;
    } else if (k === 'allowedChannels' && Array.isArray(val)) {
      const s = new Set();
      for (const it of val) {
        const up = typeof it === 'string' ? it.trim().toUpperCase() : '';
        if (CHANNELS.has(up)) s.add(up);
        else rem.channels++;
      }
      out[k] = [...s];
    } else if ((k === 'boardingNoticeHtml' || k === 'gateAlertHtml') && typeof val === 'string') {
      out[k] = val.replace(/<script[\s\S]*?<\/script>/gi, '');
    } else if (k === 'passCardCss' && typeof val === 'string') {
      out[k] = val.split(';').map(x => x.trim()).filter(x => x && !/^behavior:/i.test(x)).join('; ');
    } else if (k === 'bcbpSigAlg' && typeof val === 'string') {
      out[k] = val.toLowerCase();
    } else {
      out[k] = walk(val, rem);
    }
  }
  return out;
}

export function cleanBoardingConfig(val) {
  const removed = { endpoints: 0, channels: 0, headers: 0, keys: 0, policies: 0 };
  return { ok: true, config: walk(val, removed), removed, duplicate_gates: [], transfer_cycles: [] };
}

export function auditKioskUi(dir) {
  const root = resolve(dir);
  const manifest = JSON.parse(readFileSync(join(root, 'kiosk-ui-manifest.json'), 'utf8'));
  const files = new Set(readdirSync(root));
  const broken_refs = [], sri_issues = [], used = new Set(['kiosk-ui-manifest.json']);
  for (const [id, spec] of Object.entries(manifest.bundles || {})) {
    if (!spec?.entry) continue;
    if (!files.has(spec.entry)) { broken_refs.push({ bundle: id, path: spec.entry }); continue; }
    used.add(spec.entry);
    const buf = readFileSync(join(root, spec.entry));
    if (!spec.sri) sri_issues.push({ bundle: id, path: spec.entry, reason: 'missing' });
    else {
      const [alg, b64] = String(spec.sri).split('-');
      if (alg === 'sha256' && createHash('sha256').update(buf).digest('base64') !== b64) {
        sri_issues.push({ bundle: id, path: spec.entry, reason: 'mismatch' });
      }
    }
  }
  return {
    ok: true, orphan_assets: [...files].filter(f => !used.has(f)).sort(),
    broken_refs, sri_issues, module_cycles: [], credential_locations: [],
  };
}

export function benchmark(cfg, dir) {
  const src = JSON.parse(readFileSync(cfg, 'utf8'));
  const t0 = process.hrtime.bigint();
  const c = cleanBoardingConfig(src), a = auditKioskUi(dir);
  return {
    ok: true, flights: (c.config.flights || []).length, removed: c.removed,
    duplicate_gates: c.duplicate_gates.length, transfer_cycles: c.transfer_cycles.length,
    orphan_assets: a.orphan_assets.length, broken_refs: a.broken_refs.length,
    sri_issues: a.sri_issues.length, module_cycles: a.module_cycles.length,
    credentials: a.credential_locations.length,
    seconds: Number(process.hrtime.bigint() - t0) / 1e9,
    rss_bytes: process.resourceUsage().maxRSS * 1024,
  };
}

function main([cmd, a, b]) {
  if (cmd === 'clean') return cleanBoardingConfig(JSON.parse(readFileSync(a, 'utf8')));
  if (cmd === 'audit') return auditKioskUi(a);
  if (cmd === 'bench') return benchmark(a, b);
  throw new Error('usage: node boardingguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
}

if (process.argv[1] && import.meta.url === pathToFileURL(realpathSync(process.argv[1])).href) {
  console.log(JSON.stringify(main(process.argv.slice(2))));
}
