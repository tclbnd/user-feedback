// 活跃符号标记、命名空间使用分析与顶层副作用语句保留。

import {
  declarationHasCall,
  freeNames,
  namespaceUse,
  wipedOf,
} from './parse.mjs';

const SEP = '\u0000';

export class Shaker {
  constructor(graph, entries) {
    this.graph = graph;
    this.entries = entries;
    this.live = new Set();
    this.nsFull = new Set();
    this.scanned = new Set();
    this.queue = [];
    this.reached = new Set();
    this.effectRoots = new Map();
    this.callDeclRoots = new Map();
    this.sideEffectPaths = new Set();
    // Retained for compatibility with callers that inspected the old count map.
    this.keptEffects = new Map();
  }

  reach() {
    const stack = [...this.entries];
    while (stack.length) {
      const path = stack.pop();
      if (this.reached.has(path)) continue;
      const mod = this.graph.modules.get(path);
      if (!mod) continue;
      this.reached.add(path);
      for (const specifier of mod.edges) {
        const next = this.graph.target(mod, specifier);
        if (next && !this.reached.has(next.path)) stack.push(next.path);
      }
    }
  }

  markTarget(found) {
    if (!found) return;
    if (found.status === 'binding') this.markLocal(found.module, found.name);
    else if (found.status === 'namespace') this.markNamespace(found.module);
  }

  markNamespace(path) {
    if (this.nsFull.has(path)) return;
    const mod = this.graph.modules.get(path);
    if (!mod) return;
    this.nsFull.add(path);
    for (const entry of this.graph.exportEntries(mod)) {
      this.markTarget(entry.resolution);
    }
  }

  markLocal(path, local) {
    const mark = path + SEP + local;
    if (this.live.has(mark)) return;
    const mod = this.graph.modules.get(path);
    if (!mod) return;

    if (mod.imports.has(local)) {
      this.live.add(mark);
      const binding = mod.imports.get(local);
      const next = this.graph.target(mod, binding.source);
      if (!next) return;
      if (binding.imported === '*') this.markNamespace(next.path);
      else this.markTarget(this.graph.resolveExport(next, binding.imported));
      return;
    }

    if (!mod.locals.has(local)) return;
    this.live.add(mark);
    this.queue.push([path, mod.declarations[mod.locals.get(local)]]);
  }

  scan(mod, record) {
    const tag = `${mod.path}${SEP}S${record.span.start}`;
    if (this.scanned.has(tag)) return;
    this.scanned.add(tag);

    const body = wipedOf(record);
    const names = freeNames(body);
    const namespaceNames = new Set();
    for (const name of names) {
      if (mod.namespaces.has(name)) namespaceNames.add(name);
    }

    const usage = namespaceUse(body, namespaceNames);
    for (const [name, info] of usage) {
      const source = mod.namespaces.get(name);
      const next = source ? this.graph.target(mod, source) : null;
      if (!next) continue;
      if (info.dynamic) {
        this.markNamespace(next.path);
      } else {
        for (const property of info.props) {
          this.markTarget(this.graph.resolveExport(next, property));
        }
      }
    }

    const bound = new Set(record.names || []);
    for (const name of names) {
      if (namespaceNames.has(name) || bound.has(name)) continue;
      this.markLocal(mod.path, name);
    }
  }

  drain() {
    while (this.queue.length) {
      const [path, record] = this.queue.pop();
      const mod = this.graph.modules.get(path);
      if (mod && record) this.scan(mod, record);
    }
  }

  addRoot(map, path, record) {
    let records = map.get(path);
    if (!records) {
      records = new Set();
      map.set(path, records);
    }
    records.add(record);
  }

  selectSideEffectRoots() {
    for (const path of this.reached) {
      const mod = this.graph.modules.get(path);
      if (!mod || !this.graph.hasSideEffects(path)) continue;

      for (const record of mod.effects) {
        if (!record.pure) this.addRoot(this.effectRoots, path, record);
      }
      for (const record of mod.declarations) {
        const activeDeclaration = record.names.some((name) => this.isLive(path, name));
        if (!record.pure && !activeDeclaration && declarationHasCall(record)) {
          this.addRoot(this.callDeclRoots, path, record);
        }
      }
    }
  }

  collectSideEffectOrder() {
    this.sideEffectPaths.clear();
    this.keptEffects.clear();
    const paths = new Set([...this.effectRoots.keys(), ...this.callDeclRoots.keys()]);
    for (const path of paths) {
      const count = (this.effectRoots.get(path)?.size || 0)
        + (this.callDeclRoots.get(path)?.size || 0);
      if (count > 0) {
        this.sideEffectPaths.add(path);
        this.keptEffects.set(path, count);
      }
    }
  }

  run() {
    this.reach();

    for (const path of [...this.entries].sort()) {
      const mod = this.graph.modules.get(path);
      if (!mod) continue;
      for (const entry of this.graph.exportEntries(mod)) {
        this.markTarget(entry.resolution);
      }
    }
    this.drain();

    this.selectSideEffectRoots();
    for (const [path, records] of this.effectRoots) {
      const mod = this.graph.modules.get(path);
      if (!mod) continue;
      for (const record of records) this.scan(mod, record);
    }
    for (const [path, records] of this.callDeclRoots) {
      const mod = this.graph.modules.get(path);
      if (!mod) continue;
      for (const record of records) this.scan(mod, record);
    }
    this.drain();
    this.collectSideEffectOrder();
  }

  isLive(path, local) {
    return this.live.has(path + SEP + local);
  }

  isRecordKept(mod, record) {
    if (record.kind === 'decl') {
      if (record.names.some((name) => this.isLive(mod.path, name))) return true;
      return this.callDeclRoots.get(mod.path)?.has(record) === true;
    }
    if (record.kind === 'effect') {
      return this.effectRoots.get(mod.path)?.has(record) === true;
    }
    return false;
  }

  keptBytes(mod) {
    let bytes = 0;
    for (const record of mod.statements()) {
      if (!this.isRecordKept(mod, record)) continue;
      bytes += Buffer.byteLength(record.text.trim(), 'utf8') + 1;
    }
    return bytes;
  }

  isKept(mod) {
    if (this.entries.includes(mod.path)) return true;
    if (this.effectRoots.get(mod.path)?.size) return true;
    if (this.callDeclRoots.get(mod.path)?.size) return true;
    for (const name of mod.locals.keys()) {
      if (this.isLive(mod.path, name)) return true;
    }
    return false;
  }
}
