import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { auditBuild } from "../trace.js";
import { normalizeDoc } from "../docnorm.js";

function withDist(files, body) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "maptrace-test-"));
  try {
    for (const [name, content] of Object.entries(files)) {
      fs.writeFileSync(path.join(dir, name), content);
    }
    return body(dir);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
}

test("whitelist tags survive and dropped subtrees disappear", () => {
  const res = normalizeDoc('<p>Hi <span>there</span><script>grab()</script><a href="https://example.com/a">go</a></p>');
  assert.ok(!res.html.includes("script"));
  assert.ok(res.html.includes("<span>there</span>"));
  assert.ok(res.html.includes('<a href="https://example.com/a">go</a>'));
  assert.ok(res.droppedTags >= 1);
});

test("event handler attributes are dropped", () => {
  const res = normalizeDoc('<p onclick="boom()" class="lead">text</p>');
  assert.ok(!res.html.toLowerCase().includes("onclick"));
  assert.ok(res.html.includes('class="lead"'));
  assert.equal(res.droppedAttrs, 1);
});

test("normalization of a plain document is idempotent", () => {
  const src = '<ul><li><code>a &amp; b</code></li><li><a href="/local/page">here</a></li></ul>';
  const once = normalizeDoc(src);
  const twice = normalizeDoc(once.html);
  assert.equal(twice.html, once.html);
  assert.ok(once.html.includes("&amp;"));
});

test("marker on a mapped line traces back to the original position", () => {
  const map = {
    version: 3,
    sourceRoot: "src/",
    sources: ["cfg.ts"],
    names: ["cfg"],
    mappings: "AAAA,WAEIA",
  };
  const out = withDist({
    "a.js": 'var a=cfg("CFG_TOKEN_X1");\n//# sourceMappingURL=a.js.map\n',
    "a.js.map": JSON.stringify(map),
  }, (dir) => auditBuild(dir));
  assert.equal(out.ok, true);
  assert.equal(out.chunks, 1);
  assert.equal(out.traces.length, 1);
  assert.deepEqual(out.traces[0], {
    chunk: "a.js",
    marker: "CFG_TOKEN_X1",
    genLine: 1,
    genColumn: 12,
    originalSource: "src/cfg.ts",
    originalLine: 3,
    originalColumn: 5,
    originalName: "cfg",
  });
});

test("published map pointer and embedded sources are reported", () => {
  const out = withDist({
    "b.js": "var b=1;\n//# sourceMappingURL=b.js.map\n",
    "b.js.map": JSON.stringify({ version: 3, sources: ["b.ts"], sourcesContent: ["const b = 1;\n"], mappings: "AAAA" }),
  }, (dir) => auditBuild(dir));
  const kinds = out.issues.map((row) => row.kind);
  assert.ok(kinds.includes("map_pointer_published"));
  assert.ok(kinds.includes("sources_content_published"));
  assert.equal(out.maps.external, 1);
});
