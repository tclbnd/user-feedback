import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

function url(value) {
  return typeof value === 'string' && value.startsWith('https://') ? value : null;
}

function preview(value) {
  return typeof value === 'string' ? value.replace(/<[^>]*>/g, '') : '';
}

export function clean(config) {
  return {
    operations: config.operations.map(item => ({
      id: item.id,
      endpoint: url(item.endpoint),
      callback: url(item.callback),
      headers: Object.fromEntries(Object.entries(item.headers ?? {}).map(
        ([name, value]) => [name.toLowerCase(), value]
      )),
      preview: preview(item.preview),
      errors: Object.fromEntries(Object.entries(item.errors ?? {}).map(
        ([code, message]) => [code, preview(message)]
      )),
      meta: item.meta ?? {},
    })),
    meta: config.meta ?? {},
  };
}

export function audit(root, manifest) {
  const entries = Object.entries(manifest.entries ?? {});
  const missing = entries.filter(([, file]) => !fs.existsSync(path.join(root, file)))
    .map(([owner, file]) => ({ kind: 'entry', owner, file }));
  const listed = new Set([...entries.map(([, file]) => file), ...(manifest.assets ?? [])]);
  const orphan = fs.readdirSync(root, { withFileTypes: true })
    .filter(item => item.isFile() && !item.name.endsWith('.map') && !listed.has(item.name))
    .map(item => item.name).sort();
  return { orphan, missing, integrity: [], cycles: [], locations: [], mapErrors: [] };
}

const read = filename => JSON.parse(fs.readFileSync(filename, 'utf8'));

export function main([command, ...args]) {
  if (command === 'clean' && args.length === 1) return clean(read(args[0]));
  if (command === 'audit' && args.length === 2) return audit(args[0], read(args[1]));
  if (command === 'review' && args.length === 3) {
    return { clean: clean(read(args[0])), audit: audit(args[1], read(args[2])) };
  }
  throw new Error('expected clean CONFIG, audit ROOT MANIFEST or review CONFIG ROOT MANIFEST');
}

const entry = process.argv[1];
if (entry && fs.existsSync(entry) && import.meta.url === pathToFileURL(fs.realpathSync(entry)).href) {
  try {
    console.log(JSON.stringify(main(process.argv.slice(2))));
  } catch (error) {
    console.log(JSON.stringify({ error: error.message }));
    process.exitCode = 1;
  }
}
