import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import crypto from "node:crypto";
import { execFileSync } from "node:child_process";

test("clean drops http dataSource", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "bii-t1-"));
  try {
    const fp = path.join(dir, "d.json");
    fs.writeFileSync(fp, JSON.stringify({
      title: "ops",
      dataSources: [
        { id: "bad", url: "http://evil.test/q" },
        { id: "ok", url: "https://db.public.test/q", tlsSkipVerify: false },
      ],
      panels: [{ id: "p1", dataSourceId: "ok", query: "SELECT 1", expression: "a+b" }],
    }));
    const out = JSON.parse(execFileSync(process.execPath, ["biiguard.mjs", "clean", fp], { encoding: "utf8" }));
    assert.equal(out.ok, true);
    assert.equal(out.datasources_kept, 1);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("audit passes on clean widget dist", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "bii-t2-"));
  try {
    fs.mkdirSync(path.join(dir, "widgets"), { recursive: true });
    fs.mkdirSync(path.join(dir, "schemas"), { recursive: true });
    const body = "export const ok = 1;\n";
    fs.writeFileSync(path.join(dir, "widgets/rt.mjs"), body);
    const sri = "sha384-" + crypto.createHash("sha384").update(body).digest("base64");
    fs.writeFileSync(path.join(dir, "schemas/viz.json"), JSON.stringify({ allowedConnectors: ["postgres"] }));
    fs.writeFileSync(path.join(dir, "widgets-manifest.json"), JSON.stringify({
      entry: "rt",
      vizSchema: "schemas/viz.json",
      widgets: { rt: { file: "widgets/rt.mjs", kind: "runtime", integrity: sri, uses: [], connectors: ["postgres"] } },
    }));
    const out = JSON.parse(execFileSync(process.execPath, ["biiguard.mjs", "audit", dir], { encoding: "utf8" }));
    assert.equal(out.ok, true);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});
