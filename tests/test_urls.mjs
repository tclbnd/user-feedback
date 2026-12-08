import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { execFileSync } from "node:child_process";

const BIN = path.resolve(import.meta.dirname, "..", "postguard.mjs");
function runCli(args) {
  return JSON.parse(execFileSync(process.execPath, [BIN, ...args], { encoding: "utf8" }));
}
function tmpCard(obj) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "postg-t-"));
  const p = path.join(dir, "card.json");
  fs.writeFileSync(p, JSON.stringify(obj));
  return { dir, p };
}

test("url guards: entity-disguised protocols and SSRF ranges", () => {
  const cases = [
    ["javascript:alert(1)", "xss"],
    ["ja&Tab;vascript:alert(1)", "xss"],
    ["&#106;avascript:alert(1)", "xss"],
    ["vbscript:msgbox", "xss"],
    ["data:text/html,abc", "xss"],
    ["//evil.example/x", "xss"],
    ["/relative/path", "xss"],
    ["http://127.0.0.1/", "ssrf"],
    ["http://127.1.2.3:8080/x", "ssrf"],
    ["https://10.255.255.255/a", "ssrf"],
    ["http://172.16.5.5/", "ssrf"],
    ["http://172.31.0.1/", "ssrf"],
    ["http://172.32.0.1/", "ok"],
    ["http://192.168.1.1/", "ssrf"],
    ["http://169.254.169.254/latest/meta-data/", "ssrf"],
    ["http://0.0.0.0/", "ssrf"],
    ["http://localhost:9000/", "ssrf"],
    ["http://api.localhost/x", "ssrf"],
    ["http://[::1]/", "ssrf"],
    ["http://[::]/", "ssrf"],
    ["http://[fe80::1]/", "ssrf"],
    ["http://[fc00::1]/", "ssrf"],
    ["http://[fd12::1]/", "ssrf"],
    ["http://[::ffff:127.0.0.1]/", "ssrf"],
    ["http://[::ffff:10.0.0.1]/", "ssrf"],
    ["http://[2001:4860:4860::8888]/", "ok"],
    ["https://example.com/", "ok"],
  ];
  for (const [u, kind] of cases) {
    const { dir, p } = tmpCard({ url: u });
    const d = runCli(["sanitize", p]);
    if (kind === "ok") {
      assert.equal(d.url, u, "should pass: " + u);
    } else if (kind === "xss") {
      assert.equal(d.url, "", "should blank xss: " + u);
      assert.ok(d.blocked_xss > 0, "xss count: " + u);
    } else {
      assert.equal(d.url, "", "should blank ssrf: " + u);
      assert.ok(d.blocked_ssrf > 0, "ssrf count: " + u);
    }
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("json-ld: pollution keys, context reset, script escaping", () => {
  const card = {
    json_ld: {
      "@context": "https://evil.example",
      "@type": "Article",
      headline: "x</script><script>alert(1)</script>",
      nested: { "__proto__": { polluted: 1 }, constructor: {}, ok: 1 },
      sep: "a" + String.fromCharCode(0x2028) + "b" + String.fromCharCode(0x2029) + "c",
      amp: "a&b",
    },
  };
  const { dir, p } = tmpCard(card);
  const d = runCli(["sanitize", p]);
  const s = d.json_ld_script;
  assert.ok(s.startsWith(String.fromCharCode(60) + "script type=" + String.fromCharCode(34) + "application/ld+json" + String.fromCharCode(34) + ">"));
  assert.ok(s.endsWith("</script>"));
  assert.ok(!s.includes("__proto__"));
  assert.ok(!s.includes("constructor"));
  assert.ok(s.includes("https://schema.org"));
  assert.ok(!s.includes("</script><script>"));
  assert.ok(s.includes("\\u003c"));
  assert.ok(s.includes("\\u003e"));
  assert.ok(s.includes("\\u0026"));
  assert.ok(s.includes("\\u2028"));
  assert.ok(s.includes("\\u2029"));
  assert.ok(d.blocked_xss >= 4);
  fs.rmSync(dir, { recursive: true, force: true });
});

test("embed: whitelist, iframe sandbox, dangerous attrs", () => {
  const html = [
    "<div>",
    "<script>alert(1)</script>",
    "<style>.a{}</style>",
    String.fromCharCode(60) + "iframe src=" + String.fromCharCode(34) + "https://player.vimeo.com/video/1" + String.fromCharCode(34) + " onload=" + String.fromCharCode(34) + "x" + String.fromCharCode(34) + " sandbox=" + String.fromCharCode(34) + "allow-forms" + String.fromCharCode(34) + "></iframe>",
    "<iframe src=" + String.fromCharCode(34) + "https://www.youtube-nocookie.com/embed/abc" + String.fromCharCode(34) + " allowfullscreen></iframe>",
    "<iframe src=" + String.fromCharCode(34) + "https://evil.example/embed" + String.fromCharCode(34) + "></iframe>",
    "<a href=" + String.fromCharCode(34) + "javascript:alert(1)" + String.fromCharCode(34) + " onclick=" + String.fromCharCode(34) + "y" + String.fromCharCode(34) + ">bad</a>",
    "<a href=" + String.fromCharCode(34) + "http://169.254.169.254/latest/meta-data/" + String.fromCharCode(34) + ">meta</a>",
    "<img src=" + String.fromCharCode(34) + "https://cdn.example.com/a.png" + String.fromCharCode(34) + " src=" + String.fromCharCode(34) + "javascript:1" + String.fromCharCode(34) + " alt=" + String.fromCharCode(34) + "ok" + String.fromCharCode(34) + ">",
    "<p>Hello <!-- comment --><strong>world</strong></p>",
    "</div>",
  ].join("");
  const { dir, p } = tmpCard({ embed_html: html });
  const d = runCli(["sanitize", p]);
  const out = d.embed_html;
  assert.ok(!out.includes("<script"));
  assert.ok(!out.includes("<style"));
  assert.ok(!out.includes("onload"));
  assert.ok(!out.includes("onclick"));
  assert.ok(out.includes("sandbox=" + String.fromCharCode(34) + "allow-scripts allow-same-origin" + String.fromCharCode(34)));
  assert.ok(!out.includes("evil.example"));
  assert.ok(!out.includes("169.254.169.254"));
  assert.ok(out.includes("<img"));
  assert.ok(!out.includes("<!--"));
  assert.ok(out.includes("<strong>world</strong>"));
  assert.ok(d.blocked_xss >= 4);
  assert.ok(d.blocked_ssrf >= 1);
  fs.rmSync(dir, { recursive: true, force: true });
});
