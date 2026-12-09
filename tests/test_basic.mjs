import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { test } from "node:test";

const cli = fileURLToPath(new URL("../cardshield.mjs", import.meta.url));
function run(...args) {
  return JSON.parse(execFileSync(process.execPath, [cli, ...args], { encoding: "utf8" }));
}

test("retrospective card retains its permitted view and action", () => {
  const report = run("clean", fileURLToPath(new URL("../examples/retro.json", import.meta.url)));
  const [card] = report.config.cards;
  assert.equal(report.ok, true);
  assert.deepEqual(card.capabilities, ["document.read"]);
  assert.deepEqual(card.messageOrigins, ["https://board.example.test"]);
  assert.equal(card.actions[0].url, "https://cards.example.test/retro");
  assert.equal(card.view, "<figure><figcaption>Retrospective</figcaption></figure>");
});

test("published card with matching entry bytes is clean", (context) => {
  const root = mkdtempSync(join(tmpdir(), "retro-basic-"));
  context.after(() => rmSync(root, { recursive: true, force: true }));
  mkdirSync(join(root, "plugins/retro"), { recursive: true });
  const file = "plugins/retro/start.mjs";
  const body = "export const title = 'Retrospective';\n";
  const integrity = "sha384-" + createHash("sha384").update(body).digest("base64");
  writeFileSync(join(root, file), body);
  writeFileSync(join(root, "card-release.json"), JSON.stringify({ plugins: [{ id: "retro", entry: { file, integrity } }] }));
  assert.deepEqual(run("audit", root), { ok: true, orphan_assets: [], broken_refs: [],
    sri_failures: [], import_cycles: [], secret_findings: [] });
});
