// 活跃符号标记与顶层副作用语句保留。

import { freeNames, namespaceUse, wipedOf } from './parse.mjs';

const SEP = '\u0000';

export class Shaker {
  constructor(graph, entries) {
    this.graph = graph;
    this.entries = entries;
    this.live = new Set();
    this.nsFull = new Set();
    this.scanned = new Set();
    this.keptEffects = new Map();
    this.queue = [];
    this.reached = new Set();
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
    if (found.kind === 'binding') this.markLocal(found.module, found.name);
    else if (found.kind === 'namespace') this.markNamespace(found.module);
  }

  markNamespace(path) {
    if (this.nsFull.has(path)) return;
    const mod = this.graph.modules.get(path);
    if (!mod) return;
    this.nsFull.add(path);
    for (const name of this.graph.exportedNames(mod)) {
      this.markTarget(this.graph.resolveExport(mod, name));
    }
  }

  markLocal(path, local) {
    const mark = path + SEP + local;
    if (this.live.has(mark)) return;
    const mod = this.graph.modules.get(path);
    if (!mod) return;
    if (mod.imports.has(local)) {
      this.live.add(mark);
      const entry = mod.imports.get(local);
      const next = this.graph.target(mod, entry.source);
      if (!next) return;
      if (entry.imported === '*') this.markNamespace(next.path);
      else this.markTarget(this.graph.resolveExport(next, entry.imported));
      return;
    }
    if (!mod.locals.has(local)) return;
    this.live.add(mark);
    this.queue.push([path, mod.declarations[mod.locals.get(local)]]);
  }

  scan(mod, record) {
    const tag = mod.path + SEP + 'S' + record.span.start;
    if (this.scanned.has(tag)) return;
    this.scanned.add(tag);
    const body = wipedOf(record);
    const names = freeNames(body);
    const spaces = new Set();
    for (const name of names) {
      if (mod.namespaces.has(name)) spaces.add(name);
    }
    const usage = namespaceUse(body, spaces);
    for (const [name, info] of usage) {
      const next = this.graph.target(mod, mod.namespaces.get(name));
      if (!next) continue;
      for (const prop of info.props) {
        this.markTarget(this.graph.resolveExport(next, prop));
      }
    }
    const bound = new Set(record.names || []);
    for (const name of names) {
      if (spaces.has(name) || bound.has(name)) continue;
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

  isLive(path, local) {
    return this.live.has(path + SEP + local);
  }

  effectsOf(mod) {
    if (!this.graph.hasSideEffects(mod.path)) return [];
    return [...mod.effects];
  }

  run() {
    this.reach();
    const roots = [...this.entries].sort();
    for (const path of roots) {
      const mod = this.graph.modules.get(path);
      if (!mod) continue;
      for (const name of this.graph.exportedNames(mod)) {
        this.markTarget(this.graph.resolveExport(mod, name));
      }
    }
    this.drain();
    let changed = true;
    while (changed) {
      changed = false;
      for (const path of [...this.reached].sort()) {
        const mod = this.graph.modules.get(path);
        const kept = this.effectsOf(mod);
        const before = this.live.size + this.scanned.size;
        for (const record of kept) this.scan(mod, record);
        this.drain();
        this.keptEffects.set(path, kept.length);
        if (this.live.size + this.scanned.size !== before) changed = true;
      }
    }
    for (const path of this.reached) {
      const mod = this.graph.modules.get(path);
      this.keptEffects.set(path, this.effectsOf(mod).length);
    }
  }

  keptBytes(mod) {
    let bytes = 0;
    const seen = new Set();
    for (const record of mod.declarations) {
      if (record.names.some((name) => this.isLive(mod.path, name))) {
        seen.add(record.span.start);
      }
    }
    for (const record of this.effectsOf(mod)) seen.add(record.span.start);
    for (const record of mod.statements()) {
      if (!seen.has(record.span.start)) continue;
      bytes += Buffer.byteLength(record.text.trim(), 'utf8') + 1;
    }
    return bytes;
  }

  isKept(mod) {
    if (this.entries.includes(mod.path)) return true;
    if (this.keptEffects.get(mod.path)) return true;
    for (const name of mod.locals.keys()) {
      if (this.isLive(mod.path, name)) return true;
    }
    return false;
  }
}
