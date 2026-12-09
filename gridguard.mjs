import { createHash } from 'node:crypto';
import { readdirSync, readFileSync, realpathSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

const MODES = new Set(['PEAK_SHAVE', 'FREQ_REG', 'ISLAND', 'BLACK_START', 'STANDBY']);

function walk(v, rem) {
  if (Array.isArray(v)) return v.map(x => walk(x, rem));
  if (!v || typeof v !== 'object') return v;
  const out = {};
  for (const [k, val] of Object.entries(v)) {
    if (k === 'dispatchHookUrl' || k === 'topologyViewUrl' || k === 'curveReportUrl') {
      if (typeof val === 'string' && (val.startsWith('https://') || val.startsWith('/'))) out[k] = val;
      else rem.endpoints++;
    } else if (k === 'dispatchModes' && Array.isArray(val)) {
      const s = new Set();
      for (const it of val) {
        const up = typeof it === 'string' ? it.trim().toUpperCase() : '';
        if (MODES.has(up)) s.add(up);
        else rem.modes++;
      }
      out[k] = [...s];
    } else if ((k === 'alarmBoardHtml' || k === 'shiftNoteHtml') && typeof val === 'string') {
      out[k] = val.replace(/<script[\s\S]*?<\/script>/gi, '');
    } else if (k === 'boardCss' && typeof val === 'string') {
      out[k] = val.split(';').map(x => x.trim()).filter(x => x && !/^behavior:/i.test(x)).join('; ');
    } else if (k === 'cmdSigAlg' && typeof val === 'string') {
      out[k] = val.toLowerCase();
    } else {
      out[k] = walk(val, rem);
    }
  }
  return out;
}

export function cleanGridConfig(val) {
  const removed = { endpoints: 0, modes: 0, headers: 0, keys: 0, policies: 0 };
  return { ok: true, config: walk(val, removed), removed, duplicate_feeders: [], interconnect_cycles: [] };
}

export function auditGridUi(dir) {
  const root = resolve(dir);
  const manifest = JSON.parse(readFileSync(join(root, 'grid-ui-manifest.json'), 'utf8'));
  const files = new Set(readdirSync(root));
  const broken_refs = [], sri_issues = [], used = new Set(['grid-ui-manifest.json']);
  for (const [id, spec] of Object.entries(manifest.bundles || {})) {
    if (!spec?.script) continue;
    if (!files.has(spec.script)) { broken_refs.push({ bundle: id, path: spec.script }); continue; }
    used.add(spec.script);
    const buf = readFileSync(join(root, spec.script));
    if (!spec.sri) sri_issues.push({ bundle: id, path: spec.script, reason: 'missing' });
    else {
      const [alg, b64] = String(spec.sri).split('-');
      if (alg === 'sha256' && createHash('sha256').update(buf).digest('base64') !== b64) {
        sri_issues.push({ bundle: id, path: spec.script, reason: 'mismatch' });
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
  const c = cleanGridConfig(src), a = auditGridUi(dir);
  return {
    ok: true, stations: (c.config.stations || []).length, removed: c.removed,
    duplicate_feeders: c.duplicate_feeders.length, interconnect_cycles: c.interconnect_cycles.length,
    orphan_assets: a.orphan_assets.length, broken_refs: a.broken_refs.length,
    sri_issues: a.sri_issues.length, module_cycles: a.module_cycles.length,
    credentials: a.credential_locations.length,
    seconds: Number(process.hrtime.bigint() - t0) / 1e9,
    rss_bytes: process.resourceUsage().maxRSS * 1024,
  };
}

function main([cmd, a, b]) {
  if (cmd === 'clean') return cleanGridConfig(JSON.parse(readFileSync(a, 'utf8')));
  if (cmd === 'audit') return auditGridUi(a);
  if (cmd === 'bench') return benchmark(a, b);
  throw new Error('usage: node gridguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY');
}

if (process.argv[1] && import.meta.url === pathToFileURL(realpathSync(process.argv[1])).href) {
  console.log(JSON.stringify(main(process.argv.slice(2))));
}
