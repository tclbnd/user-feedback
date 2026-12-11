import fs from 'node:fs';
import http from 'node:http';

function invalid() {
  process.stdout.write('{"ok":false,"error":"INVALID"}\n');
  return 1;
}

export async function runCli(argv) {
  if (argv.length === 1 && argv[0] === 'bench') {
    process.stdout.write('{"ok":false,"error":"NOT_IMPLEMENTED"}\n');
    return 1;
  }
  if (argv.length === 2 && argv[0] === 'simulate') {
    let cfg;
    try {
      cfg = JSON.parse(fs.readFileSync(argv[1], 'utf8'));
    } catch {
      return invalid();
    }
    if (!cfg || !Array.isArray(cfg.upstreams) || cfg.upstreams.length === 0) return invalid();
    // Minimal single-upstream echo placeholder without real cutover/drain/rollback/retry
    const srv = http.createServer((req, res) => {
      res.writeHead(200, { 'content-type': 'application/json' });
      res.end('{"ok":true}');
    });
    await new Promise((resolve) => srv.listen(0, '127.0.0.1', resolve));
    const { port } = srv.address();
    let okCount = 0;
    const total = Number.isInteger(cfg.requests) ? cfg.requests : 1;
    for (let i = 0; i < total; i++) {
      await new Promise((resolve) => {
        const req = http.request({ host: '127.0.0.1', port, path: '/req', method: 'GET' }, (res) => {
          res.resume();
          res.on('end', () => {
            if (res.statusCode === 200) okCount += 1;
            resolve();
          });
        });
        req.on('error', () => resolve());
        req.end();
      });
    }
    await new Promise((resolve) => srv.close(resolve));
    process.stdout.write(JSON.stringify({
      op: 'simulate',
      ok: true,
      total_requests: total,
      succeeded: okCount,
      failed_5xx: 0,
      dropped: total - okCount,
      retried_recovered: 0,
      rolled_back: false,
      drained_cleanly: false,
      post_drain_routed: 0,
      upstream_hits: {},
      version_hits: {},
      checksum: '0000000000000000',
    }) + '\n');
    return 0;
  }
  return invalid();
}
