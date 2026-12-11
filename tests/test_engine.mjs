// Hermetic unit + state-machine tests for trafficmesh.
// The engine is exercised through an in-memory transport that emulates the
// upstream behavior model (delay / failRate / failOnFirst / connection errors),
// so these tests need no TCP bind and run in any environment.
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

import { validateScenario, InvalidInput } from '../src/protocol.mjs';
import { MeshEngine, sha16 } from '../src/engine.mjs';
import { buildBenchScenario, benchMethodFor } from '../src/runtime.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const BIN = path.join(ROOT, 'bin', 'trafficmesh.mjs');
const NODE = process.execPath;

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/** Mock transport mirroring the real upstream server behavior contract. */
class MockTransport {
  constructor({ connectFail = new Set(), delayJitter = 0 } = {}) {
    this.calls = [];
    this.connectFail = connectFail;
    this.delayJitter = delayJitter;
    this.closed = [];
  }

  async startUpstream(node) {
    node._firstClaimed = 0;
    node.active = 0;
    node.maxActive = 0;
  }

  async startGateway() {
    return { port: 0, server: { close(cb) { cb?.(); }, closeAllConnections() {} } };
  }

  async callUpstream(node, req) {
    this.calls.push({ id: node.spec.id, method: req.method });
    if (this.connectFail.has(node.spec.id)) {
      throw new Error(`mock connection error to ${node.spec.id}`);
    }
    const spec = node.spec;
    node.metrics.received += 1;
    node.active += 1;
    node.maxActive = Math.max(node.maxActive, node.active);

    let forced503 = false;
    if (spec.failOnFirst && node._firstClaimed < spec.failCount) {
      node._firstClaimed += 1;
      forced503 = true;
    }
    const delay = spec.delayMs + (this.delayJitter ? Math.floor(Math.random() * this.delayJitter) : 0);
    await sleep(delay);

    let status = 200;
    if (forced503) status = 503;
    else if (spec.failRate > 0 && Math.random() < spec.failRate) status = 503;
    if (req.method === 'POST') node.metrics.postReceived += 1;

    node.active -= 1;
    return {
      status,
      headers: { 'content-type': 'application/json' },
      body: Buffer.from(JSON.stringify({ upstream: spec.id, status })),
    };
  }

  async closeUpstream(node) {
    this.closed.push(node.spec.id);
    node.mockClosed = true;
  }

  async closeGateway() {}
}

function makeEngine(raw, options = {}) {
  const cfg = validateScenario(raw);
  const transport = options.transport || new MockTransport(options.transportOptions);
  const engine = new MeshEngine(cfg, {
    transport,
    methodFor: options.methodFor || (() => cfg.method),
  });
  return { cfg, transport, engine };
}

async function runMockLoad(engine, total, concurrency, methodFor) {
  const callClient = async ({ method }) => {
    await engine.processRequest({ method, url: '/traffic', headers: {}, body: Buffer.alloc(0) });
  };
  return engine.runLoad({
    total,
    concurrency,
    callClient,
    ...(methodFor ? { methodFor } : {}),
  });
}

const baseScenario = (overrides = {}) => ({
  upstreams: [
    { id: 'v1-a', version: 'v1', delayMs: 0, failRate: 0 },
    { id: 'v2-a', version: 'v2', delayMs: 0, failRate: 0 },
  ],
  weights: { v1: 1, v2: 1 },
  requests: 20,
  concurrency: 4,
  ...overrides,
});

// ---------------------------------------------------------------- validation

test('protocol accepts the documented baseline scenario', () => {
  const cfg = validateScenario({
    upstreams: [{ id: 'v1-a', version: 'v1', delayMs: 5, failRate: 0.0, failOnFirst: false }],
    weights: { v1: 1.0 },
    requests: 10,
    concurrency: 2,
  });
  assert.equal(cfg.method, 'GET');
  assert.equal(cfg.phases.length, 0);
  assert.equal(cfg.upstreams[0].failCount, 1);
});

test('protocol rejects every illegal configuration', () => {
  const bad = [
    null,
    [],
    'nope',
    {},
    { upstreams: [], weights: { v1: 1 }, requests: 1, concurrency: 1 },
    { upstreams: [{ version: 'v1', delayMs: 0, failRate: 0 }], weights: { v1: 1 }, requests: 1, concurrency: 1 },
    { upstreams: [{ id: 'a', version: '', delayMs: 0, failRate: 0 }], weights: { '': 1 }, requests: 1, concurrency: 1 },
    { upstreams: [
      { id: 'a', version: 'v1', delayMs: 0, failRate: 0 },
      { id: 'a', version: 'v1', delayMs: 0, failRate: 0 },
    ], weights: { v1: 1 }, requests: 1, concurrency: 1 },
    { upstreams: [{ id: 'a', version: 'v1', delayMs: -1, failRate: 0 }], weights: { v1: 1 }, requests: 1, concurrency: 1 },
    { upstreams: [{ id: 'a', version: 'v1', delayMs: 1.5, failRate: 0 }], weights: { v1: 1 }, requests: 1, concurrency: 1 },
    { upstreams: [{ id: 'a', version: 'v1', delayMs: 2001, failRate: 0 }], weights: { v1: 1 }, requests: 1, concurrency: 1 },
    { upstreams: [{ id: 'a', version: 'v1', delayMs: '1', failRate: 0 }], weights: { v1: 1 }, requests: 1, concurrency: 1 },
    { upstreams: [{ id: 'a', version: 'v1', delayMs: 0, failRate: -0.1 }], weights: { v1: 1 }, requests: 1, concurrency: 1 },
    { upstreams: [{ id: 'a', version: 'v1', delayMs: 0, failRate: 1.1 }], weights: { v1: 1 }, requests: 1, concurrency: 1 },
    { upstreams: [{ id: 'a', version: 'v1', delayMs: 0, failRate: 'x' }], weights: { v1: 1 }, requests: 1, concurrency: 1 },
    { upstreams: [{ id: 'a', version: 'v1', delayMs: 0, failRate: 0, failOnFirst: 'yes' }], weights: { v1: 1 }, requests: 1, concurrency: 1 },
    { upstreams: [{ id: 'a', version: 'v1', delayMs: 0, failRate: 0 }], weights: {}, requests: 1, concurrency: 1 },
    { upstreams: [{ id: 'a', version: 'v1', delayMs: 0, failRate: 0 }], weights: { v1: 0 }, requests: 1, concurrency: 1 },
    { upstreams: [{ id: 'a', version: 'v1', delayMs: 0, failRate: 0 }], weights: { v1: -0.5 }, requests: 1, concurrency: 1 },
    { upstreams: [{ id: 'a', version: 'v1', delayMs: 0, failRate: 0 }], weights: { v1: NaN }, requests: 1, concurrency: 1 },
    { upstreams: [{ id: 'a', version: 'v1', delayMs: 0, failRate: 0 }], weights: { ghost: 1 }, requests: 1, concurrency: 1 },
    { upstreams: [{ id: 'a', version: 'v1', delayMs: 0, failRate: 0 }], weights: { v1: 1 }, requests: 0, concurrency: 1 },
    { upstreams: [{ id: 'a', version: 'v1', delayMs: 0, failRate: 0 }], weights: { v1: 1 }, requests: 2001, concurrency: 1 },
    { upstreams: [{ id: 'a', version: 'v1', delayMs: 0, failRate: 0 }], weights: { v1: 1 }, requests: 1.5, concurrency: 1 },
    { upstreams: [{ id: 'a', version: 'v1', delayMs: 0, failRate: 0 }], weights: { v1: 1 }, requests: 1, concurrency: 0 },
    { upstreams: [{ id: 'a', version: 'v1', delayMs: 0, failRate: 0 }], weights: { v1: 1 }, requests: 1, concurrency: 65 },
    { upstreams: [{ id: 'a', version: 'v1', delayMs: 0, failRate: 0 }], weights: { v1: 1 }, requests: 1, concurrency: 1, method: 'PATCH' },
    { upstreams: [{ id: 'a', version: 'v1', delayMs: 0, failRate: 0 }], weights: { v1: 1 }, requests: 1, concurrency: 1, rollback: { canaryVersion: 'nope', minSamples: 1, errorRateThreshold: 0.5 } },
    { upstreams: [{ id: 'a', version: 'v1', delayMs: 0, failRate: 0 }], weights: { v1: 1 }, requests: 1, concurrency: 1, rollback: { canaryVersion: 'v1', minSamples: 0, errorRateThreshold: 0.5 } },
    { upstreams: [{ id: 'a', version: 'v1', delayMs: 0, failRate: 0 }], weights: { v1: 1 }, requests: 1, concurrency: 1, rollback: { canaryVersion: 'v1', minSamples: 1, errorRateThreshold: 0 } },
    { upstreams: [{ id: 'a', version: 'v1', delayMs: 0, failRate: 0 }], weights: { v1: 1 }, requests: 1, concurrency: 1, rollback: { canaryVersion: 'v1', minSamples: 1, errorRateThreshold: 1.1 } },
    { upstreams: [{ id: 'a', version: 'v1', delayMs: 0, failRate: 0 }], weights: { v1: 1 }, requests: 1, concurrency: 1, phases: 'nope' },
    { upstreams: [{ id: 'a', version: 'v1', delayMs: 0, failRate: 0 }], weights: { v1: 1 }, requests: 1, concurrency: 1, phases: [{ atRequest: 0, action: 'drain', upstreamId: 'a' }] },
    { upstreams: [{ id: 'a', version: 'v1', delayMs: 0, failRate: 0 }], weights: { v1: 1 }, requests: 1, concurrency: 1, phases: [{ atRequest: 1, action: 'frobnicate' }] },
    { upstreams: [{ id: 'a', version: 'v1', delayMs: 0, failRate: 0 }], weights: { v1: 1 }, requests: 1, concurrency: 1, phases: [{ atRequest: 1, action: 'drain', upstreamId: 'ghost' }] },
    { upstreams: [{ id: 'a', version: 'v1', delayMs: 0, failRate: 0 }], weights: { v1: 1 }, requests: 1, concurrency: 1, phases: [{ atRequest: 1, action: 'inject_fault', upstreamId: 'a', failRate: 2 }] },
    { upstreams: [{ id: 'a', version: 'v1', delayMs: 0, failRate: 0 }], weights: { v1: 1 }, requests: 1, concurrency: 1, phases: [{ atRequest: 1, action: 'set_weights', weights: { ghost: 1 } }] },
  ];
  for (const [i, candidate] of bad.entries()) {
    assert.throws(() => validateScenario(candidate), InvalidInput, `bad case #${i} should be rejected`);
  }
});

test('checksum is 16 lowercase hex and deterministic', () => {
  assert.match(sha16({ a: 1 }), /^[0-9a-f]{16}$/);
  assert.equal(sha16({ a: 1 }), sha16({ a: 1 }));
  assert.notEqual(sha16({ a: 1 }), sha16({ a: 2 }));
});

// ------------------------------------------------------------- routing

test('weighted routing follows configured proportions and round-robin instances', async () => {
  const raw = {
    upstreams: [
      { id: 'v1-a', version: 'v1', delayMs: 0, failRate: 0 },
      { id: 'v1-b', version: 'v1', delayMs: 0, failRate: 0 },
      { id: 'v2-a', version: 'v2', delayMs: 0, failRate: 0 },
    ],
    weights: { v1: 3, v2: 1 },
    requests: 400,
    concurrency: 16,
  };
  const { engine, transport } = makeEngine(raw);
  await engine.start();
  await runMockLoad(engine, 400, 16);
  await engine.shutdown();

  assert.equal(engine.versionHits.v1, 300);
  assert.equal(engine.versionHits.v2, 100);
  assert.equal(engine.upstreamHits['v1-a'], 150);
  assert.equal(engine.upstreamHits['v1-b'], 150);
  assert.equal(engine.upstreamHits['v2-a'], 100);
  assert.equal(transport.calls.length, 400);
  assert.equal(engine.counters.succeeded, 400);
  assert.equal(engine.counters.dropped, 0);
});

test('hot set_weights phase changes subsequent allocation', async () => {
  const raw = baseScenario({
    weights: { v1: 1, v2: 0 },
    requests: 80,
    concurrency: 8,
    phases: [{ atRequest: 20, action: 'set_weights', weights: { v1: 0, v2: 1 } }],
  });
  const { engine } = makeEngine(raw);
  await engine.start();
  await runMockLoad(engine, 80, 8);
  await engine.settlePhases();
  await engine.shutdown();
  // First 20 completions happen under v1-only; afterwards the map is replaced.
  assert.ok(engine.versionHits.v1 >= 20, `v1 hits ${engine.versionHits.v1}`);
  assert.ok(engine.versionHits.v2 > 0, 'v2 should receive traffic after hot switch');
  assert.equal(engine.counters.dropped, 0);
});

// --------------------------------------------------------------- drain

test('drain immediately stops scheduling and waits for in-flight requests', async () => {
  const raw = {
    upstreams: [{ id: 'old', version: 'v1', delayMs: 30, failRate: 0 }],
    weights: { v1: 1 },
    requests: 1,
    concurrency: 1,
  };
  const { engine, transport } = makeEngine(raw);
  await engine.start();

  // Six long requests already inside the old node.
  const inflight = Array.from({ length: 6 }, () =>
    engine.processRequest({ method: 'GET', url: '/', headers: {}, body: Buffer.alloc(0) }),
  );
  await sleep(2);
  const node = engine.nodes.get('old');
  assert.ok(node.inFlight >= 1, 'requests are in flight');

  const drainPromise = engine.drainNode('old');
  assert.equal(node.state, 'draining', 'marker is synchronous');
  assert.equal(engine.pickNode(), null, 'draining node is not schedulable');

  const outcomes = await Promise.all(inflight);
  for (const out of outcomes) assert.equal(out.status, 200, 'every in-flight request completes');
  const drainOutcome = await drainPromise;
  assert.equal(drainOutcome.clean, true);
  assert.equal(node.state, 'closed');
  assert.ok(transport.closed.includes('old'));
  assert.equal(node.hits, 6);

  // New requests find no schedulable upstream and get a deterministic 503.
  const after = await engine.processRequest({ method: 'GET', url: '/', headers: {}, body: Buffer.alloc(0) });
  assert.equal(after.status, 503);
  await engine.shutdown();
});

test('end-to-end drain phase yields clean drain with zero post-drain routing', async () => {
  const raw = {
    upstreams: [
      { id: 'old', version: 'v1', delayMs: 20, failRate: 0 },
      { id: 'new', version: 'v1', delayMs: 0, failRate: 0 },
    ],
    weights: { v1: 1 },
    requests: 60,
    concurrency: 16,
    phases: [{ atRequest: 5, action: 'drain', upstreamId: 'old' }],
  };
  const { engine } = makeEngine(raw);
  await engine.start();
  await runMockLoad(engine, 60, 16);
  await engine.settlePhases();
  const result = engine.buildSimulateResult();
  await engine.shutdown();

  assert.equal(result.drained_cleanly, true);
  assert.equal(result.post_drain_routed, 0);
  assert.equal(result.dropped, 0);
  assert.equal(result.succeeded, 60);
  assert.equal(result.failed_5xx, 0);
  assert.equal(engine.nodes.get('old').state, 'closed');
  assert.ok(engine.upstreamHits.old > 0);
  assert.ok(engine.upstreamHits.new > 0);
  // No retries in a healthy GET scenario => exactly one dispatch per request.
  assert.equal(transportCalls(engine), 60);
});

function transportCalls(engine) {
  return [...engine.nodes.values()].reduce((sum, n) => sum + n.hits, 0);
}

// ------------------------------------------------------------- rollback

test('canary sliding window trips auto rollback and sticks to stable version', async () => {
  const raw = {
    upstreams: [
      { id: 'v1-a', version: 'v1', delayMs: 0, failRate: 0 },
      { id: 'v2-a', version: 'v2', delayMs: 0, failRate: 1.0 },
    ],
    weights: { v1: 1, v2: 1 },
    rollback: { canaryVersion: 'v2', minSamples: 4, errorRateThreshold: 0.5 },
    requests: 24,
    concurrency: 1,
    method: 'POST', // writes never retry, keeping routing sequence exact
  };
  const { engine } = makeEngine(raw);
  await engine.start();
  await runMockLoad(engine, 24, 1);
  await engine.settlePhases();

  assert.equal(engine.rolledBack, true);
  assert.equal(engine.weights.get('v2'), 0);
  assert.equal(engine.effectiveWeights().get('v2'), 0);
  // Alternating 1:1 POSTs: exactly the first 4 v2 samples trip the window.
  assert.equal(engine.versionHits.v2, 4);
  assert.equal(engine.versionHits.v1, 20);
  assert.ok(engine.counters.failed5xx >= 4);
  assert.equal(engine.postNoDup, true);
  // After rollback every pick targets the stable version.
  for (let i = 0; i < 10; i++) assert.equal(engine.pickNode().spec.version, 'v1');

  const result = engine.buildSimulateResult();
  assert.equal(result.rolled_back, true);
  await engine.shutdown();
});

test('rollback does not trip below minSamples even at high error rate', async () => {
  const raw = {
    upstreams: [{ id: 'v2-a', version: 'v2', delayMs: 0, failRate: 1.0 }],
    weights: { v2: 1 },
    rollback: { canaryVersion: 'v2', minSamples: 100, errorRateThreshold: 0.25 },
    requests: 10,
    concurrency: 1,
    method: 'POST',
  };
  const { engine } = makeEngine(raw);
  await engine.start();
  await runMockLoad(engine, 10, 1);
  await engine.settlePhases();
  await engine.shutdown();
  assert.equal(engine.rolledBack, false);
});

// ------------------------------------------------- retry / idempotency

test('GET 503 fails over once to another healthy node and counts recovery', async () => {
  const raw = {
    upstreams: [
      { id: 'a', version: 'v1', delayMs: 0, failRate: 0, failOnFirst: true },
      { id: 'b', version: 'v1', delayMs: 0, failRate: 0 },
    ],
    weights: { v1: 1 },
    requests: 1,
    concurrency: 1,
  };
  const transport = new MockTransport();
  const { engine } = makeEngine(raw, { transport });
  await engine.start();
  const out = await engine.processRequest({ method: 'GET', url: '/', headers: {}, body: Buffer.alloc(0) });
  await engine.shutdown();

  assert.equal(out.status, 200);
  assert.equal(engine.counters.retriedRecovered, 1);
  assert.equal(engine.counters.succeeded, 1);
  assert.equal(engine.counters.failed5xx, 0);
  assert.equal(engine.upstreamHits.a, 1);
  assert.equal(engine.upstreamHits.b, 1);
  assert.deepEqual(transport.calls.map((c) => c.id), ['a', 'b']);
});

test('GET retry is limited to exactly one attempt and propagates 503 if failover fails', async () => {
  const raw = {
    upstreams: [
      { id: 'a', version: 'v1', delayMs: 0, failRate: 0, failOnFirst: true },
      { id: 'b', version: 'v1', delayMs: 0, failRate: 0, failOnFirst: true },
    ],
    weights: { v1: 1 },
    requests: 1,
    concurrency: 1,
  };
  const transport = new MockTransport();
  const { engine } = makeEngine(raw, { transport });
  await engine.start();
  const out = await engine.processRequest({ method: 'GET', url: '/', headers: {}, body: Buffer.alloc(0) });
  await engine.shutdown();

  assert.equal(out.status, 503);
  assert.equal(engine.counters.retriedRecovered, 0);
  assert.equal(engine.counters.failed5xx, 1);
  assert.deepEqual(transport.calls.map((c) => c.id), ['a', 'b'], 'at most one retry');
});

test('POST 503 is never retried and executes exactly once', async () => {
  const raw = {
    upstreams: [
      { id: 'a', version: 'v1', delayMs: 0, failRate: 0, failOnFirst: true },
      { id: 'b', version: 'v1', delayMs: 0, failRate: 0 },
    ],
    weights: { v1: 1 },
    requests: 1,
    concurrency: 1,
  };
  const transport = new MockTransport();
  const { engine } = makeEngine(raw, { transport });
  await engine.start();
  const out = await engine.processRequest({ method: 'POST', url: '/', headers: {}, body: Buffer.from('{}') });
  await engine.shutdown();

  assert.equal(out.status, 503, '503 transparently passed to caller');
  assert.equal(engine.counters.retriedRecovered, 0);
  assert.equal(engine.counters.failed5xx, 1);
  assert.deepEqual(transport.calls.map((c) => c.id), ['a']);
  assert.equal(engine.postNoDup, true);
});

test('GET connection error triggers one healthy failover; POST connection error does not', async () => {
  const getRaw = {
    upstreams: [
      { id: 'a', version: 'v1', delayMs: 0, failRate: 0 },
      { id: 'b', version: 'v1', delayMs: 0, failRate: 0 },
    ],
    weights: { v1: 1 },
    requests: 1,
    concurrency: 1,
  };
  const t1 = new MockTransport({ connectFail: new Set(['a']) });
  const e1 = makeEngine(getRaw, { transport: t1 }).engine;
  await e1.start();
  const outGet = await e1.processRequest({ method: 'GET', url: '/', headers: {}, body: Buffer.alloc(0) });
  await e1.shutdown();
  assert.equal(outGet.status, 200);
  assert.equal(e1.counters.retriedRecovered, 1);
  assert.deepEqual(t1.calls.map((c) => c.id), ['a', 'b']);

  const t2 = new MockTransport({ connectFail: new Set(['a']) });
  const e2 = makeEngine(getRaw, { transport: t2 }).engine;
  await e2.start();
  const outPost = await e2.processRequest({ method: 'POST', url: '/', headers: {}, body: Buffer.from('{}') });
  await e2.shutdown();
  assert.ok(outPost.status >= 500);
  assert.equal(e2.counters.retriedRecovered, 0);
  assert.deepEqual(t2.calls.map((c) => c.id), ['a']);
});

// ------------------------------------------------------------- bench scenario

test('built-in bench scenario satisfies every gate under the mock transport', async () => {
  const cfg = validateScenario(buildBenchScenario());
  assert.equal(cfg.requests, 400);
  const transport = new MockTransport();
  const engine = new MeshEngine(cfg, { transport, methodFor: benchMethodFor });
  await engine.start();
  const t0 = performance.now();
  await runMockLoad(engine, 400, 64, benchMethodFor);
  await engine.settlePhases();
  const seconds = (performance.now() - t0) / 1000;
  const result = engine.buildBenchResult({ seconds, peakRssBytes: 1 });
  await engine.shutdown();

  assert.equal(result.ok, true);
  assert.equal(result.total_requests, 400);
  assert.equal(result.dropped, 0);
  assert.equal(result.rolled_back, true);
  assert.equal(result.drained_cleanly, true);
  assert.equal(result.post_no_dup, true);
  assert.ok(result.retried_recovered >= 1);
  assert.match(result.checksum, /^[0-9a-f]{16}$/);
  assert.ok(seconds <= 0.65, `mock engine seconds=${seconds}`);
  const postExecuted = [...engine.nodes.values()].reduce((s, n) => s + n.postExec, 0);
  assert.equal(postExecuted, 100, '100 POST clients => exactly 100 upstream POST executions');
  assert.equal(engine.counters.postDrainRouted, 0);
  assert.equal(engine.nodes.get('v1-b').state, 'closed');
});

// ------------------------------------------------------------- CLI contract

function runCli(args) {
  return spawnSync(NODE, [BIN, ...args], { cwd: ROOT, encoding: 'utf8', timeout: 20000 });
}

test('CLI rejects malformed invocations with the exact INVALID payload', () => {
  const cases = [
    [],
    ['unknown'],
    ['simulate'],
    ['simulate', '/definitely/not/a/real/scenario.json'],
    ['bench', 'extra'],
    ['simulate', 'a', 'b'],
  ];
  for (const args of cases) {
    const r = runCli(args);
    assert.equal(r.status, 1, `args=${JSON.stringify(args)} stderr=${r.stderr}`);
    assert.deepEqual(JSON.parse(r.stdout.trim()), { ok: false, error: 'INVALID' }, `args=${JSON.stringify(args)}`);
  }

  const dir = fs.mkdtempSync(path.join(ROOT, '.tmp-cli-'));
  try {
    const badJson = path.join(dir, 'bad.json');
    fs.writeFileSync(badJson, '{ not json', 'utf8');
    const r1 = runCli(['simulate', badJson]);
    assert.equal(r1.status, 1);
    assert.deepEqual(JSON.parse(r1.stdout.trim()), { ok: false, error: 'INVALID' });

    const badWeights = path.join(dir, 'bad-weights.json');
    fs.writeFileSync(
      badWeights,
      JSON.stringify({
        upstreams: [{ id: 'u1', version: 'v1', delayMs: 0, failRate: 0 }],
        weights: { v1: -2 },
        requests: 4,
        concurrency: 1,
      }),
      'utf8',
    );
    const r2 = runCli(['simulate', badWeights]);
    assert.equal(r2.status, 1, r2.stdout + r2.stderr);
    assert.deepEqual(JSON.parse(r2.stdout.trim()), { ok: false, error: 'INVALID' });
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});
