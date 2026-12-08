import "./setup_env.mjs";
import test from "node:test";
import assert from "node:assert/strict";
import { sanitizeSvg } from "../svgshield.mjs";

function s(x) { return sanitizeSvg(x).svg; }

test("foreignObject subtree fully removed", () => {
  const out = s("<svg><foreignObject><script>x</script><rect width=1/></foreignObject><path d=M0 0/></svg>");
  assert.equal(out.includes("foreignObject"), false);
  assert.equal(out.includes("script"), false);
  assert.equal(out.includes("rect"), false);
  assert.ok(out.includes("<path "));
});

test("desc / title marked-up bodies removed", () => {
  const out = s("<svg><desc><b>hi</b></desc><title><i>x</i></title><circle r=1/></svg>");
  assert.equal(out.includes("desc"), false);
  assert.equal(out.includes("title"), false);
  assert.equal(out.includes("<b"), false);
  assert.ok(out.includes("<circle "));
});

test("animation event nodes removed", () => {
  const out = s("<svg><animate attributeName=x onbegin=alert(1)/><set attributeName=y to=1/><path d=M0 0/></svg>");
  assert.equal(out.includes("animate"), false);
  assert.equal(out.includes("<set"), false);
  assert.equal(out.includes("alert"), false);
});

test("entity/control-char obfuscated href rejected", () => {
  for (const href of ["&#106;avascript:alert(1)", "jav&#x61;s&amp;cript:alert(1)",
    "java\u0001script:alert(1)", "JAVASCRIPT:alert(1)", "data:text/html,x"]) {
    const out = sanitizeSvg("<svg><use href=" + JSON.stringify(href) + "/></svg>").svg;
    assert.equal(out.includes("href"), false, href);
    assert.equal(out.includes("alert"), false, href);
  }
});

test("unquoted slash-separated attributes rejected when dangerous", () => {
  const out = s("<svg><rect width=10/ height=10/ x=1 onclick=alert(1)/></svg>");
  assert.equal(out.includes("onclick"), false);
  assert.equal(out.includes("alert"), false);
  assert.ok(out.includes("width="));
});

test("duplicate attributes keep only first occurrence", () => {
  const out = s("<svg><rect id=a id=b width=1 width=2/></svg>");
  assert.equal((out.match(/id=/g) || []).length, 1);
  assert.equal((out.match(/width=/g) || []).length, 1);
  assert.ok(out.includes("id=\x22a\x22"));
  assert.ok(out.includes("width=\x221\x22"));
});

test("gradients, internal refs and geometry preserved", () => {
  const Q = String.fromCharCode(34);
  const input = "<svg><defs><linearGradient id=lg><stop offset=0 stop-color=#fff/></linearGradient>"
    + "<radialGradient id=rg fx=0.5 fy=0.5/></defs>"
    + "<use href=#lg/><path d=" + Q + "M0 0L10 10" + Q + "/><clipPath id=cp><rect width=1/></clipPath>"
    + "<mask id=m><circle r=2/></mask></svg>";
  const out = s(input);
  assert.ok(out.includes("linearGradient"));
  assert.ok(out.includes("radialGradient"));
  assert.ok(out.includes("href=\x22#lg\x22"));
  assert.ok(out.includes("url") === false);
  assert.ok(out.includes("d=\x22M0 0L10 10\x22"));
  assert.ok(out.includes("<clipPath "));
  assert.ok(out.includes("<mask "));
});

test("sensitive identifiers stripped from ids and refs", () => {
  const out = s("<svg><rect id=constructor/><g id=window/><use href=#window/><path id=__proto__/></svg>");
  assert.equal(out.includes("constructor"), false);
  assert.equal(out.includes("window"), false);
  assert.equal(out.includes("__proto__"), false);
});

test("style escapes and external urls removed", () => {
  const cases = [
    "<svg><rect style=fill:url(http://evil/a)/></svg>",
    "<svg><rect style=fill:url(//evil/a)/></svg>",
    "<svg><rect style=background:url(#a)/></svg>",
    "<svg><rect style=fill:\\65 xpression(alert(1))/></svg>",
    "<svg><rect style=fill:red;behavior:url(#x)/></svg>",
    "<svg><style>@import url(http://x);</style></svg>",
  ];
  for (const input of cases) {
    const out = s(input);
    assert.equal(out.includes("evil"), false, input);
    assert.equal(out.includes("xpression"), false, input);
    assert.equal(out.includes("behavior"), false, input);
    assert.equal(out.includes("@import"), false, input);
  }
});

test("comments, cdata and processing instructions removed", () => {
  const out = s("<svg><!-- c --><![CDATA[x]]><?pi x?><path d=M0 0/></svg>");
  assert.equal(out.includes("<!--"), false);
  assert.equal(out.includes("CDATA"), false);
  assert.equal(out.includes("<?pi"), false);
});

test("text entities escaped exactly once (idempotent)", () => {
  const out = s("<svg><text>a &amp; b &lt; c</text></svg>");
  assert.ok(out.includes("a &amp; b &lt; c"));
  assert.equal(s(out), out);
});

test("deep nesting flattened without losing geometry", () => {
  const deep = "<g>".repeat(300) + "<path d=M0 0/>" + "</g>".repeat(300);
  const a = sanitizeSvg(deep);
  assert.equal(sanitizeSvg(a.svg).svg, a.svg);
  assert.ok(a.svg.includes("<path "));
  assert.ok((a.svg.match(/<g>/g) || []).length <= 64);
  assert.equal(a.svg.includes("</g>".repeat(300)), false);
});

test("large unclosed attribute run terminates quickly", () => {
  const input = "<svg><path " + "a=1 ".repeat(200000);
  const a = sanitizeSvg(input);
  assert.equal(sanitizeSvg(a.svg).svg, a.svg);
});

test("every adversarial sample is idempotent", () => {
  const inputs = [
    "<svg><script>alert(1)</script></svg>",
    "<svg><use href=&#106;avascript:alert(1)/></svg>",
    "<svg><rect onclick=alert(1) fill=url(#ok)/><rect id=ok/></svg>",
    "<svg><a href=javascript:alert(1)><text>x</text></a></svg>",
    "<svg><image href=x/></svg>",
    "<svg><animate onload=alert(1)/></svg>",
  ];
  for (const input of inputs) {
    const first = sanitizeSvg(input).svg;
    assert.equal(sanitizeSvg(first).svg, first, input);
  }
});

