import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import crypto from "node:crypto";
import { execFileSync } from "node:child_process";

const ROOT = path.resolve(path.dirname(new URL(import.meta.url).pathname), "..");
const run = (args) => JSON.parse(execFileSync(process.execPath, [path.join(ROOT, "extguard.mjs"), ...args], { encoding: "utf8" }));
const writeJson = (fp, obj) => fs.writeFileSync(fp, JSON.stringify(obj));

test("clean upgrades manifest_version and drops debugger permission", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "ext-t1-"));
  try {
    const fp = path.join(dir, "m.json");
    writeJson(fp, {
      manifest_version: 2,
      name: "demo",
      permissions: ["storage", "debugger"],
      host_permissions: ["https://api.public.test/*"],
      content_security_policy: { extension_pages: "script-src 'self'; object-src 'none'" },
    });
    const out = run(["clean", fp]);
    assert.equal(out.ok, true);
    assert.equal(out.manifest.manifest_version, 3);
    assert.deepEqual(out.manifest.permissions, ["storage"]);
    assert.equal(out.blocked_permissions, 1);
    assert.equal(out.hardened_policies, 1);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("audit passes on clean extension build", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "ext-t2-"));
  try {
    fs.mkdirSync(path.join(dir, "bundles"), { recursive: true });
    fs.mkdirSync(path.join(dir, "schemas"), { recursive: true });
    const body = "export const ok = 1;\n";
    fs.writeFileSync(path.join(dir, "bundles/bg.mjs"), body);
    const sri = "sha384-" + crypto.createHash("sha384").update(body).digest("base64");
    writeJson(path.join(dir, "schemas/apis.json"), { allowedApis: ["storage"] });
    writeJson(path.join(dir, "extension-build.json"), {
      entry: "bg",
      apiSchema: "schemas/apis.json",
      bundles: { bg: { file: "bundles/bg.mjs", target: "background", integrity: sri, imports: [], apis: ["storage"] } },
    });
    const out = run(["audit", dir]);
    assert.equal(out.ok, true);
    assert.deepEqual(out, {
      ok: true, orphans: [], missing_files: [], missing_imports: [],
      unknown_apis: [], sri_issues: [], cycles: [], secret_leaks: [],
    });
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("clean blocks wide host permissions and private/metadata hosts", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "ext-t3-"));
  try {
    const fp = path.join(dir, "m.json");
    writeJson(fp, {
      manifest_version: 3,
      host_permissions: [
        "https://api.public.test/v1/*",
        "https://*.cdn.public.test/a/b",
        "<all_urls>", "*://*/*", "http://*", "https://*/*", "file://*", "chrome://*", "ftp://*",
        "https://localhost/x", "https://127.0.0.1/x", "https://10.1.2.3/x",
        "https://169.254.169.254/latest/meta-data/", "https://metadata.google.internal/",
        "https://[::1]/x", "http://insecure.test/x", "https://host.internal/x",
      ],
      content_security_policy: { extension_pages: "script-src 'self'; object-src 'none'" },
    });
    const out = run(["clean", fp]);
    assert.deepEqual(out.manifest.host_permissions, [
      "https://api.public.test/v1/*",
      "https://*.cdn.public.test/a/b",
    ]);
    assert.equal(out.blocked_permissions, 15);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("clean hardens CSP tokens, remote sources and object-src", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "ext-t4-"));
  try {
    const fp = path.join(dir, "m.json");
    writeJson(fp, {
      manifest_version: 3,
      content_security_policy: {
        extension_pages:
          "script-src 'self' 'unsafe-inline' 'unsafe-eval' https://evil.test/x.js; " +
          "img-src data: blob:; object-src *",
      },
    });
    const out = run(["clean", fp]);
    const csp = out.manifest.content_security_policy.extension_pages;
    assert.ok(!csp.includes("unsafe-inline"));
    assert.ok(!csp.includes("unsafe-eval"));
    assert.ok(!csp.includes("https://evil.test/x.js"));
    assert.ok(csp.includes("img-src data: blob:") === false);
    assert.ok(csp.endsWith("object-src 'none'"));
    // unsafe-inline, unsafe-eval, remote url, data:, blob:, object token *, object rewrite
    assert.equal(out.blocked_csp_risks, 6);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("clean injects default CSP when missing", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "ext-t5-"));
  try {
    const fp = path.join(dir, "m.json");
    writeJson(fp, { manifest_version: 3 });
    const out = run(["clean", fp]);
    assert.deepEqual(out.manifest.content_security_policy, {
      extension_pages: "script-src 'self'; object-src 'none'",
    });
    assert.equal(out.hardened_policies, 1);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("clean filters content scripts, web accessible resources and externally connectable", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "ext-t6-"));
  try {
    const fp = path.join(dir, "m.json");
    writeJson(fp, {
      manifest_version: 3,
      content_security_policy: { extension_pages: "script-src 'self'; object-src 'none'" },
      content_scripts: [
        {
          matches: ["https://app.public.test/*", "https://localhost/x"],
          js: ["js/a.js", "https://cdn.evil.test/b.js", "../secret.js"],
          css: ["css/a.css"],
          world: "MAIN",
        },
        { matches: ["https://only.test/*"], js: [] },
      ],
      web_accessible_resources: [
        { resources: ["img/a.png", "*.html", "../b.txt"], matches: ["https://ok.test/*", "*://*/*"] },
      ],
      externally_connectable: { matches: ["https://call.public.test/x", "ftp://*"] },
    });
    const out = run(["clean", fp]);
    assert.equal(out.manifest.content_scripts.length, 1);
    const cs = out.manifest.content_scripts[0];
    assert.deepEqual(cs.matches, ["https://app.public.test/*"]);
    assert.deepEqual(cs.js, ["js/a.js"]);
    assert.deepEqual(cs.css, ["css/a.css"]);
    assert.equal(cs.world, "ISOLATED");
    assert.deepEqual(out.manifest.web_accessible_resources, [
      { resources: ["img/a.png"], matches: ["https://ok.test/*"] },
    ]);
    assert.deepEqual(out.manifest.externally_connectable.matches, ["https://call.public.test/x"]);
    assert.equal(out.blocked_injections, 8);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("clean strips prototype pollution keys and XSS payloads", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "ext-t7-"));
  try {
    const fp = path.join(dir, "m.json");
    writeJson(fp, {
      manifest_version: 3,
      content_security_policy: { extension_pages: "script-src 'self'; object-src 'none'" },
      description: "<script>alert(1)</script>hi",
      popupTemplate: "<img src=x onerror=alert(1)>",
      metadata: {
        author: "team",
        note: '<a href="javascript:alert(1)">x</a>',
        __proto__: { polluted: true },
        nested: { constructor: { bad: 1 }, ok: "fine" },
      },
      constructor: { bad: 1 },
    });
    const out = run(["clean", fp]);
    assert.equal(Object.prototype.polluted, undefined);
    assert.ok(!("constructor" in out.manifest));
    assert.ok(!("__proto__" in out.manifest.metadata));
    assert.ok(!("constructor" in out.manifest.metadata.nested));
    assert.equal(out.manifest.metadata.nested.ok, "fine");
    assert.equal(out.manifest.description, "alert(1)hi");
    assert.ok(!out.manifest.popupTemplate.includes("onerror"));
    assert.ok(!out.manifest.metadata.note.includes("javascript:"));
    assert.equal(out.sanitized_metadata, 5);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("clean does not mutate the input manifest", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "ext-t8-"));
  try {
    const fp = path.join(dir, "m.json");
    const input = {
      manifest_version: 2,
      permissions: ["debugger"],
      content_security_policy: { extension_pages: "script-src 'self'; object-src 'none'" },
    };
    writeJson(fp, input);
    run(["clean", fp]);
    assert.equal(input.manifest_version, 2);
    assert.deepEqual(input.permissions, ["debugger"]);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("audit detects orphans, missing files/imports, unknown apis and sri issues", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "ext-t9-"));
  try {
    fs.mkdirSync(path.join(dir, "bundles"), { recursive: true });
    fs.mkdirSync(path.join(dir, "schemas"), { recursive: true });
    const good = "export const good = 1;\n";
    const weak = "export const weak = 2;\n";
    const bad = "export const bad = 3;\n";
    fs.writeFileSync(path.join(dir, "bundles/good.mjs"), good);
    fs.writeFileSync(path.join(dir, "bundles/weak.mjs"), weak);
    fs.writeFileSync(path.join(dir, "bundles/bad.mjs"), bad);
    fs.writeFileSync(path.join(dir, "bundles/orphan.mjs"), "export const orphan = 4;\n");
    writeJson(path.join(dir, "schemas/apis.json"), { allowedApis: ["storage"] });
    writeJson(path.join(dir, "extension-build.json"), {
      entry: "good",
      apiSchema: "schemas/apis.json",
      bundles: {
        good: {
          file: "bundles/good.mjs", target: "background",
          integrity: "sha384-" + crypto.createHash("sha384").update(good).digest("base64"),
          imports: ["ghost"], apis: ["storage"],
        },
        weak: {
          file: "bundles/weak.mjs", target: "popup",
          integrity: "sha256-" + crypto.createHash("sha256").update(weak).digest("base64"),
          imports: [], apis: ["power"],
        },
        bad: {
          file: "bundles/bad.mjs", target: "content",
          integrity: "sha384-" + crypto.createHash("sha384").update("tampered").digest("base64"),
          imports: [], apis: [],
        },
        gone: { file: "bundles/missing.mjs", target: "shared", imports: [], apis: [] },
      },
    });
    const out = run(["audit", dir]);
    assert.equal(out.ok, false);
    assert.deepEqual(out.orphans, ["bundles/orphan.mjs"]);
    assert.deepEqual(out.missing_files, ["bundles/missing.mjs"]);
    assert.deepEqual(out.missing_imports, ["good->ghost"]);
    assert.deepEqual(out.unknown_apis, ["weak:power"]);
    assert.deepEqual(out.sri_issues, ["bad:mismatch", "gone:missing", "weak:weak"]);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("audit reports cycles including self loops with canonical rotation", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "ext-t10-"));
  try {
    fs.mkdirSync(path.join(dir, "bundles"), { recursive: true });
    fs.mkdirSync(path.join(dir, "schemas"), { recursive: true });
    const body = "export const x = 1;\n";
    for (const f of ["a", "b", "c", "s"]) fs.writeFileSync(path.join(dir, `bundles/${f}.mjs`), body);
    const sri = "sha384-" + crypto.createHash("sha384").update(body).digest("base64");
    const mk = (id, imports) => ({ file: `bundles/${id}.mjs`, target: "worker", integrity: sri, imports, apis: [] });
    writeJson(path.join(dir, "schemas/apis.json"), { allowedApis: [] });
    writeJson(path.join(dir, "extension-build.json"), {
      entry: "a", apiSchema: "schemas/apis.json",
      bundles: { a: mk("a", ["b"]), b: mk("b", ["c"]), c: mk("c", ["a"]), s: mk("s", ["s"]) },
    });
    const out = run(["audit", dir]);
    assert.deepEqual(out.cycles, ["a->b->c->a", "s->s"]);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

const B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
function vlq(n) {
  let x = n < 0 ? ((-n) << 1) | 1 : n << 1;
  let out = "";
  do {
    let d = x & 31;
    x >>= 5;
    if (x > 0) d |= 32;
    out += B64[d];
  } while (x > 0);
  return out;
}
const seg = (...vals) => vals.map(vlq).join("");

test("audit traces secrets through external and inline source maps", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "ext-t11-"));
  try {
    fs.mkdirSync(path.join(dir, "bundles"), { recursive: true });
    fs.mkdirSync(path.join(dir, "schemas"), { recursive: true });
    const line0 = "var a = 1;";
    const line1 = 'const password = "hunter2hunter2";';
    const line2 = 'const aws = "AKIAIOSFODNN7EXAMPLE";';
    const body = `${line0}\n${line1}\n${line2}\n//# sourceMappingURL=app.js.map?v=2#frag\n`;
    fs.writeFileSync(path.join(dir, "bundles/app.mjs"), body);
    const map = {
      version: 3,
      sources: ["src/app.ts"],
      mappings: [seg(0, 0, 0, 0), seg(18, 0, 1, 18), seg(-5, 0, 1, -5)].join(";"),
    };
    fs.writeFileSync(path.join(dir, "bundles/app.js.map"), JSON.stringify(map));

    const inlineBody = 'const t = "ghp_0123456789012345678901234567890123456";\n';
    const inlineMap = {
      version: 3,
      sources: ["src/inline.ts"],
      mappings: seg(0, 0, 0, 0),
    };
    const dataUrl = "data:application/json;charset=utf-8;base64," +
      Buffer.from(JSON.stringify(inlineMap)).toString("base64");
    fs.writeFileSync(
      path.join(dir, "bundles/inline.mjs"),
      inlineBody + "//# sourceMappingURL=" + dataUrl + "\n",
    );

    const appSri = "sha384-" + crypto.createHash("sha384").update(body).digest("base64");
    const inlineSri = "sha384-" + crypto.createHash("sha384")
      .update(inlineBody + "//# sourceMappingURL=" + dataUrl + "\n").digest("base64");
    writeJson(path.join(dir, "schemas/apis.json"), { allowedApis: [] });
    writeJson(path.join(dir, "extension-build.json"), {
      entry: "app", apiSchema: "schemas/apis.json",
      bundles: {
        app: { file: "bundles/app.mjs", target: "background", integrity: appSri, imports: [], apis: [] },
        inline: { file: "bundles/inline.mjs", target: "shared", integrity: inlineSri, imports: [], apis: [] },
      },
    });
    const out = run(["audit", dir]);
    assert.equal(out.ok, false);
    const byBundle = Object.groupBy(out.secret_leaks, (s) => s.bundleFile);
    const appLeaks = byBundle["bundles/app.mjs"];
    assert.ok(appLeaks);
    const pwd = appLeaks.find((s) => s.kind === "generic_credential");
    assert.equal(pwd.genLine, 1);
    assert.equal(pwd.genCol, 18);
    assert.equal(pwd.origSource, "src/app.ts");
    assert.equal(pwd.origLine, 1);
    assert.equal(pwd.origCol, 18);
    const aws = appLeaks.find((s) => s.kind === "aws_access_key");
    assert.equal(aws.genLine, 2);
    assert.equal(aws.origSource, "src/app.ts");
    const inlineLeaks = byBundle["bundles/inline.mjs"];
    assert.ok(inlineLeaks && inlineLeaks.some((s) => s.kind === "github_token"));
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("bench completes within the time and memory budget", () => {
  const out = run(["bench"]);
  assert.equal(out.ok, true);
  assert.equal(out.audit_ok, true);
  assert.ok(out.elapsed_s < 0.45, `bench took ${out.elapsed_s}s`);
});

test("audit resolves secrets through indexed sections source maps", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "ext-t12-"));
  try {
    fs.mkdirSync(path.join(dir, "bundles"), { recursive: true });
    fs.mkdirSync(path.join(dir, "schemas"), { recursive: true });
    // section 0 covers generated line 0; section 1 starts at line 2, column 0.
    const body =
      'const a = "safe";\n' +
      "\n" +
      'const token = "xoxb-1234567890abcdef";\n' +
      "//# sourceMappingURL=indexed.js.map\n";
    fs.writeFileSync(path.join(dir, "bundles/sec.mjs"), body);
    const indexed = {
      version: 3,
      sections: [
        {
          offset: { line: 0, column: 0 },
          map: { version: 3, sources: ["src/a.ts"], mappings: seg(0, 0, 0, 0) },
        },
        {
          offset: { line: 2, column: 0 },
          // col 15 -> src b.ts line 0 col 15
          map: { version: 3, sources: ["src/b.ts"], mappings: seg(15, 0, 0, 15) },
        },
      ],
    };
    fs.writeFileSync(path.join(dir, "bundles/indexed.js.map"), JSON.stringify(indexed));
    const sri = "sha384-" + crypto.createHash("sha384").update(body).digest("base64");
    writeJson(path.join(dir, "schemas/apis.json"), { allowedApis: [] });
    writeJson(path.join(dir, "extension-build.json"), {
      entry: "sec", apiSchema: "schemas/apis.json",
      bundles: {
        sec: { file: "bundles/sec.mjs", target: "background", integrity: sri, imports: [], apis: [] },
      },
    });
    const out = run(["audit", dir]);
    const leak = out.secret_leaks.find((s) => s.kind === "slack_token");
    assert.ok(leak, JSON.stringify(out.secret_leaks));
    assert.equal(leak.bundleFile, "bundles/sec.mjs");
    assert.equal(leak.genLine, 2);
    assert.equal(leak.origSource, "src/b.ts");
    assert.equal(leak.origLine, 0);
    assert.equal(leak.origCol, 15);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

