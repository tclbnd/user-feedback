// 模块图构建与导出名解析。

import { parseModule } from './parse.mjs';

export function joinPath(fromPath, specifier) {
  const base = fromPath.split('/').slice(0, -1);
  const out = [];
  for (const part of base.concat(specifier.split('/'))) {
    if (part === '' || part === '.') continue;
    if (part === '..') out.pop();
    else out.push(part);
  }
  return out.join('/');
}

export function isRelative(specifier) {
  return specifier.startsWith('./') || specifier.startsWith('../');
}

// package.json 的 sideEffects 开关。
export function sideEffectRule(manifest) {
  const declared = manifest && Object.hasOwn(manifest, 'sideEffects')
    ? manifest.sideEffects
    : true;
  if (declared === true || declared === undefined) return () => true;
  return () => false;
}

const NO_ENTRY = new Map();
const NO_ITEM = [];

class Module {
  constructor(path, source) {
    this.path = path;
    this.locals = NO_ENTRY;
    this.imports = NO_ENTRY;
    this.namespaces = NO_ENTRY;
    this.localExports = NO_ENTRY;
    this.indirect = NO_ENTRY;
    this.nsExports = NO_ENTRY;
    this.stars = NO_ITEM;
    this.edges = NO_ITEM;
    this.effects = NO_ITEM;
    this.declarations = NO_ITEM;
    const put = (slot, key, value) => {
      if (this[slot] === NO_ENTRY) this[slot] = new Map();
      this[slot].set(key, value);
    };
    const add = (slot, value) => {
      if (this[slot] === NO_ITEM) this[slot] = [];
      this[slot].push(value);
    };
    for (const record of parseModule(source)) {
      if (record.kind === 'decl') {
        add('declarations', record);
        const slot = this.declarations.length - 1;
        for (const name of record.names) put('locals', name, slot);
        for (const name of record.exported) put('localExports', name, name);
      } else if (record.kind === 'import') {
        add('edges', record.source);
        for (const bind of record.binds) {
          if (bind.imported === '*') put('namespaces', bind.local, record.source);
          put('imports', bind.local, { source: record.source, imported: bind.imported });
        }
      } else if (record.kind === 'bare') {
        add('edges', record.source);
      } else if (record.kind === 'star') {
        add('edges', record.source);
        add('stars', record.source);
      } else if (record.kind === 'star-as') {
        add('edges', record.source);
        put('nsExports', record.local, record.source);
      } else if (record.kind === 'reexport') {
        add('edges', record.source);
        for (const item of record.items) {
          put('indirect', item.inner, { source: record.source, imported: item.outer });
        }
      } else if (record.kind === 'export-list') {
        for (const item of record.items) put('localExports', item.inner, item.outer);
      } else {
        add('effects', record);
      }
    }
    if (this.stars !== NO_ITEM) this.stars.sort();
  }

  statements() {
    return [...this.declarations, ...this.effects]
      .sort((left, right) => left.span.start - right.span.start);
  }
}

export class Graph {
  constructor(files, manifest) {
    this.modules = new Map();
    this.externals = new Set();
    this.conflicts = new Map();
    this.hasSideEffects = sideEffectRule(manifest);
    for (const [path, source] of files) {
      this.modules.set(path, new Module(path, source));
    }
  }

  target(mod, specifier) {
    if (!isRelative(specifier)) {
      this.externals.add(specifier);
      return null;
    }
    const path = joinPath(mod.path, specifier);
    const found = this.modules.get(path);
    if (!found) {
      this.externals.add(path);
      return null;
    }
    return found;
  }

  exportedNames(mod) {
    const walk = (node) => {
      const names = new Set();
      for (const name of node.localExports.keys()) names.add(name);
      for (const name of node.indirect.keys()) names.add(name);
      for (const name of node.nsExports.keys()) names.add(name);
      for (const specifier of node.stars) {
        const next = this.target(node, specifier);
        if (!next) continue;
        for (const name of walk(next)) {
          if (name !== 'default') names.add(name);
        }
      }
      return [...names];
    };
    return walk(mod).sort();
  }

  resolveExport(mod, name) {
    const walk = (node, want) => {
      for (const specifier of node.stars) {
        const next = this.target(node, specifier);
        if (!next) continue;
        const found = walk(next, want);
        if (found) return found;
      }
      if (node.localExports.has(want)) {
        return { kind: 'binding', module: node.path, name: node.localExports.get(want) };
      }
      if (node.nsExports.has(want)) {
        const next = this.target(node, node.nsExports.get(want));
        if (!next) return { kind: 'external', module: node.nsExports.get(want), name: want };
        return { kind: 'namespace', module: next.path, name: '*' };
      }
      if (node.indirect.has(want)) {
        const entry = node.indirect.get(want);
        const next = this.target(node, entry.source);
        if (!next) return { kind: 'external', module: entry.source, name: entry.imported };
        if (entry.imported === '*') return { kind: 'namespace', module: next.path, name: '*' };
        return walk(next, entry.imported);
      }
      return null;
    };
    return walk(mod, name);
  }
}
