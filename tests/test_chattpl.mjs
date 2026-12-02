import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { execFileSync, spawnSync } from "node:child_process";
import { renderChatTemplate, TemplateError } from "../src/engine.mjs";

const root = path.resolve(import.meta.dirname, "..");
const render = (template, context = {}, options = {}) => renderChatTemplate(template, context, options);

const TOOL_AGENT_EXPECTED =
  "<|sys|>SYSTEM: Be concise.\n" +
  '<|tools|>[{"name":"search"}]\n' +
  "<|0:USER|>hello world\n" +
  "<|1:ASSISTANT|>last-ok\n" +
  "<|gen|>";

/* ------------------------------ fixtures ------------------------------ */

test("renders basic chat messages fixture", () => {
  const data = JSON.parse(fs.readFileSync(path.join(root, "fixtures", "basic_chat.json"), "utf8"));
  const rendered = renderChatTemplate(data.template, data.context, data.options);
  assert.equal(rendered, "<|user|>\nHello\n<|assistant|>\nHi there\n<|assistant|>\n");
});

test("renders tool agent fixture without stray blank lines or role leakage", () => {
  const data = JSON.parse(fs.readFileSync(path.join(root, "fixtures", "tool_agent_chat.json"), "utf8"));
  const rendered = renderChatTemplate(data.template, data.context, data.options);
  assert.equal(rendered, TOOL_AGENT_EXPECTED);
});

/* ------------------------------ whitespace ------------------------------ */

test("{{- -}} and {%- -%} strip adjacent static whitespace", () => {
  assert.equal(render("  {{- x -}}  ", { x: "a" }), "a");
  assert.equal(render("a\n{%- if true %}\nb\n{%- endif %}\nc"), "a\nb\nc");
  assert.equal(render("{{ x -}}   \n  y", { x: "1" }), "1y");
});

test("trim_blocks strips one newline after block tags only", () => {
  const tpl = "{% if true %}\nfoo\n{% endif %}\nbar";
  assert.equal(render(tpl, {}, { trim_blocks: true }), "foo\nbar");
  assert.equal(render(tpl), "\nfoo\n\nbar");
  // {{ }} is not affected by trim_blocks
  assert.equal(render("{{ x }}\nbar", { x: "a" }, { trim_blocks: true }), "a\nbar");
});

test("+%} overrides trim_blocks", () => {
  assert.equal(render("{% if true +%}\nfoo{% endif %}", {}, { trim_blocks: true }), "\nfoo");
});

test("lstrip_blocks strips line-leading spaces before block tags", () => {
  const tpl = "a\n   {% if true %}x{% endif %}";
  assert.equal(render(tpl, {}, { lstrip_blocks: true }), "a\nx");
  assert.equal(render(tpl), "a\n   x");
  // does not strip when other characters precede the tag on the line
  assert.equal(render("a   {% if true %}x{% endif %}", {}, { lstrip_blocks: true }), "a   x");
});

test("{%+ overrides lstrip_blocks", () => {
  assert.equal(render("a\n   {%+ if true %}x{% endif %}", {}, { lstrip_blocks: true }), "a\n   x");
});

test("comments vanish and honor whitespace control", () => {
  assert.equal(render("a{# note #}b"), "ab");
  assert.equal(render("a{# note #}\nb", {}, { trim_blocks: true }), "ab");
  assert.equal(render("a  {#- note -#}  b"), "ab");
});

test("trailing newline is preserved unless stripped", () => {
  assert.equal(render("{{ x }}\n", { x: "a" }), "a\n");
  assert.equal(render("{{ x }}\n", { x: "a" }, { trim_blocks: true }), "a\n");
});

/* ------------------------------ truthiness ------------------------------ */

test("python truthiness for empty containers and scalars", () => {
  const tpl = "{% if v %}y{% else %}n{% endif %}";
  assert.equal(render(tpl, { v: [] }), "n");
  assert.equal(render(tpl, { v: {} }), "n");
  assert.equal(render(tpl, { v: "" }), "n");
  assert.equal(render(tpl, { v: 0 }), "n");
  assert.equal(render(tpl, { v: null }), "n");
  assert.equal(render(tpl, { v: false }), "n");
  assert.equal(render(tpl), "n"); // undefined
  assert.equal(render(tpl, { v: [0] }), "y");
  assert.equal(render(tpl, { v: { a: 1 } }), "y");
  assert.equal(render(tpl, { v: "0" }), "y");
});

/* ------------------------------ scopes & namespace ------------------------------ */

test("set inside for is loop-scoped, if shares the outer scope", () => {
  assert.equal(render('{% set r = "o" %}{% for i in [1, 2] %}{% set r = "i" %}{% endfor %}{{ r }}'), "o");
  assert.equal(render('{% for i in [1, 2] %}{{ r | default("?") }}{% set r = "i" %}{% endfor %}'), "??");
  assert.equal(render('{% if true %}{% set r = "x" %}{% endif %}{{ r }}'), "x");
});

test("namespace() carries state across loop iterations", () => {
  const tpl = "{% set ns = namespace(c=0) %}{% for i in [1, 2, 3] %}{% set ns.c = ns.c + i %}{% endfor %}{{ ns.c }}";
  assert.equal(render(tpl), "6");
});

test("attribute set on non-namespace object throws", () => {
  assert.throws(() => render("{% set d = {} %}{% set d.x = 1 %}"), TemplateError);
  assert.throws(() => render("{% set d = {} %}{% set d.x = 1 %}"), /non-namespace/);
  assert.throws(() => render('{% set s = "str" %}{% set s.x = 1 %}'), TemplateError);
});

/* ------------------------------ expressions ------------------------------ */

test("negative indexing and slicing with optional step", () => {
  const ctx = { s: "abcdef", xs: [1, 2, 3, 4] };
  assert.equal(render("{{ s[-1] }}", ctx), "f");
  assert.equal(render("{{ s[1:3] }}", ctx), "bc");
  assert.equal(render("{{ s[::-1] }}", ctx), "fedcba");
  assert.equal(render("{{ s[-2:] }}", ctx), "ef");
  assert.equal(render("{{ s[:-2] }}", ctx), "abcd");
  assert.equal(render("{{ s[::2] }}", ctx), "ace");
  assert.equal(render("{{ xs[-2:] | join(',') }}", ctx), "3,4");
  assert.equal(render("{{ xs[::-1] | join(',') }}", ctx), "4,3,2,1");
});

test("in and not in for strings, sequences and mappings", () => {
  const ctx = { xs: [1, 2, 3], d: { k: 1 } };
  assert.equal(render('{{ "b" in "abc" }}', ctx), "True");
  assert.equal(render("{{ 2 in xs }}", ctx), "True");
  assert.equal(render("{{ 5 not in xs }}", ctx), "True");
  assert.equal(render('{{ "k" in d }}', ctx), "True");
  assert.equal(render('{{ "z" not in d }}', ctx), "True");
});

test("and/or short-circuit and return operands, not coerces to bool", () => {
  assert.equal(render("{{ false and missing.deep.chain }}"), "False");
  assert.equal(render("{{ true or missing.deep.chain }}"), "True");
  assert.equal(render('{{ 0 or "dflt" }}'), "dflt");
  assert.equal(render('{{ "a" and "b" }}'), "b");
  assert.equal(render("{{ not [] }}"), "True");
  assert.equal(render('{{ missing.deep.chain or "fb" }}'), "fb");
});

test("conditional expression and ~ concatenation", () => {
  assert.equal(render('{{ "y" if ok else "n" }}', { ok: true }), "y");
  assert.equal(render('{{ "y" if ok else "n" }}', { ok: false }), "n");
  assert.equal(render('{{ "y" if ok }}', { ok: false }), "");
  assert.equal(render('{{ "a" ~ 1 ~ none }}'), "a1None");
});

test("arithmetic with python semantics", () => {
  assert.equal(render("{{ 1 + 2 * 3 }}"), "7");
  assert.equal(render("{{ 10 - 2 * 3 }}"), "4");
  assert.equal(render("{{ 7 // 2 }}"), "3");
  assert.equal(render("{{ 7 % 3 }}"), "1");
  assert.equal(render("{{ -7 % 3 }}"), "2"); // python modulo sign
  assert.equal(render("{{ 2 ** 3 }}"), "8");
  assert.equal(render("{{ -2 ** 2 }}"), "-4");
  assert.equal(render("{{ 5 / 2 }}"), "2.5");
  assert.equal(render('{{ "ab" * 2 }}'), "abab");
  assert.throws(() => render("{{ 1 / 0 }}"), TemplateError);
});

test("is / is not tests", () => {
  const ctx = { x: 1, n: null, s: "str", xs: [1], d: { a: 1 } };
  assert.equal(render("{{ x is defined }}", ctx), "True");
  assert.equal(render("{{ y is defined }}", ctx), "False");
  assert.equal(render("{{ y is not defined }}", ctx), "True");
  assert.equal(render("{{ n is none }}", ctx), "True");
  assert.equal(render("{{ s is string }}", ctx), "True");
  assert.equal(render("{{ d is mapping }}", ctx), "True");
  assert.equal(render("{{ xs is mapping }}", ctx), "False");
  assert.equal(render("{{ xs is sequence }}", ctx), "True");
  assert.equal(render("{{ s is sequence }}", ctx), "True");
  assert.equal(render("{{ d is not sequence }}", ctx), "True");
});

test("stringification of none/booleans/undefined/containers", () => {
  const ctx = { n: null, t: true, f: false, xs: [1, "a"] };
  assert.equal(render("{{ n }}", ctx), "None");
  assert.equal(render("{{ t }}", ctx), "True");
  assert.equal(render("{{ f }}", ctx), "False");
  assert.equal(render("{{ missing }}", ctx), "");
  assert.equal(render("{{ xs }}", ctx), "[1, 'a']");
});

/* ------------------------------ filters ------------------------------ */

test("filter chains and common filters", () => {
  assert.equal(render('{{ "  HeLLo " | trim | lower }}'), "hello");
  assert.equal(render('{{ xs | join(", ") }}', { xs: ["a", "b"] }), "a, b");
  assert.equal(render("{{ xs | length }}", { xs: [1, 2, 3] }), "3");
  assert.equal(render("{{ 'abc' | length }}"), "3");
  assert.equal(render("{{ d | length }}", { d: { a: 1, b: 2 } }), "2");
  assert.equal(render("{{ 'x' | upper | trim }}"), "X");
});

test("default / d with boolean flag", () => {
  assert.equal(render('{{ missing | default("fb") }}'), "fb");
  assert.equal(render('{{ "" | default("fb", true) }}'), "fb");
  assert.equal(render('{{ "" | default("fb") }}'), "");
  assert.equal(render('{{ 0 | d("fb", boolean=true) }}'), "fb");
  assert.equal(render('{{ "v" | default("fb") }}'), "v");
});

test("tojson compact, sort_keys and indent", () => {
  const d = { b: 1, a: [true, null] };
  assert.equal(render("{{ d | tojson }}", { d }), '{"b":1,"a":[true,null]}');
  assert.equal(render("{{ d | tojson(sort_keys=true) }}", { d }), '{"a":[true,null],"b":1}');
  assert.equal(
    render("{{ d | tojson(indent=2, sort_keys=true) }}", { d }),
    JSON.stringify({ a: [true, null], b: 1 }, null, 2),
  );
});

test("unknown filter throws TemplateError", () => {
  assert.throws(() => render("{{ 1 | nosuchfilter }}"), /No filter named/);
});

/* ------------------------------ for loops ------------------------------ */

test("loop special variable", () => {
  const tpl = '{% for x in ["a", "b", "c"] %}{{ loop.index }}/{{ loop.length }}:{{ x }}{{ "," if not loop.last else "" }}{% endfor %}';
  assert.equal(render(tpl), "1/3:a,2/3:b,3/3:c");
  const tpl2 = "{% for x in ['a', 'b'] %}{{ loop.index0 }}{{ loop.revindex }}{{ loop.revindex0 }}{{ loop.first }}{{ loop.last }};{% endfor %}";
  assert.equal(render(tpl2), "021TrueFalse;110FalseTrue;");
});

test("for else branch on empty iterable", () => {
  assert.equal(render("{% for x in [] %}a{% else %}empty{% endfor %}"), "empty");
  assert.equal(render("{% for x in [1] %}a{% else %}empty{% endfor %}"), "a");
});

test("tuple unpacking and dict iteration", () => {
  const pairs = [
    [1, "a"],
    [2, "b"],
  ];
  assert.equal(render("{% for k, v in pairs %}{{ k }}={{ v }};{% endfor %}", { pairs }), "1=a;2=b;");
  assert.equal(render("{% for k in d %}{{ k }}={{ d[k] }};{% endfor %}", { d: { a: 1, b: 2 } }), "a=1;b=2;");
});

test("if / elif / else chains", () => {
  const tpl = "{% if x == 1 %}one{% elif x == 2 %}two{% else %}other{% endif %}";
  assert.equal(render(tpl, { x: 1 }), "one");
  assert.equal(render(tpl, { x: 2 }), "two");
  assert.equal(render(tpl, { x: 9 }), "other");
});

/* ------------------------------ sandbox ------------------------------ */

test("blocks prototype-chain and underscore attribute access", () => {
  const ctx = { a: { k: 1 } };
  for (const tpl of ["{{ a.__proto__ }}", "{{ a.constructor }}", "{{ a._hidden }}", '{{ a["prototype"] }}', '{{ a["__proto__"] }}']) {
    assert.throws(() => render(tpl, ctx), TemplateError, tpl);
    assert.throws(() => render(tpl, ctx), /prohibited/, tpl);
  }
  // inherited (non-own) properties resolve to undefined instead of leaking
  assert.equal(render("{{ a.toString }}", ctx), "");
  // namespace attribute writes are sandboxed too
  assert.throws(() => render("{% set ns = namespace() %}{% set ns.__proto__ = 1 %}"), /prohibited/);
});

test("enforces maxDepth on nested blocks", () => {
  const tpl = "{% if true %}".repeat(40) + "x" + "{% endif %}".repeat(40);
  assert.throws(() => render(tpl), /nesting depth/);
  assert.equal(render(tpl, {}, { maxDepth: 64 }), "x");
});

test("enforces maxSteps on long loops", () => {
  const xs = Array.from({ length: 20000 }, (_, i) => i);
  assert.throws(() => render("{% for i in xs %}{{ i }}{% endfor %}", { xs }), /steps/);
  const ok = render("{% for i in xs %}{{ i }}{% endfor %}", { xs }, { maxSteps: 200000 });
  assert.ok(ok.startsWith("01234"));
  assert.ok(ok.endsWith("19999"));
});

/* ------------------------------ error handling ------------------------------ */

test("malformed templates raise TemplateError", () => {
  assert.throws(() => render("{% bogus %}"), /Unknown statement/);
  assert.throws(() => render("{% if x %}oops"), /endif/);
  assert.throws(() => render("{% for x in [1] %}oops"), /endfor/);
  assert.throws(() => render("{{ 1 + }}"), TemplateError);
  assert.throws(() => render("{% for x in 5 %}{% endfor %}"), /not iterable/);
  assert.throws(() => render(42), TemplateError);
  assert.throws(() => render("{% set d.x = 1 %}"), TemplateError);
  const err = assert.throws(() => render("{% if x %}{% endif %}{% endif %}"));
  assert.ok(err instanceof TemplateError);
  assert.equal(err.name, "TemplateError");
});

/* ------------------------------ CLI ------------------------------ */

test("CLI exits with code 2 when no files are provided", () => {
  assert.throws(
    () => execFileSync(process.execPath, [path.join(root, "bin", "render-chat.mjs")], { stdio: "pipe" }),
    (err) => err.status === 2,
  );
});

test("CLI renders fixtures and reports hashes", () => {
  const out = execFileSync(
    process.execPath,
    [path.join(root, "bin", "render-chat.mjs"), "fixtures/basic_chat.json", "fixtures/tool_agent_chat.json"],
    { cwd: root, encoding: "utf8" },
  );
  const reports = JSON.parse(out);
  assert.equal(reports.length, 2);
  assert.ok(reports.every((r) => r.valid));
  assert.equal(reports[1].rendered, TOOL_AGENT_EXPECTED);
  assert.equal(reports[1].char_count, TOOL_AGENT_EXPECTED.length);
  assert.match(reports[0].sha256_prefix, /^[0-9a-f]{16}$/);
});

test("CLI exits 1 and reports error for invalid template", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "chattpl-"));
  const file = path.join(dir, "bad.json");
  fs.writeFileSync(file, JSON.stringify({ name: "bad", template: "{% if x %}oops" }));
  const res = spawnSync(process.execPath, [path.join(root, "bin", "render-chat.mjs"), file], { encoding: "utf8" });
  assert.equal(res.status, 1);
  const reports = JSON.parse(res.stdout);
  assert.equal(reports.length, 1);
  assert.equal(reports[0].valid, false);
  assert.match(reports[0].error, /endif/);
});

