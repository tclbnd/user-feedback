// 模块图构建、确定性的 export * 环路收集与歧义解析。

import { parseModule } from './parse.mjs';
import { createSideEffectPredicate } from './side-effects.mjs';

export { sideEffectRule } from './side-effects.mjs';

const SEP = '\u0000';
const CYCLE = Symbol('export-resolution-cycle');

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

  ownExportNames() {
    const names = new Set();
    for (const name of this.localExports.keys()) names.add(name);
    for (const name of this.indirect.keys()) names.add(name);
    for (const name of this.nsExports.keys()) names.add(name);
    return names;
  }
}

export class Graph {
  constructor(files, manifest) {
    this.modules = new Map();
    this.externals = new Set();
    this.conflicts = new Map();
    this.hasSideEffects = createSideEffectPredicate(manifest);
    this.targetCache = new Map();
    this.resolutionCache = new Map();
    for (const [path, source] of files) {
      this.modules.set(path, new Module(path, source));
    }
  }

  target(mod, specifier) {
    const cacheKey = `${mod.path}${SEP}${specifier}`;
    if (this.targetCache.has(cacheKey)) return this.targetCache.get(cacheKey);

    let found = null;
    if (!isRelative(specifier)) {
      this.externals.add(specifier);
    } else {
      const path = joinPath(mod.path, specifier);
      const next = this.modules.get(path);
      if (!next) this.externals.add(path);
      else found = next;
    }
    this.targetCache.set(cacheKey, found);
    return found;
  }

  // Names reachable through explicit exports and the star-export closure.
  // The traversal is iterative and visited-set based, so arbitrary star
  // cycles converge without recursive expansion or stack overflow.
  candidateExportNames(mod) {
    const names = mod.ownExportNames();
    const seenModules = new Set([mod.path]);
    const stack = [mod];
    while (stack.length) {
      const owner = stack.pop();
      for (const specifier of owner.stars) {
        const next = this.target(owner, specifier);
        if (!next || seenModules.has(next.path)) continue;
        seenModules.add(next.path);
        for (const name of next.ownExportNames()) {
          // `default` is never propagated by `export *`.
          if (name !== 'default') names.add(name);
        }
        stack.push(next);
      }
    }
    return [...names].sort();
  }

  exportedNames(mod) {
    return this.exportEntries(mod).map((entry) => entry.name);
  }

  exportEntries(mod) {
    const entries = [];
    for (const name of this.candidateExportNames(mod)) {
      const resolution = this.resolveExport(mod, name);
      if (resolution && resolution.status !== 'conflict') {
        entries.push({ name, resolution });
      }
    }
    return entries;
  }

  sourceLabel(resolution) {
    if (!resolution) return null;
    if (resolution.status === 'binding') return `${resolution.module}:${resolution.name}`;
    if (resolution.status === 'namespace') return `${resolution.module}:*`;
    return null;
  }

  normalizeBinding(mod, localName, trail) {
    if (mod.imports.has(localName)) {
      const binding = mod.imports.get(localName);
      const next = this.target(mod, binding.source);
      if (!next) return { status: 'external', specifier: binding.source };
      if (binding.imported === '*') return { status: 'namespace', module: next.path };
      return this.resolveKey(next.path, binding.imported, trail);
    }
    if (mod.locals.has(localName)) {
      return { status: 'binding', module: mod.path, name: localName };
    }
    return null;
  }

  resolveKey(path, name, trail) {
    const key = `${path}${SEP}${name}`;
    if (this.resolutionCache.has(key)) return this.resolutionCache.get(key);
    if (trail.has(key)) return CYCLE;

    const mod = this.modules.get(path);
    if (!mod) return null;

    trail.add(key);
    let encounteredCycle = false;
    let result = null;

    // Every explicit export has priority over all `export *` contributions.
    if (mod.localExports.has(name)) {
      const resolved = this.normalizeBinding(mod, mod.localExports.get(name), trail);
      if (resolved === CYCLE) {
        encounteredCycle = true;
        result = null;
      } else {
        result = resolved;
      }
    } else if (mod.nsExports.has(name)) {
      const source = mod.nsExports.get(name);
      const next = this.target(mod, source);
      result = next
        ? { status: 'namespace', module: next.path }
        : { status: 'external', specifier: source };
    } else if (mod.indirect.has(name)) {
      const entry = mod.indirect.get(name);
      const next = this.target(mod, entry.source);
      if (!next) {
        result = { status: 'external', specifier: entry.source };
      } else if (entry.imported === '*') {
        result = { status: 'namespace', module: next.path };
      } else {
        const resolved = this.resolveKey(next.path, entry.imported, trail);
        if (resolved === CYCLE) {
          encounteredCycle = true;
          result = null;
        } else {
          result = resolved;
        }
      }
    } else {
      const candidates = [];
      for (const specifier of mod.stars) {
        const next = this.target(mod, specifier);
        if (!next) continue;
        const resolved = this.resolveKey(next.path, name, trail);
        if (resolved === CYCLE) {
          encounteredCycle = true;
          continue;
        }
        if (!resolved || resolved.status === 'conflict' || resolved.status === 'external') {
          continue;
        }
        candidates.push(resolved);
      }

      const distinct = new Map();
      for (const candidate of candidates) {
        const label = this.sourceLabel(candidate);
        if (label && !distinct.has(label)) distinct.set(label, candidate);
      }

      if (distinct.size === 1) {
        result = [...distinct.values()][0];
      } else if (distinct.size > 1) {
        const sources = [...distinct.keys()].sort();
        const conflict = { module: mod.path, name, sources };
        this.conflicts.set(key, conflict);
        result = { status: 'conflict', ...conflict };
      }
    }

    trail.delete(key);
    if (!encounteredCycle) this.resolutionCache.set(key, result);
    return result;
  }

  resolveExport(mod, name) {
    return this.resolveKey(mod.path, name, new Set());
  }
}
