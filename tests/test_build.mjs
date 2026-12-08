import "./setup_env.mjs";
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import crypto from "node:crypto";
import { auditBuild } from "../svgshield.mjs";

const B64CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

function vlq(v) {
  let x = v < 0 ? ((-v) << 1) + 1 : v << 1;
  let out = "";
  do {
    let digit = x & 31;
    x >>>= 5;
    if (x > 0) digit |= 32;
    out += B64CHARS[digit];
  } while (x > 0);
  return out;
}

// segments: array of [genLine, [ [genCol, srcIdx, origLine, origCol] ... ] ]
function encodeMap(segments) {
  const lines = [];
  let ps = 0, pol = 0, poc = 0;
  for (const [gl, segs] of segments) {
    let pgc = 0;
    const parts = [];
    for (const seg of segs) {
      parts.push(vlq(seg[0] - pgc) + vlq(seg[1] - ps) + vlq(seg[2] - pol) + vlq(seg[3] - poc));
      pgc = seg[0]; ps = seg[1]; pol = seg[2]; poc = seg[3];
    }
    lines[gl] = parts.join(",");
  }
  return lines.map((l) => l || "").join(";");
}

function mkTmp() {
  const base = process.env.SHIELD_TMP || os.tmpdir();
  return fs.mkdtempSync(path.join(base, "svgshield-build-"));
}

test("recursive subdirectory artefacts are scanned", () => {
  const dir = mkTmp();
  try {
    const nested = path.join(dir, "a", "b", "c");
    fs.mkdirSync(nested, { recursive: true });
    fs.writeFileSync(path.join(nested, "deep.js"), "x\n//# sourceMappingURL=deep.js.map\n");
    fs.writeFileSync(path.join(nested, "deep.js.map"), JSON.stringify({
      version: 3, sources: ["deep-src.js"], sourcesContent: ["var leak = 1;\n"], mappings: "AAAA",
    }));
    const r = auditBuild(dir);
    assert.equal(r.files_scanned, 1);
    assert.ok(r.findings.some((f) => f.bundle === "deep.js" && f.kind === "external_sourcemap"));
    assert.ok(r.findings.some((f) => f.kind === "sources_content_leak"));
  } finally {
    try { fs.rmSync(dir, { recursive: true, force: true }); } catch (e) { void e; }
  }
});

test("inline base64 sourcemap counted and audited", () => {
  const dir = mkTmp();
  try {
    const payload = Buffer.from(JSON.stringify({
      version: 3, sources: ["s.js"], sourcesContent: ["const k = 'sk_live_abcdefghijkl';\n"],
      mappings: encodeMap([[0, [[0, 0, 0, 11]]]]),
    }), "utf8").toString("base64");
    fs.writeFileSync(path.join(dir, "app.css"),
      "body{}\n/*# sourceMappingURL=data:application/json;base64," + payload + " */\n");
    const r = auditBuild(dir);
    assert.equal(r.inline_maps, 1);
    const secret = r.findings.find((f) => f.kind === "secret_in_source");
    assert.ok(secret);
    assert.equal(secret.source, "s.js");
    assert.equal(secret.orig_line, 1);
    assert.equal(secret.orig_col, 12);
    assert.equal(secret.gen_line, 1);
  } finally {
    try { fs.rmSync(dir, { recursive: true, force: true }); } catch (e) { void e; }
  }
});

test("external map with query params resolves", () => {
  const dir = mkTmp();
  try {
    fs.writeFileSync(path.join(dir, "b.js"), "y\n//# sourceMappingURL=b.js.map?v=42\n");
    fs.writeFileSync(path.join(dir, "b.js.map"), JSON.stringify({
      version: 3, sources: ["src/b.js"], sourcesContent: ["const x = 1;\n"], mappings: "AAAA",
    }));
    const r = auditBuild(dir);
    assert.equal(r.maps_found, 1);
    assert.ok(r.findings.some((f) => f.kind === "sources_content_leak"));
    assert.ok(r.findings.some((f) => f.kind === "external_sourcemap" && f.snippet === "b.js.map?v=42"));
  } finally {
    try { fs.rmSync(dir, { recursive: true, force: true }); } catch (e) { void e; }
  }
});

test("index map sections offset generated positions", () => {
  const dir = mkTmp();
  try {
    fs.writeFileSync(path.join(dir, "i.js"), "x\n//# sourceMappingURL=i.js.map\n");
    const idx = {
      version: 3,
      sections: [
        { offset: { line: 0, column: 0 }, map: { version: 3, sources: ["one.js"],
          sourcesContent: ["const a = 1;\n"], mappings: encodeMap([[0, [[0, 0, 0, 0]]]]) } },
        { offset: { line: 4, column: 3 }, map: { version: 3, sources: ["two.js"],
          sourcesContent: ["const b = 'sk_live_abcdefghijkl';\n"], mappings: encodeMap([[0, [[5, 0, 0, 11]]]]) } },
      ],
    };
    fs.writeFileSync(path.join(dir, "i.js.map"), JSON.stringify(idx));
    const r = auditBuild(dir);
    const s = r.findings.find((f) => f.kind === "secret_in_source");
    assert.ok(s);
    assert.equal(s.source, "two.js");
    assert.equal(s.orig_line, 1);
    assert.equal(s.orig_col, 12);
    assert.equal(s.gen_line, 5);
    assert.equal(s.gen_col, 9);
  } finally {
    try { fs.rmSync(dir, { recursive: true, force: true }); } catch (e) { void e; }
  }
});

test("two-stage cascade resolves deepest original source and lines", () => {
  const dir = mkTmp();
  try {
    fs.writeFileSync(path.join(dir, "up.js.map"), JSON.stringify({
      version: 3, file: "mid.js",
      sources: ["../../src/real.js"],
      sourcesContent: ["const API_SECRET = 'abcdef123456';\nconst c = 2;\n"],
      mappings: encodeMap([[0, [[0, 0, 0, 19]]], [1, [[0, 0, 1, 0]]]]),
    }));
    fs.writeFileSync(path.join(dir, "down.js.map"), JSON.stringify({
      version: 3, file: "app.js",
      sources: ["mid.js"],
      sourcesContent: ["const API_SECRET = 'abcdef123456';\nconst c = 2;\n"],
      mappings: encodeMap([[0, [[0, 0, 0, 0]]], [2, [[4, 0, 1, 0]]]]),
      x_upstreamMaps: { "mid.js": "up.js.map" },
    }));
    fs.writeFileSync(path.join(dir, "app.js"), "z\n//# sourceMappingURL=down.js.map\n");
    const r = auditBuild(dir);
    const s = r.findings.find((f) => f.kind === "secret_in_source");
    assert.ok(s);
    assert.equal(s.source, "../../src/real.js");
    assert.equal(s.orig_line, 1);
    assert.equal(s.orig_col, 20);
    assert.equal(s.gen_line, 1);
    assert.equal(s.gen_col, 1);
  } finally {
    try { fs.rmSync(dir, { recursive: true, force: true }); } catch (e) { void e; }
  }
});

test("SRI detects tampered and missing assets", () => {
  const dir = mkTmp();
  try {
    const body = "console.log(1)\n";
    fs.writeFileSync(path.join(dir, "ok.js"), body);
    fs.writeFileSync(path.join(dir, "bad.js"), body);
    const okHash = "sha384-" + crypto.createHash("sha384").update(body).digest("base64");
    fs.writeFileSync(path.join(dir, "manifest.json"), JSON.stringify({
      assets: {
        "ok.js": { integrity: okHash },
        "bad.js": { integrity: "sha384-AAAA" },
        "gone.js": { integrity: "sha384-BBBB" },
      },
    }));
    const r = auditBuild(dir);
    assert.equal(r.sri_checked, 3);
    const bad = r.findings.filter((f) => f.kind === "sri_mismatch");
    assert.equal(bad.length, 2);
    assert.ok(bad.some((f) => f.bundle === "bad.js"));
    assert.ok(bad.some((f) => f.bundle === "gone.js" && f.snippet === "missing_asset"));
    assert.equal(bad.some((f) => f.bundle === "ok.js"), false);
  } finally {
    try { fs.rmSync(dir, { recursive: true, force: true }); } catch (e) { void e; }
  }
});

test("findings are sorted deterministically", () => {
  const dir = mkTmp();
  try {
    fs.writeFileSync(path.join(dir, "s.js"), "q\n//# sourceMappingURL=s.js.map\n");
    fs.writeFileSync(path.join(dir, "s.js.map"), JSON.stringify({
      version: 3, sources: ["z.js", "a.js"],
      sourcesContent: ["const k = 'AKIAIOSFODNN7EXAMPLE';\n", "const j = 'sk_live_abcdefghijkl';\n"],
      mappings: encodeMap([[0, [[0, 0, 0, 11]]], [1, [[0, 1, 0, 11]]]]),
    }));
    const r = auditBuild(dir);
    for (let i = 1; i < r.findings.length; i++) {
      const a = r.findings[i - 1];
      const b = r.findings[i];
      const ka = [a.bundle, a.source, a.orig_line, a.orig_col, a.kind, a.snippet];
      const kb = [b.bundle, b.source, b.orig_line, b.orig_col, b.kind, b.snippet];
      assert.ok(JSON.stringify(ka) <= JSON.stringify(kb));
    }
  } finally {
    try { fs.rmSync(dir, { recursive: true, force: true }); } catch (e) { void e; }
  }
});

