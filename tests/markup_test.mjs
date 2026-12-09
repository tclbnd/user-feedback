import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { execFileSync } from "node:child_process";

const tool = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "mfshield.mjs");

function cleanMarkup(markup, t) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "mk-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const file = path.join(dir, "in.json");
  fs.writeFileSync(file, JSON.stringify({
    remotes: [{ name: "r", remoteEntry: "https://cdn.example.test/r/remoteEntry.js",
      mountMarkup: markup }],
  }));
  return JSON.parse(execFileSync(process.execPath, [tool, "clean", file], { encoding: "utf8" }));
}

test("active content is stripped while display content survives", (t) => {
  const cases = [
    ["<p>a <script>evil()</script> b</p>", "<p>a  b</p>"],
    ["<p><iframe src='x'></iframe>text</p>", "<p>text</p>"],
    ["<p><object data='x'></object>text</p>", "<p>text</p>"],
    ["<p><embed src='x'/></p>text", "<p></p>text"],
    ["<p><form><button>go</button></form>after</p>", "<p>after</p>"],
    ["<ul><li>one</li><!-- c --><li>two</li></ul>", "<ul><li>one</li><li>two</li></ul>"],
    ["<img src='https://cdn.example.test/a.png' alt='a'>",
      "<img src=\"https://cdn.example.test/a.png\" alt=\"a\">"],
    ["<br><hr>", "<br><hr>"],
    ["<a href='#top'>top</a>", "<a href=\"#top\">top</a>"],
    ["<a href='docs/page.html'>rel</a>", "<a href=\"docs/page.html\">rel</a>"],
    ["plain < text > kept", "plain &lt; text &gt; kept"],
    ["<p title='T &amp; C'>x</p>", "<p title=\"T &amp;amp; C\">x</p>"],
  ];
  for (const [input, expected] of cases) {
    const report = cleanMarkup(input, t);
    assert.equal(report.config.remotes[0].mountMarkup, expected, input);
    assert.ok(report.federation_violations.includes("remote:r:mountMarkup") ===
      (expected !== input), input);
  }
});

test("already-clean display markup is not counted as changed", (t) => {
  const clean = [
    "<p>Hello</p>",
    "<h1>Title</h1><p>Body with <strong>bold</strong> and <em>italic</em>.</p>",
    "<ul><li>a</li><li>b</li></ul>",
    "<button type=\"button\">Press</button>",
  ];
  for (const markup of clean) {
    const report = cleanMarkup(markup, t);
    assert.equal(report.config.remotes[0].mountMarkup, markup);
    assert.equal(report.sanitized_mounts, 0, markup);
    assert.deepEqual(report.federation_violations, []);
  }
});

test("event handlers and dangerous URLs are removed", (t) => {
  const report = cleanMarkup(
    "<p onclick='x()' onload='y()'>a</p><a href=\"JaVaScRiPt:alert(1)\">b</a>" +
    "<a href='data:text/html,x'>c</a><img src='vbscript:x'>", t);
  const out = report.config.remotes[0].mountMarkup;
  assert.ok(!out.includes("onclick"), out);
  assert.ok(!out.includes("onload"), out);
  assert.ok(!out.toLowerCase().includes("javascript"), out);
  assert.ok(!out.toLowerCase().includes("vbscript"), out);
  assert.ok(!out.toLowerCase().includes("data:"), out);
  assert.ok(report.sanitized_mounts >= 1);
});
