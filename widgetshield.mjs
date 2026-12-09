import fs from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { createHash } from 'node:crypto';
import { auditRelease, readManifest } from './release.mjs';
import { cleanMarkup, cleanStyle, list, publicUrl, record, reservedKey, stripReserved } from './policy.mjs';

const marker = /\bZQ_WIDGET_FIXTURE_(API|SIGNING)_[A-Z0-9]{12}\b/g;
const slug = /^[a-z][a-z0-9-]{0,39}$/;
const allowedFlags = new Set([
  'allow-scripts', 'allow-same-origin', 'allow-forms', 'allow-popups', 'allow-modals',
  'allow-top-navigation-by-user-activation',
]);
const channelTypes = new Set(['impression', 'engagement', 'error']);

function goodId(value) {
  return typeof value === 'string' && slug.test(value) && !reservedKey(value);
}

function hostRules(hosts, reject) {
  const accepted = new Set();
  for (const [index, host] of list(hosts).entries()) {
    const origin = publicUrl(host, true);
    if (!origin || origin !== host) reject(`host:${index}`);
    else accepted.add(origin);
  }
  return [...accepted];
}

function sandboxRules(flags, reject) {
  const accepted = new Set();
  const value = list(flags);
  const scripts = value.includes('allow-scripts');
  for (const [index, flag] of value.entries()) {
    if (flag === 'allow-top-navigation-by-user-activation' || !allowedFlags.has(flag) || (scripts && flag === 'allow-same-origin')) reject(`sandbox:${index}`);
    else accepted.add(flag);
  }
  return [...accepted];
}

function channelsFor(entries, hosts, reject) {
  const seen = new Set();
  const allowedHosts = new Set(hosts);
  const kept = [];
  for (const [index, row] of list(entries).entries()) {
    const url = publicUrl(row?.url);
    const scope = row?.host == null ? null : publicUrl(row.host, true);
    if (!record(row) || !channelTypes.has(row.event) || !url || url.includes('#')
      || (row.host != null && (!allowedHosts.has(scope) || row.host !== scope))) {
      reject(`channel:${index}`);
      continue;
    }
    const key = JSON.stringify([row.event, scope]);
    if (seen.has(key)) {
      reject(`channel:${index}`);
      continue;
    }
    seen.add(key);
    kept.push(scope === null ? { event: row.event, url } : { event: row.event, url, host: scope });
  }
  return kept;
}

export function clean(input) {
  const { config, count } = stripReserved(input);
  const rejected = [];
  const widgets = [];
  const seen = new Set();
  for (const [index, widget] of list(config.widgets).entries()) {
    const reject = reason => rejected.push(`widget:${index}:${reason}`);
    if (!record(widget) || !goodId(widget.id) || seen.has(widget.id)) {
      reject('id');
      continue;
    }
    const hosts = hostRules(widget.hosts, reject);
    const sandbox = sandboxRules(widget.sandbox, reject);
    const telemetry = channelsFor(widget.telemetry, hosts, reject);
    const view = widget.view ?? {};
    widgets.push({ id: widget.id, hosts, sandbox, telemetry, view: {
      welcome: cleanMarkup(view.welcome), content: cleanMarkup(view.content), style: cleanStyle(view.style),
    } });
    seen.add(widget.id);
  }
  return { ok: true, widgets, removed_keys: count, rejected };
}

function namespace(id, row, required, extra = []) {
  return { id, file: row?.file, digest: row?.integrity, required,
    dependencies: [...list(row?.needs).filter(ref => typeof ref === 'string'), ...extra] };
}

export function audit(root) {
  const manifest = readManifest(root, 'widget-catalog.json');
  const units = [];
  for (const pkg of list(manifest.packages)) {
    if (!goodId(pkg?.id)) continue;
    const themes = list(pkg.availableThemes).filter(goodId).map(id => `theme/${pkg.id}/${id}`);
    units.push(namespace(`widget/${pkg.id}`, pkg.bootstrap, true, themes));
    for (const chunk of list(pkg.chunks)) {
      if (goodId(chunk?.id)) units.push(namespace(`chunk/${pkg.id}/${chunk.id}`, chunk, chunk.pinned === true));
    }
    for (const theme of list(pkg.themes)) {
      if (goodId(theme?.id)) units.push(namespace(`theme/${pkg.id}/${theme.id}`, theme, theme.pinned === true));
    }
  }
  return auditRelease(root, 'dist', units, marker);
}

function bench() {
  const start = performance.now();
  const root = fs.mkdtempSync(join(tmpdir(), 'widgetshield-'));
  try {
    const widgets = Array.from({ length: 180 }, (_, index) => ({
      id: `badge-${index}`, hosts: ['https://orders.example.test'], sandbox: ['allow-scripts', 'allow-forms'],
      telemetry: [{ event: 'impression', url: 'https://events.example.test/count', host: 'https://orders.example.test/' }],
      view: { welcome: '<p style="color: navy">Ask us a question</p>', content: '<p><a href="/help">Help</a></p>' },
    }));
    let retained = 0;
    for (let i = 0; i < 16; i++) retained += clean({ widgets }).widgets.length;
    fs.mkdirSync(join(root, 'dist'), { recursive: true });
    const leaf = { version: 3, sources: ['intro.ts'], sourcesContent: ['ZQ_WIDGET_FIXTURE_API_SAMPLE000001'], mappings: 'AAAA' };
    const source = { version: 3, sections: [{ offset: { line: 1, column: 7 }, map: leaf }] };
    const payload = '        \n               \n//# sourceMappingURL=data:application/json;charset=utf-8;base64,'
      + Buffer.from(JSON.stringify(source)).toString('base64') + '\n';
    const digest = 'sha512-' + createHash('sha512').update(payload).digest('base64');
    const packages = [];
    for (let index = 0; index < 150; index++) {
      const file = `dist/badge-${index}.js`;
      fs.writeFileSync(join(root, file), payload);
      packages.push({ id: `badge-${index}`, bootstrap: { file, integrity: digest } });
    }
    fs.writeFileSync(join(root, 'widget-catalog.json'), JSON.stringify({ packages }));
    const result = audit(root);
    return { ok: true, retained, audited: 150, findings: result.secret_findings.length,
      elapsed_sec: (performance.now() - start) / 1000 };
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
}

function main() {
  const [command, input] = process.argv.slice(2);
  if (command === 'clean' && input) return clean(JSON.parse(fs.readFileSync(input, 'utf8')));
  if (command === 'audit' && input) return audit(input);
  if (command === 'bench' && !input) return bench();
  throw new Error('usage: widgetshield.mjs clean <config> | audit <directory> | bench');
}

if (process.argv[1] && fs.existsSync(process.argv[1]) && import.meta.url === pathToFileURL(fs.realpathSync(process.argv[1])).href) {
  try {
    console.log(JSON.stringify(main()));
  } catch (error) {
    console.error(error.message);
    process.exitCode = 1;
  }
}
