import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import crypto from "node:crypto";
import { execFileSync } from "node:child_process";

const GUARD = path.resolve("k8sguard.mjs");
const B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

function run(args, dir) {
  return JSON.parse(execFileSync(process.execPath, [GUARD, ...args], {
    encoding: "utf8",
    cwd: dir ? undefined : undefined,
    env: { ...process.env, TMPDIR: process.env.TMPDIR || os.tmpdir() },
  }));
}
function clean(dir, payload) {
  const fp = path.join(dir, "w.json");
  fs.writeFileSync(fp, JSON.stringify(payload));
  return run(["clean", fp]);
}
function audit(dir) {
  return run(["audit", dir]);
}
function sriOf(algo, body) {
  return `${algo}-${crypto.createHash(algo).update(body).digest("base64")}`;
}
function writeTree(dir, tree) {
  for (const [rel, content] of Object.entries(tree)) {
    const fp = path.join(dir, rel);
    fs.mkdirSync(path.dirname(fp), { recursive: true });
    fs.writeFileSync(fp, content);
  }
}
function vlqEncode(values) {
  let out = "";
  for (const num of values) {
    let n = num < 0 ? ((-num) << 1) | 1 : num << 1;
    do {
      let digit = n & 31;
      n >>>= 5;
      if (n > 0) digit |= 32;
      out += B64[digit];
    } while (n > 0);
  }
  return out;
}
/* 构造把 orig(0,0)->gen(0,0)、orig(0,col)->gen(0,col) 的 source map */
function makeSourceMap(sourceName, sourceContent, secretCol = 0, genCol = secretCol) {
  const fields = [];
  fields.push(vlqEncode([0, 0, 0, 0]));
  if (genCol > 0) fields.push(vlqEncode([genCol, 0, 0, secretCol]));
  else if (secretCol > 0) fields.push(vlqEncode([0, 0, 0, secretCol]));
  return {
    version: 3,
    sources: [sourceName],
    sourcesContent: [sourceContent],
    mappings: fields.join(",") + ";;",
    names: [],
  };
}

const DIG = "b".repeat(64);
const GOOD_IMAGE = `ghcr.io/org/web@sha256:${DIG}`;

test("clean strips hostNetwork and privileged flag", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "k8s-t1-"));
  try {
    const out = clean(dir, {
      workloads: [{
        name: "web",
        namespace: "default",
        hostNetwork: true,
        automountServiceAccountToken: false,
        containers: [{
          name: "c1",
          image: GOOD_IMAGE,
          securityContext: { privileged: true, allowPrivilegeEscalation: false, runAsNonRoot: true, runAsUser: 10001, readOnlyRootFilesystem: true, capabilities: { add: [], drop: ["ALL"] } },
        }],
      }],
    });
    assert.equal(out.ok, true);
    assert.equal(out.workloads_kept, 1);
    assert.equal(out.config.workloads[0].hostNetwork, false);
    assert.equal(out.config.workloads[0].containers[0].securityContext.privileged, false);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("audit passes on clean plugin dist", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "k8s-t2-"));
  try {
    fs.mkdirSync(path.join(dir, "plugins"), { recursive: true });
    fs.mkdirSync(path.join(dir, "schemas"), { recursive: true });
    const body = "export const ok = 1;\n";
    fs.writeFileSync(path.join(dir, "plugins/core.mjs"), body);
    writeTree(dir, {
      "schemas/permissions.json": JSON.stringify({ allowedPermissions: ["pods:read"] }),
      "console-manifest.json": JSON.stringify({
        entry: "core",
        schemaFile: "schemas/permissions.json",
        modules: { core: { file: "plugins/core.mjs", kind: "core", integrity: sriOf("sha384", body), imports: [], permissions: ["pods:read"] } },
      }),
    });
    const out = audit(dir);
    assert.equal(out.ok, true);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

/* ---------------- 净化：宿主机逃逸 ---------------- */

test("clean blocks all host namespaces, hostPath volumes and dangling mounts", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "k8s-t3-"));
  try {
    const out = clean(dir, { workloads: [{
      name: "w", hostNetwork: true, hostPID: true, hostIPC: true,
      automountServiceAccountToken: true,
      volumes: [
        { name: "keep", type: "emptyDir" },
        { name: "sock", type: "HOSTPATH", hostPath: { path: "/var/run/docker.sock" } },
        { name: "direct", hostPath: { path: "/etc" } },
      ],
      containers: [{
        name: "c", image: GOOD_IMAGE,
        volumeMounts: [
          { name: "keep", mountPath: "/keep" },
          { name: "sock", mountPath: "/sock" },
          { name: "direct", mountPath: "/etc" },
        ],
      }],
    }] });
    assert.equal(out.stripped_host_escape, 5); // 3 namespace + 2 hostPath volumes
    assert.equal(out.hardened_policies, 2);    // automount + drop ALL
    const w = out.config.workloads[0];
    assert.deepEqual(w.hostNetwork, false);
    assert.deepEqual(w.hostPID, false);
    assert.deepEqual(w.hostIPC, false);
    assert.deepEqual(w.automountServiceAccountToken, false);
    assert.deepEqual(w.volumes.map((v) => v.name), ["keep"]);
    assert.deepEqual(w.containers[0].volumeMounts.map((m) => m.name), ["keep"]);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

/* ---------------- 净化：特权与能力收口 ---------------- */

test("clean hardens securityContext and strips dangerous capabilities", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "k8s-t4-"));
  try {
    const out = clean(dir, { workloads: [{
      name: "w",
      containers: [{
        name: "c", image: GOOD_IMAGE,
        securityContext: {
          privileged: true,
          allowPrivilegeEscalation: true,
          runAsNonRoot: false,
          readOnlyRootFilesystem: false,
          runAsUser: 0,
          capabilities: { add: ["cap_sys_admin", "NET_RAW", "CHOWN", "CAP_ALL"], drop: ["CHOWN"] },
        },
      }],
    }] });
    assert.equal(out.blocked_privileges, 8); // 5 context violations + 3 dangerous caps (ALL dedupes)
    assert.equal(out.hardened_policies, 1);  // drop ALL added
    const sc = out.config.workloads[0].containers[0].securityContext;
    assert.deepEqual(sc.privileged, false);
    assert.deepEqual(sc.allowPrivilegeEscalation, false);
    assert.deepEqual(sc.runAsNonRoot, true);
    assert.deepEqual(sc.readOnlyRootFilesystem, true);
    assert.equal(sc.runAsUser, 10001);
    assert.deepEqual(sc.capabilities.add, ["CHOWN"]);
    assert.ok(sc.capabilities.drop.includes("ALL"));
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("clean fills defaults when securityContext is absent and counts drop ALL only once", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "k8s-t5-"));
  try {
    const out = clean(dir, { workloads: [{
      name: "w",
      containers: [{ name: "c", image: GOOD_IMAGE, securityContext: { capabilities: { drop: ["cap_all"] } } }],
    }] });
    assert.equal(out.blocked_privileges, 0);
    assert.equal(out.hardened_policies, 0);
    const sc = out.config.workloads[0].containers[0].securityContext;
    assert.equal(sc.runAsUser, undefined);
    assert.deepEqual(sc.capabilities.drop, ["cap_all"]);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

/* ---------------- 净化：镜像卡口 ---------------- */

test("clean blocks untagged, private-registry and :latest images; drops emptied workloads", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "k8s-t6-"));
  try {
    const mk = (image) => ({ name: "c", image });
    const out = clean(dir, { workloads: [
      { name: "bad-latest", containers: [mk("registry.example.com/org/app:latest")] },
      { name: "bad-localhost", containers: [mk(`localhost:5000/org/app@sha256:${DIG}`)] },
      { name: "bad-ip", containers: [mk(`10.0.0.5/org/app@sha256:${DIG}`)] },
      { name: "bad-metadata", containers: [mk(`169.254.1.1/latest@sha256:${DIG}`)] },
      { name: "bad-v6", containers: [mk(`[::1]/org/app@sha256:${DIG}`)] },
      { name: "bad-digest", containers: [mk(`ghcr.io/org/app@sha256:${"A".repeat(64)}`)] },
      { name: "bad-nohost", containers: [mk(`app@sha256:${DIG}`)] },
      { name: "mixed", containers: [
        mk(`192.168.1.1/x@sha256:${DIG}`),
        mk(GOOD_IMAGE),
      ] },
    ] });
    assert.equal(out.blocked_images, 8);
    assert.equal(out.workloads_kept, 1);
    assert.equal(out.config.workloads[0].name, "mixed");
    assert.equal(out.config.workloads[0].containers.length, 1);
    assert.equal(out.config.workloads[0].containers[0].image, GOOD_IMAGE);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

/* ---------------- 净化：凭据脱敏 ---------------- */

test("clean redacts sensitive env names and secret-shaped values, keeps reference values", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "k8s-t7-"));
  try {
    const out = clean(dir, { workloads: [{
      name: "w",
      containers: [{
        name: "c", image: GOOD_IMAGE,
        env: [
          { name: "PLAIN", value: "hello" },
          { name: "MY_PASSWORD", value: "p@ssw0rd" },
          { name: "AWS_CREDS", value: "AKIAIOSFODNN7EXAMPLE" },
          { name: "GH", value: `ghp_${"a".repeat(36)}` },
          { name: "OPENAI", value: `sk-${"a".repeat(32)}` },
          { name: "LIVE", value: `k8s_live_${"x".repeat(20)}` },
          { name: "JWTISH", value: "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcDEF_-gh" },
          { name: "PEM", value: "-----BEGIN RSA PRIVATE KEY-----\nMIIE" },
          { name: "REF1", value: "secretRef:vault/key" },
          { name: "REF2", value: "vault:secret/data/x" },
          { name: "INJECTED", valueFrom: { secretKeyRef: { name: "s", key: "k" } } },
        ],
      }],
    }] });
    assert.equal(out.redacted_secrets, 7);
    const env = out.config.workloads[0].containers[0].env;
    const byName = Object.fromEntries(env.map((e) => [e.name, e]));
    assert.deepEqual(byName.MY_PASSWORD, { name: "MY_PASSWORD", valueFrom: { secretRef: "redacted" } });
    assert.deepEqual(byName.AWS_CREDS.valueFrom, { secretRef: "redacted" });
    assert.equal(byName.REF1.value, "secretRef:vault/key");
    assert.equal(byName.REF2.value, "vault:secret/data/x");
    assert.deepEqual(byName.INJECTED.valueFrom, { secretKeyRef: { name: "s", key: "k" } });
    assert.equal(byName.PLAIN.value, "hello");
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

/* ---------------- 净化：注解与原型污染 ---------------- */

test("clean sanitizes pollution keys, comments, tags, event handlers and obfuscated schemes", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "k8s-t8-"));
  try {
    const out = clean(dir, { workloads: [{
      name: "w",
      annotations: {
        __proto__: { polluted: 1 },
        constructor: "x",
        prototype: "y",
        note: "<!-- secret --!><p>hi</p><script>alert(1)</script><b onclick='steal()'>x</b>",
        link: '<a href="&#106;avascript:alert(1)">x</a><img src="data:text/html,x">',
        style: '<div style="width:1px"><span style="background:url(javascript:1)">x</span></div>',
        nested: "<svg><script>x</script></svg><iframe src='x'></iframe>",
        clean: "normal description",
      },
      containers: [{ name: "c", image: GOOD_IMAGE }],
    }] });
    assert.equal(out.sanitized_annotations, 6); // 2 enumerable pollution keys + 4 changed values
    const a = out.config.workloads[0].annotations;
    assert.equal(Object.hasOwn(a, "__proto__"), false);
    assert.equal(Object.hasOwn(a, "constructor"), false);
    assert.equal(Object.hasOwn(a, "prototype"), false);
    assert.equal(a.note, "<p>hi</p><b>x</b>");
    assert.equal(a.link, '<a >x</a><img >');
    assert.equal(a.style, '<div style="width:1px"><span >x</span></div>');
    assert.equal(a.nested, "");
    assert.equal(a.clean, "normal description");
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("clean strips __proto__ pollution keys parsed from JSON without polluting prototypes", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "k8s-t8b-"));
  try {
    const fp = path.join(dir, "w.json");
    fs.writeFileSync(fp, JSON.stringify({
      workloads: [{
        name: "w",
        annotations: JSON.parse('{"__proto__":{"polluted":true},"constructor":"x","prototype":"y","ok":"v"}'),
        containers: [{ name: "c", image: GOOD_IMAGE }],
      }],
    }));
    const out = run(["clean", fp]);
    assert.equal(out.sanitized_annotations, 3);
    const a = out.config.workloads[0].annotations;
    assert.deepEqual(Object.keys(a), ["ok"]);
    assert.equal(({}).polluted, undefined);
    assert.equal(a.ok, "v");
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("clean does not mutate the input document", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "k8s-t9-"));
  try {
    const payload = { workloads: [{
      name: "w", hostNetwork: true,
      annotations: { x: "<script>a</script>" },
      containers: [{ name: "c", image: GOOD_IMAGE, securityContext: { privileged: true } }],
    }] };
    const snapshot = JSON.stringify(payload);
    clean(dir, payload);
    assert.equal(JSON.stringify(payload), snapshot);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

/* ---------------- 审计：孤儿 / 缺失 / 权限 / SRI ---------------- */

test("audit detects orphans, missing files, missing imports, unknown perms and SRI failures", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "k8s-t10-"));
  try {
    const coreBody = "export const core = 1;\n";
    const plugBody = "import './core.mjs';\nexport const p = 2;\n";
    writeTree(dir, {
      "plugins/core.mjs": coreBody,
      "plugins/plugin.mjs": plugBody,
      "plugins/unregistered.mjs": "export const ghost = 1;\n",
      "extra.json": "{}\n",
      "schemas/permissions.json": JSON.stringify({ allowedPermissions: ["pods:read"] }),
      "console-manifest.json": JSON.stringify({
        entry: "core",
        schemaFile: "schemas/permissions.json",
        modules: {
          core: { file: "plugins/core.mjs", kind: "core", integrity: sriOf("sha384", coreBody), imports: [], permissions: ["pods:read"] },
          plugin: { file: "plugins/plugin.mjs", kind: "plugin", integrity: sriOf("sha256", plugBody), imports: ["core", "ghost-mod"], permissions: ["pods:read", "nodes:admin"] },
          shared: { file: "plugins/missing.mjs", kind: "shared", integrity: null, imports: [] },
          escape: { file: "../escape.mjs", kind: "plugin", integrity: sriOf("sha384", "x"), imports: [] },
        },
      }),
    });
    const out = audit(dir);
    assert.equal(out.ok, false);
    assert.deepEqual(out.orphans, ["extra.json", "plugins/unregistered.mjs"]);
    assert.ok(out.missing_files.includes("plugins/missing.mjs"));
    assert.ok(out.missing_files.includes("../escape.mjs"));
    assert.deepEqual(out.missing_imports, ["plugin->ghost-mod"]);
    assert.deepEqual(out.unknown_permissions, ["plugin:nodes:admin"]);
    assert.ok(out.sri_issues.includes("plugin:weak"));
    assert.ok(out.sri_issues.includes("shared:missing"));
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("audit reports SRI mismatch when a core script is tampered", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "k8s-t11-"));
  try {
    writeTree(dir, {
      "plugins/core.mjs": "export const tampered = true;\n",
      "schemas/permissions.json": JSON.stringify({ allowedPermissions: [] }),
      "console-manifest.json": JSON.stringify({
        entry: "core",
        schemaFile: "schemas/permissions.json",
        modules: {
          core: { file: "plugins/core.mjs", kind: "core", integrity: sriOf("sha512", "original content"), imports: [], permissions: [] },
        },
      }),
    });
    const out = audit(dir);
    assert.deepEqual(out.sri_issues, ["core:mismatch"]);
    assert.equal(out.ok, false);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("audit flags missing schemaFile", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "k8s-t12-"));
  try {
    const body = "export const x=1;\n";
    writeTree(dir, {
      "plugins/core.mjs": body,
      "console-manifest.json": JSON.stringify({
        entry: "core",
        schemaFile: "schemas/gone.json",
        modules: { core: { file: "plugins/core.mjs", kind: "core", integrity: sriOf("sha384", body), imports: [], permissions: [] } },
      }),
    });
    const out = audit(dir);
    assert.deepEqual(out.missing_files, ["schemas/gone.json"]);
    assert.equal(out.ok, false);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

/* ---------------- 审计：循环依赖归并 ---------------- */

test("audit enumerates simple cycles rotated, deduplicated and sorted", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "k8s-t13-"));
  try {
    writeTree(dir, {
      "schemas/p.json": JSON.stringify({ allowedPermissions: [] }),
      "console-manifest.json": JSON.stringify({
        entry: "a",
        schemaFile: "schemas/p.json",
        modules: {
          a: { file: "a.mjs", kind: "shared", imports: ["b", "c"], permissions: [] },
          b: { file: "b.mjs", kind: "shared", imports: ["a"], permissions: [] },
          c: { file: "c.mjs", kind: "shared", imports: ["a"], permissions: [] },
          d: { file: "d.mjs", kind: "shared", imports: ["d"], permissions: [] },
          iso: { file: "iso.mjs", kind: "shared", imports: [], permissions: [] },
        },
      }),
    });
    for (const f of ["a.mjs", "b.mjs", "c.mjs", "d.mjs", "iso.mjs"]) {
      fs.writeFileSync(path.join(dir, f), "export const x=1;\n");
    }
    const out = audit(dir);
    assert.deepEqual(out.cycles, ["a->b->a", "a->c->a", "d->d->d"]);
    assert.equal(out.ok, false);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("audit finds nested 3-node cycle without spurious repeats", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "k8s-t14-"));
  try {
    writeTree(dir, {
      "schemas/p.json": JSON.stringify({ allowedPermissions: [] }),
      "console-manifest.json": JSON.stringify({
        entry: "a",
        schemaFile: "schemas/p.json",
        modules: {
          a: { file: "a.mjs", kind: "shared", imports: ["b"], permissions: [] },
          b: { file: "b.mjs", kind: "shared", imports: ["c"], permissions: [] },
          c: { file: "c.mjs", kind: "shared", imports: ["a", "b"], permissions: [] },
        },
      }),
    });
    for (const f of ["a.mjs", "b.mjs", "c.mjs"]) fs.writeFileSync(path.join(dir, f), "export const x=1;\n");
    const out = audit(dir);
    assert.deepEqual(out.cycles, ["a->b->c->a", "b->c->b"]);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

/* ---------------- 审计：SourceMap 凭据反向定位 ---------------- */

test("audit traces leaked credentials from external source map back to origin", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "k8s-t15-"));
  try {
    const secret = `k8s_live_${"z".repeat(20)}`;
    const orig = `const token = "${secret}";\nexport default token;\n`;
    const col = orig.indexOf(secret);
    const map = makeSourceMap("../src/plugin.ts", orig, col, col);
    const bundle = `const token = "${secret}";\nexport default token;\n//# sourceMappingURL=plugin.mjs.map?build=42#chunk\n`;
    writeTree(dir, {
      "plugins/plugin.mjs": bundle,
      "plugins/plugin.mjs.map": JSON.stringify(map),
      "schemas/p.json": JSON.stringify({ allowedPermissions: [] }),
      "console-manifest.json": JSON.stringify({
        entry: "plugin",
        schemaFile: "schemas/p.json",
        modules: {
          plugin: { file: "plugins/plugin.mjs", kind: "plugin", integrity: sriOf("sha384", bundle), imports: [], permissions: [] },
        },
      }),
    });
    const out = audit(dir);
    assert.equal(out.secret_leaks.length, 1);
    const leak = out.secret_leaks[0];
    assert.equal(leak.bundleFile, "plugins/plugin.mjs");
    assert.equal(leak.origSource, "../src/plugin.ts");
    assert.equal(leak.origLine, 0);
    assert.equal(leak.origCol, col);
    assert.equal(leak.genLine, 0);
    assert.equal(leak.genCol, col);
    assert.equal(leak.kind, "k8s_live_token");
    assert.equal(out.ok, false);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("audit parses inline base64 data-URL source maps and sectioned indexes", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "k8s-t16-"));
  try {
    const secret = `ghp_${"g".repeat(36)}`;
    const orig = `export const t = "${secret}";\n`;
    const col = orig.indexOf(secret);
    const map = makeSourceMap("inline.js", orig, col, col);
    const dataUrl = "data:application/json;charset=utf-8;base64," + Buffer.from(JSON.stringify(map)).toString("base64");
    const bundle = `export const t = "${secret}";\n//# sourceMappingURL=${dataUrl}\n`;

    const secSecret = "AKIAIOSFODNN7EXAMPLE";
    const secOrig = `const aws = "${secSecret}";\n`;
    const secCol = secOrig.indexOf(secSecret);
    const secMap = makeSourceMap("section.js", secOrig, secCol, secCol);
    const sectioned = { version: 3, sections: [{ offset: { line: 0, column: 0 }, map: secMap }] };
    const bundle2 = `const aws = "${secSecret}";\n//# sourceMappingURL=sectioned.js.map\n`;

    writeTree(dir, {
      "plugins/inline.mjs": bundle,
      "plugins/sectioned.mjs": bundle2,
      "plugins/sectioned.js.map": JSON.stringify(sectioned),
      "schemas/p.json": JSON.stringify({ allowedPermissions: [] }),
      "console-manifest.json": JSON.stringify({
        entry: "inline",
        schemaFile: "schemas/p.json",
        modules: {
          inline: { file: "plugins/inline.mjs", kind: "plugin", integrity: sriOf("sha384", bundle), imports: [], permissions: [] },
          sectioned: { file: "plugins/sectioned.mjs", kind: "plugin", integrity: sriOf("sha384", bundle2), imports: [], permissions: [] },
        },
      }),
    });
    const out = audit(dir);
    const kinds = out.secret_leaks.map((l) => l.kind).sort();
    assert.deepEqual(kinds, ["aws_access_key", "github_token"]);
    const aws = out.secret_leaks.find((l) => l.kind === "aws_access_key");
    assert.equal(aws.bundleFile, "plugins/sectioned.mjs");
    assert.equal(aws.origSource, "section.js");
    assert.equal(aws.origCol, secCol);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("audit reports no secret leaks for bundles without source maps", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "k8s-t17-"));
  try {
    const body = "export const t = 'k8s_live_aaaaaaaaaaaaaaaaaaaa';\n";
    writeTree(dir, {
      "plugins/core.mjs": body,
      "schemas/p.json": JSON.stringify({ allowedPermissions: [] }),
      "console-manifest.json": JSON.stringify({
        entry: "core",
        schemaFile: "schemas/p.json",
        modules: {
          core: { file: "plugins/core.mjs", kind: "core", integrity: sriOf("sha384", body), imports: [], permissions: [] },
        },
      }),
    });
    const out = audit(dir);
    assert.deepEqual(out.secret_leaks, []);
    assert.equal(out.ok, true);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

/* ---------------- 边界与混淆对抗 ---------------- */

test("clean defeats nested and mixed-case XSS obfuscation and unclosed danger tags", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "k8s-t18-"));
  try {
    const out = clean(dir, { workloads: [{
      name: "w",
      annotations: {
        a: "<ScRiPt>evil()</ScRiPt><img OnErRoR='x()' src=1>",
        b: "<iframe src='x'>never closed",
        c: '<a href="  jAvAsCrIpT:1 ">x</a><a href="vbscript:msgbox">y</a>',
        d: "<p style='x:expression(alert(1))'>p</p><style>@import url(evil.css)</style>",
        e: "<!--><svg onload=alert(1)// -->tail",
        f: "<scripted>keep me</scripted>",
      },
      containers: [{ name: "c", image: GOOD_IMAGE }],
    }] });
    const a = out.config.workloads[0].annotations;
    assert.equal(out.sanitized_annotations, 5);
    assert.equal(a.a, "<img src=1>");
    assert.equal(a.b, "");
    assert.equal(a.c, "<a >x</a><a >y</a>");
    assert.equal(a.d, "<p >p</p>");
    assert.equal(a.e, "tail");
    assert.equal(a.f, "<scripted>keep me</scripted>");
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("clean blocks full private IP range variants and bad digest shapes", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "k8s-t19-"));
  try {
    const bad = [
      `172.16.0.1/o/a@sha256:${DIG}`,
      `172.31.255.255/o/a@sha256:${DIG}`,
      `172.32.0.1/o/a@sha256:${"g".repeat(64)}`, // 172.32 公网段但摘要含非法字符
      `127.0.0.1:8080/o/a@sha256:${DIG}`,
      `0.0.0.0/o/a@sha256:${DIG}`,
      `[::1]:5000/o/a@sha256:${DIG}`,
      `ghcr.io/org/a@sha256:${"c".repeat(63)}`, // 长度只有 63
      "ghcr.io/org/a@sha256:z" + "z".repeat(63), // 长度 64 但含非十六进制字符
      "ghcr.io/org/a@sha512:" + "d".repeat(64), // 错误的算法锚点
    ];
    const workloads = bad.map((image, i) => ({ name: `w${i}`, containers: [{ name: "c", image }] }));
    const out = clean(dir, { workloads });
    assert.equal(out.blocked_images, bad.length);
    assert.equal(out.workloads_kept, 0);

    /* 172.32 不在保留段，应放行 */
    const good = clean(dir, { workloads: [{
      name: "ok",
      containers: [{ name: "c", image: `172.32.0.1/o/a@sha256:${DIG}` }],
    }] });
    assert.equal(good.workloads_kept, 1);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("audit maps secret on a later origin line through multi-line VLQ mappings", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "k8s-t20-"));
  try {
    const secret = `ghp_${"h".repeat(36)}`;
    const lines = ["import x from './x';", "const t = 1;", `export const k = "${secret}";`, "export default k;"];
    const orig = lines.join("\n") + "\n";
    const origLine = 2;
    const origCol = lines[2].indexOf(secret);
    /* mappings: gen(0,0)->src0(0,0); gen(1,0)->src0(1,0); gen(2,origCol)->src0(2,origCol) */
    const mappings = [
      vlqEncode([0, 0, 0, 0]),
      vlqEncode([0, 0, 1, 0]),
      vlqEncode([origCol, 0, 1, origCol]),
    ].join(";") + ";;";
    const map = { version: 3, sources: ["src/bundle.js"], sourcesContent: [orig], mappings, names: [] };
    const bundle = orig + "//# sourceMappingURL=bundle.js.map\n";
    writeTree(dir, {
      "plugins/bundle.mjs": bundle,
      "plugins/bundle.js.map": JSON.stringify(map),
      "schemas/p.json": JSON.stringify({ allowedPermissions: [] }),
      "console-manifest.json": JSON.stringify({
        entry: "bundle",
        schemaFile: "schemas/p.json",
        modules: {
          bundle: { file: "plugins/bundle.mjs", kind: "core", integrity: sriOf("sha384", bundle), imports: [], permissions: [] },
        },
      }),
    });
    const out = audit(dir);
    assert.equal(out.secret_leaks.length, 1);
    const leak = out.secret_leaks[0];
    assert.equal(leak.origLine, origLine);
    assert.equal(leak.origCol, origCol);
    assert.equal(leak.genLine, origLine);
    assert.equal(leak.genCol, origCol);
    assert.equal(leak.kind, "github_token");
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("audit treats absolute and traversal schema/module paths as missing and ignores SRI for non-tracked kinds", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "k8s-t21-"));
  try {
    writeTree(dir, {
      "plugins/m.mjs": "export const m=1;\n",
      "console-manifest.json": JSON.stringify({
        entry: "m",
        schemaFile: "/etc/schemas/p.json",
        modules: {
          m: { file: "plugins/m.mjs", kind: "data", integrity: "md5-deadbeef", imports: [], permissions: ["anything"] },
        },
      }),
    });
    const out = audit(dir);
    assert.deepEqual(out.missing_files, ["/etc/schemas/p.json"]);
    assert.deepEqual(out.sri_issues, []); // data kind is not SRI-tracked
    assert.deepEqual(out.unknown_permissions, []); // schema missing => no permission baseline
    assert.equal(out.ok, false);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("clean leaves already-compliant workloads untouched and counts nothing", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "k8s-t22-"));
  try {
    const payload = { workloads: [{
      name: "w",
      hostNetwork: false, hostPID: false, hostIPC: false,
      automountServiceAccountToken: false,
      annotations: { desc: "plain text description" },
      containers: [{
        name: "c",
        image: GOOD_IMAGE,
        securityContext: {
          privileged: false, allowPrivilegeEscalation: false, runAsNonRoot: true,
          readOnlyRootFilesystem: true, runAsUser: 10001,
          capabilities: { add: ["CHOWN"], drop: ["ALL"] },
        },
        env: [{ name: "LOG_LEVEL", value: "info" }],
      }],
    }] };
    const out = clean(dir, payload);
    assert.equal(out.stripped_host_escape, 0);
    assert.equal(out.blocked_privileges, 0);
    assert.equal(out.hardened_policies, 0);
    assert.equal(out.blocked_images, 0);
    assert.equal(out.redacted_secrets, 0);
    assert.equal(out.sanitized_annotations, 0);
    assert.deepEqual(out.config.workloads, payload.workloads);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("clean handles private-address boundary hosts and JWT-looking but non-JWT strings", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "k8s-t23-"));
  try {
    const out = clean(dir, { workloads: [
      { name: "low-edge", containers: [{ name: "c", image: `172.15.255.255/o/a@sha256:${DIG}` }] },
      { name: "high-edge", containers: [{ name: "c", image: `172.32.0.0/o/a@sha256:${DIG}` }] },
      { name: "jwt-env", containers: [{
        name: "c", image: GOOD_IMAGE,
        env: [
          { name: "MAYBE", value: "eyJabc.eyJdef.xyz" },
          { name: "REAL_JWT", value: "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c" },
        ],
      }] },
    ] });
    assert.equal(out.blocked_images, 0);
    assert.equal(out.workloads_kept, 3);
    const env = out.config.workloads[2].containers[0].env;
    assert.deepEqual(env[0].valueFrom, { secretRef: "redacted" }); // eyJ 头的三段 token 命中 JWT 模式
    assert.deepEqual(env[1].valueFrom, { secretRef: "redacted" });
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("audit excludes source maps from orphans and walks nested orphan directories", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "k8s-t24-"));
  try {
    const body = "export const x=1;\n";
    writeTree(dir, {
      "plugins/core.mjs": body,
      "plugins/core.mjs.map": "{}",
      "plugins/nested/ghost.mjs": "export const g=1;\n",
      "plugins/notes.txt": "ignore me",
      "schemas/p.json": JSON.stringify({ allowedPermissions: [] }),
      "console-manifest.json": JSON.stringify({
        entry: "core",
        schemaFile: "schemas/p.json",
        modules: {
          core: { file: "plugins/core.mjs", kind: "core", integrity: sriOf("sha512", body), imports: [], permissions: [] },
        },
      }),
    });
    const out = audit(dir);
    assert.deepEqual(out.orphans, ["plugins/nested/ghost.mjs"]);
    assert.deepEqual(out.sri_issues, []); // sha512 是受认可的强算法
    assert.equal(out.ok, false);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("audit traces leaks in a multi-source indexed source map to the right origin file", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "k8s-t25-"));
  try {
    const secret = `sk-${"s".repeat(32)}`;
    const srcA = "export const a = 1;\n";
    const srcB = `export const b = "${secret}";\n`;
    const col = srcB.indexOf(secret);
    /* srcB 中 secret 位于源行 0；映射：行0->src0(0,0)，行1->src1(0,col)，再补仅推进生成列的段 */
    const mappings = [
      vlqEncode([0, 0, 0, 0]),
      [vlqEncode([0, 1, 0, col]), vlqEncode([col, 0, 0, 0])].join(","),
    ].join(";");
    const map = {
      version: 3,
      sources: ["src/a.js", "src/b.js"],
      sourcesContent: [srcA, srcB],
      mappings,
      names: [],
    };
    const bundle = `export const a = 1;\nexport const b = "${secret}";\n//# sourceMappingURL=multi.js.map\n`;
    writeTree(dir, {
      "plugins/multi.mjs": bundle,
      "plugins/multi.js.map": JSON.stringify(map),
      "schemas/p.json": JSON.stringify({ allowedPermissions: [] }),
      "console-manifest.json": JSON.stringify({
        entry: "multi",
        schemaFile: "schemas/p.json",
        modules: {
          multi: { file: "plugins/multi.mjs", kind: "plugin", integrity: sriOf("sha384", bundle), imports: [], permissions: [] },
        },
      }),
    });
    const out = audit(dir);
    assert.equal(out.secret_leaks.length, 1);
    const leak = out.secret_leaks[0];
    assert.equal(leak.origSource, "src/b.js");
    assert.equal(leak.origLine, 0);
    assert.equal(leak.origCol, col);
    assert.equal(leak.genLine, 1);
    assert.equal(leak.genCol, col);
    assert.equal(leak.kind, "openai_key");
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("clean and audit tolerate empty and malformed inputs without crashing", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "k8s-t26-"));
  try {
    const empty = clean(dir, {});
    assert.equal(empty.workloads_kept, 0);
    assert.equal(empty.ok, true);

    const nullish = clean(dir, { workloads: [null, { containers: [] }] });
    assert.equal(nullish.workloads_kept, 0);

    const body = "export const x=1;\n";
    const secret = `ghp_${"q".repeat(36)}`;
    const brokenMap = JSON.stringify({ version: 3, sources: ["x.js"], sourcesContent: [`const t="${secret}";`], mappings: "!!!not-base64!!!", names: [] });
    const plainData = "data:application/json;charset=utf-8," + encodeURIComponent(JSON.stringify(
      makeSourceMap("p.js", `const t="${secret}";\n`, 10, 10),
    ));
    writeTree(dir, {
      "plugins/broken.mjs": `export const x=1;\n//# sourceMappingURL=broken.js.map\n`,
      "plugins/broken.js.map": brokenMap,
      "plugins/inline.mjs": `export const y=2;\n//# sourceMappingURL=${plainData}\n`,
      "plugins/escape.mjs": `export const z=3;\n//# sourceMappingURL=../../etc/evil.js.map\n`,
      "schemas/p.json": JSON.stringify({ allowedPermissions: [] }),
      "console-manifest.json": JSON.stringify({
        entry: "broken",
        schemaFile: "schemas/p.json",
        modules: {
          broken: { file: "plugins/broken.mjs", kind: "plugin", integrity: sriOf("sha384", body), imports: [], permissions: [] },
          inline: { file: "plugins/inline.mjs", kind: "plugin", integrity: sriOf("sha384", `export const y=2;\n//# sourceMappingURL=${plainData}\n`), imports: [], permissions: [] },
          escape: { file: "plugins/escape.mjs", kind: "plugin", integrity: sriOf("sha384", `export const z=3;\n//# sourceMappingURL=../../etc/evil.js.map\n`), imports: [], permissions: [] },
        },
      }),
    });
    const out = audit(dir);
    /* 畸形 map 不崩溃；内联明文 data URL 中的凭据仍被定位；越界 map 静默跳过 */
    const kinds = out.secret_leaks.map((l) => l.kind);
    assert.ok(kinds.includes("github_token"));
    assert.equal(out.secret_leaks.filter((l) => l.bundleFile === "plugins/escape.mjs").length, 0);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

