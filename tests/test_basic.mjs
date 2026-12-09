import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import crypto from "node:crypto";
import { execFileSync } from "node:child_process";

const ROOT = path.resolve(path.dirname(new URL(import.meta.url).pathname), "..");
const RUN = (args) => JSON.parse(execFileSync(process.execPath, [path.join(ROOT, "tfguard.mjs"), ...args], { encoding: "utf8" }));
const sha40 = "a".repeat(40);

function writeJson(fp, obj) {
  fs.writeFileSync(fp, JSON.stringify(obj));
}

function sri(body, algo = "sha384") {
  return algo + "-" + crypto.createHash(algo).update(body).digest("base64");
}

test("clean blocks http module and publicAccess bucket", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "tf-t1-"));
  try {
    const fp = path.join(dir, "iac.json");
    writeJson(fp, {
      modules: [
        { name: "bad", source: "http://evil.test/mod.zip" },
        { name: "ok", source: "acme/vpc/aws", version: "1.4.2" },
      ],
      resources: [
        { id: "b1", type: "bucket", properties: { publicAccess: true, encrypted: true, tlsMinVersion: "TLS1.2" }, tags: { env: "prod" } },
      ],
      variables: [{ name: "region", default: "us-east-1", sensitive: false }],
    });
    const out = RUN(["clean", fp]);
    assert.equal(out.ok, true);
    assert.equal(out.modules_kept, 1);
    assert.equal(out.blocked_modules, 1);
    assert.equal(out.config.resources[0].properties.publicAccess, false);
    assert.equal(out.blocked_iam_risks, 1);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("audit passes on clean registry dist", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "tf-t2-"));
  try {
    fs.mkdirSync(path.join(dir, "plugins"), { recursive: true });
    fs.mkdirSync(path.join(dir, "schemas"), { recursive: true });
    const body = "export const ok = 1;\n";
    fs.writeFileSync(path.join(dir, "plugins/core.mjs"), body);
    writeJson(path.join(dir, "schemas/providers.json"), { approvedProviders: ["aws"] });
    writeJson(path.join(dir, "registry-manifest.json"), {
      entry: "core",
      providerSchema: "schemas/providers.json",
      plugins: { core: { file: "plugins/core.mjs", role: "core", integrity: sri(body), deps: [], providers: ["aws"] } },
    });
    const out = RUN(["audit", dir]);
    assert.equal(out.ok, true);
    assert.deepEqual(out.orphans, []);
    assert.deepEqual(out.cycles, []);
    assert.deepEqual(out.secret_leaks, []);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

/* ---------------- clean：模块来源与版本固定 ---------------- */

test("clean module gating covers relative, https, git::sha and registry forms", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "tf-mod-"));
  try {
    const fp = path.join(dir, "iac.json");
    writeJson(fp, {
      modules: [
        { source: "./modules/vpc" },                                   // keep
        { source: "./a/../b" },                                        // block
        { source: "https://github.com/org/repo" },                     // keep
        { source: "https://10.0.0.9/x.zip" },                          // block private host
        { source: "https://169.254.169.254/latest" },                  // block metadata
        { source: "git::https://github.com/o/r.git?ref=" + sha40 },    // keep
        { source: "git::https://github.com/o/r.git?ref=deadbeef" },    // block short ref
        { source: "git::https://github.com/o/r.git" },                 // block no ref
        { source: "acme/vpc/aws", version: "1.2.3" },                  // keep
        { source: "acme/vpc/aws", version: "1.2" },                    // block bad semver
        { source: "acme/vpc/aws" },                                    // block missing version
        { source: "git::ssh://git@github.com/o/r.git" },               // block non-https
      ],
      resources: [],
      variables: [],
    });
    const out = RUN(["clean", fp]);
    assert.equal(out.modules_kept, 4);
    assert.equal(out.blocked_modules, 8);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

/* ---------------- clean：IAM / 网络 / 加密收口 ---------------- */

test("clean hardens policy statements, ingress and encryption", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "tf-iam-"));
  try {
    const fp = path.join(dir, "iac.json");
    writeJson(fp, {
      modules: [],
      resources: [{
        id: "r1",
        type: "bucket",
        properties: {
          publicAccess: true,
          encrypted: false,
          tlsMinVersion: "TLS1.0",
          policyStatements: [
            { effect: "Allow", actions: ["*"], resources: ["*"] },
            { effect: "Allow", actions: ["iam:*", "s3:GetObject"], resources: ["arn:aws:s3:::b/*"] },
            { effect: "Deny", actions: ["*"], resources: ["*"] },
          ],
          ingress: [
            { cidr: "0.0.0.0/0", fromPort: 22, toPort: 22 },
            { cidr: "::/0", fromPort: 0, toPort: 65535 },
            { cidr: "10.0.0.0/8", fromPort: 443, toPort: 443 },
            { cidr: "0.0.0.0/0", fromPort: 8080, toPort: 8090 },
          ],
        },
      }],
      variables: [],
    });
    const out = RUN(["clean", fp]);
    const p = out.config.resources[0].properties;
    assert.equal(p.publicAccess, false);
    assert.equal(p.encrypted, true);
    assert.equal(p.tlsMinVersion, "TLS1.2");
    assert.equal(p.policyStatements.length, 2);
    assert.deepEqual(p.policyStatements[0].actions, ["s3:GetObject"]);
    assert.deepEqual(p.policyStatements[1], { effect: "Deny", actions: ["*"], resources: ["*"] });
    assert.equal(p.ingress.length, 2);
    assert.equal(out.blocked_iam_risks, 1 + 1 + 1 + 2); // 1 条整句 + 1 个通配动作 + publicAccess + 2 条 ingress
    assert.equal(out.hardened_resources, 2);            // encrypted + tls
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

/* ---------------- clean：标签污染与富文本 ---------------- */

test("clean strips pollution keys and dangerous rich text in tags", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "tf-tag-"));
  try {
    const fp = path.join(dir, "iac.json");
    writeJson(fp, {
      modules: [],
      resources: [{
        id: "r",
        type: "x",
        properties: { encrypted: true },
        tags: {
          __proto__: { polluted: 1 },
          constructor: "C",
          prototype: "P",
          ok: "plain",
          xss: '<img src=x onerror="alert(1)">',
          proto: '<a href="java&#115;cript:alert(1)">x</a>',
          block: "<script>bad()</script><p>keep</p>",
        },
      }],
      variables: [],
    });
    const out = RUN(["clean", fp]);
    const tags = out.config.resources[0].tags;
    assert.equal("__proto__" in tags, false);
    assert.equal("constructor" in tags, false);
    assert.equal("prototype" in tags, false);
    assert.equal(tags.ok, "plain");
    assert.equal(/onerror/i.test(tags.xss), false);
    assert.equal(/javascript:/i.test(tags.proto), false);
    assert.equal(/<script/i.test(tags.block), false);
    assert.ok(tags.block.includes("keep"));
    assert.ok(out.sanitized_tags >= 5);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

/* ---------------- clean：明文凭据脱敏 ---------------- */

test("clean redacts plaintext secrets but keeps references", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "tf-sec-"));
  try {
    const fp = path.join(dir, "iac.json");
    writeJson(fp, {
      modules: [],
      resources: [],
      variables: [
        { name: "DB_PASSWORD", default: "plain123" },
        { name: "aws_key", default: "AKIAIOSFODNN7EXAMPLE" },
        { name: "gh", default: "ghp_" + "a".repeat(36) },
        { name: "vaulted", default: "vault:secret/data/db#password" },
        { name: "region", default: "us-east-1" },
        { name: "empty", default: "" },
      ],
    });
    const out = RUN(["clean", fp]);
    const vars = Object.fromEntries(out.config.variables.map((v) => [v.name, v]));
    assert.equal(vars.DB_PASSWORD.default, null);
    assert.equal(vars.DB_PASSWORD.sensitive, true);
    assert.equal(vars.aws_key.default, null);
    assert.equal(vars.gh.default, null);
    assert.equal(vars.vaulted.default, "vault:secret/data/db#password");
    assert.equal(vars.region.default, "us-east-1");
    assert.equal(vars.empty.default, "");
    assert.equal(out.redacted_secrets, 3);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

/* ---------------- audit：孤儿 / 缺失 / 提供商 / SRI / 环 ---------------- */

test("audit detects orphans, missing files/deps, unknown providers, sri and cycles", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "tf-audit-"));
  try {
    fs.mkdirSync(path.join(dir, "plugins"), { recursive: true });
    fs.mkdirSync(path.join(dir, "schemas"), { recursive: true });
    const bodyA = "export const a = 1;\n";
    const bodyB = "export const b = 2;\n";
    fs.writeFileSync(path.join(dir, "plugins/a.mjs"), bodyA);
    fs.writeFileSync(path.join(dir, "plugins/b.mjs"), bodyB);
    fs.writeFileSync(path.join(dir, "plugins/orphan.mjs"), "export const o = 1;\n");
    writeJson(path.join(dir, "schemas/providers.json"), { approvedProviders: ["aws"] });
    writeJson(path.join(dir, "registry-manifest.json"), {
      entry: "a",
      providerSchema: "schemas/providers.json",
      plugins: {
        a: { file: "plugins/a.mjs", role: "core", integrity: sri(bodyA), deps: ["b", "ghost"], providers: ["aws", "aliyun"] },
        b: { file: "plugins/b.mjs", role: "provider", integrity: sri(bodyB), deps: ["a"], providers: ["aws"] },
        c: { file: "plugins/missing.mjs", role: "widget", integrity: sri("x"), deps: [], providers: [] },
        d: { file: "../escape.mjs", role: "widget", deps: [], providers: [] },
        e: { file: "plugins/e.mjs", role: "widget", deps: [], providers: [] },
      },
    });
    const out = RUN(["audit", dir]);
    assert.equal(out.ok, false);
    assert.deepEqual(out.orphans, ["plugins/orphan.mjs"]);
    assert.ok(out.missing_files.includes("plugins/missing.mjs"));
    assert.ok(out.missing_files.includes("../escape.mjs"));
    assert.deepEqual(out.missing_deps, ["a->ghost"]);
    assert.deepEqual(out.unknown_providers, ["a:aliyun"]);
    assert.ok(out.sri_issues.some((x) => x.startsWith("e:") && x.endsWith(":missing")));
    assert.deepEqual(out.cycles, ["a->b->a"]);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("audit flags weak and mismatched SRI", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "tf-sri-"));
  try {
    fs.mkdirSync(path.join(dir, "plugins"), { recursive: true });
    fs.mkdirSync(path.join(dir, "schemas"), { recursive: true });
    const body = "export const x = 1;\n";
    fs.writeFileSync(path.join(dir, "plugins/w.mjs"), body);
    writeJson(path.join(dir, "schemas/providers.json"), { approvedProviders: [] });
    writeJson(path.join(dir, "registry-manifest.json"), {
      providerSchema: "schemas/providers.json",
      plugins: {
        weak: { file: "plugins/w.mjs", role: "widget", integrity: "sha256-" + crypto.createHash("sha256").update(body).digest("base64"), deps: [], providers: [] },
      },
    });
    const out1 = RUN(["audit", dir]);
    assert.ok(out1.sri_issues.includes("weak:weak"));
    writeJson(path.join(dir, "registry-manifest.json"), {
      providerSchema: "schemas/providers.json",
      plugins: {
        weak: { file: "plugins/w.mjs", role: "widget", integrity: sri("different content"), deps: [], providers: [] },
      },
    });
    const out2 = RUN(["audit", dir]);
    assert.ok(out2.sri_issues.includes("weak:mismatch"));
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

/* ---------------- audit：SourceMap 凭据回溯（外链/内联/sections） ---------------- */

function encodeVlq(value) {
  const chars = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
  let v = value < 0 ? ((-value) << 1) | 1 : value << 1;
  let out = "";
  do {
    let digit = v & 0x1f;
    v >>= 5;
    if (v > 0) digit |= 0x20;
    out += chars[digit];
  } while (v > 0);
  return out;
}

function buildMap(sources, sourcesContent, segmentLists) {
  // segmentLists: 每行 [[genCol, srcIdx, srcLine, srcCol], ...]
  let genCol = 0, srcIdx = 0, srcLine = 0, srcCol = 0;
  const groups = segmentLists.map((segs, lineNo) => {
    genCol = 0; // 每行生成列归零
    return segs.map((seg) => {
      const parts = [encodeVlq(seg[0] - genCol)];
      genCol = seg[0];
      parts.push(encodeVlq(seg[1] - srcIdx)); srcIdx = seg[1];
      parts.push(encodeVlq(seg[2] - srcLine)); srcLine = seg[2];
      parts.push(encodeVlq(seg[3] - srcCol)); srcCol = seg[3];
      return parts.join("");
    }).join(",");
  });
  return { version: 3, sources, sourcesContent, mappings: groups.join(";"), names: [] };
}

test("audit traces secret leaks through external, inline and sectioned source maps", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "tf-map-"));
  try {
    fs.mkdirSync(path.join(dir, "plugins"), { recursive: true });
    fs.mkdirSync(path.join(dir, "schemas"), { recursive: true });

    // ① 外链 source map（带 query/hash）
    const src1 = 'const key = "AKIAIOSFODNN7EXAMPLE";\n';
    const bundle1 = 'var k="AKIAIOSFODNN7EXAMPLE";\n//# sourceMappingURL=a.mjs.map?x=1#frag\n';
    const map1 = buildMap(["src/app.js"], [src1], [[[7, 0, 0, 13]]]);
    fs.writeFileSync(path.join(dir, "plugins/a.mjs"), bundle1);
    fs.writeFileSync(path.join(dir, "plugins/a.mjs.map"), JSON.stringify(map1));

    // ② 内联 Base64 source map（带 charset）
    const src2 = 'const t = "ghp_' + "a".repeat(36) + '";\n';
    const bundle2Body = 'var t="ghp_' + "a".repeat(36) + '";\n';
    const map2 = buildMap(["src/token.js"], [src2], [[[7, 0, 0, 11]]]);
    const inline = Buffer.from(JSON.stringify(map2), "utf8").toString("base64");
    const bundle2 = bundle2Body + "//# sourceMappingURL=data:application/json;charset=utf-8;base64," + inline + "\n";
    fs.writeFileSync(path.join(dir, "plugins/b.mjs"), bundle2);

    // ③ sections 分段索引 map
    const src3 = 'const s = "sk-' + "b".repeat(32) + '";\n';
    const bundle3 = 'var s="sk-' + "b".repeat(32) + '";\n//# sourceMappingURL=c.mjs.map\n';
    const sub = buildMap(["src/sec.js"], [src3], [[[7, 0, 0, 11]]]);
    const sectioned = { version: 3, file: "c.mjs", sections: [{ offset: { line: 0, column: 0 }, map: sub }] };
    fs.writeFileSync(path.join(dir, "plugins/c.mjs"), bundle3);
    fs.writeFileSync(path.join(dir, "plugins/c.mjs.map"), JSON.stringify(sectioned));

    const body = "export const core = 1;\n";
    fs.writeFileSync(path.join(dir, "plugins/core.mjs"), body);
    writeJson(path.join(dir, "schemas/providers.json"), { approvedProviders: ["aws"] });
    writeJson(path.join(dir, "registry-manifest.json"), {
      entry: "core",
      providerSchema: "schemas/providers.json",
      plugins: { core: { file: "plugins/core.mjs", role: "core", integrity: sri(body), deps: [], providers: ["aws"] } },
    });

    const out = RUN(["audit", dir]);
    assert.equal(out.ok, false);
    const byBundle = Object.fromEntries(out.secret_leaks.map((l) => [l.bundleFile, l]));
    const leak1 = byBundle["plugins/a.mjs"];
    assert.ok(leak1);
    assert.equal(leak1.kind, "akia");
    assert.equal(leak1.origSource, "src/app.js");
    assert.equal(leak1.origLine, 1);
    assert.equal(leak1.origCol, 13);
    assert.equal(leak1.genLine, 1);
    assert.equal(leak1.genCol, 7);
    const leak2 = byBundle["plugins/b.mjs"];
    assert.ok(leak2 && leak2.kind === "ghp");
    assert.equal(leak2.origSource, "src/token.js");
    const leak3 = byBundle["plugins/c.mjs"];
    assert.ok(leak3 && leak3.kind === "sk");
    assert.equal(leak3.origSource, "src/sec.js");
    // .map 文件不作为孤儿
    assert.equal(out.orphans.includes("plugins/a.mjs.map"), false);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("bench completes within time and memory budgets", { timeout: 30000 }, () => {
  const out = RUN(["bench"]);
  assert.equal(out.ok, true);
  assert.equal(out.audit_ok, true);
  assert.equal(out.modules_kept, 400);
  assert.ok(out.elapsed_s <= 0.45, "elapsed " + out.elapsed_s);
  assert.ok(out.rss_mib <= 180, "rss " + out.rss_mib);
});

