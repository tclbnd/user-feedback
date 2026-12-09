import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { execFileSync } from "node:child_process";

const tool = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "mfshield.mjs");
const run = arg => JSON.parse(execFileSync(process.execPath, [tool, "audit", arg],
  { encoding: "utf8" }));

function vlq(value) {
  let num = value < 0 ? ((-value) << 1) | 1 : value << 1;
  let out = "";
  do {
    let digit = num & 31;
    num >>>= 5;
    if (num > 0) digit |= 32;
    out += "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"[digit];
  } while (num > 0);
  return out;
}
const seg = (...vals) => vals.map(vlq).join("");

test("external map with sourceRoot, multi-line mappings and UTF-16 columns", (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "sm-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const dir2 = path.join(dir, "publish/sales");
  fs.mkdirSync(dir2, { recursive: true });

  // Line 1: ASCII AWS key at column 10 (0-based 9). Line 2: emoji before GitHub token.
  const genBody = [
    'const k="AKIAIOSFODNN7EXAMPLE";',
    'const g="😀ghp_' + "a".repeat(36) + '";',
    "//# sourceMappingURL=view.mjs.map",
    "",
  ].join("\n");
  fs.writeFileSync(path.join(dir2, "view.mjs"), genBody);

  const line2TokenByte = Buffer.byteLength('const g="😀'); // bytes before token
  const line2Prefix = 'const g="😀';
  const utf16Col = line2Prefix.length; // code units before token, 0-based
  const map = {
    version: 3,
    sourceRoot: "webpack:///sales/",
    sources: ["original.js"],
    sourcesContent: [
      'const awsKey = "AKIAIOSFODNN7EXAMPLE";\nconst ghKey = "ghp_' + "a".repeat(36) + '";\n',
    ],
    // line 1: gen col 9 -> source 0, line 0, col 13
    // line 2: reset gen col delta, source line delta +1, col 13
    mappings: [
      seg(9, 0, 0, 13),
      seg(utf16Col - 9, 0, 1, 0),
    ].join(";"),
  };
  fs.writeFileSync(path.join(dir2, "view.mjs.map"), JSON.stringify(map));
  fs.writeFileSync(path.join(dir, "federation-release.json"), JSON.stringify({
    containers: [{
      name: "sales",
      entry: { path: "publish/sales/remoteEntry.js", integrity: "" },
      fragments: [{ id: "view", path: "publish/sales/view.mjs", critical: true, requires: [] }],
    }],
  }));
  // entry file
  fs.writeFileSync(path.join(dir2, "remoteEntry.js"), "entry\n");

  const report = run(dir);
  assert.equal(report.secret_findings.length, 2);
  assert.deepEqual(report.secret_findings[0], {
    gen_file: "publish/sales/view.mjs",
    gen_line: 1,
    gen_col: 10,
    orig_source: "webpack:///sales/original.js",
    orig_line: 1,
    kind: "aws",
  });
  assert.equal(report.secret_findings[1].kind, "github");
  assert.equal(report.secret_findings[1].gen_col, utf16Col + 1);
  assert.equal(report.secret_findings[1].orig_line, 2);
  assert.equal(line2TokenByte > utf16Col, true); // proves byte vs UTF-16 distinction
});

test("segmented index map stitches sections and dedups same source/line/kind", (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "sm3-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const dir2 = path.join(dir, "publish/s");
  fs.mkdirSync(dir2, { recursive: true });

  const aws = "AKIAIOSFODNN7EXAMPLE";
  // generated line 1 holds one AWS key, line 3 a second one from the same source line
  const genBody = [
    `const a="${aws}";`,
    "const middle = 1;",
    `const b="${aws}";`,
    "//# sourceMappingURL=data:application/json;base64,",
  ].join("\n");
  const section1 = {
    offset: { line: 0, column: 0 },
    map: {
      version: 3,
      sources: ["src/a.js"],
      sourcesContent: [`const key = "${aws}";\n`],
      mappings: seg(9, 0, 0, 12),
    },
  };
  const section2 = {
    offset: { line: 2, column: 0 },
    map: {
      version: 3,
      sources: ["src/b.js"],
      sourcesContent: [`const key2 = "${aws}";\n`],
      mappings: seg(9, 0, 0, 13),
    },
  };
  const indexMap = { version: 3, sections: [section1, section2] };
  const full = genBody + Buffer.from(JSON.stringify(indexMap)).toString("base64") + "\n";
  fs.writeFileSync(path.join(dir2, "view.mjs"), full);
  fs.writeFileSync(path.join(dir2, "remoteEntry.js"), "entry\n");
  fs.writeFileSync(path.join(dir, "federation-release.json"), JSON.stringify({
    containers: [{
      name: "s",
      entry: { path: "publish/s/remoteEntry.js", integrity: "" },
      fragments: [{ id: "view", path: "publish/s/view.mjs", requires: [] }],
    }],
  }));
  const report = run(dir);
  // two distinct orig sources => two findings, each mapped through its own section
  assert.equal(report.secret_findings.length, 2);
  assert.equal(report.secret_findings[0].gen_line, 1);
  assert.equal(report.secret_findings[0].orig_source, "src/a.js");
  assert.equal(report.secret_findings[1].gen_line, 3);
  assert.equal(report.secret_findings[1].orig_source, "src/b.js");
});

test("secrets without mapping points are not reported; external URL maps ignored", (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "sm2-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const dir2 = path.join(dir, "publish/x");
  fs.mkdirSync(dir2, { recursive: true });
  // no source map at all
  fs.writeFileSync(path.join(dir2, "a.mjs"), 'const k="AKIAIOSFODNN7EXAMPLE";\n');
  // external URL annotation must not be fetched
  fs.writeFileSync(path.join(dir2, "b.mjs"),
    'const k="AKIAIOSFODNN7EXAMPLE";\n//# sourceMappingURL=https://evil.test/a.map\n');
  // mapping present but maps nothing (empty mappings)
  const map = { version: 3, sources: ["o.js"], sourcesContent: ['"AKIAIOSFODNN7EXAMPLE"'], mappings: "" };
  fs.writeFileSync(path.join(dir2, "c.mjs"),
    'const k="AKIAIOSFODNN7EXAMPLE";\n//# sourceMappingURL=data:application/json;base64,' +
    Buffer.from(JSON.stringify(map)).toString("base64") + "\n");
  fs.writeFileSync(path.join(dir, "federation-release.json"), JSON.stringify({ containers: [] }));
  const report = run(dir);
  assert.deepEqual(report.secret_findings, []);
  assert.ok(report.orphan_assets.includes("publish/x/a.mjs"));
});
