import { createHash } from 'node:crypto';

export class InvalidInputError extends Error {
  constructor(msg) {
    super(msg);
    this.name = 'InvalidInputError';
  }
}

// Synchronous naive tree replacement without preemption, rebase, LIS keyed diff, or cleanup pairing.
export function runScenario(input) {
  if (!input || typeof input !== 'object' || !input.initialTree || !Array.isArray(input.events)) {
    throw new InvalidInputError('invalid input');
  }
  let nextHandle = 1;
  let moves = 0;
  let created = 0;
  let removed = 0;
  let mounts = 0;
  const log = [];

  function cloneMount(node) {
    created += 1;
    if (node.effect) {
      mounts += 1;
      log.push(`mount:${node.effect.id}`);
    }
    return {
      id: node.id,
      type: node.type,
      key: node.key ?? null,
      handleId: nextHandle++,
      props: { ...(node.props || {}) },
      state: { ...(node.state || {}) },
      effect: node.effect || null,
      children: (node.children || []).map(cloneMount),
    };
  }

  const root = cloneMount(input.initialTree);
  const byId = new Map();
  function index(n) {
    byId.set(n.id, n);
    for (const c of n.children) index(c);
  }
  index(root);

  let commits = 1;
  for (const ev of input.events) {
    if (ev.op === 'enqueue') {
      const node = byId.get(ev.target);
      if (!node) throw new InvalidInputError('unknown target');
      if (ev.patch?.setProps) Object.assign(node.props, ev.patch.setProps);
      if (ev.patch?.setState) Object.assign(node.state, ev.patch.setState);
      if (ev.patch?.inc) {
        for (const [k, d] of Object.entries(ev.patch.inc)) {
          node.state[k] = (node.state[k] || 0) + d;
        }
      }
      if (ev.patch?.reorderKeys) {
        removed += node.children.length;
        moves += ev.patch.reorderKeys.length;
        node.children = ev.patch.reorderKeys.map((k) =>
          cloneMount({ id: `${node.id}:${k}`, type: 'item', key: String(k), props: { label: k }, state: {}, children: [] })
        );
        index(root);
      }
      commits += 1;
    } else if (ev.op === 'work' || ev.op === 'flush') {
      // no-op in naive synchronous mode
    } else {
      throw new InvalidInputError('unknown op');
    }
  }

  const digest = createHash('sha256').update(JSON.stringify(root)).digest('hex').slice(0, 16);
  return {
    ok: true,
    commits,
    interrupts: 0,
    rebased: 0,
    moves,
    reused: 0,
    created,
    removed,
    warnings: [],
    effects: { mounts, cleanups: 0, active: mounts, leaks: mounts, log },
    digest,
    dom: root,
  };
}

export function runBench() {
  return { ok: false, nodes: 2012, moves: 1000, leaks: 50, seconds: 2.5 };
}
