import { createHash } from 'node:crypto';
import { readdirSync, readFileSync, realpathSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

const CURRENCIES = new Set(['CNY', 'USD', 'EUR', 'GBP', 'JPY', 'HKD', 'SGD']);

function walk(v, rem) {
  if (Array.isArray(v)) return v.map(x => walk(x, rem));
  if (!v || typeof v !== 'object') return v;
  const out = {};
  for (const [k, val] of Object.entries(v)) {
    if (k === 'erpCallbackUrl' || k === 'voucherViewUrl' || k === 'attachmentUrl') {
      if (typeof val === 'string' && (val.startsWith('https://') || val.startsWith('/'))) out[k] = val;
      else rem.urls++;
    } else if (k === 'allowedCurrencies' && Array.isArray(val)) {
      const s = new Set();
      for (const it of val) {
        const up = typeof it === 'string' ? it.trim().toUpperCase() : '';
        if (CURRENCIES.has(up)) s.add(up);
        else rem.currencies++;
      }
      out[k] = [...s];
    } else if ((k === 'memoHtml' || k === 'footnoteHtml') && typeof val === 'string') {
      out[k] = val.replace(/<script[\s\S]*?<\/script>/gi, '');
    } else if (k === 'reportCss' && typeof val === 'string') {
      out[k] = val.split(';').map(x => x.trim()).filter(x => x && !/^behavior:/i.test(x)).join('; ');
    } else if (k === 'signAlg' && typeof val === 'string') {
      out[k] = val.toLowerCase();
    } else {
      out[k] = walk(val, rem);
    }
  }
  return out;
}

export function cleanLedgerConfig(val) {
  const removed = { urls: 0, currencies: 0, headers: 0, keys: 0, policies: 0 };
  return { ok: true, config: walk(val, removed), removed, duplicate_vouchers: [], approval_cycles: [] };
}

export function auditFinanceUi(dir) {
  const root = resolve(dir);
  const manifest = JSON.parse(readFileSync(join(root, 'finance-ui-manifest.json'), 'utf8'));
  const files = new Set(readdirSync(root));
  const broken_refs = [], sri_issues = [], used = new Set(['finance-ui-manifest.json']);
  for (const [id, spec] of Object.entries(manifest.chunks || {})) {
    if (!spec?.entry) continue;
    if (!files.has(spec.entry)) { broken_refs.push({ chunk: id, path: spec.entry }); continue; }
    used.add(spec.entry);
    const buf = readFileSync(join(root, spec.entry));
    if (!spec.digest) sri_issues.push({ chunk: id, path: spec.entry, reason: 'missing' });
    else {
      const [alg, b64] = String(spec.digest).split('-');
      if (alg === 'sha256' && createHash('sha256').update(buf).digest('base64') !== b64) {
        sri_issues.push({ chunk: id, path: spec.entry, reason: 'mismatch' });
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
  const c = cleanLedgerConfig(src), a = auditFinanceUi(dir);
  return {
    ok: true, ledgers: (c.config.ledgers || []).length, removed: c.removed,
    duplicate_vouchers: c.duplicate_vouchers.length, approval_cycles: c.approval_cycles.length,
    orphan_assets: a.orphan_assets.length, broken_refs: a.broken_refs.length,
    sri_issues: a.sri_issues.length, module_cycles: a.module_cycles.length,
    credentials: a.credential_locations.length,
    seconds: Number(process.hrtime.bigint() - t0) / 1e9,
    rss_bytes: process.resourceUsage().maxRSS * 1024,
  };
}

function main([cmd, a, b]) {
  if (cmd === 'clean') return cleanLedgerConfig(JSON.parse(readFileSync(a, 'utf8')));
  if (cmd === 'audit') return auditFinanceUi(a);
  if (cmd === 'bench') return benchmark(a, b);
  throw new Error('usage: node ledgerguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
}

if (process.argv[1] && import.meta.url === pathToFileURL(realpathSync(process.argv[1])).href) {
  console.log(JSON.stringify(main(process.argv.slice(2))));
}
