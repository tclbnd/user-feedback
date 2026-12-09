import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { createHash } from "node:crypto";

const digest = (body) => "sha384-" + createHash("sha384").update(body).digest("base64");

function benchmark(clean, audit, plan) {
  const start = performance.now();
  const retained = plan.accepted(clean(plan.input(Array.from({ length: 3072 }, (_, index) => plan.sample(index)))));
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "publication-bench-"));
  let result;
  try {
    fs.mkdirSync(path.join(root, "publish"));
    const entries = {};
    const assets = {};
    const entryBody = "export const boot = true;\n";
    const main = { path: "publish/index.mjs", integrity: digest(entryBody), requires: [plan.assetPrefix + "part0"] };
    fs.writeFileSync(path.join(root, main.path), entryBody);
    if (plan.standalone) entries[plan.standalone] = main;
    else entries[plan.entryGroup] = { index: main };
    entries[plan.assetGroup] = assets;
    const sourceMap = Buffer.from(JSON.stringify({
      version: 3, sourceRoot: "fixture", sources: ["sample.ts"],
      sourcesContent: ['const api_key = "fixture_value_000";'], mappings: "AAAA",
    })).toString("base64");
    for (let i = 0; i < 191; i++) {
      const filename = "publish/part" + i + ".mjs";
      const body = "export const item = " + i + ";\n" +
        (i % 8 === 0 ? "//# sourceMappingURL=data:application/json;charset=utf-8;base64," + sourceMap + "\n" : "");
      fs.writeFileSync(path.join(root, filename), body);
      assets["part" + i] = {
        path: filename, integrity: digest(body), critical: i % 2 === 0,
        requires: i ? [plan.assetPrefix + "part" + (i - 1)] : [],
      };
    }
    fs.writeFileSync(path.join(root, plan.manifest), JSON.stringify(entries));
    const report = audit(root);
    const problems = report.orphan_assets.length + report.broken_refs.length +
      report.sri_failures.length + report.import_cycles.length;
    result = {
      ok: report.ok && problems === 0,
      retained,
      audited: 1 + Object.keys(assets).length - report.broken_refs.filter(({ reason }) => reason === "missing_file").length,
      findings: report.secret_findings.length,
    };
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
  return { ...result, elapsed_sec: Number(((performance.now() - start) / 1000).toFixed(4)) };
}

export function launch(name, clean, audit, plan) {
  const args = process.argv.slice(2);
  const [mode, value] = args;
  try {
    let result;
    if (mode === "clean" && args.length === 2) result = clean(JSON.parse(fs.readFileSync(value, "utf8")));
    else if (mode === "audit" && args.length === 2) result = audit(value);
    else if (mode === "bench" && args.length === 1) result = benchmark(clean, audit, plan);
    else {
      console.error("usage: node " + name + ".mjs <clean|audit|bench> [path]");
      process.exitCode = 2;
      return;
    }
    console.log(JSON.stringify(result));
  } catch (error) {
    console.error(name + ": " + error.message);
    process.exitCode = 1;
  }
}
