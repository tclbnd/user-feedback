import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { sanitizeHtml, auditDist } from "../htmlguard.mjs";

test("basic safe html and script removal", () => {
  const res = sanitizeHtml('<p>Hello <b>World</b><script>alert(1)</script><a href="https://example.com">ok</a></p>');
  assert.equal(res.ok, true);
  assert.ok(!res.html.includes("<script"));
  assert.ok(res.html.includes("<b>World</b>"));
  assert.ok(res.html.includes('href="https://example.com"'));
});

test("basic external sourcemap detection", () => {
  const d = fs.mkdtempSync(path.join(os.tmpdir(), "hg-t-"));
  try {
    fs.writeFileSync(path.join(d, "a.js"), "console.log(1);\n//# sourceMappingURL=a.js.map\n");
    fs.writeFileSync(path.join(d, "a.js.map"), JSON.stringify({
      version: 3, sources: ["src/a.js"], sourcesContent: ["const x = 1;\n"], mappings: "AAAA",
    }));
    const r = auditDist(d);
    assert.equal(r.ok, true);
    assert.equal(r.maps_found, 1);
  } finally {
    fs.rmSync(d, { recursive: true, force: true });
  }
});
