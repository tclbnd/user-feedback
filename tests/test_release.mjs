import assert from "node:assert/strict";
import { test } from "node:test";
import { mkdtempSync, mkdirSync, writeFileSync, rmSync, symlinkSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { createHash } from "node:crypto";
import { fileURLToPath } from "node:url";
import { auditPackage } from "../release.mjs";

function makePackage() {
  const root = mkdtempSync(join(tmpdir(), "mapshield-"));
  mkdirSync(join(root, "dist"), { recursive: true });
  const write = (rel, content) => {
    const full = join(root, "dist", rel);
    mkdirSync(join(full, ".."), { recursive: true });
    writeFileSync(full, content);
  };
  const manifest = modules =>
    writeFileSync(join(root, "map-package.json"), JSON.stringify({ modules }));
  const sha256 = rel =>
    "sha256-" + createHash("sha256").update(
      readFileSync(join(root, "dist", rel))).digest("base64");
  return { root, write, manifest, sha256, cleanup: () => rmSync(root, { recursive: true, force: true }) };
}

test("entry, chunks and integrity are audited end to end", () => {
  const pkg = makePackage();
  try {
    pkg.write("a/entry.mjs", "// MAP_MARK_A\n");
    pkg.write("a/chunk.cjs", "// MAP_MARK_B\n");
    pkg.write("a/retired.css", ".x {}");
    pkg.manifest({
      alpha: {
        entry: "a/entry.mjs",
        chunks: ["a/chunk.cjs"],
        integrity: {
          "a/entry.mjs": pkg.sha256("a/entry.mjs"),
          "a/chunk.cjs": "sha512-" + "A".repeat(87) + "=",
        },
      },
    });
    const report = auditPackage(pkg.root);
    const codes = report.issues.map(i => i.code);
    assert.ok(codes.includes("orphan"));
    assert.ok(codes.includes("mismatch"));
    assert.ok(!codes.includes("weak-digest"));
    const orphan = report.issues.find(i => i.code === "orphan");
    assert.equal(orphan.path, "a/retired.css");
    assert.equal(orphan.module, null);
    const markers = report.markers.map(m => m.token);
    assert.deepEqual(markers, ["MAP_MARK_A", "MAP_MARK_B"]);
  } finally {
    pkg.cleanup();
  }
});

test("missing files, weak digests and bad paths are reported with roles", () => {
  const pkg = makePackage();
  try {
    pkg.write("keep.js", "");
    pkg.manifest({
      m: {
        entry: "gone/entry.mjs",
        style: "gone/style.json",
        sprite: "gone/icons",
        chunks: ["deep/gone/chunk.js"],
        assets: ["/absolute/path"],
        integrity: { "keep.js": "md5-not-allowed" },
      },
    });
    const report = auditPackage(pkg.root);
    const byPath = Object.fromEntries(report.issues.map(i => [i.path, i.code]));
    assert.equal(byPath["gone/entry.mjs"], "missing-entry");
    assert.equal(byPath["gone/style.json"], "missing-style");
    assert.equal(byPath["gone/icons.json"], "missing-sprite");
    assert.equal(byPath["gone/icons.png"], "missing-sprite");
    assert.equal(byPath["deep/gone/chunk.js"], "missing-chunk");
    assert.equal(byPath["/absolute/path"], "bad-path");
    assert.equal(byPath["keep.js"], "weak-digest");
  } finally {
    pkg.cleanup();
  }
});

test("missing dependencies and dependency cycles are enumerated", () => {
  const pkg = makePackage();
  try {
    pkg.manifest({
      a: { entry: "a.js", deps: ["b", "ghost"] },
      b: { entry: "b.js", deps: ["c"] },
      c: { entry: "c.js", deps: ["a"] },
      d: { entry: "d.js", deps: ["d"] },
    });
    for (const name of ["a.js", "b.js", "c.js", "d.js"]) pkg.write(name, "");
    const report = auditPackage(pkg.root);
    assert.deepEqual(
      report.issues.filter(i => i.code === "missing-dependency"),
      [{ code: "missing-dependency", module: "a", path: "ghost" }],
    );
    assert.deepEqual(report.cycles, [
      ["a", "b", "c", "a"],
      ["d", "d", "d"],
    ]);
  } finally {
    pkg.cleanup();
  }
});

test("reverse cycles are kept and rotations are canonicalized", () => {
  const pkg = makePackage();
  try {
    pkg.manifest({
      z: { entry: "z.js", deps: ["a"] },
      a: { entry: "a.js", deps: ["z"] },
    });
    pkg.write("z.js", "");
    pkg.write("a.js", "");
    const report = auditPackage(pkg.root);
    assert.deepEqual(report.cycles, [["a", "z", "a"]]);
  } finally {
    pkg.cleanup();
  }
});

test("bad modules and non-array collections are flagged", () => {
  const pkg = makePackage();
  try {
    pkg.manifest({
      broken: { style: "x.json" },
      weird: { entry: "w.js", deps: "not-a-list", chunks: { 0: "x" } },
    });
    pkg.write("w.js", "");
    const report = auditPackage(pkg.root);
    assert.ok(report.issues.some(i => i.code === "bad-module" && i.module === "broken"));
    assert.ok(report.issues.some(i => i.code === "bad-module" && i.module === "weird"));
  } finally {
    pkg.cleanup();
  }
});

test("source map markers resolve to original positions", () => {
  const pkg = makePackage();
  try {
    pkg.write("n/entry.mjs",
      "// MAP_MARK_GATE\n//# sourceMappingURL=entry.mjs.map\n");
    pkg.write("n/entry.mjs.map",
      JSON.stringify({
        version: 3, sources: ["route.ts"], names: ["gate"],
        mappings: "GAGEEA",
      }));
    pkg.manifest({ m: { entry: "n/entry.mjs" } });
    const report = auditPackage(pkg.root);
    assert.equal(report.issues.filter(i => i.code === "bad-map").length, 0);
    assert.deepEqual(report.markers, [{
      path: "n/entry.mjs", token: "MAP_MARK_GATE", line: 0, column: 3,
      original: { source: "n/route.ts", line: 3, column: 2, name: "gate" },
    }]);
  } finally {
    pkg.cleanup();
  }
});

test("broken and external maps produce bad-map but keep generated positions", () => {
  const pkg = makePackage();
  try {
    pkg.write("x.js", "// MAP_MARK_X\n//# sourceMappingURL=https://evil.example/x.map\n");
    pkg.manifest({ m: { entry: "x.js" } });
    const report = auditPackage(pkg.root);
    assert.deepEqual(report.issues.filter(i => i.code === "bad-map"),
      [{ code: "bad-map", module: null, path: "x.js" }]);
    assert.equal(report.markers[0].original, null);
    assert.equal(report.markers[0].line, 0);
  } finally {
    pkg.cleanup();
  }
});

test("inline base64 maps are supported", () => {
  const pkg = makePackage();
  try {
    const map = Buffer.from(JSON.stringify({
      version: 3, sources: ["s.ts"], names: [], mappings: "GAGE",
    })).toString("base64");
    pkg.write("i.js", `// MAP_MARK_I\n//# sourceMappingURL=data:application/json;base64,${map}\n`);
    pkg.manifest({ m: { entry: "i.js" } });
    const report = auditPackage(pkg.root);
    assert.equal(report.issues.filter(i => i.code === "bad-map").length, 0);
    assert.deepEqual(report.markers[0].original,
      { source: null, line: 3, column: 2 });
  } finally {
    pkg.cleanup();
  }
});

test("symlinks are not treated as assets and maps are excluded from orphans", () => {
  const pkg = makePackage();
  try {
    pkg.write("real.js", "");
    pkg.write("real.js.map", "{}");
    symlinkSync(join(pkg.root, "dist", "real.js"), join(pkg.root, "dist", "link.js"));
    pkg.manifest({ m: { entry: "real.js" } });
    const report = auditPackage(pkg.root);
    assert.ok(!report.issues.some(i => i.path === "link.js"));
    assert.ok(!report.issues.some(i => i.path === "real.js.map"));
  } finally {
    pkg.cleanup();
  }
});

test("shipped example package reports marker, missing sprites and the orphan", () => {
  const home = fileURLToPath(new URL("../examples/release", import.meta.url));
  const report = auditPackage(home);
  assert.deepEqual(report.markers, [{
    path: "navigation/entry.mjs", token: "MAP_MARK_MUSEUM_GATE", line: 0, column: 3,
    original: { source: "navigation/route.ts", line: 3, column: 2 },
  }]);
  const codes = report.issues.map(i => i.code).sort();
  assert.deepEqual(codes, ["missing-sprite", "missing-sprite", "orphan"]);
  assert.deepEqual(report.issues.filter(i => i.code === "orphan"),
    [{ code: "orphan", module: null, path: "navigation/retired.css" }]);
  assert.deepEqual(report.cycles, []);
});

