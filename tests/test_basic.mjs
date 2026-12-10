import test from "node:test";
import assert from "node:assert/strict";
import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { execFileSync } from "node:child_process";

const BIN = path.resolve(import.meta.dirname, "..", "gqlshield.mjs");

function runCli(args) {
  return JSON.parse(execFileSync(process.execPath, [BIN, ...args], { encoding: "utf8" }));
}

test("basic clean preserves safe GraphQL query", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "gql-b1-"));
  const p = path.join(dir, "q.json");
  fs.writeFileSync(p, JSON.stringify({ query: "query GetUser { user(id: \"1\") { id name } }", maxDepth: 4, maxAliases: 4 }));
  const d = runCli(["clean", p]);
  assert.equal(d.ok, true);
  assert.equal(d.queries.length, 1);
  assert.ok(d.queries[0].includes("user"));
  fs.rmSync(dir, { recursive: true, force: true });
});

test("basic audit passes clean federation manifest", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "gql-b2-"));
  fs.mkdirSync(path.join(dir, "assets"));
  const body = "export const gw = 1;\n";
  fs.writeFileSync(path.join(dir, "assets/gw.js"), body);
  const sri = "sha384-" + crypto.createHash("sha384").update(body).digest("base64");
  fs.writeFileSync(
    path.join(dir, "federation-manifest.json"),
    JSON.stringify({
      gatewayEntry: { file: "assets/gw.js", integrity: sri },
      subgraphs: {},
      sharedChunks: {},
    })
  );
  const d = runCli(["audit", dir]);
  assert.equal(d.ok, true);
  assert.deepEqual(d.orphan_assets, []);
  assert.deepEqual(d.broken_refs, []);
  assert.deepEqual(d.sri_failures, []);
  fs.rmSync(dir, { recursive: true, force: true });
});

test("clean blocks deep recursion, alias amplification and batch flooding", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "gql-c1-"));
  const p = path.join(dir, "q.json");
  const deep = "query { a1 { a2 { a3 { a4 { a5 { a6 } } } } } }";
  fs.writeFileSync(p, JSON.stringify({ query: deep, maxDepth: 3 }));
  let d = runCli(["clean", p]);
  assert.equal(d.max_observed_depth, 3);
  assert.ok(d.blocked_abuse >= 1);
  assert.ok(!d.queries[0].includes("a4"));

  const fields = Array.from({ length: 10 }, (_, i) => `a${i}: f`).join(" ");
  fs.writeFileSync(p, JSON.stringify({ query: `query { ${fields} }`, maxAliases: 3 }));
  d = runCli(["clean", p]);
  assert.equal(d.alias_count, 3);
  assert.equal(d.blocked_abuse, 7);

  fs.writeFileSync(p, JSON.stringify({ batch: ["{a}", "{b}", "{c}", "{d}", "{e}"], maxBatch: 2 }));
  d = runCli(["clean", p]);
  assert.equal(d.queries.length, 2);
  assert.equal(d.blocked_abuse, 3);
  fs.rmSync(dir, { recursive: true, force: true });
});

test("clean blocks disguised introspection but keeps __typename", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "gql-c2-"));
  const p = path.join(dir, "q.json");
  fs.writeFileSync(
    p,
    JSON.stringify({ query: 'query { x: __schema { types { name } } __type(name: "T") { f } __typename ok }' })
  );
  const d = runCli(["clean", p]);
  assert.equal(d.blocked_abuse, 2);
  assert.ok(!d.queries[0].includes("__schema"));
  assert.ok(!d.queries[0].includes("__type("));
  assert.ok(d.queries[0].includes("__typename"));
  assert.ok(d.queries[0].includes("ok"));
  fs.rmSync(dir, { recursive: true, force: true });
});

test("clean keeps # inside strings and block strings while stripping comments", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "gql-c3-"));
  const p = path.join(dir, "q.json");
  fs.writeFileSync(
    p,
    JSON.stringify({
      query: 'query {\n  a(arg: "keep # this") # real comment\n  b(desc: """block # not comment""")\n}',
    })
  );
  const d = runCli(["clean", p]);
  assert.ok(d.queries[0].includes("keep # this"));
  assert.ok(d.queries[0].includes("block # not comment"));
  assert.ok(!d.queries[0].includes("real comment"));
  assert.ok(d.queries[0].includes("a") && d.queries[0].includes("b"));
  fs.rmSync(dir, { recursive: true, force: true });
});

test("clean reports fragment cycles and breaks back-edges", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "gql-c4-"));
  const p = path.join(dir, "q.json");
  fs.writeFileSync(
    p,
    JSON.stringify({
      query: "query { ...A } fragment A on T { x ...B } fragment B on T { y ...A }",
    })
  );
  const d = runCli(["clean", p]);
  assert.deepEqual(d.fragment_cycles, [["A", "B", "A"]]);
  assert.equal(d.blocked_cycles, 1);
  assert.ok(d.queries[0].includes("x") && d.queries[0].includes("y"));
  fs.rmSync(dir, { recursive: true, force: true });
});

test("clean strips dangerous directives and dedupes stacked ones", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "gql-c5-"));
  const p = path.join(dir, "q.json");
  fs.writeFileSync(
    p,
    JSON.stringify({ query: "query @live { a @skip(if: false) @skip(if: true) @defer b @include(if: $x) }" })
  );
  const d = runCli(["clean", p]);
  assert.equal(d.blocked_abuse, 3);
  assert.ok(d.queries[0].includes("@include"));
  assert.equal((d.queries[0].match(/@skip/g) || []).length, 1);
  assert.ok(!d.queries[0].includes("@defer"));
  assert.ok(!d.queries[0].includes("@live"));
  fs.rmSync(dir, { recursive: true, force: true });
});

test("audit flags orphans, broken refs, weak sri and import cycles", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "gql-a1-"));
  fs.mkdirSync(path.join(dir, "assets/nested"), { recursive: true });
  const w = (rel, body) => fs.writeFileSync(path.join(dir, rel), body);
  const sri = (body) => "sha384-" + crypto.createHash("sha384").update(body).digest("base64");
  w("assets/gw.js", "GW");
  w("assets/a.js", "A");
  w("assets/b.js", "B");
  w("assets/a.graphql", "# @requires-subgraph: ghost\ntype A { id: ID }\n");
  w("assets/nested/deep.js", "X");
  w("assets/stray.gql", "type Stray { id: ID }\n");
  w(
    "federation-manifest.json",
    JSON.stringify({
      gatewayEntry: { file: "assets/gw.js", integrity: sri("GW") },
      subgraphs: {
        a: { bundle: "assets/a.js", schema: "assets/a.graphql", imports: ["b", "ghost"], integrity: sri("A") },
        b: {
          bundle: "assets/b.js",
          schema: "assets/missing.graphql",
          imports: ["a"],
          integrity: "sha256-" + crypto.createHash("sha256").update("B").digest("base64"),
        },
      },
      sharedChunks: {},
    })
  );
  const d = runCli(["audit", dir]);
  assert.deepEqual(d.orphan_assets, ["assets/nested/deep.js", "assets/stray.gql"]);
  assert.deepEqual(d.broken_refs, [
    { entry: "a", ref: "ghost", reason: "missing_key" },
    { entry: "a", ref: "ghost", reason: "missing_subgraph" },
    { entry: "b", ref: "assets/missing.graphql", reason: "missing_file" },
  ]);
  assert.deepEqual(d.sri_failures, [{ entry: "b", file: "assets/b.js", reason: "weak_or_missing_sri" }]);
  assert.deepEqual(d.import_cycles, [["a", "b", "a"]]);
  fs.rmSync(dir, { recursive: true, force: true });
});

test("audit traces secrets back through source maps", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "gql-a2-"));
  fs.mkdirSync(path.join(dir, "assets"), { recursive: true });
  const map = {
    version: 3,
    sourceRoot: "webpack://app",
    sources: ["src/keys.ts"],
    names: [],
    mappings: "AAAA",
  };
  const js =
    'var k = "AKIAIOSFODNN7EXAMPLE";\n' +
    "//# sourceMappingURL=data:application/json;base64," +
    Buffer.from(JSON.stringify(map)).toString("base64");
  fs.writeFileSync(path.join(dir, "assets/app.js"), js);
  const gwBody = "export const gw = 1;\n";
  fs.writeFileSync(path.join(dir, "assets/gw.js"), gwBody);
  fs.writeFileSync(
    path.join(dir, "federation-manifest.json"),
    JSON.stringify({
      gatewayEntry: {
        file: "assets/gw.js",
        integrity: "sha384-" + crypto.createHash("sha384").update(gwBody).digest("base64"),
      },
      subgraphs: {},
      sharedChunks: {},
    })
  );
  const d = runCli(["audit", dir]);
  assert.deepEqual(d.secret_findings, [
    {
      gen_file: "assets/app.js",
      kind: "aws_key",
      gen_line: 1,
      gen_col: 10,
      orig_source: "webpack://app/src/keys.ts",
      orig_line: 1,
    },
  ]);
  fs.rmSync(dir, { recursive: true, force: true });
});

test("bench meets latency and memory budgets", () => {
  const d = runCli(["bench"]);
  assert.equal(d.ok, true);
  assert.ok(d.seconds <= 0.45, `bench too slow: ${d.seconds}s`);
  assert.ok(d.max_rss <= 180 * 1024 * 1024, `rss too high: ${d.max_rss}`);
});
