import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { sanitizeCss, auditSite } from "../cspshield.mjs";

test("keeps basic safe css rule", () => {
  const r = sanitizeCss(".btn { color: #222; padding: 8px; }");
  assert.equal(r.ok, true);
  assert.match(r.css, /color: #222/);
});

test("removes plain @import", () => {
  const r = sanitizeCss("@import url(https://evil.test/x.css); .a { color: red; }");
  assert.equal(r.css.includes("@import"), false);
});

test("removes expression value", () => {
  const r = sanitizeCss(".a { width: expression(alert(1)); color: blue; }");
  assert.equal(r.css.includes("expression"), false);
});

test("removes behavior declaration", () => {
  const r = sanitizeCss(".a { behavior: url(x.htc); color: green; }");
  assert.equal(r.css.includes("behavior"), false);
});

test("flags single unsafe-eval header", () => {
  const d = fs.mkdtempSync(path.join(os.tmpdir(), "csp-t-"));
  try {
    fs.writeFileSync(path.join(d, "csp-headers.json"), JSON.stringify({
      headers: ["default-src 'self'; script-src 'self' 'unsafe-eval'; object-src 'none'; base-uri 'self'"],
    }));
    const r = auditSite(d);
    assert.ok(r.csp_issues.includes("unsafe_eval_script"));
  } finally {
    fs.rmSync(d, { recursive: true, force: true });
  }
});
