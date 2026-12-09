import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import crypto from "node:crypto";
import { execFileSync } from "node:child_process";

const BIN = path.resolve("sbomguard.mjs");

function runCli(args) {
  return JSON.parse(execFileSync(process.execPath, [BIN, ...args], { encoding: "utf8" }));
}

const B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
function vlq(value) {
  let n = value < 0 ? ((-value) << 1) | 1 : value << 1;
  let out = "";
  do {
    let digit = n & 31;
    n >>= 5;
    if (n > 0) digit |= 32;
    out += B64[digit];
  } while (n > 0);
  return out;
}
// 段：[genColDelta, srcDelta, origLineDelta, origColDelta]
function seg(a, b, c, d) {
  return vlq(a) + vlq(b) + vlq(c) + vlq(d);
}

test("clean safe SBOM", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "sbom-t1-"));
  try {
    const fp = path.join(tmp, "bom.json");
    fs.writeFileSync(
      fp,
      JSON.stringify({
        bomVersion: 1,
        components: [{
          bomRef: "core",
          purl: "pkg:npm/core@2.1.0",
          license: "MIT",
          downloadUrl: "https://registry.public.test/core-2.1.0.tgz",
          hashes: [{ alg: "SHA-256", content: "a".repeat(64) }],
        }],
        dependencies: [{ ref: "core", dependsOn: [] }],
      }),
    );
    const res = runCli(["clean", fp]);
    assert.equal(res.ok, true);
    assert.equal(res.blocked_ssrf, 0);
    assert.equal(res.blocked_purl, 0);
    assert.equal(res.blocked_license, 0);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test("audit valid SBOM dist", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "sbom-t2-"));
  try {
    const assets = path.join(tmp, "assets");
    fs.mkdirSync(assets, { recursive: true });
    const app = Buffer.from("export const app=1;\n");
    fs.writeFileSync(path.join(assets, "app.js"), app);
    fs.writeFileSync(path.join(assets, "bom.cdx"), JSON.stringify({ components: [{ bomRef: "a", purl: "pkg:npm/a@1.0.0" }] }));
    const sri = (b) => "sha384-" + crypto.createHash("sha384").update(b).digest("base64");
    fs.writeFileSync(
      path.join(tmp, "release-sbom-manifest.json"),
      JSON.stringify({
        entrypoint: { file: "assets/app.js", integrity: sri(app) },
        sbomFile: "assets/bom.cdx",
        artifacts: { a: { file: "assets/app.js", purl: "pkg:npm/a@1.0.0", isCritical: true, deps: [], integrity: sri(app) } },
      }),
    );
    const res = runCli(["audit", tmp]);
    assert.equal(res.ok, true);
    assert.deepEqual(res.orphan_assets, []);
    assert.deepEqual(res.broken_refs, []);
    assert.deepEqual(res.sri_failures, []);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test("clean blocks forged purl, weak hash, SSRF urls, denied licenses, cycles and missing deps", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "sbom-t3-"));
  try {
    const sha = "a".repeat(64);
    const fp = path.join(tmp, "bom.json");
    fs.writeFileSync(fp, JSON.stringify({
      bomVersion: 1,
      components: [
        { bomRef: "c1", purl: "pkg:npm/bad@latest",
          downloadUrl: "file:///tmp/x.tgz",
          hashes: [{ alg: "MD5", content: "d".repeat(32) }], license: "MIT" },
        { bomRef: "c2", purl: "pkg:npm/../../etc@1.0.0",
          downloadUrl: "http://169.254.169.254/latest/meta-data",
          externalRefs: [{ url: "https://good.example.com" }, { url: "ftp://bad/y" }],
          hashes: [{ alg: "sha256", content: sha }] },
        { bomRef: "c3", purl: "pkg:gem/rails@7.0",
          downloadUrl: "https://10.0.0.5/x",
          hashes: [{ alg: "SHA-384", content: "b".repeat(96) }], license: "NOASSERTION" },
        { bomRef: "c4", purl: "pkg:pypi/django@4.2.1",
          downloadUrl: "https://files.pythonhosted.org/d.tgz",
          hashes: [{ alg: "SHA-512", content: "c".repeat(128) }], license: "BSD-3-Clause" },
        { bomRef: "c5", purl: "pkg:cargo/serde@1.0",
          hashes: [{ alg: "SHA-256", content: sha }], license: "MIT OR AGPL-3.0" },
      ],
      dependencies: [
        { ref: "c1", dependsOn: ["c2"] },
        { ref: "c2", dependsOn: ["c1"] },
        { ref: "c3", dependsOn: ["ghost"] },
        { ref: "ghost", dependsOn: [] },
        { ref: "c4", dependsOn: [] },
        { ref: "c5", dependsOn: ["c5"] },
      ],
    }));
    const res = runCli(["clean", fp]);
    assert.equal(res.blocked_purl, 4);   // 3 invalid purl + 1 weak hash
    assert.equal(res.blocked_ssrf, 4);   // file + metadata http + ftp extref + 10.x
    assert.equal(res.blocked_license, 3); // missing + NOASSERTION + composite
    assert.deepEqual(res.missing_deps, ["ghost"]);
    assert.deepEqual(res.dep_cycles, [["c1", "c2", "c1"], ["c5", "c5"]]);
    assert.ok(res.sbom_violations.includes("comp:c1:invalid_purl"));
    assert.ok(res.sbom_violations.includes("comp:c1:weak_or_missing_hash"));
    assert.ok(res.sbom_violations.includes("comp:c1:unsafe_download_url"));
    assert.ok(res.sbom_violations.includes("comp:c2:unsafe_ext_ref"));
    assert.ok(res.sbom_violations.includes("comp:c2:denied_license"));
    assert.ok(res.sbom_violations.includes("comp:c3:denied_license"));
    assert.ok(res.sbom_violations.includes("comp:c5:denied_license"));
    assert.deepEqual(res.sbom_violations, [...res.sbom_violations].sort());
    // 字段确实被净化
    const byRef = Object.fromEntries(res.sbom.components.map((c) => [c.bomRef, c]));
    assert.equal(byRef.c1.purl, undefined);
    assert.equal(byRef.c1.downloadUrl, undefined);
    assert.equal(byRef.c1.weakHash, true);
    assert.deepEqual(byRef.c2.externalRefs, [{ url: "https://good.example.com" }]);
    assert.equal(byRef.c4.purl, "pkg:pypi/django@4.2.1");
    assert.equal(byRef.c4.licenseBlocked, undefined);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test("clean SSRF covers localhost, private ranges, link-local and cloud metadata", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "sbom-t4-"));
  try {
    const sha = "a".repeat(64);
    const badUrls = [
      "http://example.com/a",
      "//cdn.example.org/x",
      "https://localhost/x",
      "https://host.local/x",
      "https://svc.internal/x",
      "https://0.0.0.0/x",
      "https://127.0.0.1/x",
      "https://192.168.1.1/x",
      "https://172.16.0.1/x",
      "https://172.31.255.255/x",
      "https://[::1]/x",
      "https://[fd00::1]/x",
      "https://[fe80::1]/x",
      "https://user@host.example/x",
    ];
    const components = badUrls.map((downloadUrl, i) => ({
      bomRef: `u${i}`, purl: `pkg:npm/lib${i}@1.0.0`,
      license: "MIT", downloadUrl, hashes: [{ alg: "SHA-256", content: sha }],
    }));
    components.push({
      bomRef: "uok", purl: "pkg:npm/ok@1.0.0", license: "MIT",
      downloadUrl: "https://registry.public.test/ok.tgz",
      hashes: [{ alg: "SHA-256", content: sha }],
    });
    const fp = path.join(tmp, "bom.json");
    fs.writeFileSync(fp, JSON.stringify({ bomVersion: 1, components, dependencies: [] }));
    const res = runCli(["clean", fp]);
    assert.equal(res.blocked_ssrf, badUrls.length);
    const ok = res.sbom.components.find((c) => c.bomRef === "uok");
    assert.equal(ok.downloadUrl, "https://registry.public.test/ok.tgz");
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test("audit finds orphans, broken refs, sri failures, cycles and sourcemap secrets", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "sbom-t5-"));
  try {
    const assets = path.join(tmp, "assets");
    fs.mkdirSync(path.join(assets, "sub"), { recursive: true });
    const app = Buffer.from("export const app=1;\n");
    const good = Buffer.from("export const good=1;\n");
    const crit = Buffer.from("export const crit=2;\n");
    const weak = Buffer.from("export const weak=3;\n");
    fs.writeFileSync(path.join(assets, "app.js"), app);
    fs.writeFileSync(path.join(assets, "good.js"), good);
    fs.writeFileSync(path.join(assets, "crit.js"), crit);
    fs.writeFileSync(path.join(assets, "weak.js"), weak);
    fs.writeFileSync(path.join(assets, "sub", "orphan.json"), "{}");
    fs.writeFileSync(path.join(assets, "bom.cdx"), JSON.stringify({
      components: [{ bomRef: "good", purl: "pkg:npm/good@1.0.0" }],
    }));
    const sri = (alg, b) => `${alg}-` + crypto.createHash(alg).update(b).digest("base64");

    // 内联 Source Map：源 src/app.js 第 2 行含 AWS key，映射到生成文件第 2 行第 1 列
    const origSource = [
      "function f() {",
      "const k = 'AKIAIOSFODNN7EXAMPLE';",
      "}",
    ].join("\n");
    const mappings = [
      seg(0, 0, 0, 0),                              // gen(1,1) -> orig line 1
      [seg(0, 0, 1, 0), seg(10, 0, 0, 5)].join(","), // gen(2,1)/(2,11) -> orig line 2
    ].join(";");
    const sourceMap = {
      version: 3,
      sources: ["src/app.js"],
      sourcesContent: [origSource],
      mappings,
    };
    const inline = "data:application/json;base64," +
      Buffer.from(JSON.stringify(sourceMap)).toString("base64");
    const genFile = "export const app=1;\nconsole.log(1);\n//# sourceMappingURL=" + inline + "\n";
    fs.writeFileSync(path.join(assets, "app.js"), genFile);

    fs.writeFileSync(path.join(tmp, "release-sbom-manifest.json"), JSON.stringify({
      entrypoint: { file: "assets/app.js", integrity: sri("sha384", Buffer.from(genFile)) },
      sbomFile: "assets/bom.cdx",
      artifacts: {
        good: { file: "assets/good.js", purl: "pkg:npm/good@1.0.0",
                isCritical: false, deps: ["crit"], integrity: sri("sha384", good) },
        crit: { file: "assets/crit.js", purl: "pkg:npm/crit@1.0.0",
                isCritical: true, deps: ["good"],
                integrity: sri("sha384", Buffer.from("tampered")) },
        weak: { file: "assets/weak.js", purl: "pkg:npm/weak@9.9.9",
                isCritical: true, deps: ["nope"], integrity: sri("sha256", weak) },
        ghost: { file: "assets/missing.js", deps: [], isCritical: false },
      },
    }));

    const res = runCli(["audit", tmp]);
    assert.deepEqual(res.orphan_assets, ["assets/sub/orphan.json"]);
    const br = new Set(res.broken_refs.map((b) => `${b.entry}|${b.ref}|${b.reason}`));
    assert.ok(br.has("ghost|assets/missing.js|missing_file"));
    assert.ok(br.has("weak|nope|missing_key"));
    assert.ok(br.has("weak|pkg:npm/weak@9.9.9|unlisted_purl"));
    const sf = new Set(res.sri_failures.map((s) => `${s.entry}|${s.reason}`));
    assert.ok(sf.has("crit|mismatch"));
    assert.ok(sf.has("weak|weak_or_missing_sri"));
    assert.deepEqual(res.import_cycles, [["crit", "good", "crit"]]);
    assert.equal(res.secret_findings.length, 1);
    const f0 = res.secret_findings[0];
    assert.equal(f0.kind, "aws_key");
    assert.equal(f0.gen_file, "assets/app.js");
    assert.equal(f0.gen_line, 2);
    assert.equal(f0.gen_col, 1);
    assert.equal(f0.orig_source, "src/app.js");
    assert.equal(f0.orig_line, 2);
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
});

test("bench stays within time and memory budget", () => {
  const out = JSON.parse(execFileSync(process.execPath, [BIN, "bench"], { encoding: "utf8" }));
  assert.equal(out.ok, true);
  assert.ok(out.elapsed_sec <= 0.45, `elapsed ${out.elapsed_sec}s exceeds 0.45s`);
});
