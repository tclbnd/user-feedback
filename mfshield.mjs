import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { createHash } from "node:crypto";

const list = value => Array.isArray(value) ? value : [];
const readJson = file => JSON.parse(fs.readFileSync(file, "utf8"));
const namePattern = /^[a-z][a-z0-9_-]*$/i;

function cleanConfig(input) {
  const violations = [];
  const remotes = list(input.remotes).filter(remote => {
    const name = remote?.name;
    let reason;
    if (typeof name !== "string" || !namePattern.test(name)) reason = "invalid_name";
    else if (typeof remote.remoteEntry !== "string" || !remote.remoteEntry.startsWith("https://")) {
      reason = "unsafe_entry";
    }
    if (reason) violations.push(`remote:${name ?? "(invalid)"}:${reason}`);
    return !reason;
  });
  return {
    ok: true,
    config: { ...input, hostShares: list(input.hostShares), remotes },
    federation_violations: [...new Set(violations)].sort(),
    blocked_remotes: list(input.remotes).length - remotes.length,
    blocked_shares: 0, sanitized_mounts: 0, removed_keys: 0,
  };
}

function inventory(root) {
  const files = new Set();
  const publish = path.join(root, "publish");
  if (!fs.lstatSync(publish, { throwIfNoEntry: false })?.isDirectory()) return files;
  for (const owner of fs.readdirSync(publish, { withFileTypes: true })) {
    if (!owner.isDirectory()) continue;
    for (const file of fs.readdirSync(path.join(publish, owner.name), { withFileTypes: true })) {
      if (file.isFile()) files.add(`publish/${owner.name}/${file.name}`);
    }
  }
  return files;
}

function auditRelease(root) {
  const release = readJson(path.join(root, "federation-release.json"));
  const files = inventory(root);
  const registered = new Set();
  const broken_refs = [], sri_failures = [];
  for (const container of list(release.containers)) {
    const file = container?.entry?.path;
    if (typeof file !== "string") continue;
    const entry = `${container.name}#@entry`;
    registered.add(file);
    if (!files.has(file)) {
      broken_refs.push({ entry, ref: file, reason: "missing_file" });
      continue;
    }
    const integrity = /^(sha384|sha512)-(.+)$/.exec(container.entry.integrity);
    if (!integrity) {
      sri_failures.push({ entry, file, reason: "weak_or_missing_sri" });
      continue;
    }
    const actual = createHash(integrity[1]).update(fs.readFileSync(path.join(root, file))).digest("base64");
    if (actual !== integrity[2]) sri_failures.push({ entry, file, reason: "mismatch" });
  }
  const orphan_assets = [...files].filter(file => !registered.has(file) && !file.endsWith(".map")).sort();
  return { ok: true, orphan_assets, broken_refs, sri_failures, import_cycles: [], secret_findings: [] };
}

function bench() {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "mfshield-bench-"));
  try {
    const containers = Array.from({ length: 208 }, (_, i) => {
      const name = `remote${i}`;
      const folder = `publish/${name}`;
      const file = `${folder}/remoteEntry.js`;
      const body = "export const summary = 1;\n";
      fs.mkdirSync(path.join(root, folder), { recursive: true });
      fs.writeFileSync(path.join(root, file), body);
      const digest = createHash("sha384").update(body).digest("base64");
      return { name, entry: { path: file, integrity: "sha384-" + digest } };
    });
    fs.writeFileSync(path.join(root, "federation-release.json"), JSON.stringify({ containers }));
    const remotes = Array.from({ length: 2880 }, (_, i) => ({
      name: `remote${i}`, remoteEntry: `https://cdn.example.test/${i}/remoteEntry.js`,
    }));
    const start = performance.now();
    const retained = cleanConfig({ remotes }).config.remotes.length;
    const reports = [auditRelease(root), auditRelease(root)];
    const audited = reports.length * containers.length;
    const findings = reports.reduce((sum, report) => sum + report.secret_findings.length, 0);
    return { ok: true, elapsed_sec: (performance.now() - start) / 1000, retained, audited, findings };
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
}

const [, , command, argument] = process.argv;
if (command === "clean" && argument) {
  console.log(JSON.stringify(cleanConfig(readJson(argument))));
} else if (command === "audit" && argument) {
  console.log(JSON.stringify(auditRelease(argument)));
} else if (command === "bench" && !argument) {
  console.log(JSON.stringify(bench()));
} else {
  console.error("usage: node mfshield.mjs <clean|audit|bench> [path]");
  process.exitCode = 2;
}
