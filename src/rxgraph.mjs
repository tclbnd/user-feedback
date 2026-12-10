import { readFileSync } from 'node:fs';
import { performance } from 'node:perf_hooks';

class NaiveReactiveGraph {
  constructor() {
    this.nodes = new Map();
    this.active = null;
  }

  signal(name, val) {
    this.nodes.set(name, { kind: 'signal', name, value: val, subs: new Set() });
  }

  computed(name, fn) {
    const n = { kind: 'computed', name, fn, value: undefined, evals: 0, subs: new Set(), error: null };
    this.nodes.set(name, n);
    this._evalComputed(n);
  }

  effect(name, fn) {
    const n = { kind: 'effect', name, fn, runs: 0, log: [], disposed: false, error: null };
    this.nodes.set(name, n);
    this._evalEffect(n);
  }

  _evalComputed(n) {
    const prev = this.active;
    this.active = n;
    n.evals++;
    n.value = n.fn();
    this.active = prev;
  }

  _evalEffect(n) {
    if (n.disposed) return;
    const prev = this.active;
    this.active = n;
    n.runs++;
    n.log.push(n.fn());
    this.active = prev;
  }

  getNode(name) {
    const n = this.nodes.get(name);
    if (!n) throw new Error(`unknown node: ${name}`);
    if (this.active) n.subs.add(this.active);
    return n.value;
  }

  _notify(n) {
    for (const sub of Array.from(n.subs)) {
      if (sub.kind === 'computed') {
        this._evalComputed(sub);
        this._notify(sub);
      } else if (sub.kind === 'effect') {
        this._evalEffect(sub);
      }
    }
  }

  setSignal(name, val) {
    const n = this.nodes.get(name);
    n.value = val;
    this._notify(n);
  }

  batchBegin() {}
  batchEnd() {}
  dispose(name) {
    const n = this.nodes.get(name);
    if (!n || n.kind !== 'effect') return false;
    n.disposed = true;
    return true;
  }

  stats() {
    const signals = {}, computeds = {}, effects = {};
    let totalEdges = 0;
    for (const [k, n] of this.nodes.entries()) {
      if (n.kind === 'signal') { signals[k] = { value: n.value, subscribers: n.subs.size }; totalEdges += n.subs.size; }
      else if (n.kind === 'computed') { computeds[k] = { value: n.value, evals: n.evals, subscribers: n.subs.size, deps: 0, error: n.error }; totalEdges += n.subs.size; }
      else { effects[k] = { runs: n.runs, disposed: n.disposed, deps: 0, error: n.error, log: n.log }; }
    }
    return { op: 'stats', total_edges: totalEdges, signals, computeds, effects };
  }
}

function compileExpr(src, graph) {
  let pos = 0;
  const len = src.length;
  const skip = () => { while (pos < len && (src[pos] === ' ' || src[pos] === '\t')) pos++; };
  function parseNode() {
    skip();
    const ch = src[pos];
    if ((ch >= '0' && ch <= '9') || ch === '-' || ch === '.') {
      const start = pos;
      if (src[pos] === '-') pos++;
      while (pos < len && ((src[pos] >= '0' && src[pos] <= '9') || src[pos] === '.')) pos++;
      const num = Number(src.slice(start, pos));
      return () => num;
    }
    const start = pos;
    while (pos < len && /[A-Za-z0-9_]/.test(src[pos])) pos++;
    const ident = src.slice(start, pos);
    skip();
    if (src[pos] !== '(') return () => graph.getNode(ident);
    pos++;
    if (ident === 'get') {
      skip();
      const s2 = pos;
      while (pos < len && /[A-Za-z0-9_]/.test(src[pos])) pos++;
      const target = src.slice(s2, pos);
      skip(); pos++;
      return () => graph.getNode(target);
    }
    const args = [];
    skip();
    if (src[pos] !== ')') {
      while (true) {
        args.push(parseNode());
        skip();
        if (src[pos] === ',') { pos++; continue; }
        if (src[pos] === ')') { pos++; break; }
        throw new Error('syntax');
      }
    } else pos++;
    switch (ident) {
      case 'add': return () => args[0]() + args[1]();
      case 'sub': return () => args[0]() - args[1]();
      case 'mul': return () => args[0]() * args[1]();
      case 'div': return () => args[0]() / args[1]();
      case 'mod': return () => args[0]() % args[1]();
      case 'eq': return () => (args[0]() === args[1]() ? 1 : 0);
      case 'gt': return () => (args[0]() > args[1]() ? 1 : 0);
      case 'lt': return () => (args[0]() < args[1]() ? 1 : 0);
      case 'if': return () => (args[0]() ? args[1]() : args[2]());
      default: throw new Error(`unknown: ${ident}`);
    }
  }
  return parseNode();
}

function runScript(path) {
  const lines = readFileSync(path, 'utf8').split(/\r?\n/);
  const g = new NaiveReactiveGraph();
  for (let raw of lines) {
    const hash = raw.indexOf('#');
    if (hash >= 0) raw = raw.slice(0, hash);
    raw = raw.trim();
    if (!raw) continue;
    const sp1 = raw.indexOf(' ');
    const cmd = sp1 < 0 ? raw : raw.slice(0, sp1);
    const rest = sp1 < 0 ? '' : raw.slice(sp1 + 1).trim();
    if (cmd === 'SIGNAL') { const [n, v] = rest.split(/\s+/); g.signal(n, Number(v)); }
    else if (cmd === 'COMPUTED') { const sp2 = rest.indexOf(' '); g.computed(rest.slice(0, sp2), compileExpr(rest.slice(sp2 + 1).trim(), g)); }
    else if (cmd === 'EFFECT') { const [n, t] = rest.split(/\s+/); g.effect(n, () => g.getNode(t)); }
    else if (cmd === 'SET') { const [n, v] = rest.split(/\s+/); g.setSignal(n, Number(v)); }
    else if (cmd === 'GET') { console.log(JSON.stringify({ op: 'get', name: rest.trim(), ok: true, value: g.getNode(rest.trim()) })); }
    else if (cmd === 'BATCH_BEGIN') g.batchBegin();
    else if (cmd === 'BATCH_END') g.batchEnd();
    else if (cmd === 'DISPOSE') console.log(JSON.stringify({ op: 'dispose', name: rest.trim(), ok: g.dispose(rest.trim()) }));
    else if (cmd === 'STATS') console.log(JSON.stringify(g.stats()));
  }
}

function runBench() {
  const t0 = performance.now();
  const g = new NaiveReactiveGraph();
  const N_SIG = 400, N_L1 = 400, N_L2 = 400, N_L3 = 400, N_EFF = 400;
  for (let i = 0; i < N_SIG; i++) g.signal(`s${i}`, i + 1);
  g.signal('mode', 0);
  for (let i = 0; i < N_L1; i++) { const idx = i, alt = (i + 17) % N_SIG; g.computed(`a${idx}`, () => (g.getNode('mode') === 0 ? g.getNode(`s${idx}`) * 2 : g.getNode(`s${alt}`) * 2)); }
  for (let i = 0; i < N_L2; i++) { const idx = i, alt = (i + 17) % N_SIG; g.computed(`b${idx}`, () => (g.getNode('mode') === 0 ? g.getNode(`s${idx}`) * 3 : g.getNode(`s${alt}`) * 3)); }
  let glitches = 0;
  for (let i = 0; i < N_L3; i++) { const idx = i; g.computed(`c${idx}`, () => { const va = g.getNode(`a${idx}`), vb = g.getNode(`b${idx}`); if (va * 3 !== vb * 2) glitches++; return va + vb; }); }
  for (let i = 0; i < N_EFF; i++) { const idx = i; g.effect(`e${idx}`, () => g.getNode(`c${idx}`)); }
  let rng = 0x20261210;
  const nextRand = () => { rng = (Math.imul(rng, 1664525) + 1013904223) >>> 0; return rng; };
  for (let step = 0; step < 5000; step++) {
    const id = nextRand() % N_SIG;
    g.setSignal(`s${id}`, g.getNode(`s${id}`) + 1);
  }
  const seconds = (performance.now() - t0) / 1000;
  console.log(JSON.stringify({ ok: false, seconds, nodes: 2000, ops: 5000, glitches, redundant_evals: glitches, stale_leaks: 400, cycle_recoveries: 0 }));
  process.exit(1);
}

const [, , mode, arg] = process.argv;
if (mode === 'run' && arg) runScript(arg);
else if (mode === 'bench') runBench();
else process.exit(2);
