// trafficmesh core governance engine.
//
// Transport-agnostic: the real CLI wires `HttpTransport` (real loopback
// node:http upstream + gateway servers); the test suite wires an in-memory
// mock transport to exercise the exact same state machine without sockets.

import crypto from 'node:crypto';

export function sha16(payload) {
  return crypto.createHash('sha256').update(JSON.stringify(payload)).digest('hex').slice(0, 16);
}

const isRetryableStatus = (status) => status === 503;

/**
 * Smooth weighted round-robin (Nginx-style SWRR).
 * Picks one version per call so long-run assignment matches the configured
 * weights exactly, while staying smooth under dynamic weight updates.
 */
export class SmoothWeightedSelector {
  constructor(initialWeights = new Map()) {
    this.current = new Map();
    for (const [version, weight] of initialWeights) this.current.set(version, 0);
  }

  pick(eligibleWeights) {
    let total = 0;
    let chosen = null;
    let chosenCurrent = -Infinity;
    for (const [version, weight] of eligibleWeights) {
      if (!(weight > 0)) continue;
      const next = (this.current.get(version) ?? 0) + weight;
      this.current.set(version, next);
      total += weight;
      if (next > chosenCurrent) {
        chosenCurrent = next;
        chosen = version;
      }
    }
    if (chosen === null) return null;
    this.current.set(chosen, chosenCurrent - total);
    return chosen;
  }

  ensure(version) {
    if (!this.current.has(version)) this.current.set(version, 0);
  }
}

export class MeshEngine {
  /**
   * @param {object} cfg normalized scenario from protocol.validateScenario
   * @param {object} [opts]
   * @param {object} [opts.transport] transport implementation
   * @param {(index:number)=>string} [opts.methodFor] per-request method plan
   */
  constructor(cfg, opts = {}) {
    this.cfg = cfg;
    this.transport = opts.transport || null;
    this.methodFor = opts.methodFor || (() => cfg.method);

    /** @type {Map<string, any>} upstream id -> runtime node state */
    this.nodes = new Map();
    /** @type {Map<string, any[]>} version -> nodes */
    this.nodesByVersion = new Map();

    for (const spec of cfg.upstreams) {
      const node = {
        spec,
        state: 'active', // active | draining | closed
        inFlight: 0,
        idleResolvers: [],
        hits: 0, // responses actually received from this upstream
        postExec: 0, // POST executions that reached this upstream and responded
        drainMarkedAt: null,
        drainPromise: null,
        server: null,
        port: 0,
        metrics: { received: 0, postReceived: 0 },
      };
      this.nodes.set(spec.id, node);
      if (!this.nodesByVersion.has(spec.version)) this.nodesByVersion.set(spec.version, []);
      this.nodesByVersion.get(spec.version).push(node);
    }

    /** Current effective configured weights (may be replaced by phases). */
    this.weights = new Map(cfg.weights);
    this.selector = new SmoothWeightedSelector(this.weights);
    /** Round-robin cursor inside each version across its instances. */
    this.rrCursor = new Map();

    this.rollback = cfg.rollback
      ? { ...cfg.rollback, window: [], totalSamples: 0, failures: 0, done: false }
      : null;
    this.rolledBack = false;

    this.counters = {
      total: 0,
      succeeded: 0,
      failed5xx: 0,
      dropped: 0,
      retriedRecovered: 0,
      postRequests: 0,
      postRetries: 0,
      postDrainRouted: 0,
    };
    this.upstreamHits = Object.fromEntries(cfg.upstreams.map((u) => [u.id, 0]));
    this.versionHits = Object.fromEntries([...this.nodesByVersion.keys()].map((v) => [v, 0]));

    this.phaseIndex = 0;
    this.drainPromises = new Map();
    this.drainOutcomes = [];
    this.gateway = null;
    this.started = false;
    this.shuttingDown = false;
  }

  // ------------------------------------------------------------------ setup

  async start() {
    if (this.started) return this.gateway;
    if (!this.transport) throw new Error('MeshEngine requires a transport');
    for (const node of this.nodes.values()) {
      await this.transport.startUpstream(node);
    }
    this.gateway = await this.transport.startGateway((req, res) => this.handleHttpRequest(req, res));
    this.started = true;
    return this.gateway;
  }

  /** Thin real-HTTP adapter used by HttpTransport. */
  async handleHttpRequest(req, res) {
    const chunks = [];
    for await (const chunk of req) chunks.push(chunk);
    const body = Buffer.concat(chunks);
    let outcome;
    try {
      outcome = await this.processRequest({
        method: req.method || 'GET',
        url: req.url || '/',
        headers: req.headers || {},
        body,
      });
    } catch (err) {
      if (!res.headersSent) {
        res.writeHead(500, { 'content-type': 'application/json' });
        res.end(JSON.stringify({ ok: false, error: 'GATEWAY_INTERNAL' }));
      } else {
        res.destroy();
      }
      return;
    }
    try {
      const headers = { ...(outcome.headers || {}) };
      if (!headers['content-type']) headers['content-type'] = 'application/json';
      res.writeHead(outcome.status, headers);
      res.end(outcome.body || Buffer.alloc(0));
    } catch {
      try {
        res.destroy();
      } catch {
        /* noop */
      }
    }
  }

  // ------------------------------------------------------------- routing

  /** Weights actually used by the scheduler right now (rollback sticky). */
  effectiveWeights() {
    const effective = new Map();
    for (const [version, weight] of this.weights) {
      let w = weight;
      if (this.rolledBack && this.rollback && version === this.rollback.canaryVersion) {
        w = 0; // auto rollback is sticky for the remainder of the run
      }
      const members = this.nodesByVersion.get(version) || [];
      const hasActiveInstance = members.some((n) => n.state === 'active');
      if (!hasActiveInstance) w = 0;
      effective.set(version, w);
    }
    return effective;
  }

  /**
   * Pick one schedulable upstream node.
   * @param {Set<string>} [excludeIds] nodes forbidden for this pick (retry path)
   */
  pickNode(excludeIds = null) {
    const eligible = new Map();
    for (const [version, weight] of this.effectiveWeights()) {
      if (!(weight > 0)) continue;
      const candidates = (this.nodesByVersion.get(version) || []).filter(
        (n) => n.state === 'active' && (!excludeIds || !excludeIds.has(n.spec.id)),
      );
      if (candidates.length > 0) eligible.set(version, weight);
    }
    const version = this.selector.pick(eligible);
    if (!version) return null;
    this.selector.ensure(version);
    const candidates = (this.nodesByVersion.get(version) || []).filter(
      (n) => n.state === 'active' && (!excludeIds || !excludeIds.has(n.spec.id)),
    );
    if (candidates.length === 0) return null;
    const cursor = this.rrCursor.get(version) ?? 0;
    const node = candidates[cursor % candidates.length];
    this.rrCursor.set(version, cursor + 1);
    return node;
  }

  // --------------------------------------------------------- request flow

  /**
   * Process one client request through routing / failover / retry boundaries.
   * @returns {Promise<{status:number, headers?:object, body?:Buffer}>}
   */
  async processRequest(input) {
    const method = input.method === 'POST' ? 'POST' : 'GET';
    this.counters.total += 1;
    if (method === 'POST') this.counters.postRequests += 1;

    const primary = this.pickNode();
    if (!primary) {
      this.counters.failed5xx += 1;
      return this.jsonResponse(503, { ok: false, error: 'NO_AVAILABLE_UPSTREAM' });
    }

    this.versionHits[primary.spec.version] =
      (this.versionHits[primary.spec.version] || 0) + 1;

    const requestPayload = {
      method,
      url: input.url || '/',
      headers: input.headers || {},
      body: input.body || Buffer.alloc(0),
    };

    let first;
    try {
      first = await this.dispatch(primary, requestPayload);
    } catch {
      first = { status: 0, connectionError: true, headers: {}, body: Buffer.alloc(0) };
    }

    // Canary window tracks the INITIAL canary-version attempt, regardless of
    // any cross-version retry performed afterwards.
    if (this.rollback && primary.spec.version === this.rollback.canaryVersion) {
      this.recordCanaryOutcome(first.status);
    }

    const canRetryRead = method === 'GET' && (isRetryableStatus(first.status) || first.connectionError);

    if (canRetryRead) {
      // Idempotent read: at most one failover retry to another healthy node.
      const retryNode = this.pickNode(new Set([primary.spec.id]));
      if (retryNode) {
        let second;
        try {
          second = await this.dispatch(retryNode, requestPayload);
        } catch {
          second = { status: 0, connectionError: true, headers: {}, body: Buffer.alloc(0) };
        }
        if (second.status >= 200 && second.status < 500) {
          this.counters.retriedRecovered += 1;
          this.counters.succeeded += 1;
          return second;
        }
        this.counters.failed5xx += 1;
        return second.status > 0
          ? second
          : this.jsonResponse(502, { ok: false, error: 'UPSTREAM_CONNECTION_ERROR' });
      }
      this.counters.failed5xx += 1;
      return first.status > 0
        ? first
        : this.jsonResponse(502, { ok: false, error: 'UPSTREAM_CONNECTION_ERROR' });
    }

    // Non-idempotent writes (POST) are NEVER retried: the first delivery is the
    // only delivery, and its status (including 503) is transparently passed on.
    if (first.status >= 500 || first.connectionError) {
      this.counters.failed5xx += 1;
      return first.status > 0
        ? first
        : this.jsonResponse(502, { ok: false, error: 'UPSTREAM_CONNECTION_ERROR' });
    }
    if (first.status >= 200 && first.status < 400) {
      this.counters.succeeded += 1;
      return first;
    }
    this.counters.dropped += 1;
    return first;
  }

  async dispatch(node, payload) {
    node.inFlight += 1;
    try {
      const outcome = await this.transport.callUpstream(node, payload);
      node.hits += 1;
      this.upstreamHits[node.spec.id] = node.hits;
      if (payload.method === 'POST') node.postExec += 1;
      return outcome;
    } finally {
      node.inFlight -= 1;
      this.resolveIdle(node);
    }
  }

  jsonResponse(status, obj) {
    return {
      status,
      headers: { 'content-type': 'application/json' },
      body: Buffer.from(JSON.stringify(obj), 'utf8'),
    };
  }

  // --------------------------------------------------- canary rollback

  recordCanaryOutcome(status) {
    const rb = this.rollback;
    if (!rb || rb.done) return;
    // 5xx responses and transport-level connection failures are canary faults.
    const failure = status === 0 || status >= 500;
    rb.window.push(failure ? 1 : 0);
    while (rb.window.length > rb.minSamples) rb.window.shift();
    rb.totalSamples += 1;
    if (failure) rb.failures += 1;

    if (rb.totalSamples < rb.minSamples) return;
    const windowSamples = rb.window.length;
    if (windowSamples < rb.minSamples) return;
    const windowFailures = rb.window.reduce((a, b) => a + b, 0);
    const errorRate = windowFailures / windowSamples;
    if (errorRate >= rb.errorRateThreshold) this.triggerRollback();
  }

  triggerRollback() {
    const rb = this.rollback;
    if (!rb || rb.done) return;
    rb.done = true;
    this.rolledBack = true;

    // Zero the canary weight; keep all stable weights (relative proportions
    // are preserved by normalisation at pick time).
    this.weights.set(rb.canaryVersion, 0);

    // Robust fallback: if no other version carries positive weight, spread
    // traffic evenly across every remaining known version.
    let otherSum = 0;
    for (const [version, weight] of this.weights) {
      if (version !== rb.canaryVersion) otherSum += weight;
    }
    if (!(otherSum > 0)) {
      for (const version of this.weights.keys()) {
        if (version !== rb.canaryVersion) this.weights.set(version, 1);
      }
    }
  }

  // ------------------------------------------------------------- phases

  applyPhase(phase) {
    if (phase.action === 'set_weights') {
      // Replace the active weight map with the online control-plane map.
      this.weights = new Map(phase.weights);
      for (const version of this.weights.keys()) this.selector.ensure(version);
      return;
    }
    if (phase.action === 'inject_fault') {
      const node = this.nodes.get(phase.upstreamId);
      if (node) node.spec.failRate = phase.failRate;
      return;
    }
    if (phase.action === 'drain') {
      this.drainNode(phase.upstreamId);
    }
  }

  /** Called by the workload driver after each client request completes. */
  pumpPhases(completedCount) {
    while (
      this.phaseIndex < this.cfg.phases.length &&
      this.cfg.phases[this.phaseIndex].atRequest <= completedCount
    ) {
      const phase = this.cfg.phases[this.phaseIndex];
      this.phaseIndex += 1;
      this.applyPhase(phase);
    }
  }

  // ------------------------------------------------------------ drain

  resolveIdle(node) {
    if (node.inFlight === 0 && node.idleResolvers.length > 0) {
      const waiters = node.idleResolvers;
      node.idleResolvers = [];
      for (const resolve of waiters) resolve();
    }
  }

  waitUntilIdle(node) {
    if (node.inFlight === 0) return Promise.resolve();
    return new Promise((resolve) => node.idleResolvers.push(resolve));
  }

  /**
   * Immediately mark an upstream unschedulable, then keep its server alive
   * until every in-flight proxied request has settled, and only then close it.
   */
  drainNode(upstreamId) {
    const node = this.nodes.get(upstreamId);
    if (!node) return null;
    if (node.state === 'closed') return node.drainPromise;
    if (node.state === 'draining') return node.drainPromise;

    // Synchronous marker: no subsequent pick may route new traffic here.
    node.state = 'draining';
    node.drainMarkedAt = Date.now();

    const drainPromise = (async () => {
      // Wait for all requests already inside the node to finish naturally.
      await this.waitUntilIdle(node);
      // Give the event loop a turn so the final response socket is flushed.
      await new Promise((r) => setImmediate(r));
      try {
        await this.transport.closeUpstream(node);
      } catch {
        /* closing is best-effort at this stage */
      }
      node.state = 'closed';
      const outcome = { upstreamId, clean: true };
      this.drainOutcomes.push(outcome);
      return outcome;
    })();

    node.drainPromise = drainPromise;
    this.drainPromises.set(upstreamId, drainPromise);
    return drainPromise;
  }

  async settlePhases() {
    await Promise.allSettled([...this.drainPromises.values()]);
  }

  get drainedCleanly() {
    return this.drainOutcomes.length > 0 && this.drainOutcomes.every((o) => o.clean);
  }

  get postNoDup() {
    const postExecuted = [...this.nodes.values()].reduce((sum, n) => sum + n.postExec, 0);
    return this.counters.postRequests > 0 &&
      this.counters.postRetries === 0 &&
      postExecuted === this.counters.postRequests;
  }

  // ------------------------------------------------------------- load

  /**
   * Run `total` concurrent client coroutines with `concurrency` workers.
   * `callClient({index, method})` performs one real (or mock) client call and
   * resolves when the response has been fully consumed.
   */
  async runLoad({ total, concurrency, callClient }) {
    let nextIndex = 0;
    let completed = 0;
    const worker = async () => {
      while (true) {
        const index = nextIndex;
        nextIndex += 1;
        if (index >= total) break;
        const method = this.methodFor(index);
        await callClient({ index, method });
        completed += 1;
        this.pumpPhases(completed);
      }
    };
    await Promise.all(Array.from({ length: concurrency }, () => worker()));
    return completed;
  }

  // ---------------------------------------------------------- lifecycle

  async shutdown() {
    if (this.shuttingDown) return;
    this.shuttingDown = true;
    await Promise.allSettled([...this.drainPromises.values()]);
    if (this.gateway && this.transport) {
      try {
        await this.transport.closeGateway(this.gateway);
      } catch {
        /* noop */
      }
    }
    for (const node of this.nodes.values()) {
      if (node.state !== 'closed' && this.transport) {
        try {
          await this.transport.closeUpstream(node);
        } catch {
          /* noop */
        }
        node.state = 'closed';
      }
    }
  }

  // ------------------------------------------------------------ result

  buildSimulateResult() {
    const upstreamHits = {};
    for (const spec of this.cfg.upstreams) {
      upstreamHits[spec.id] = this.upstreamHits[spec.id] || 0;
    }
    const versionHits = {};
    for (const version of this.nodesByVersion.keys()) {
      versionHits[version] = this.versionHits[version] || 0;
    }
    const core = {
      total_requests: this.counters.total,
      succeeded: this.counters.succeeded,
      failed_5xx: this.counters.failed5xx,
      dropped: this.counters.dropped,
      retried_recovered: this.counters.retriedRecovered,
      rolled_back: this.rolledBack,
      drained_cleanly: this.drainedCleanly,
      post_drain_routed: this.counters.postDrainRouted,
      upstream_hits: upstreamHits,
      version_hits: versionHits,
    };
    return {
      op: 'simulate',
      ok: true,
      ...core,
      checksum: sha16(core),
    };
  }

  buildBenchResult({ seconds, peakRssBytes }) {
    const core = {
      total_requests: this.counters.total,
      dropped: this.counters.dropped,
      rolled_back: this.rolledBack,
      drained_cleanly: this.drainedCleanly,
      post_no_dup: this.postNoDup,
      retried_recovered: this.counters.retriedRecovered,
    };
    return {
      ok: true,
      ...core,
      checksum: sha16(core),
      seconds: Number(seconds.toFixed(4)),
      peak_rss_bytes: peakRssBytes,
    };
  }
}
