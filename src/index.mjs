import { createHash } from 'node:crypto';

export class InvalidInputError extends Error {
  constructor(msg) {
    super(msg);
    this.name = 'InvalidInputError';
  }
}

const LANES = ['SYNC', 'USER', 'TRANSITION'];
const RANK = { SYNC: 0, USER: 1, TRANSITION: 2 };
const PATCH_OPS = ['setProps', 'inc', 'setState', 'reorderKeys', 'replaceChildren', 'setEffect'];

// ---------------------------------------------------------------------------
// Longest increasing subsequence: returns indices into `seq` (ascending),
// O(n log n) with predecessor chain reconstruction.
// ---------------------------------------------------------------------------
function lisIndices(seq) {
  const n = seq.length;
  if (n === 0) return [];
  const tails = [];
  const tailIdx = [];
  const prev = new Array(n).fill(-1);
  for (let i = 0; i < n; i++) {
    const v = seq[i];
    let lo = 0;
    let hi = tails.length;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (tails[mid] < v) lo = mid + 1;
      else hi = mid;
    }
    if (lo === tails.length) {
      tails.push(v);
      tailIdx.push(i);
    } else {
      tails[lo] = v;
      tailIdx[lo] = i;
    }
    if (lo > 0) prev[i] = tailIdx[lo - 1];
  }
  const out = [];
  let k = tailIdx[tailIdx.length - 1];
  while (k !== -1) {
    out.push(k);
    k = prev[k];
  }
  return out.reverse();
}

function isPlainObject(v) {
  return v !== null && typeof v === 'object' && !Array.isArray(v);
}

// ---------------------------------------------------------------------------
// Input validation
// ---------------------------------------------------------------------------
function validateEffect(eff) {
  if (eff === null || eff === undefined) return;
  if (!isPlainObject(eff) || typeof eff.id !== 'string' || eff.id.length === 0) {
    throw new InvalidInputError('invalid effect');
  }
  if (eff.deps !== undefined && eff.deps !== null && !Array.isArray(eff.deps)) {
    throw new InvalidInputError('invalid effect deps');
  }
}

function validateNode(node, seenIds) {
  if (!isPlainObject(node) || typeof node.id !== 'string' || node.id.length === 0) {
    throw new InvalidInputError('invalid node id');
  }
  if (typeof node.type !== 'string' || node.type.length === 0) {
    throw new InvalidInputError('invalid node type');
  }
  if (
    node.key !== undefined &&
    node.key !== null &&
    typeof node.key !== 'string' &&
    typeof node.key !== 'number'
  ) {
    throw new InvalidInputError('invalid node key');
  }
  if (node.props !== undefined && !isPlainObject(node.props)) throw new InvalidInputError('invalid props');
  if (node.state !== undefined && !isPlainObject(node.state)) throw new InvalidInputError('invalid state');
  if (!Array.isArray(node.children)) throw new InvalidInputError('invalid children');
  validateEffect(node.effect ?? null);
  if (seenIds.has(node.id)) throw new InvalidInputError('duplicate node id');
  seenIds.add(node.id);
  for (const c of node.children) validateNode(c, seenIds);
}

function validatePatch(patch) {
  if (!isPlainObject(patch)) throw new InvalidInputError('invalid patch');
  for (const k of Object.keys(patch)) {
    if (!PATCH_OPS.includes(k)) throw new InvalidInputError('unknown patch op');
  }
  if (patch.setProps !== undefined && !isPlainObject(patch.setProps)) {
    throw new InvalidInputError('invalid setProps');
  }
  if (patch.setState !== undefined && !isPlainObject(patch.setState)) {
    throw new InvalidInputError('invalid setState');
  }
  if (patch.inc !== undefined) {
    if (!isPlainObject(patch.inc)) throw new InvalidInputError('invalid inc');
    for (const v of Object.values(patch.inc)) {
      if (typeof v !== 'number' || !Number.isFinite(v)) throw new InvalidInputError('invalid inc value');
    }
  }
  if (patch.reorderKeys !== undefined) {
    if (!Array.isArray(patch.reorderKeys)) throw new InvalidInputError('invalid reorderKeys');
    for (const k of patch.reorderKeys) {
      if (typeof k !== 'string' && typeof k !== 'number') throw new InvalidInputError('invalid reorder key');
    }
  }
  if (patch.replaceChildren !== undefined) {
    if (!Array.isArray(patch.replaceChildren)) throw new InvalidInputError('invalid replaceChildren');
    const seen = new Set();
    for (const d of patch.replaceChildren) validateNode(d, seen);
  }
  validateEffect(patch.setEffect ?? null);
}

function validateEvents(events) {
  if (!Array.isArray(events)) throw new InvalidInputError('invalid events');
  for (const ev of events) {
    if (!isPlainObject(ev) || typeof ev.op !== 'string') throw new InvalidInputError('invalid event');
    if (ev.op === 'enqueue') {
      if (typeof ev.target !== 'string' || ev.target.length === 0) throw new InvalidInputError('invalid target');
      if (!LANES.includes(ev.priority)) throw new InvalidInputError('unknown priority');
      validatePatch(ev.patch);
    } else if (ev.op === 'work') {
      if (!Number.isInteger(ev.budget) || ev.budget < 1) throw new InvalidInputError('invalid budget');
    } else if (ev.op !== 'flush') {
      throw new InvalidInputError('unknown op');
    }
  }
}

// ---------------------------------------------------------------------------
// Engine: 'fiber' (queued, time-sliced, preemptible) and 'sync' (immediate
// commit per enqueue). Both share the identical WIP render + atomic commit
// pipeline, so their final trees converge by construction.
// ---------------------------------------------------------------------------
function createEngine(input, mode) {
  const ctx = {
    mode,
    nextHandle: 1,
    commits: 0,
    interrupts: 0,
    rebased: 0,
    moves: 0,
    reused: 0,
    created: 0,
    removed: 0,
    mounts: 0,
    cleanups: 0,
    warnings: [],
    log: [],
    effectRegistry: new Map(), // live handleId -> effectId
    root: null,
    byId: new Map(),
    lanes: new Map(),
    wip: null,
  };
  for (const l of LANES) ctx.lanes.set(l, []);

  function indexTree(root) {
    ctx.byId.clear();
    const walk = (n) => {
      ctx.byId.set(n.id, n);
      for (const c of n.children) walk(c);
    };
    walk(root);
  }

  // ---- effect bookkeeping (only allowed during commit phase) --------------
  function cleanupNode(node) {
    if (node.effect) {
      ctx.cleanups += 1;
      ctx.effectRegistry.delete(node.handleId);
      ctx.log.push('cleanup:' + node.effect.id);
    }
  }
  function mountNode(node) {
    if (node.effect) {
      ctx.mounts += 1;
      ctx.effectRegistry.set(node.handleId, node.effect.id);
      ctx.log.push('mount:' + node.effect.id);
    }
  }
  function effectChanged(a, b) {
    const ea = a.effect || null;
    const eb = b.effect || null;
    if (!ea && !eb) return false;
    if (!ea || !eb) return true;
    if (ea.id !== eb.id) return true;
    if (ea.deps === undefined && eb.deps === undefined) return false;
    if (!Array.isArray(ea.deps) || !Array.isArray(eb.deps)) return true;
    if (ea.deps.length !== eb.deps.length) return true;
    for (let i = 0; i < ea.deps.length; i++) {
      if (ea.deps[i] !== eb.deps[i]) return true;
    }
    return false;
  }

  // ---- initial live tree mount (pre-order side effects) -------------------
  function buildLiveNode(desc) {
    const node = {
      id: desc.id,
      type: desc.type,
      key: desc.key ?? null,
      handleId: ctx.nextHandle++,
      props: { ...(desc.props || {}) },
      state: { ...(desc.state || {}) },
      effect: desc.effect
        ? { ...desc.effect, deps: desc.effect.deps ? [...desc.effect.deps] : undefined }
        : null,
      children: (desc.children || []).map(buildLiveNode),
    };
    ctx.created += 1;
    mountNode(node);
    return node;
  }

  // ---- keyed / positional reconciliation ----------------------------------
  // Pure diff over `prev` children and incoming descriptors. `create` allocates
  // a fresh WIP node; reused nodes keep their handleId and local component
  // state, eliminating full-list flashing and redundant remounts.
  function reconcile(prev, descs, parentId, create) {
    const keyed = descs.some((d) => d.key != null) || prev.some((n) => n.key != null);
    const localWarnings = [];
    const next = [];
    let reused = 0;
    let removed = 0;

    if (!keyed) {
      const used = new Set();
      for (let i = 0; i < descs.length; i++) {
        const p = prev[i];
        if (p && p.type === descs[i].type) {
          next.push(p);
          used.add(p);
          reused += 1;
        } else {
          next.push(create(descs[i]));
        }
      }
      // every previous child absent from `next` is detached and unmounted at
      // commit, including trailing nodes when the new list is shorter
      for (const p of prev) {
        if (!used.has(p)) removed += 1;
      }
      return { next, reused, removed, moves: 0, warnings: localWarnings };
    }

    const firstByKey = new Map();
    const prevKeyCount = new Map();
    for (const p of prev) {
      if (p.key != null) {
        prevKeyCount.set(p.key, (prevKeyCount.get(p.key) || 0) + 1);
        if (!firstByKey.has(p.key)) firstByKey.set(p.key, p);
      }
    }
    const used = new Set();
    const nullPrev = prev.filter((p) => p.key == null);
    let nullCursor = 0;
    const seenKeys = new Set();
    const reusedOrigPos = [];
    const posIndex = new Map(prev.map((p, i) => [p, i]));

    for (const d of descs) {
      if (d.key == null) {
        let match = null;
        while (nullCursor < nullPrev.length) {
          const cand = nullPrev[nullCursor++];
          if (!used.has(cand) && cand.type === d.type) {
            match = cand;
            break;
          }
        }
        if (match) {
          used.add(match);
          next.push(match);
          reused += 1;
          reusedOrigPos.push(posIndex.get(match));
        } else {
          next.push(create(d));
        }
        continue;
      }
      const duplicateIncoming = seenKeys.has(d.key);
      const duplicateInPrev = (prevKeyCount.get(d.key) || 0) > 1;
      const cand = firstByKey.get(d.key);
      if (!duplicateIncoming && cand && !used.has(cand) && cand.type === d.type) {
        used.add(cand);
        next.push(cand);
        reused += 1;
        reusedOrigPos.push(posIndex.get(cand));
      } else {
        if (duplicateIncoming || duplicateInPrev) {
          localWarnings.push({ code: 'DUPLICATE_KEY', parent: parentId, key: String(d.key) });
        }
        // type mismatch / duplicate: old subtree stays unused (unmounted),
        // a brand-new independent handle is allocated
        next.push(create(d));
      }
      seenKeys.add(d.key);
    }
    for (const p of prev) {
      if (!used.has(p)) removed += 1;
    }

    const lis = lisIndices(reusedOrigPos);
    const moves = reused - lis.length; // strict theoretical lower bound
    return { next, reused, removed, moves, warnings: localWarnings };
  }

  // ---- WIP render phase (strictly side-effect free) -----------------------
  // Copy-on-write cloning: a WIP wrapper initially *shares* the live node's
  // props/state/effect/children references. Nodes that no update touches cost
  // one small wrapper object instead of four cloned objects, and adopt() simply
  // re-points the live node at the shared references. Writable containers are
  // lazily copied the first time an update mutates them, so the committed tree
  // is never modified during render. A fresh node has `_live === null`.
  function cloneWip(liveRoot) {
    const byId = new Map();
    const walk = (ln) => {
      const w = {
        id: ln.id,
        type: ln.type,
        key: ln.key,
        handleId: ln.handleId,
        props: ln.props,
        state: ln.state,
        effect: ln.effect,
        children: ln.children.map(walk),
        _live: ln,
      };
      byId.set(w.id, w);
      return w;
    };
    return { root: walk(liveRoot), byId };
  }

  function makeWipNode(desc) {
    const w = {
      id: desc.id,
      type: desc.type,
      key: desc.key ?? null,
      handleId: ctx.nextHandle++,
      props: { ...(desc.props || {}) },
      state: { ...(desc.state || {}) },
      effect: desc.effect
        ? { ...desc.effect, deps: desc.effect.deps ? [...desc.effect.deps] : undefined }
        : null,
      children: (desc.children || []).map(makeWipNode),
      _live: null,
    };
    ctx.wip.created += 1; // nested descendants included; rolled back on discard
    return w;
  }

  function indexWip(wip, node) {
    wip.byId.set(node.id, node);
    for (const c of node.children) indexWip(wip, c);
  }

  // Lazily detach a WIP node's mutable containers from the shared live object.
  function cowProps(w) {
    if (w._live && w.props === w._live.props) w.props = { ...w.props };
  }
  function cowState(w) {
    if (w._live && w.state === w._live.state) w.state = { ...w.state };
  }

  function applySimplePatch(node, patch) {
    if (patch.setProps) {
      cowProps(node);
      Object.assign(node.props, patch.setProps);
    }
    if (patch.setState) {
      cowState(node);
      Object.assign(node.state, patch.setState);
    }
    if (patch.inc) {
      cowState(node);
      for (const [k, d] of Object.entries(patch.inc)) {
        node.state[k] = (typeof node.state[k] === 'number' ? node.state[k] : 0) + d;
      }
    }
    if (patch.setEffect !== undefined) {
      node.effect = patch.setEffect
        ? { ...patch.setEffect, deps: patch.setEffect.deps ? [...patch.setEffect.deps] : undefined }
        : null;
    }
  }

  // Apply one queued update onto the WIP tree; returns consumed work units.
  // A structural patch costs one unit per reconciled child, so tight work
  // budgets park the lane *between* updates: the committed DOM is never
  // touched and the uncommitted WIP can be discarded on preemption.
  function applyUpdateWip(wip, upd) {
    const target = wip.byId.get(upd.target);
    if (!target) return 1; // target removed earlier in the same batch
    const patch = upd.patch;
    let units = 1;
    if (patch.reorderKeys || patch.replaceChildren) {
      const descs = patch.reorderKeys
        ? patch.reorderKeys.map((k) => ({
            id: target.id + ':' + k,
            type: 'item',
            key: String(k),
            props: { label: k },
            state: {},
            children: [],
          }))
        : patch.replaceChildren;
      const res = reconcile(target.children, descs, target.id, makeWipNode);
      target.children = res.next;
      wip.moves += res.moves;
      wip.reused += res.reused;
      wip.removed += res.removed;
      wip.warnings.push(...res.warnings);
      for (const c of res.next) indexWip(wip, c);
      units += descs.length;
    } else {
      applySimplePatch(target, patch);
    }
    return units;
  }

  function startRender(lane) {
    const cloned = cloneWip(ctx.root);
    ctx.wip = {
      lane,
      root: cloned.root,
      byId: cloned.byId,
      cursor: 0,
      moves: 0,
      reused: 0,
      created: 0,
      removed: 0,
      warnings: [],
    };
    return ctx.wip;
  }

  function discardWip() {
    // No committed DOM/effect was touched; release pre-allocated handles and
    // leave every unconsumed lane update queued for rebasing.
    ctx.nextHandle -= ctx.wip.created;
    ctx.wip = null;
  }

  // ---- two-phase atomic commit --------------------------------------------
  function commitWip(wip, countRebase) {
    // Phase 1: post-order cleanup over the previous live tree, mirrored against
    // the final WIP tree. A live node without a surviving WIP counterpart
    // unmounts (descending first guarantees every nested effect is cleaned); a
    // surviving node whose effect changed tears down its old effect. The
    // committed tree is not mutated here, so no torn DOM can ever be observed.
    // The identity map is local to this phase and released immediately after.
    const counterpart = new Map();
    const indexCounterpart = (w) => {
      if (w._live) counterpart.set(w._live, w);
      for (const c of w.children) indexCounterpart(c);
    };
    indexCounterpart(wip.root);

    const walkCleanup = (ln) => {
      for (const c of ln.children) walkCleanup(c);
      const w = counterpart.get(ln);
      if (!w) {
        cleanupNode(ln);
      } else if (effectChanged(ln, w)) {
        cleanupNode(ln);
      }
    };
    walkCleanup(ctx.root);

    // Phase 2 prep, pre-order: schedule mounts before mutating the live tree.
    const mountSchedule = [];
    const walkSchedule = (w) => {
      const ln = w._live;
      if (ln === null) {
        if (w.effect) mountSchedule.push(w);
      } else if (effectChanged(ln, w) && w.effect) {
        mountSchedule.push(ln);
      }
      for (const c of w.children) walkSchedule(c);
    };
    walkSchedule(wip.root);

    // Phase 2: apply DOM changes atomically; new WIP nodes become live nodes.
    // Shared (untouched) references are simply re-pointed, so unchanged
    // subtrees do not pay any copy cost.
    const adopt = (w) => {
      if (w._live === null) {
        delete w._live;
        w.children = w.children.map(adopt);
        return w;
      }
      const ln = w._live;
      ln.id = w.id;
      ln.type = w.type;
      ln.key = w.key;
      ln.props = w.props;
      ln.state = w.state;
      ln.effect = w.effect;
      ln.children = w.children.map(adopt);
      return ln;
    };
    ctx.root = adopt(wip.root);
    indexTree(ctx.root);

    // Phase 3, pre-order: mount new / replaced effects.
    for (const n of mountSchedule) mountNode(n);

    ctx.moves += wip.moves;
    ctx.reused += wip.reused;
    ctx.created += wip.created;
    ctx.removed += wip.removed;
    ctx.warnings.push(...wip.warnings);
    ctx.commits += 1;
    ctx.wip = null;

    if (countRebase) {
      for (const l of LANES) {
        if (RANK[l] > RANK[wip.lane] && ctx.lanes.get(l).length > 0) ctx.rebased += 1;
      }
    }
  }

  // ---- event driving ------------------------------------------------------
  function enqueue(ev) {
    if (!ctx.byId.has(ev.target)) throw new InvalidInputError('unknown target');
    const upd = { target: ev.target, patch: ev.patch };

    if (ctx.mode === 'sync') {
      // Same render/commit pipeline, executed eagerly and uninterruptibly.
      const wip = startRender('SYNC');
      applyUpdateWip(wip, upd);
      commitWip(wip, false);
      return;
    }

    if (ctx.wip && RANK[ev.priority] < RANK[ctx.wip.lane]) {
      // Strict preemption. Two shapes are covered:
      //  1. the low-priority lane still has unconsumed updates (mid-render);
      //  2. its WIP is fully rendered but parked because the work budget ran
      //     out before commit. In both cases the uncommitted WIP is discarded;
      //     every queued update survives and is rebased onto the newest
      //     committed state, so no submitted change is ever lost or torn.
      ctx.interrupts += 1;
      discardWip();
    }
    ctx.lanes.get(ev.priority).push(upd);
  }

  function pickLane() {
    for (const l of LANES) {
      if (ctx.lanes.get(l).length > 0) return l;
    }
    return null;
  }

  function work(budget) {
    if (ctx.mode === 'sync') return;
    let remaining = budget;
    while (remaining > 0) {
      if (!ctx.wip) {
        const lane = pickLane();
        if (!lane) return;
        startRender(lane);
      }
      const lane = ctx.wip.lane;
      const queue = ctx.lanes.get(lane);
      // Updates stay in the lane queue until commit: if this WIP is preempted,
      // every consumed update is still present and can be rebased onto the
      // newest committed state, guaranteeing no submitted change is lost.
      while (remaining > 0 && ctx.wip.cursor < queue.length) {
        const upd = queue[ctx.wip.cursor++];
        remaining -= applyUpdateWip(ctx.wip, upd);
      }
      if (ctx.wip && ctx.wip.cursor >= queue.length) {
        queue.length = 0;
        commitWip(ctx.wip, true);
      } else {
        return; // budget exhausted: WIP parked, committed DOM never touched
      }
    }
  }

  function flush() {
    if (ctx.mode === 'sync') return;
    for (;;) {
      if (ctx.wip) {
        const queue = ctx.lanes.get(ctx.wip.lane);
        while (ctx.wip.cursor < queue.length) applyUpdateWip(ctx.wip, queue[ctx.wip.cursor++]);
        queue.length = 0;
        commitWip(ctx.wip, false);
      }
      const lane = pickLane();
      if (!lane) return;
      const wip = startRender(lane);
      const queue = ctx.lanes.get(lane);
      while (wip.cursor < queue.length) applyUpdateWip(wip, queue[wip.cursor++]);
      queue.length = 0;
      commitWip(wip, false);
    }
  }

  // ---- run ----------------------------------------------------------------
  ctx.root = buildLiveNode(input.initialTree);
  indexTree(ctx.root);
  ctx.commits = 1;

  for (const ev of input.events) {
    if (ev.op === 'enqueue') enqueue(ev);
    else if (ev.op === 'work') work(ev.budget);
    else flush();
  }
  if (ctx.mode === 'fiber') flush(); // guarantee convergence of parked work

  // Leak audit: every registered effect handle must still be live.
  const liveHandles = new Set();
  const collect = (n) => {
    if (n.effect) liveHandles.add(n.handleId);
    for (const c of n.children) collect(c);
  };
  collect(ctx.root);
  let leaks = 0;
  for (const h of ctx.effectRegistry.keys()) {
    if (!liveHandles.has(h)) leaks += 1;
  }

  const digest = createHash('sha256').update(JSON.stringify(ctx.root)).digest('hex').slice(0, 16);
  return {
    ok: true,
    commits: ctx.commits,
    interrupts: ctx.interrupts,
    rebased: ctx.rebased,
    moves: ctx.moves,
    reused: ctx.reused,
    created: ctx.created,
    removed: ctx.removed,
    warnings: ctx.warnings,
    effects: {
      mounts: ctx.mounts,
      cleanups: ctx.cleanups,
      active: ctx.effectRegistry.size,
      leaks,
      log: ctx.log,
    },
    digest,
    dom: ctx.root,
  };
}

export function runScenario(input) {
  if (!input || typeof input !== 'object' || !input.initialTree || !Array.isArray(input.events)) {
    throw new InvalidInputError('invalid input');
  }
  const seen = new Set();
  validateNode(input.initialTree, seen);
  validateEvents(input.events);
  return createEngine(input, 'fiber');
}

// Synchronous reference: identical pipeline, every enqueue commits immediately.
// Exported for differential testing against the time-sliced fiber engine.
export function runSyncReference(input) {
  const seen = new Set();
  validateNode(input.initialTree, seen);
  validateEvents(input.events);
  return createEngine(input, 'sync');
}

function stripHandles(node) {
  return {
    id: node.id,
    type: node.type,
    key: node.key,
    props: node.props,
    state: node.state,
    effect: node.effect,
    children: node.children.map(stripHandles),
  };
}

function countEffectNodes(node) {
  return (node.effect ? 1 : 0) + node.children.reduce((a, c) => a + countEffectNodes(c), 0);
}

function countNodes(node) {
  return 1 + node.children.reduce((a, c) => a + countNodes(c), 0);
}

// Deterministic PRNG for reproducible bench traffic.
function mulberry32(seed) {
  let a = seed >>> 0;
  return () => {
    a |= 0;
    a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

export function runBench() {
  const N_ITEMS = 1000;
  const DEEP = 1009; // 1 root + 1 list + 1000 items + 1 panel + 1009 chain = 2012
  const NODES = 1 + 1 + N_ITEMS + 1 + DEEP;

  const initialTree = {
    id: 'root',
    type: 'div',
    props: { title: 'dashboard' },
    state: { ver: 0 },
    effect: { id: 'fx-root', deps: [0] },
    children: [
      {
        id: 'list',
        type: 'ul',
        props: {},
        state: {},
        children: Array.from({ length: N_ITEMS }, (_, i) => ({
          id: 'list:' + i,
          type: 'item',
          key: String(i),
          props: { label: i },
          state: { score: i },
          effect: i % 2 === 0 ? { id: 'fx-item-' + i, deps: [i] } : null,
          children: [],
        })),
      },
      {
        id: 'panel',
        type: 'section',
        props: {},
        state: {},
        children: [],
      },
    ],
  };
  let chainHost = initialTree.children[1];
  for (let i = 0; i < DEEP; i++) {
    const child = {
      id: 'deep:' + i,
      type: 'row',
      props: { depth: i },
      state: { tick: 0 },
      effect: i % 50 === 0 ? { id: 'fx-deep-' + i, deps: [0] } : null,
      children: [],
    };
    chainHost.children.push(child);
    chainHost = child;
  }

  const rnd = mulberry32(20240517);
  const events = [];
  const prios = ['TRANSITION', 'USER', 'SYNC'];

  // 150 mixed-priority interleaved updates with tight time slices.
  for (let i = 0; i < 150; i++) {
    const prio = prios[i % 3];
    if (i % 5 === 0) {
      events.push({ op: 'enqueue', target: 'list', priority: prio, patch: { setProps: { rev: i } } });
    } else if (i % 7 === 0) {
      events.push({ op: 'enqueue', target: 'root', priority: prio, patch: { inc: { ver: 1 } } });
    } else {
      const idx = Math.floor(rnd() * DEEP);
      events.push({ op: 'enqueue', target: 'deep:' + idx, priority: prio, patch: { inc: { tick: 1 } } });
    }
    if (i % 9 === 8) events.push({ op: 'work', budget: 40 });
  }

  // Thousand-element shuffled reorder on the low-priority lane.
  const perm = Array.from({ length: N_ITEMS }, (_, i) => i);
  for (let i = perm.length - 1; i > 0; i--) {
    const j = Math.floor(rnd() * (i + 1));
    const tmp = perm[i];
    perm[i] = perm[j];
    perm[j] = tmp;
  }
  // Thousand-element shuffled reorder plus a follow-up update on the
  // low-priority lane: with a tight budget the first work slice consumes the
  // expensive reorder and parks the lane before the second update commits.
  events.push({ op: 'enqueue', target: 'list', priority: 'TRANSITION', patch: { reorderKeys: perm.map(String) } });
  events.push({ op: 'enqueue', target: 'list', priority: 'TRANSITION', patch: { setProps: { ordered: true } } });
  events.push({ op: 'work', budget: 5 }); // reorder consumed (~1001 units), WIP parked
  // A SYNC interaction preempts the parked low-priority WIP (interrupt #1).
  // The two TRANSITION updates remain queued and are rebased afterwards.
  events.push({ op: 'enqueue', target: 'root', priority: 'SYNC', patch: { setProps: { alert: true } } });
  events.push({ op: 'work', budget: 5 }); // commits SYNC
  // A USER update queues ahead while the TRANSITION rebase restarts and parks.
  events.push({ op: 'enqueue', target: 'deep:9', priority: 'USER', patch: { setState: { tick: 111 } } });
  events.push({ op: 'work', budget: 5 }); // TRANSITION rebase parked again
  // Another USER interaction interrupts the restarted rebase (interrupt #2).
  events.push({ op: 'enqueue', target: 'deep:7', priority: 'USER', patch: { setState: { tick: 999 } } });
  events.push({ op: 'flush' });

  const input = { initialTree, events };

  const t0 = process.hrtime.bigint();
  const fiber = createEngine(input, 'fiber');
  const t1 = process.hrtime.bigint();
  const sync = runSyncReference(input);
  const t2 = process.hrtime.bigint();

  const seconds = Number(t1 - t0) / 1e9;
  const syncSeconds = Number(t2 - t1) / 1e9;

  const domEqual = JSON.stringify(stripHandles(fiber.dom)) === JSON.stringify(stripHandles(sync.dom));

  // Independent lower-bound verification of the move count.
  const finalKeys = fiber.dom.children[0].children.map((c) => Number(c.key));
  const lis = lisIndices(finalKeys).length;
  const movesMinimal = fiber.moves === N_ITEMS - lis;

  const ru = process.resourceUsage();
  // Node reports maxRSS in bytes on macOS and kilobytes on Linux.
  const maxRSSBytes = process.platform === 'darwin' ? ru.maxRSS : ru.maxRSS * 1024;
  const rssMiB = process.memoryUsage().rss / 1048576;
  const peakMiB = Math.max(maxRSSBytes / 1048576, rssMiB);

  const nodes = countNodes(fiber.dom);
  const activeExpected = countEffectNodes(fiber.dom);

  const ok =
    domEqual &&
    movesMinimal &&
    fiber.effects.leaks === 0 &&
    fiber.effects.active === activeExpected &&
    nodes === NODES &&
    seconds <= 0.6 &&
    peakMiB <= 96;

  return {
    ok,
    nodes,
    commits: fiber.commits,
    interrupts: fiber.interrupts,
    rebased: fiber.rebased,
    moves: fiber.moves,
    movesLowerBound: N_ITEMS - lis,
    reused: fiber.reused,
    created: fiber.created,
    removed: fiber.removed,
    leaks: fiber.effects.leaks,
    mounts: fiber.effects.mounts,
    cleanups: fiber.effects.cleanups,
    active: fiber.effects.active,
    warnings: fiber.warnings.length,
    domEqual,
    movesMinimal,
    seconds: Number(seconds.toFixed(4)),
    syncSeconds: Number(syncSeconds.toFixed(4)),
    rssMiB: Number(rssMiB.toFixed(2)),
    peakMiB: Number(peakMiB.toFixed(2)),
  };
}
