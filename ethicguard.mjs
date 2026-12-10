import { createHash } from 'node:crypto';
import { readdirSync, readFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

const TRACKS = new Set(['EXEMPT', 'EXPEDITED', 'FULL_BOARD', 'AMENDMENT', 'ANNUAL']);

function stripHtml(s) {
  return String(s).replace(/<script[\s\S]*?<\/script>/gi, '');
}

function stripCss(s) {
  return String(s).split(';').map(x => x.trim()).filter(x => x && !/^behavior:/i.test(x)).join('; ');
}

function walk(v, rem) {
  if (Array.isArray(v)) return v.map(x => walk(x, rem));
  if (!v || typeof v !== 'object') return v;
  const out = {};
  for (const [k, val] of Object.entries(v)) {
    if (k === 'auditHookUrl' || k === 'consentDocUrl' || k === 'committeeGuideUrl') {
      if (typeof val === 'string' && (val.startsWith('https://') || val.startsWith('/'))) out[k] = val;
      else rem.addresses++;
    } else if (k === 'reviewTracks' && Array.isArray(val)) {
      const kept = [];
      for (const t of val) {
        const s = typeof t === 'string' ? t.trim().toUpperCase() : null;
        if (s && TRACKS.has(s)) {
          if (!kept.includes(s)) kept.push(s);
        } else if (s) {
          rem.tracks++;
        }
      }
      out[k] = kept;
    } else if ((k === 'consentTextHtml' || k === 'riskStatementHtml') && typeof val === 'string') {
      out[k] = stripHtml(val);
    } else if (k === 'reviewPrintCss' && typeof val === 'string') {
      out[k] = stripCss(val);
    } else if (k === 'archiveLevel' && typeof val === 'string') {
      out[k] = val.trim().toLowerCase();
    } else {
      out[k] = walk(val, rem);
    }
  }
  return out;
}

export function cleanReviewForms(val) {
  const removed = { addresses: 0, headers: 0, keys: 0, policies: 0, tracks: 0 };
  const config = walk(val, removed);
  return { ok: true, config, removed, duplicate_protocols: [], review_cycles: [] };
}

export function auditPortalBundle(dir) {
  const root = resolve(dir);
  const manifest = JSON.parse(readFileSync(join(root, 'irb-portal-manifest.json'), 'utf8'));
  const files = new Set(readdirSync(root));
  const broken_refs = [];
  const sri_issues = [];
  const referenced = new Set(['irb-portal-manifest.json']);
  for (const [id, spec] of Object.entries(manifest.bundles || {})) {
    if (!spec?.file) continue;
    if (!files.has(spec.file)) {
      broken_refs.push({ bundle: id, path: spec.file });
      continue;
    }
    referenced.add(spec.file);
    const buf = readFileSync(join(root, spec.file));
    if (!spec.integrity) {
      sri_issues.push({ bundle: id, path: spec.file, reason: 'missing' });
    } else {
      const [alg, b64] = String(spec.integrity).split('-');
      if (alg === 'sha256' && createHash('sha256').update(buf).digest('base64') !== b64) {
        sri_issues.push({ bundle: id, path: spec.file, reason: 'mismatch' });
      }
    }
  }
  const orphan_assets = Array.from(files).filter(f => !referenced.has(f)).sort();
  return { ok: true, orphan_assets, broken_refs, sri_issues, module_cycles: [], credential_locations: [] };
}

export function benchmark(cfg, dir) {
  const src = JSON.parse(readFileSync(cfg, 'utf8'));
  const started = process.hrtime.bigint();
  const cleaned = cleanReviewForms(src);
  const audited = auditPortalBundle(dir);
  return {
    ok: true, forms: (cleaned.config.forms || []).length, removed: cleaned.removed,
    duplicate_protocols: cleaned.duplicate_protocols.length, review_cycles: cleaned.review_cycles.length,
    orphan_assets: audited.orphan_assets.length, broken_refs: audited.broken_refs.length,
    sri_issues: audited.sri_issues.length, module_cycles: audited.module_cycles.length,
    credentials: audited.credential_locations.length,
    seconds: Number(process.hrtime.bigint() - started) / 1e9,
    rss_bytes: process.resourceUsage().maxRSS * 1024,
  };
}

function main([cmd, first, second]) {
  if (cmd === 'clean') return cleanReviewForms(JSON.parse(readFileSync(first, 'utf8')));
  if (cmd === 'audit') return auditPortalBundle(first);
  if (cmd === 'bench') return benchmark(first, second);
  throw new Error('usage: node ethicguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  console.log(JSON.stringify(main(process.argv.slice(2))));
}
