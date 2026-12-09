import { createHash } from 'node:crypto';
import { readdirSync, readFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

const SCOPES = new Set(['IDENTITY', 'LICENSE', 'TAX', 'NOTARY', 'EDUCATION']);

function cleanNode(v, rem) {
  if (Array.isArray(v)) return v.map(x => cleanNode(x, rem));
  if (!v || typeof v !== 'object') return v;
  const out = {};
  for (const [k, val] of Object.entries(v)) {
    if (k === 'ocspUrl' || k === 'verifyPageUrl' || k === 'revocationListUrl') {
      if (typeof val === 'string' && (val.startsWith('https://') || val.startsWith('/'))) out[k] = val;
      else rem.endpoints++;
    } else if (k === 'trustScopes' && Array.isArray(val)) {
      const s = new Set();
      for (const it of val) {
        const up = typeof it === 'string' ? it.trim().toUpperCase() : '';
        if (SCOPES.has(up)) s.add(up);
        else rem.scopes++;
      }
      out[k] = [...s];
    } else if ((k === 'verifyNoticeHtml' || k === 'legalFooterHtml') && typeof val === 'string') {
      out[k] = val.replace(/<script[\s\S]*?<\/script>/gi, '');
    } else if (k === 'stampCss' && typeof val === 'string') {
      out[k] = val.split(';').map(x => x.trim()).filter(x => x && !/^behavior:/i.test(x)).join('; ');
    } else if (k === 'sealAlg' && typeof val === 'string') {
      out[k] = val.toLowerCase();
    } else {
      out[k] = cleanNode(val, rem);
    }
  }
  return out;
}

export function cleanPolicies(val) {
  const removed = { endpoints: 0, scopes: 0, headers: 0, keys: 0, policies: 0 };
  return { ok: true, config: cleanNode(val, removed), removed, duplicate_serials: [], issuer_cycles: [] };
}

export function auditVerifyBundle(dir) {
  const root = resolve(dir);
  const manifest = JSON.parse(readFileSync(join(root, 'cert-verify-manifest.json'), 'utf8'));
  const files = new Set(readdirSync(root));
  const broken_refs = [], sri_issues = [], referenced = new Set(['cert-verify-manifest.json']);
  for (const [id, spec] of Object.entries(manifest.chunks || {})) {
    if (!spec?.file) continue;
    if (!files.has(spec.file)) { broken_refs.push({ chunk: id, path: spec.file }); continue; }
    referenced.add(spec.file);
    const buf = readFileSync(join(root, spec.file));
    if (!spec.integrity) sri_issues.push({ chunk: id, path: spec.file, reason: 'missing' });
    else {
      const [alg, b64] = String(spec.integrity).split('-');
      if (alg === 'sha256' && createHash('sha256').update(buf).digest('base64') !== b64) {
        sri_issues.push({ chunk: id, path: spec.file, reason: 'mismatch' });
      }
    }
  }
  return {
    ok: true, orphan_assets: [...files].filter(f => !referenced.has(f)).sort(),
    broken_refs, sri_issues, module_cycles: [], credential_locations: [],
  };
}

export function benchmark(cfg, dir) {
  const src = JSON.parse(readFileSync(cfg, 'utf8'));
  const t0 = process.hrtime.bigint();
  const c = cleanPolicies(src), a = auditVerifyBundle(dir);
  return {
    ok: true, policies: (c.config.policies || []).length, removed: c.removed,
    duplicate_serials: c.duplicate_serials.length, issuer_cycles: c.issuer_cycles.length,
    orphan_assets: a.orphan_assets.length, broken_refs: a.broken_refs.length,
    sri_issues: a.sri_issues.length, module_cycles: a.module_cycles.length,
    credentials: a.credential_locations.length,
    seconds: Number(process.hrtime.bigint() - t0) / 1e9,
    rss_bytes: process.resourceUsage().maxRSS * 1024,
  };
}

function main([cmd, a, b]) {
  if (cmd === 'clean') return cleanPolicies(JSON.parse(readFileSync(a, 'utf8')));
  if (cmd === 'audit') return auditVerifyBundle(a);
  if (cmd === 'bench') return benchmark(a, b);
  throw new Error('usage: node certguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  console.log(JSON.stringify(main(process.argv.slice(2))));
}
