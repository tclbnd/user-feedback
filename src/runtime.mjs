// Real loopback HTTP transport + CLI runtimes (simulate / bench).
// Only Node built-ins: node:http, node:perf_hooks (global performance).

import http from 'node:http';
import { performance } from 'node:perf_hooks';
import { MeshEngine } from './engine.mjs';
import { validateScenario } from './protocol.mjs';

const listenAsync = (server, port, host) =>
  new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(port, host, () => {
      server.removeListener('error', reject);
      resolve();
    });
  });

const closeServerAsync = (server) =>
  new Promise((resolve) => {
    if (!server || !server.listening) return resolve();
    server.close(() => resolve());
    // All callers only close after in-flight work has settled / load finished,
    // so any remaining sockets are idle keep-alive connections; drop them so the
    // process never hangs on the default keep-alive timeout.
    if (typeof server.closeAllConnections === 'function') {
      server.closeAllConnections();
    }
  });

/**
 * Build the simulated upstream server. It faithfully implements the scenario
 * behavior model: per-upstream delay, probabilistic 5xx rate and the
 * failOnFirst / failCount deterministic first-failure window.
 */
function createUpstreamServer(node) {
  const spec = node.spec;
  let firstClaimed = 0;

  return http.createServer((req, res) => {
    node.metrics.received += 1;

    // Claim the deterministic first-failure slot at receipt time so that
    // concurrent requests cannot skip or duplicate the failOnFirst window.
    let forced503 = false;
    if (spec.failOnFirst && firstClaimed < spec.failCount) {
      firstClaimed += 1;
      forced503 = true;
    }

    const delayMs = Number.isInteger(spec.delayMs) ? spec.delayMs : 0;
    setTimeout(() => {
      let status = 200;
      if (forced503) {
        status = 503;
      } else if (spec.failRate > 0 && Math.random() < spec.failRate) {
        status = 503;
      }
      if (req.method === 'POST') node.metrics.postReceived += 1;

      const body = JSON.stringify({
        ok: status === 200,
        upstream: spec.id,
        version: spec.version,
        status,
        method: req.method,
      });
      res.writeHead(status, { 'content-type': 'application/json' });
      res.end(body);
    }, delayMs);

    // If the client (gateway) goes away while waiting, destroy the response so
    // the server socket does not linger. The engine only closes a drained node
    // after its in-flight call has settled, so this is a defensive path.
    req.on('error', () => {
      try {
        res.destroy();
      } catch {
        /* noop */
      }
    });
  });
}

const HOP_BY_HOP = new Set([
  'connection',
  'keep-alive',
  'proxy-authenticate',
  'proxy-authorization',
  'te',
  'trailer',
  'transfer-encoding',
  'upgrade',
]);

/** Concrete transport driving real 127.0.0.1 HTTP servers. */
export class HttpTransport {
  async startUpstream(node) {
    const server = createUpstreamServer(node);
    node.server = server;
    await listenAsync(server, 0, '127.0.0.1');
    node.port = server.address().port;
  }

  async startGateway(handler) {
    const server = http.createServer(handler);
    await listenAsync(server, 0, '127.0.0.1');
    return { server, port: server.address().port };
  }

  async callUpstream(node, request) {
    return new Promise((resolve, reject) => {
      const headers = {};
      for (const [key, value] of Object.entries(request.headers || {})) {
        if (HOP_BY_HOP.has(key.toLowerCase())) continue;
        headers[key] = value;
      }
      headers.host = `127.0.0.1:${node.port}`;
      const body = request.body || Buffer.alloc(0);
      if (body.length > 0) headers['content-length'] = body.length;

      const upstreamReq = http.request(
        {
          host: '127.0.0.1',
          port: node.port,
          path: request.url || '/',
          method: request.method || 'GET',
          headers,
        },
        (upRes) => {
          const chunks = [];
          upRes.on('data', (chunk) => chunks.push(chunk));
          upRes.on('end', () =>
            resolve({
              status: upRes.statusCode || 502,
              headers: upRes.headers || {},
              body: Buffer.concat(chunks),
            }),
          );
          upRes.on('error', reject);
        },
      );
      upstreamReq.on('error', reject);
      if (body.length > 0) upstreamReq.write(body);
      upstreamReq.end();
    });
  }

  async closeUpstream(node) {
    await closeServerAsync(node.server);
    if (node.server && typeof node.server.closeAllConnections === 'function') {
      node.server.closeAllConnections();
    }
  }

  async closeGateway(gateway) {
    if (!gateway) return;
    await closeServerAsync(gateway.server);
    if (gateway.server && typeof gateway.server.closeAllConnections === 'function') {
      gateway.server.closeAllConnections();
    }
  }
}

/** Real concurrent HTTP client coroutine callback used by the workload driver. */
function createHttpClient(gatewayPort) {
  return ({ index, method }) =>
    new Promise((resolve) => {
      const isPost = method === 'POST';
      const payload = isPost ? Buffer.from(JSON.stringify({ index, payload: 'trafficmesh' })) : null;
      const headers = payload
        ? { 'content-type': 'application/json', 'content-length': payload.length }
        : {};
      const req = http.request(
        {
          host: '127.0.0.1',
          port: gatewayPort,
          path: `/traffic?i=${index}`,
          method,
          headers,
        },
        (res) => {
          res.resume();
          res.on('end', resolve);
          res.on('error', resolve);
        },
      );
      req.on('error', resolve);
      if (payload) req.write(payload);
      req.end();
    });
}

/** Run a validated normalized scenario through the full real HTTP stack. */
export async function runScenario(cfg, options = {}) {
  const transport = options.transport || new HttpTransport();
  const engine = new MeshEngine(cfg, {
    transport,
    methodFor: options.methodFor || (() => cfg.method),
  });
  const gateway = await engine.start();
  const callClient = options.callClient || createHttpClient(gateway.port);
  try {
    await engine.runLoad({ total: cfg.requests, concurrency: cfg.concurrency, callClient });
    await engine.settlePhases();
    const result = engine.buildSimulateResult();
    await engine.shutdown();
    return { result, engine };
  } catch (err) {
    await engine.shutdown().catch(() => {});
    throw err;
  }
}

// ------------------------------------------------------------------ bench

/**
 * Built-in high-concurrency multi-stage verification scenario.
 *
 * Timeline (thresholds are completed-request counts):
 *  - initial weights  v1(stable, two replicas) : v2(canary) = 4 : 1
 *  - at 10 completions: hot set_weights to v1:v2 = 1:2 (灰度放量)
 *  - at 40 completions: inject failRate=1.0 on canary v2-a (突发异常)
 *  - canary sliding window trips minSamples=8 @ threshold 0.25 -> auto rollback
 *  - at 120 completions: graceful drain of slow old replica v1-b (在途保护)
 *  - mixed read/write plan: 3/4 GET, 1/4 POST; first GET hits v1-a's
 *    failOnFirst 503 and is transparently failed over to a healthy node.
 */
export function buildBenchScenario() {
  return {
    upstreams: [
      { id: 'v1-a', version: 'v1', delayMs: 1, failRate: 0.0, failOnFirst: true },
      { id: 'v1-b', version: 'v1', delayMs: 45, failRate: 0.0 },
      { id: 'v2-a', version: 'v2', delayMs: 1, failRate: 0.0 },
    ],
    weights: { v1: 4, v2: 1 },
    rollback: { canaryVersion: 'v2', minSamples: 8, errorRateThreshold: 0.25 },
    requests: 400,
    concurrency: 64,
    method: 'GET',
    phases: [
      { atRequest: 10, action: 'set_weights', weights: { v1: 1, v2: 2 } },
      { atRequest: 40, action: 'inject_fault', upstreamId: 'v2-a', failRate: 1.0 },
      { atRequest: 120, action: 'drain', upstreamId: 'v1-b' },
    ],
  };
}

/** Deterministic mixed method plan: indices ≡ 3 (mod 4) are non-idempotent POST. */
export function benchMethodFor(index) {
  return index % 4 === 3 ? 'POST' : 'GET';
}

function peakRssBytes(sampledPeak) {
  // process.resourceUsage().maxRSS is reported in KiB on both Linux (ru_maxrss)
  // and macOS (normalised by Node); multiply to bytes for the contract field.
  const kernelPeakKiB = Number(process.resourceUsage().maxRSS) || 0;
  return Math.max(sampledPeak, kernelPeakKiB * 1024);
}

export async function runBench() {
  const cfg = validateScenario(buildBenchScenario());
  const engine = new MeshEngine(cfg, {
    transport: new HttpTransport(),
    methodFor: benchMethodFor,
  });
  const gateway = await engine.start();

  let sampledPeak = process.memoryUsage().rss;
  const sampler = setInterval(() => {
    const rss = process.memoryUsage().rss;
    if (rss > sampledPeak) sampledPeak = rss;
  }, 2);

  const startedAt = performance.now();
  try {
    await engine.runLoad({
      total: cfg.requests,
      concurrency: cfg.concurrency,
      callClient: createHttpClient(gateway.port),
    });
    await engine.settlePhases();
    const seconds = (performance.now() - startedAt) / 1000;
    clearInterval(sampler);
    await engine.shutdown();
    return engine.buildBenchResult({ seconds, peakRssBytes: peakRssBytes(sampledPeak) });
  } catch (err) {
    clearInterval(sampler);
    await engine.shutdown().catch(() => {});
    throw err;
  }
}
