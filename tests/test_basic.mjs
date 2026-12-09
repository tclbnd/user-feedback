import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import crypto from "node:crypto";
import { execFileSync } from "node:child_process";

const BIN = path.resolve("cspbox.mjs");

function runCli(args) {
  return JSON.parse(execFileSync(process.execPath, [BIN, ...args], { encoding: "utf8" }));
}

test("clean safe microapp sandbox config", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "csp-t1-"));
  try {
    const fp = path.join(tmp, "s.json");
    fs.writeFileSync(
      fp,
      JSON.stringify({
        hostOrigin: "https://host.public.test",
        iframes: [
          {
            id: "chart",
            src: "/widgets/chart",
            srcdoc: "<p>Safe chart</p>",
            sandbox: ["allow-scripts", "allow-forms"],
            allow: ["clipboard-read 'self'"],
          },
        ],
        messageRoutes: [
          {
            id: "r1",
            targetOrigin: "https://partner.public.test",
            allowedOrigins: ["https://partner.public.test"],
            allowWildcard: false,
          },
        ],
        permissionsPolicy: { camera: ["'none'"] },
      }),
    );
    const res = runCli(["clean", fp]);
    assert.equal(res.ok, true);
    assert.equal(res.blocked_escape, 0);
    assert.equal(res.blocked_origin, 0);
    assert.equal(res.blocked_xss, 0);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test("audit valid microapp dist", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "csp-t2-"));
  try {
    const assets = path.join(tmp, "assets");
    fs.mkdirSync(assets, { recursive: true });
    const sh = Buffer.from("export const shell=1;\n");
    const app = Buffer.from("export const app=1;\n");
    fs.writeFileSync(path.join(assets, "shell.js"), sh);
    fs.writeFileSync(path.join(assets, "app.js"), app);
    const sri = (b) => "sha384-" + crypto.createHash("sha384").update(b).digest("base64");
    fs.writeFileSync(
      path.join(tmp, "microapp-manifest.json"),
      JSON.stringify({
        shellEntry: { file: "assets/shell.js", integrity: sri(sh) },
        mountPoints: ["#main"],
        apps: { a1: { entry: "assets/app.js", styles: [], containerSelector: "#main", sharedDeps: [], integrity: sri(app) } },
        shared: {},
      }),
    );
    const res = runCli(["audit", tmp]);
    assert.equal(res.ok, true);
    assert.deepEqual(res.orphan_assets, []);
    assert.deepEqual(res.broken_refs, []);
    assert.deepEqual(res.sri_failures, []);
    assert.deepEqual(res.import_cycles, []);
    assert.deepEqual(res.secret_findings, []);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

function runClean(config) {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "csp-clean-"));
  try {
    const fp = path.join(tmp, "s.json");
    fs.writeFileSync(fp, JSON.stringify(config));
    return runCli(["clean", fp]);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
}

test("clean blocks scripts+same-origin and unsafe sandbox tokens", () => {
  const res = runClean({
    hostOrigin: "https://host.public.test",
    iframes: [
      {
        id: "f",
        sandbox: [
          "allow-scripts",
          "allow-same-origin",
          "allow-top-navigation",
          "allow-popups-to-escape-sandbox",
          "allow-widget",
        ],
      },
    ],
  });
  assert.deepEqual(res.config.iframes[0].sandbox, ["allow-scripts"]);
  assert.deepEqual(res.sandbox_violations, [
    "f:scripts_same_origin_escape",
    "f:unsafe_sandbox_token",
  ]);
  assert.equal(res.blocked_escape, 4);
});

test("clean rewrites delegated sensitive features and global policy", () => {
  const res = runClean({
    hostOrigin: "https://host.public.test",
    iframes: [{ id: "f", allow: ["camera *", "microphone https://evil.test", "clipboard-read 'self'"] }],
    permissionsPolicy: { camera: ["*"], geolocation: ["'self'", "https://10.0.0.1"], usb: ["*"] },
  });
  assert.deepEqual(res.config.iframes[0].allow, ["camera 'none'", "microphone 'none'", "clipboard-read 'self'"]);
  assert.deepEqual(res.config.permissionsPolicy, {
    camera: ["'none'"],
    geolocation: ["'self'"],
    usb: ["'none'"],
  });
  assert.deepEqual(res.sandbox_violations, [
    "f:sensitive_feature_delegation",
    "policy:camera",
    "policy:geolocation",
    "policy:usb",
  ]);
  assert.equal(res.blocked_escape, 5);
});

test("clean rejects dangerous iframe src (scheme, loopback, credentials)", () => {
  const res = runClean({
    hostOrigin: "https://host.public.test",
    iframes: [
      { id: "loop", src: "https://127.0.0.1/embed" },
      { id: "proto", src: "//evil.test/embed" },
      { id: "cred", src: "https://user@evil.test/embed" },
      { id: "rel", src: "/widgets/chart" },
      { id: "ok", src: "https://cdn.public.test/embed" },
    ],
  });
  const frames = res.config.iframes;
  assert.equal(frames[0].src, undefined);
  assert.equal(frames[1].src, undefined);
  assert.equal(frames[2].src, undefined);
  assert.equal(frames[3].src, "/widgets/chart");
  assert.equal(frames[4].src, "https://cdn.public.test/embed");
  assert.deepEqual(res.sandbox_violations, [
    "cred:unsafe_src",
    "loop:unsafe_src",
    "proto:unsafe_src",
  ]);
  assert.equal(res.blocked_origin, 3);
});

test("clean sanitizes srcdoc containers, comments and protocols", () => {
  const res = runClean({
    hostOrigin: "https://host.public.test",
    iframes: [
      {
        id: "d",
        srcdoc:
          "<p>keep</p><svg><svg onload=alert(1)>x</svg></svg><!-- c --!>" +
          "<script>steal()</script><a href=\"&#106;avascript:alert(1)\">x</a><img src=x onerror=alert(1)>",
      },
    ],
  });
  assert.equal(res.config.iframes[0].srcdoc, "<p>keep</p>x</a>");
  assert.equal(res.blocked_xss, 5);
});

test("clean blocks wildcard / insecure message routes", () => {
  const res = runClean({
    hostOrigin: "https://host.public.test",
    messageRoutes: [
      {
        id: "r",
        targetOrigin: "https://*.wild.test",
        allowedOrigins: ["https://ok.public.test", "http://bad.test", "https://10.0.0.1"],
        allowWildcard: true,
      },
    ],
  });
  const route = res.config.messageRoutes[0];
  assert.equal(route.targetOrigin, "https://host.public.test");
  assert.deepEqual(route.allowedOrigins, ["https://ok.public.test"]);
  assert.equal(route.allowWildcard, false);
  assert.deepEqual(res.sandbox_violations, [
    "route:r:unsafe_allowed_origin",
    "route:r:unsafe_target_origin",
    "route:r:wildcard_enabled",
  ]);
  assert.equal(res.blocked_origin, 4);
});

const sriOf = (buf, algo = "sha384") => `${algo}-${crypto.createHash(algo).update(buf).digest("base64")}`;

function writeDist(files, manifest) {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "csp-dist-"));
  for (const [rel, data] of Object.entries(files)) {
    const fp = path.join(tmp, rel);
    fs.mkdirSync(path.dirname(fp), { recursive: true });
    fs.writeFileSync(fp, data);
  }
  fs.writeFileSync(path.join(tmp, "microapp-manifest.json"), JSON.stringify(manifest));
  return tmp;
}

test("audit flags nested orphan assets, broken refs and mount selectors", () => {
  const tmp = writeDist(
    {
      "assets/shell.js": "shell",
      "assets/app.js": "app",
      "assets/nested/orphan.css": "a{}",
      "assets/nested/orphan.json": "{}",
    },
    {
      shellEntry: { file: "assets/shell.js", integrity: sriOf(Buffer.from("shell")) },
      mountPoints: ["#app-main"],
      apps: {
        a1: {
          entry: "assets/app.js",
          styles: ["assets/missing.css"],
          containerSelector: "#app-main",
          sharedDeps: ["ghost", "s1"],
          integrity: sriOf(Buffer.from("app")),
        },
        a2: {
          entry: "assets/absent.js",
          styles: [],
          containerSelector: "#nowhere",
          sharedDeps: [],
          integrity: sriOf(Buffer.from("absent")),
        },
      },
      shared: { s1: { file: "assets/app.js", isCritical: false, imports: ["s1", "phantom"], integrity: sriOf(Buffer.from("app")) } },
    },
  );
  try {
    const res = runCli(["audit", tmp]);
    assert.deepEqual(res.orphan_assets, ["assets/nested/orphan.css", "assets/nested/orphan.json"]);
    assert.deepEqual(res.broken_refs, [
      { entry: "a1", ref: "assets/missing.css", reason: "missing_file" },
      { entry: "a1", ref: "ghost", reason: "missing_key" },
      { entry: "a2", ref: "#nowhere", reason: "invalid_mount" },
      { entry: "a2", ref: "assets/absent.js", reason: "missing_file" },
      { entry: "s1", ref: "phantom", reason: "missing_key" },
    ]);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test("audit enforces strong SRI and tamper detection", () => {
  const appBuf = Buffer.from("app");
  const critBuf = Buffer.from("crit");
  const tmp = writeDist(
    {
      "assets/shell.js": "shell",
      "assets/app.js": appBuf,
      "assets/crit.js": critBuf,
    },
    {
      shellEntry: { file: "assets/shell.js", integrity: sriOf(Buffer.from("shell"), "sha256") },
      mountPoints: ["#main"],
      apps: {
        a1: { entry: "assets/app.js", styles: [], containerSelector: "#main", sharedDeps: [], integrity: sriOf(Buffer.from("tampered")) },
        a2: { entry: "assets/app.js", styles: [], containerSelector: "#main", sharedDeps: [], integrity: sriOf(appBuf, "sha256") },
      },
      shared: {
        c1: { file: "assets/crit.js", isCritical: true, imports: [], integrity: sriOf(critBuf, "sha512") },
        c2: { file: "assets/crit.js", isCritical: true, imports: [], integrity: sriOf(critBuf, "sha256") },
        c3: { file: "assets/crit.js", isCritical: false, imports: [], integrity: "" },
      },
    },
  );
  try {
    const res = runCli(["audit", tmp]);
    assert.deepEqual(res.sri_failures, [
      { entry: "a1", file: "assets/app.js", reason: "mismatch" },
      { entry: "a2", file: "assets/app.js", reason: "weak_or_missing_sri" },
      { entry: "c2", file: "assets/crit.js", reason: "weak_or_missing_sri" },
      { entry: "shellEntry", file: "assets/shell.js", reason: "weak_or_missing_sri" },
    ]);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test("audit reports canonical import cycles", () => {
  const tmp = writeDist(
    { "assets/a.js": "a" },
    {
      shellEntry: { file: "assets/a.js", integrity: sriOf(Buffer.from("a")) },
      mountPoints: ["#m"],
      apps: {
        alpha: { entry: "assets/a.js", styles: [], containerSelector: "#m", sharedDeps: ["beta", "s1"], integrity: sriOf(Buffer.from("a")) },
        beta: { entry: "assets/a.js", styles: [], containerSelector: "#m", sharedDeps: ["gamma"], integrity: sriOf(Buffer.from("a")) },
        gamma: { entry: "assets/a.js", styles: [], containerSelector: "#m", sharedDeps: ["alpha"], integrity: sriOf(Buffer.from("a")) },
      },
      shared: {
        s1: { file: "assets/a.js", isCritical: true, imports: ["s2"], integrity: sriOf(Buffer.from("a")) },
        s2: { file: "assets/a.js", isCritical: true, imports: ["s1"], integrity: sriOf(Buffer.from("a")) },
      },
    },
  );
  try {
    const res = runCli(["audit", tmp]);
    assert.deepEqual(res.import_cycles, [
      ["alpha", "beta", "gamma", "alpha"],
      ["s1", "s2", "s1"],
    ]);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test("audit localizes secrets through sectioned source maps", () => {
  const B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
  const vlq = (v) => {
    let x = v < 0 ? ((-v) << 1) | 1 : v << 1;
    let s = "";
    do {
      let d = x & 31;
      x >>>= 5;
      if (x > 0) d |= 32;
      s += B64[d];
    } while (x > 0);
    return s;
  };
  const segment = (genCol, srcIdx, origLine, origCol) => vlq(genCol) + vlq(srcIdx) + vlq(origLine) + vlq(origCol);
  // Generated line 1 col 0 and col 6 map to original line 1.
  const mappings = "AAAA;" + segment(0, 0, 1, 0) + "," + segment(6, 0, 1, 8);
  const secretLine = 'const k = "sk_live_' + "B".repeat(24) + '";';
  const inner = {
    version: 3,
    sources: ["src/key.ts"],
    sourcesContent: ["x\n" + secretLine],
    names: [],
    mappings,
  };
  const indexMap = { version: 3, sections: [{ offset: { line: 3, column: 0 }, map: inner }] };
  const gen = "a\nb\nc\nd\n//# sourceMappingURL=data:application/json;base64," + Buffer.from(JSON.stringify(indexMap)).toString("base64");
  const tmp = writeDist(
    { "assets/a.js": gen },
    {
      shellEntry: { file: "assets/a.js", integrity: sriOf(Buffer.from(gen)) },
      mountPoints: [],
      apps: {},
      shared: {},
    },
  );
  try {
    const res = runCli(["audit", tmp]);
    assert.deepEqual(res.secret_findings, [
      {
        gen_file: "assets/a.js",
        gen_line: 5,
        gen_col: 1,
        kind: "stripe_key",
        orig_source: "src/key.ts",
        orig_line: 2,
      },
    ]);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test("bench meets time and memory budget", () => {
  const out = JSON.parse(execFileSync(process.execPath, [BIN, "bench"], { encoding: "utf8" }));
  assert.equal(out.ok, true);
  assert.ok(out.elapsed_sec <= 0.45, `elapsed ${out.elapsed_sec}`);
  assert.ok(out.peak_rss_mib <= 180, `rss ${out.peak_rss_mib}`);
});

