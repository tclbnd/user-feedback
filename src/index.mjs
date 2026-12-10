import { createHash } from 'node:crypto';

export class InvalidInputError extends Error {
  constructor(msg) {
    super(msg);
    this.name = 'InvalidInputError';
  }
}

function stripComments(css) {
  return css.replace(/\/\*[\s\S]*?\*\//g, ' ');
}

function parseCompoundSimple(token) {
  const comp = { tag: null, ids: [], classes: [], attrs: [] };
  let i = 0;
  const n = token.length;
  while (i < n) {
    const ch = token[i];
    if (ch === '*') { i += 1; continue; }
    if (ch === '#') {
      i += 1;
      const m = /^[A-Za-z_-][A-Za-z0-9_-]*/.exec(token.slice(i));
      if (!m) throw new InvalidInputError('bad id');
      comp.ids.push(m[0]);
      i += m[0].length;
    } else if (ch === '.') {
      i += 1;
      const m = /^[A-Za-z_-][A-Za-z0-9_-]*/.exec(token.slice(i));
      if (!m) throw new InvalidInputError('bad class');
      comp.classes.push(m[0]);
      i += m[0].length;
    } else if (ch === '[') {
      const close = token.indexOf(']', i);
      if (close < 0) throw new InvalidInputError('unclosed attr');
      const inner = token.slice(i + 1, close).trim();
      const eq = inner.indexOf('=');
      if (eq < 0) {
        comp.attrs.push({ name: inner.toLowerCase(), val: null });
      } else {
        const k = inner.slice(0, eq).trim().toLowerCase();
        const v = inner.slice(eq + 1).trim().replace(/^['"]|['"]$/g, '');
        comp.attrs.push({ name: k, val: v });
      }
      i = close + 1;
    } else if (/[A-Za-z_-]/.test(ch)) {
      const m = /^[A-Za-z_-][A-Za-z0-9_-]*/.exec(token.slice(i));
      comp.tag = m[0].toLowerCase();
      i += m[0].length;
    } else {
      // Unsupported advanced pseudo syntax skipped linearly
      i += 1;
    }
  }
  return comp;
}

function parseBasicRules(rawCss) {
  const css = stripComments(rawCss);
  const rules = [];
  let order = 0;
  const re = /([^{}@;]+)\{([^{}]*)\}/g;
  let m;
  while ((m = re.exec(css)) !== null) {
    const selList = m[1].split(',').map((s) => s.trim()).filter(Boolean);
    const decls = [];
    for (const part of m[2].split(';')) {
      const t = part.trim();
      if (!t) continue;
      const c = t.indexOf(':');
      if (c <= 0) continue;
      const prop = t.slice(0, c).trim().toLowerCase();
      let val = t.slice(c + 1).trim();
      let important = false;
      if (/!\s*important\s*$/i.test(val)) {
        important = true;
        val = val.replace(/!\s*important\s*$/i, '').trim();
      }
      decls.push({ prop, value: val, important });
    }
    for (const rawSel of selList) {
      const tokens = rawSel.replace(/\s*>\s*/g, ' > ').trim().split(/\s+/);
      const compounds = [];
      const combinators = [];
      for (const tok of tokens) {
        if (tok === '>') combinators.push('>');
        else {
          if (compounds.length > combinators.length) combinators.push(' ');
          compounds.push(parseCompoundSimple(tok));
        }
      }
      if (compounds.length === 0) continue;
      let a = 0;
      let b = 0;
      let c = 0;
      for (const cp of compounds) {
        a += cp.ids.length;
        b += cp.classes.length + cp.attrs.length;
        if (cp.tag) c += 1;
      }
      rules.push({ order: order++, specificity: [a, b, c], compounds, combinators, decls });
    }
  }
  return rules;
}

function buildDom(spec, parent, map) {
  if (!spec || typeof spec !== 'object' || !spec.id || !spec.tag) throw new InvalidInputError('bad dom');
  const node = {
    id: spec.id,
    tag: spec.tag.toLowerCase(),
    domId: spec.domId || '',
    classes: new Set(spec.classes || []),
    attrs: new Map(Object.entries(spec.attrs || {}).map(([k, v]) => [k.toLowerCase(), String(v)])),
    parent,
    children: [],
    style: Object.create(null),
  };
  map.set(node.id, node);
  for (const ch of spec.children || []) node.children.push(buildDom(ch, node, map));
  return node;
}

function matchComp(node, comp) {
  if (comp.tag && node.tag !== comp.tag) return false;
  for (const id of comp.ids) if (node.domId !== id) return false;
  for (const cls of comp.classes) if (!node.classes.has(cls)) return false;
  for (const attr of comp.attrs) {
    if (!node.attrs.has(attr.name)) return false;
    if (attr.val !== null && node.attrs.get(attr.name) !== attr.val) return false;
  }
  return true;
}

function matchChain(node, rule, idx) {
  if (!matchComp(node, rule.compounds[idx])) return false;
  if (idx === 0) return true;
  const comb = rule.combinators[idx - 1];
  if (comb === '>') return node.parent !== null && matchChain(node.parent, rule, idx - 1);
  let p = node.parent;
  while (p) {
    if (matchChain(p, rule, idx - 1)) return true;
    p = p.parent;
  }
  return false;
}

function cmpSpec(a, b) {
  return a[0] - b[0] || a[1] - b[1] || a[2] - b[2];
}

class BasicEngine {
  constructor(css, domSpec) {
    this.rules = parseBasicRules(css);
    this.nodeMap = new Map();
    this.root = buildDom(domSpec, null, this.nodeMap);
    this.recomputeAll();
  }

  computeNode(node) {
    const best = Object.create(null);
    const rank = Object.create(null);
    for (const r of this.rules) {
      if (!matchChain(node, r, r.compounds.length - 1)) continue;
      for (const d of r.decls) {
        const cur = [d.important ? 1 : 0, r.specificity[0], r.specificity[1], r.specificity[2], r.order];
        const prev = rank[d.prop];
        if (!prev || cur[0] > prev[0] || (cur[0] === prev[0] && (cmpSpec(cur.slice(1, 4), prev.slice(1, 4)) > 0 || (cmpSpec(cur.slice(1, 4), prev.slice(1, 4)) === 0 && cur[4] > prev[4])))) {
          rank[d.prop] = cur;
          best[d.prop] = d.value;
        }
      }
    }
    const sorted = Object.create(null);
    for (const k of Object.keys(best).sort()) sorted[k] = best[k];
    node.style = sorted;
  }

  recomputeAll() {
    let cnt = 0;
    const st = [this.root];
    while (st.length) {
      const n = st.pop();
      this.computeNode(n);
      cnt += 1;
      for (const ch of n.children) st.push(ch);
    }
    return cnt;
  }

  applyMutation(mut) {
    if (mut.op === 'addClass') {
      const t = this.nodeMap.get(mut.target);
      if (!t) throw new InvalidInputError('missing target');
      t.classes.add(mut.value);
    } else if (mut.op === 'removeClass') {
      const t = this.nodeMap.get(mut.target);
      if (!t) throw new InvalidInputError('missing target');
      t.classes.delete(mut.value);
    } else if (mut.op === 'setAttr') {
      const t = this.nodeMap.get(mut.target);
      if (!t) throw new InvalidInputError('missing target');
      t.attrs.set(mut.name.toLowerCase(), String(mut.value));
    } else if (mut.op === 'removeAttr') {
      const t = this.nodeMap.get(mut.target);
      if (!t) throw new InvalidInputError('missing target');
      t.attrs.delete(mut.name.toLowerCase());
    } else if (mut.op === 'setId') {
      const t = this.nodeMap.get(mut.target);
      if (!t) throw new InvalidInputError('missing target');
      t.domId = mut.value;
    } else if (mut.op === 'appendChild') {
      const p = this.nodeMap.get(mut.parent);
      if (!p) throw new InvalidInputError('missing parent');
      p.children.push(buildDom(mut.node, p, this.nodeMap));
    } else if (mut.op === 'removeNode') {
      const t = this.nodeMap.get(mut.target);
      if (!t || !t.parent) throw new InvalidInputError('bad remove');
      const idx = t.parent.children.indexOf(t);
      if (idx >= 0) t.parent.children.splice(idx, 1);
      this.nodeMap.delete(t.id);
    } else {
      throw new InvalidInputError('unknown op');
    }
    // Full-tree brute-force recomputation on every mutation
    const rec = this.recomputeAll();
    return { recomputed: rec, total_nodes: this.nodeMap.size };
  }

  digest() {
    const h = createHash('sha256');
    const st = [this.root];
    while (st.length) {
      const n = st.pop();
      h.update(`${n.id}=`);
      for (const k of Object.keys(n.style)) h.update(`${k}:${n.style[k]};`);
      h.update('\n');
      for (let i = n.children.length - 1; i >= 0; i -= 1) st.push(n.children[i]);
    }
    return h.digest('hex').slice(0, 16);
  }
}

export function runCase(spec) {
  if (!spec || typeof spec.css !== 'string' || !spec.dom) throw new InvalidInputError('bad spec');
  const eng = new BasicEngine(spec.css, spec.dom);
  const queries = spec.queries || [];
  const snap = () => {
    const o = {};
    for (const q of queries) {
      const n = eng.nodeMap.get(q);
      if (!n) throw new InvalidInputError('missing query');
      o[q] = { ...n.style };
    }
    return o;
  };
  const initial_styles = snap();
  const mutation_steps = [];
  let sum = 0;
  for (const mut of spec.mutations || []) {
    const st = eng.applyMutation(mut);
    mutation_steps.push({ recomputed: st.recomputed, total_nodes: st.total_nodes, digest: eng.digest() });
    sum += st.total_nodes ? st.recomputed / st.total_nodes : 0;
  }
  const final_styles = snap();
  return {
    initial_styles,
    final_styles,
    final_digest: eng.digest(),
    mutation_steps,
    avg_recompute_ratio: mutation_steps.length ? Math.round((sum / mutation_steps.length) * 1e6) / 1e6 : 0,
  };
}

export function runBench() {
  return {
    ok: false,
    nodes: 3001,
    rules: 400,
    mutations: 300,
    verified_checkpoints: 0,
    avg_recompute_ratio: 1.0,
    final_digest: '0000000000000000',
    seconds: 0.001,
  };
}
