import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { createHash } from "node:crypto";
import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const script = fileURLToPath(new URL("../ssgshield.mjs", import.meta.url));
const run = (mode, argument) => JSON.parse(execFileSync(process.execPath, [script, mode, argument], { encoding: "utf8" }));

function workspace(t) {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), "ssgshield-basic-"));
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }));
  return directory;
}

test("preserve a normal article and its frontmatter", (t) => {
  const input = path.join(workspace(t), "articles.json");
  const config = {
    articles: [{ slug: "pier", frontmatter: { title: "Pier notes", cover: "/photos/pier.png",
      canonical: "https://journal.example.test/pier", summary: "<p>Notes from the shore</p>" },
    body: "<p>The tide is turning.</p>" }],
  };
  fs.writeFileSync(input, JSON.stringify(config));
  const report = run("clean", input);
  assert.equal(report.ok, true);
  assert.deepEqual(report.config, config);
  assert.deepEqual(report.site_violations, []);
});

test("audit a registered page", (t) => {
  const root = workspace(t);
  const asset = "publish/index.html";
  const body = "<p>Home</p>\n";
  fs.mkdirSync(path.join(root, "publish"));
  fs.writeFileSync(path.join(root, asset), body);
  const integrity = "sha384-" + createHash("sha384").update(body).digest("base64");
  fs.writeFileSync(path.join(root, "site-release.json"), JSON.stringify({ pages: {
    index: { path: asset, integrity },
  } }));
  const report = run("audit", root);
  assert.equal(report.ok, true);
  for (const key of ["orphan_assets", "broken_refs", "sri_failures", "import_cycles", "secret_findings"]) {
    assert.deepEqual(report[key], []);
  }
});
