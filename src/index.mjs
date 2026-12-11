import fs from 'node:fs';

const FNV_OFFSET = 14695981039346656037n;
const FNV_PRIME = 1099511628211n;
const MASK64 = 0xffffffffffffffffn;

function fnv1a64Hex(str) {
  let h = FNV_OFFSET;
  const buf = Buffer.from(str, 'utf8');
  for (let i = 0; i < buf.length; i++) {
    h ^= BigInt(buf[i]);
    h = (h * FNV_PRIME) & MASK64;
  }
  return h.toString(16).padStart(16, '0');
}

const STANDARD_PROPS = {
  color: { initial: 'black', inherited: true },
  'font-size': { initial: '16px', inherited: true },
  'line-height': { initial: '1.5', inherited: true },
  'font-weight': { initial: '400', inherited: true },
  'text-align': { initial: 'left', inherited: true },
  visibility: { initial: 'visible', inherited: true },
  background: { initial: 'transparent', inherited: false },
  display: { initial: 'block', inherited: false },
  margin: { initial: '0px', inherited: false },
  padding: { initial: '0px', inherited: false },
  border: { initial: 'none', inherited: false },
  opacity: { initial: '1', inherited: false },
  'z-index': { initial: 'auto', inherited: false },
};
const PROP_NAMES = Object.keys(STANDARD_PROPS).sort();

function cmpSpec(a, b) {
  if (a[0] !== b[0]) return a[0] - b[0];
  if (a[1] !== b[1]) return a[1] - b[1];
  return a[2] - b[2];
}

function addSpec(a, b) {
  return [a[0] + b[0], a[1] + b[1], a[2] + b[2]];
}

function maxSpec(specs) {
  let best = [0, 0, 0];
  for (const s of specs) {
    if (cmpSpec(s, best) > 0) best = s;
  }
  return best;
}

// Strict recursive-descent CSS selector parser
class SelectorParser {
  constructor(src) {
    this.s = src;
    this.i = 0;
  }

  ws() {
    let saw = false;
    while (this.i < this.s.length && /\s/.test(this.s[this.i])) {
      this.i++;
      saw = true;
    }
    return saw;
  }

  ident() {
    const start = this.i;
    while (this.i < this.s.length && /[A-Za-z0-9_-]/.test(this.s[this.i])) this.i++;
    if (this.i === start) return null;
    return this.s.slice(start, this.i);
  }

  parseList() {
    this.ws();
    const list = [];
    const first = this.parseComplex();
    if (!first) return null;
    list.push(first);
    while (true) {
      this.ws();
      if (this.i < this.s.length && this.s[this.i] === ',') {
        this.i++;
        this.ws();
        const nxt = this.parseComplex();
        if (!nxt) return null;
        list.push(nxt);
      } else {
        break;
      }
    }
    return list;
  }

  parseComplex() {
    const first = this.parseCompound();
    if (!first) return null;
    const parts = [{ comb: null, compound: first }];
    while (true) {
      const save = this.i;
      const hadWs = this.ws();
      if (this.i >= this.s.length || this.s[this.i] === ',' || this.s[this.i] === ')') {
        this.i = save;
        break;
      }
      let comb = null;
      const ch = this.s[this.i];
      if (ch === '>' || ch === '+' || ch === '~') {
        comb = ch;
        this.i++;
        this.ws();
      } else if (hadWs) {
        comb = ' ';
      } else {
        return null;
      }
      const nextComp = this.parseCompound();
      if (!nextComp) return null;
      parts.push({ comb, compound: nextComp });
    }
    let spec = [0, 0, 0];
    for (const p of parts) spec = addSpec(spec, p.compound.spec);
    return { parts, spec };
  }

  parseCompound() {
    let tag = null;
    let id = null;
    const classes = [];
    const attrs = [];
    const pseudos = [];
    let spec = [0, 0, 0];
    let any = false;

    if (this.i < this.s.length) {
      if (this.s[this.i] === '*') {
        tag = '*';
        this.i++;
        any = true;
      } else if (/[A-Za-z]/.test(this.s[this.i])) {
        tag = this.ident().toLowerCase();
        spec = addSpec(spec, [0, 0, 1]);
        any = true;
      }
    }

    while (this.i < this.s.length) {
      const ch = this.s[this.i];
      if (ch === '#') {
        this.i++;
        const name = this.ident();
        if (!name) return null;
        if (id !== null && id !== name) id = '__IMPOSSIBLE__';
        else id = name;
        spec = addSpec(spec, [1, 0, 0]);
        any = true;
      } else if (ch === '.') {
        this.i++;
        const cls = this.ident();
        if (!cls) return null;
        classes.push(cls);
        spec = addSpec(spec, [0, 1, 0]);
        any = true;
      } else if (ch === '[') {
        this.i++;
        this.ws();
        const attrName = this.ident();
        if (!attrName) return null;
        this.ws();
        let op = null;
        let val = null;
        if (this.s[this.i] !== ']') {
          if (this.s[this.i] === '=') {
            op = '=';
            this.i++;
          } else if (this.i + 1 < this.s.length && this.s[this.i + 1] === '=' && '^$*'.includes(this.s[this.i])) {
            op = this.s.slice(this.i, this.i + 2);
            this.i += 2;
          } else {
            return null;
          }
          this.ws();
          if (this.s[this.i] === '"' || this.s[this.i] === "'") {
            const q = this.s[this.i++];
            const st = this.i;
            while (this.i < this.s.length && this.s[this.i] !== q) this.i++;
            if (this.i >= this.s.length) return null;
            val = this.s.slice(st, this.i++);
          } else {
            const st = this.i;
            while (this.i < this.s.length && /[A-Za-z0-9_-]/.test(this.s[this.i])) this.i++;
            if (this.i === st) return null;
            val = this.s.slice(st, this.i);
          }
          this.ws();
        }
        if (this.s[this.i] !== ']') return null;
        this.i++;
        attrs.push({ name: attrName, op, val });
        spec = addSpec(spec, [0, 1, 0]);
        any = true;
      } else if (ch === ':') {
        this.i++;
        const pname = this.ident();
        if (!pname) return null;
        const low = pname.toLowerCase();
        if (low === 'first-child' || low === 'last-child' || low === 'empty') {
          pseudos.push({ type: low });
          spec = addSpec(spec, [0, 1, 0]);
          any = true;
        } else if (low === 'is' || low === 'where' || low === 'not') {
          if (this.s[this.i] !== '(') return null;
          this.i++;
          const argList = this.parseList();
          if (!argList || argList.length === 0) return null;
          this.ws();
          if (this.s[this.i] !== ')') return null;
          this.i++;
          pseudos.push({ type: low, list: argList });
          if (low === 'where') {
            // :where() contributes ZERO specificity no matter how complex its args are.
            spec = addSpec(spec, [0, 0, 0]);
          } else {
            // :is()/:not() take the single highest-specificity argument branch;
            // branches must never be summed.
            spec = addSpec(spec, maxSpec(argList.map((sel) => sel.spec)));
          }
          any = true;
        } else {
          return null;
        }
      } else {
        break;
      }
    }
    if (!any) return null;
    return { tag, id, classes, attrs, pseudos, spec };
  }
}

function parseSelectorList(str) {
  if (typeof str !== 'string' || !str.trim()) return null;
  const p = new SelectorParser(str);
  const list = p.parseList();
  p.ws();
  if (!list || p.i !== str.length) return null;
  return list;
}

function matchCompound(node, comp) {
  if (comp.tag && comp.tag !== '*' && node.tag !== comp.tag) return false;
  if (comp.id !== null && node.id !== comp.id) return false;
  for (const c of comp.classes) {
    if (!node.classSet.has(c)) return false;
  }
  for (const a of comp.attrs) {
    if (!(a.name in node.attrs)) return false;
    if (a.op !== null) {
      const actual = toAttrString(node.attrs[a.name]);
      if (a.op === '=' && actual !== a.val) return false;
      if (a.op === '^=' && !actual.startsWith(a.val)) return false;
      if (a.op === '$=' && !actual.endsWith(a.val)) return false;
      if (a.op === '*=' && !actual.includes(a.val)) return false;
    }
  }
  for (const ps of comp.pseudos) {
    if (ps.type === 'first-child' && node.childIndex !== 0) return false;
    if (ps.type === 'last-child' && node.childIndex !== node.siblingCount - 1) return false;
    if (ps.type === 'empty' && node.children.length !== 0) return false;
    if (ps.type === 'is' || ps.type === 'where') {
      if (!ps.list.some((sel) => matchComplex(node, sel))) return false;
    }
    if (ps.type === 'not') {
      if (ps.list.some((sel) => matchComplex(node, sel))) return false;
    }
  }
  return true;
}

function matchComplexAt(node, parts, idx) {
  if (!matchCompound(node, parts[idx].compound)) return false;
  if (idx === 0) return true;
  const comb = parts[idx].comb;
  if (comb === '>') {
    return node.parent !== null && matchComplexAt(node.parent, parts, idx - 1);
  }
  if (comb === ' ') {
    let cur = node.parent;
    while (cur !== null) {
      if (matchComplexAt(cur, parts, idx - 1)) return true;
      cur = cur.parent;
    }
    return false;
  }
  if (comb === '+') {
    return node.prevSibling !== null && matchComplexAt(node.prevSibling, parts, idx - 1);
  }
  if (comb === '~') {
    let cur = node.prevSibling;
    while (cur !== null) {
      if (matchComplexAt(cur, parts, idx - 1)) return true;
      cur = cur.prevSibling;
    }
    return false;
  }
  return false;
}

function matchComplex(node, sel) {
  return matchComplexAt(node, sel.parts, sel.parts.length - 1);
}

// Cascade comparator: returns >0 if candidate A beats B
function compareCandidate(a, b) {
  // 1. Important beats normal
  if (a.important !== b.important) return a.important ? 1 : -1;
  // 2. Inline beats stylesheet rules within same importance bucket
  if (a.inline !== b.inline) return a.inline ? 1 : -1;
  // 3. Layer priority. layerRank: 0..L-1 for named layers in first-declaration
  //    order (the first declared layer is rank 0), Infinity for unlayered styles.
  if (!a.inline && a.layerRank !== b.layerRank) {
    if (!a.important) {
      // Normal declarations: unlayered (Infinity) outranks every named layer; among
      // named layers the later-declared / higher-rank layer wins.
      return a.layerRank > b.layerRank ? 1 : -1;
    }
    // Important declarations use the REVERSED layer order: the first-declared
    // (lowest-rank) named layer's !important beats later layers' !important, and
    // every named layer's !important beats unlayered !important (Infinity is the
    // lowest bucket here).
    return a.layerRank < b.layerRank ? 1 : -1;
  }
  // 4. Specificity
  const sc = cmpSpec(a.spec, b.spec);
  if (sc !== 0) return sc;
  // 5. Source declaration order
  return a.order - b.order;
}

// Parse top-level comma inside var(...) balancing nested parentheses
function parseVarCall(str, startIdx) {
  // str starts with "var(" at startIdx
  let depth = 1;
  let i = startIdx + 4;
  let commaIdx = -1;
  while (i < str.length && depth > 0) {
    const ch = str[i];
    if (ch === '(') depth++;
    else if (ch === ')') {
      depth--;
      if (depth === 0) break;
    } else if (ch === ',' && commaIdx < 0) {
      commaIdx = i;
    }
    i++;
  }
  if (depth !== 0) return null;
  const endIdx = i; // index of matching ')'
  const innerStart = startIdx + 4;
  const varName = (commaIdx < 0 ? str.slice(innerStart, endIdx) : str.slice(innerStart, commaIdx)).trim();
  if (!varName.startsWith('--') || varName.length < 3 || /\s/.test(varName)) return null;
  const fallback = commaIdx < 0 ? null : str.slice(commaIdx + 1, endIdx).trim();
  return { varName, fallback, endIdx };
}

const INVALID_SENTINEL = Symbol('IACVT');

// Expand every var() call in `input` using `lookup(name)` which returns either a
// resolved string or INVALID_SENTINEL. Lazy fallback semantics are preserved: when
// the primary custom property is valid the fallback text is never evaluated; when
// it is undefined/guaranteed-invalid the fallback is expanded instead.
//
// The traversal uses an explicit heap stack (frames) instead of recursive calls, so
// deeply nested fallbacks and very long custom-property reference chains cannot
// exhaust the call stack.
function expandVars(input, lookup) {
  if (typeof input !== 'string') return INVALID_SENTINEL;
  if (!input.includes('var(')) return input;
  const rootFrame = { s: input, i: 0, out: [], parentOut: null };
  const stack = [rootFrame];
  while (stack.length > 0) {
    const frame = stack[stack.length - 1];
    let childPushed = false;
    while (frame.i < frame.s.length) {
      const idx = frame.s.indexOf('var(', frame.i);
      if (idx < 0) {
        frame.out.push(frame.s.slice(frame.i));
        frame.i = frame.s.length;
        break;
      }
      if (idx > frame.i) frame.out.push(frame.s.slice(frame.i, idx));
      const call = parseVarCall(frame.s, idx);
      if (!call) return INVALID_SENTINEL;
      frame.i = call.endIdx + 1;
      const resolved = lookup(call.varName);
      if (resolved !== INVALID_SENTINEL && resolved !== undefined && resolved !== null) {
        frame.out.push(resolved);
        continue;
      }
      if (call.fallback === null) return INVALID_SENTINEL;
      // Expand the fallback in a child frame; its joined result is appended to the
      // parent frame's output when the child completes.
      stack.push({ s: call.fallback, i: 0, out: [], parentOut: frame.out });
      childPushed = true;
      break;
    }
    if (childPushed) continue;
    const text = frame.out.join('');
    stack.pop();
    if (frame.parentOut) {
      frame.parentOut.push(text);
    } else {
      return text.trim();
    }
  }
  return INVALID_SENTINEL;
}

// Collect every custom-property name referenced by a raw value, including names
// nested inside var() fallbacks. Iterative (stack-safe).
function collectVarNames(value) {
  const names = new Set();
  const work = [value];
  while (work.length > 0) {
    const s = work.pop();
    let i = 0;
    while (i < s.length) {
      const idx = s.indexOf('var(', i);
      if (idx < 0) break;
      const call = parseVarCall(s, idx);
      if (!call) break;
      names.add(call.varName);
      if (call.fallback !== null) work.push(call.fallback);
      i = call.endIdx + 1;
    }
  }
  return names;
}

// Iterative Kosaraju SCC over the custom-property reference graph.
// A node set that forms an SCC of size > 1, or a single node with a self edge, is a
// reference cycle; every member of such SCC is marked guaranteed-invalid.
// Returns { cyclic: Set<name>, cycleCount: number of cyclic SCCs }.
function findCustomCycles(namesIterable, deps) {
  const nodes = [...namesIterable];
  const index = new Map(nodes.map((n, i) => [n, i]));
  const adj = nodes.map(() => []);
  const radj = nodes.map(() => []);
  for (const u of nodes) {
    for (const v of deps.get(u) || []) {
      const vi = index.get(v);
      if (vi !== undefined) {
        adj[index.get(u)].push(vi);
        radj[vi].push(index.get(u));
      }
    }
  }

  // First pass: DFS on the forward graph to obtain finish order (explicit stack).
  const seen = new Uint8Array(nodes.length);
  const order = [];
  for (let start = 0; start < nodes.length; start++) {
    if (seen[start]) continue;
    seen[start] = 1;
    const st = [{ v: start, next: 0 }];
    while (st.length > 0) {
      const fr = st[st.length - 1];
      if (fr.next < adj[fr.v].length) {
        const w = adj[fr.v][fr.next++];
        if (!seen[w]) {
          seen[w] = 1;
          st.push({ v: w, next: 0 });
        }
      } else {
        order.push(fr.v);
        st.pop();
      }
    }
  }

  // Second pass: DFS on the reversed graph in reverse finish order.
  const comp = new Int32Array(nodes.length).fill(-1);
  const compMembers = [];
  let compCount = 0;
  for (let k = order.length - 1; k >= 0; k--) {
    const start = order[k];
    if (comp[start] !== -1) continue;
    comp[start] = compCount;
    const members = [start];
    const st = [start];
    while (st.length > 0) {
      const v = st.pop();
      for (const w of radj[v]) {
        if (comp[w] === -1) {
          comp[w] = compCount;
          members.push(w);
          st.push(w);
        }
      }
    }
    compMembers.push(members);
    compCount++;
  }

  const cyclic = new Set();
  let cycleCount = 0;
  for (const members of compMembers) {
    let isCycle = members.length > 1;
    if (!isCycle) {
      const u = members[0];
      isCycle = adj[u].some((w) => w === u); // --x: var(--x)
    }
    if (isCycle) {
      cycleCount++;
      for (const u of members) cyclic.add(nodes[u]);
    }
  }
  return { cyclic, cycleCount };
}

// Resolve all custom properties effective on a single node.
// rawCustom maps each effective custom name to its raw token string (parent's
// already-resolved/inherited values seeded first, then this node's cascade winners
// and CSS-wide keywords applied by the caller).
// Returns { clean: Map<name, resolvedString>, cycles: number of cycles found }.
function resolveNodeCustomProps(rawCustom) {
  const deps = new Map();
  for (const [name, raw] of rawCustom) {
    deps.set(name, collectVarNames(raw));
  }
  const { cyclic, cycleCount } = findCustomCycles(rawCustom.keys(), deps);

  const resolved = new Map(); // name -> string | INVALID_SENTINEL
  for (const name of cyclic) resolved.set(name, INVALID_SENTINEL);

  // Topological order of the non-cyclic subgraph. Edges u -> v mean "u references
  // v", so Kahn's referrer-first order is reversed before evaluation so that every
  // dependency is resolved before its referrer.
  const locals = [...rawCustom.keys()].filter((n) => !cyclic.has(n));
  const localSet = new Set(locals);
  const indeg = new Map(locals.map((n) => [n, 0]));
  const outEdges = new Map(locals.map((n) => [n, []]));
  for (const u of locals) {
    for (const v of deps.get(u) || []) {
      if (localSet.has(v)) {
        indeg.set(v, indeg.get(v) + 1);
        outEdges.get(u).push(v);
      }
    }
  }
  const queue = locals.filter((n) => indeg.get(n) === 0);
  const topo = [];
  while (queue.length > 0) {
    const u = queue.shift();
    topo.push(u);
    for (const v of outEdges.get(u)) {
      const d = indeg.get(v) - 1;
      indeg.set(v, d);
      if (d === 0) queue.push(v);
    }
  }
  // The SCC pass removed every cycle, so Kahn must order every local node; this
  // append is only a defensive guard against unexpected graph shapes.
  for (const u of locals) {
    if (!topo.includes(u)) topo.push(u);
  }

  const lookup = (name) => (resolved.has(name) ? resolved.get(name) : INVALID_SENTINEL);
  for (const name of topo.reverse()) {
    if (resolved.has(name)) continue;
    const expanded = expandVars(rawCustom.get(name), lookup);
    resolved.set(name, expanded === INVALID_SENTINEL ? INVALID_SENTINEL : expanded);
  }

  const clean = new Map();
  for (const [name, value] of resolved) {
    if (value !== INVALID_SENTINEL) clean.set(name, value);
  }
  return { clean, cycles: cycleCount };
}

function toAttrString(v) {
  if (v === null || v === undefined) return '';
  try {
    return String(v);
  } catch {
    return '';
  }
}

function buildTree(raw, parent, childIndex, siblingCount, allNodes) {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
  if (typeof raw.tag !== 'string' || !raw.tag.trim()) return null;
  if (raw.classes !== undefined && raw.classes !== null) {
    if (!Array.isArray(raw.classes) || raw.classes.some((c) => typeof c !== 'string')) return null;
  }
  if (raw.attrs !== undefined && raw.attrs !== null) {
    if (typeof raw.attrs !== 'object' || Array.isArray(raw.attrs)) return null;
  }
  if (raw.children !== undefined && !Array.isArray(raw.children)) return null;
  if (raw.inline !== undefined) {
    if (!Array.isArray(raw.inline)) return null;
    for (const d of raw.inline) {
      if (!d || typeof d !== 'object' || Array.isArray(d)) return null;
      if (typeof d.prop !== 'string' || !d.prop || typeof d.value !== 'string') return null;
    }
  }
  const node = {
    tag: raw.tag.toLowerCase(),
    id: typeof raw.id === 'string' && raw.id ? raw.id : null,
    classes: Array.isArray(raw.classes) ? raw.classes.slice() : [],
    classSet: new Set(Array.isArray(raw.classes) ? raw.classes : []),
    attrs: raw.attrs && typeof raw.attrs === 'object' && !Array.isArray(raw.attrs) ? raw.attrs : {},
    inline: Array.isArray(raw.inline) ? raw.inline : [],
    parent,
    childIndex,
    siblingCount,
    prevSibling: null,
    children: [],
    computed: null,
    customResolved: null,
  };
  allNodes.push(node);
  const rawKids = Array.isArray(raw.children) ? raw.children : [];
  for (let k = 0; k < rawKids.length; k++) {
    const kid = buildTree(rawKids[k], node, k, rawKids.length, allNodes);
    if (!kid) return null;
    if (k > 0) kid.prevSibling = node.children[k - 1];
    node.children.push(kid);
  }
  return node;
}

function computeStylesDocument(doc) {
  if (!doc || typeof doc !== 'object' || Array.isArray(doc)) return null;
  if (!Array.isArray(doc.rules) || !doc.tree) return null;

  const layerMap = new Map();
  if (doc.layerOrder !== undefined) {
    if (!Array.isArray(doc.layerOrder)) return null;
    for (const ln of doc.layerOrder) {
      if (typeof ln !== 'string' || !ln) return null;
      if (!layerMap.has(ln)) layerMap.set(ln, layerMap.size);
    }
  }

  const parsedRules = [];
  let declOrder = 0;
  for (const r of doc.rules) {
    if (!r || typeof r !== 'object' || typeof r.selector !== 'string' || !Array.isArray(r.decls)) return null;
    const sels = parseSelectorList(r.selector);
    if (!sels) return null;
    let layerRank = Infinity;
    if (r.layer !== null && r.layer !== undefined) {
      if (typeof r.layer !== 'string' || !r.layer) return null;
      if (!layerMap.has(r.layer)) layerMap.set(r.layer, layerMap.size);
      layerRank = layerMap.get(r.layer);
    }
    const decls = [];
    for (const d of r.decls) {
      if (!d || typeof d.prop !== 'string' || !d.prop || typeof d.value !== 'string') return null;
      decls.push({
        prop: d.prop.startsWith('--') ? d.prop : d.prop.toLowerCase(),
        value: d.value.trim(),
        important: Boolean(d.important),
        order: declOrder++,
      });
    }
    parsedRules.push({ sels, layerRank, decls });
  }

  const allNodes = [];
  const root = buildTree(doc.tree, null, 0, 1, allNodes);
  if (!root) return null;

  let cyclesDetected = 0;

  function processNode(node) {
    const winners = new Map(); // prop -> candidate

    function offer(prop, cand) {
      const prev = winners.get(prop);
      if (!prev || compareCandidate(cand, prev) > 0) {
        winners.set(prop, cand);
      }
    }

    // Match stylesheet rules
    for (const rule of parsedRules) {
      let bestSpec = null;
      for (const sel of rule.sels) {
        if (matchComplex(node, sel)) {
          if (bestSpec === null || cmpSpec(sel.spec, bestSpec) > 0) {
            bestSpec = sel.spec;
          }
        }
      }
      if (bestSpec !== null) {
        for (const d of rule.decls) {
          offer(d.prop, {
            value: d.value,
            important: d.important,
            inline: false,
            layerRank: rule.layerRank,
            spec: bestSpec,
            order: d.order,
          });
        }
      }
    }

    // Inline declarations (inline structure was validated while building the tree)
    for (let k = 0; k < node.inline.length; k++) {
      const d = node.inline[k];
      const prop = d.prop.startsWith('--') ? d.prop : d.prop.toLowerCase();
      offer(prop, {
        value: d.value.trim(),
        important: Boolean(d.important),
        inline: true,
        layerRank: Infinity,
        spec: [0, 0, 0],
        order: declOrder + k,
      });
    }

    // Seed custom properties from the parent's already-resolved computed values,
    // because custom properties inherit. Parent variables that were guaranteed-
    // invalid (cycles) are absent here; a reference to them then takes its fallback
    // or triggers IACVT exactly like a missing custom property.
    const rawCustom = new Map();
    if (node.parent && node.parent.customResolved) {
      for (const [k, v] of node.parent.customResolved.entries()) {
        rawCustom.set(k, v);
      }
    }
    for (const [prop, cand] of winners.entries()) {
      if (!prop.startsWith('--')) continue;
      const kw = cand.value.trim().toLowerCase();
      if (kw === 'initial') {
        // The initial value of an unregistered custom property is the
        // guaranteed-invalid value.
        rawCustom.delete(prop);
      } else if (kw === 'inherit' || kw === 'unset') {
        // Custom properties are inherited by default, so keep the parent value seeded
        // above (unset on an inherited property equals inherit).
      } else {
        rawCustom.set(prop, cand.value);
      }
    }

    // Cycle-safe custom property evaluation: rings are detected up front over the
    // full reference graph and every ring member becomes guaranteed-invalid; the
    // remaining DAG is evaluated dependency-first without recursive traversal.
    const { clean: cleanCustom, cycles } = resolveNodeCustomProps(rawCustom);
    cyclesDetected += cycles;
    node.customResolved = cleanCustom;

    // Resolve the documented standard properties: inheritance, CSS-wide keywords
    // evaluated against the node's own semantics, and IACVT fallback after a failed
    // var() substitution.
    const comp = {};
    const customLookup = (vn) => (cleanCustom.has(vn) ? cleanCustom.get(vn) : INVALID_SENTINEL);
    for (const prop of PROP_NAMES) {
      const meta = STANDARD_PROPS[prop];
      const parentComputed = node.parent ? node.parent.computed[prop] : meta.initial;
      const win = winners.get(prop);
      if (!win) {
        comp[prop] = meta.inherited ? parentComputed : meta.initial;
        continue;
      }
      const rawV = win.value;
      const kw = rawV.trim().toLowerCase();
      if (kw === 'initial') {
        comp[prop] = meta.initial;
      } else if (kw === 'inherit') {
        // Explicit inherit always takes the parent computed value (root -> initial),
        // even for properties that are not inherited by default.
        comp[prop] = parentComputed;
      } else if (kw === 'unset') {
        // Inherited properties behave as inherit; non-inherited as initial.
        comp[prop] = meta.inherited ? parentComputed : meta.initial;
      } else {
        const sub = expandVars(rawV, customLookup);
        if (sub === INVALID_SENTINEL || sub === '') {
          // Computed-value invalidation (IACVT): inherited properties fall back to
          // the parent computed value (root uses the initial value); non-inherited
          // properties fall back to their initial value.
          comp[prop] = meta.inherited ? parentComputed : meta.initial;
        } else {
          comp[prop] = sub;
        }
      }
    }
    node.computed = comp;

    for (const kid of node.children) processNode(kid);
  }

  processNode(root);

  const computedById = {};
  const chkParts = [];
  for (let idx = 0; idx < allNodes.length; idx++) {
    const nd = allNodes[idx];
    const key = nd.id || `#${idx}`;
    if (nd.id) computedById[nd.id] = nd.computed;
    chkParts.push(key + ':' + PROP_NAMES.map((p) => nd.computed[p]).join(','));
  }

  return {
    op: 'compute',
    ok: true,
    node_count: allNodes.length,
    rule_count: parsedRules.length,
    cycles_detected: cyclesDetected,
    computed: computedById,
    checksum: fnv1a64Hex(chkParts.join('\n')),
  };
}

// Public entry point. Validation failures and any unexpected runtime condition are
// reported as null so the CLI can emit the canonical {"ok":false,"error":"INVALID"}
// protocol instead of crashing; valid (including cyclic) documents always resolve.
export function computeStyles(doc) {
  try {
    return computeStylesDocument(doc);
  } catch {
    return null;
  }
}

function runBench() {
  const t0 = process.hrtime.bigint();
  const layers = ['reset', 'tokens', 'base', 'components', 'theme', 'overrides'];
  const rules = [
    // Explicit invariant test rules embedded in the 300-rule sheet
    { layer: 'reset', selector: '#probe_imp', decls: [{ prop: 'color', value: 'crimson', important: true }] },
    { layer: 'overrides', selector: '#probe_imp.hi', decls: [{ prop: 'color', value: 'navy', important: true }] },
    { layer: null, selector: '#probe_imp.hi', decls: [{ prop: 'color', value: 'green', important: true }] },
    { layer: 'theme', selector: ':where(#probe_spec, .x) span', decls: [{ prop: 'font-weight', value: '700', important: false }] },
    { layer: 'theme', selector: 'span', decls: [{ prop: 'font-weight', value: '500', important: false }] },
    { layer: 'theme', selector: '#probe_var', decls: [
      { prop: '--cycA', value: 'var(--cycB)', important: false },
      { prop: '--cycB', value: 'var(--cycA)', important: false },
      { prop: 'color', value: 'var(--cycA, var(--missing, teal))', important: false },
    ] },
  ];

  // Fill up to 300 deterministic rules across layers, :is(), :where(), :not(), combinators
  const tags = ['div', 'section', 'article', 'p', 'span'];
  for (let i = rules.length; i < 300; i++) {
    const layer = (i % 7 === 0) ? null : layers[i % layers.length];
    const cls = `c${i % 25}`;
    const tag = tags[i % tags.length];
    const sel = (i % 4 === 0)
      ? `:where(.${cls}) > ${tag}`
      : (i % 4 === 1)
        ? `:is(.${cls}, .alt${i % 10}) ${tag}:not(.muted)`
        : (i % 4 === 2)
          ? `div.${cls} > ${tag}`
          : `${tag}.${cls}`;
    rules.push({
      layer,
      selector: sel,
      decls: [
        { prop: '--accent', value: `rgb(${(i * 17) % 255}, ${(i * 31) % 255}, 128)`, important: false },
        { prop: 'color', value: i % 5 === 0 ? 'var(--accent, black)' : `color_${i % 16}`, important: i % 29 === 0 },
        { prop: 'padding', value: `${(i % 4) * 4}px`, important: false },
      ],
    });
  }

  // Build deterministic 2000-node tree
  const root = {
    tag: 'div', id: 'root', classes: [],
    children: [
      { tag: 'p', id: 'probe_imp', classes: ['hi'], children: [] },
      { tag: 'div', id: 'probe_spec', classes: ['x'], children: [{ tag: 'span', id: 'probe_spec_s', children: [] }] },
      { tag: 'div', id: 'probe_var', classes: [], children: [] },
    ],
  };
  let count = 5;
  const sections = [];
  for (let s = 0; s < 40 && count < 2000; s++) {
    const sec = { tag: 'section', id: `sec_${s}`, classes: [`c${s % 25}`], children: [] };
    root.children.push(sec);
    sections.push(sec);
    count++;
  }
  let sIdx = 0;
  while (count < 2000) {
    const parent = sections[sIdx % sections.length];
    const card = { tag: 'div', id: count < 200 ? `n_${count}` : undefined, classes: [`c${count % 25}`], children: [] };
    parent.children.push(card);
    count++;
    if (count < 2000) {
      card.children.push({ tag: 'span', classes: [`c${(count * 3) % 25}`], children: [] });
      count++;
    }
    if (count < 2000) {
      card.children.push({ tag: 'p', classes: [`c${(count * 5) % 25}`], children: [] });
      count++;
    }
    sIdx++;
  }

  const doc = { layerOrder: layers, rules, tree: root };
  const res = computeStyles(doc);
  // Full second recomputation on the same snapshot: the engine must be deterministic
  // and produce an identical checksum on consecutive full recalculations.
  const res2 = computeStyles(doc);
  const stable = Boolean(
    res && res2 &&
    res2.checksum === res.checksum &&
    res2.node_count === res.node_count &&
    res2.rule_count === res.rule_count &&
    res2.cycles_detected === res.cycles_detected,
  );
  const invOk = Boolean(
    res &&
    stable &&
    res.node_count === 2000 &&
    res.rule_count === 300 &&
    res.cycles_detected >= 1 &&
    res.computed.probe_imp.color === 'crimson' &&
    res.computed.probe_spec_s['font-weight'] === '500' &&
    res.computed.probe_var.color === 'teal',
  );
  const seconds = Number(process.hrtime.bigint() - t0) / 1e9;
  const peakRss = process.memoryUsage().rss;
  process.stdout.write(JSON.stringify({
    ok: invOk,
    nodes: res ? res.node_count : 0,
    rules: res ? res.rule_count : 0,
    invariants_ok: invOk,
    checksum: res ? res.checksum : '0000000000000000',
    seconds: Number(seconds.toFixed(6)),
    peak_rss_bytes: peakRss,
  }) + '\n');
  return invOk ? 0 : 1;
}

function invalid() {
  process.stdout.write('{"ok":false,"error":"INVALID"}\n');
  return 1;
}

export function runCli(argv) {
  try {
    if (argv.length === 1 && argv[0] === 'bench') {
      return runBench();
    }
    if (argv.length === 2 && argv[0] === 'compute') {
      let doc;
      try {
        doc = JSON.parse(fs.readFileSync(argv[1], 'utf8'));
      } catch {
        return invalid();
      }
      const res = computeStyles(doc);
      if (!res) return invalid();
      process.stdout.write(JSON.stringify(res) + '\n');
      return 0;
    }
    return invalid();
  } catch {
    // Any unexpected engine/runtime failure must still answer with the canonical
    // error protocol instead of crashing with a stack trace.
    return invalid();
  }
}
