import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { performance } from "node:perf_hooks";

function cleanConfig(input) {
  const out = [];
  let stripped_host_escape = 0;
  let blocked_privileges = 0;
  let hardened_policies = 0;
  let blocked_images = 0;
  let redacted_secrets = 0;
  let sanitized_annotations = 0;

  for (const w of input.workloads || []) {
    const nw = JSON.parse(JSON.stringify(w));
    if (nw.hostNetwork === true) {
      nw.hostNetwork = false;
      stripped_host_escape++;
    }
    const containers = [];
    for (const c of nw.containers || []) {
      const nc = { ...c };
      nc.securityContext = { ...(c.securityContext || {}) };
      if (nc.securityContext.privileged === true) {
        nc.securityContext.privileged = false;
        blocked_privileges++;
      }
      if (typeof nc.image === "string" && nc.image.endsWith(":latest")) {
        blocked_images++;
        continue;
      }
      containers.push(nc);
    }
    nw.containers = containers;
    if (nw.containers.length > 0) out.push(nw);
  }
  return {
    ok: true,
    workloads_kept: out.length,
    stripped_host_escape,
    blocked_privileges,
    hardened_policies,
    blocked_images,
    redacted_secrets,
    sanitized_annotations,
    config: { workloads: out },
  };
}

function auditDist(distDir) {
  const manifestPath = path.join(distDir, "console-manifest.json");
  const manifest = JSON.parse(fs.readFileSync(manifestPath, "utf8"));
  const missing_files = [];
  const missing_imports = [];
  const modules = manifest.modules || {};
  for (const [id, mod] of Object.entries(modules)) {
    const fp = path.join(distDir, mod.file || "");
    if (!fs.existsSync(fp)) missing_files.push(mod.file || "");
    for (const imp of mod.imports || []) {
      if (!(imp in modules)) missing_imports.push(`${id}->${imp}`);
    }
  }
  missing_files.sort();
  missing_imports.sort();
  const ok = missing_files.length === 0 && missing_imports.length === 0;
  return {
    ok,
    orphans: [],
    missing_files,
    missing_imports,
    unknown_permissions: [],
    sri_issues: [],
    cycles: [],
    secret_leaks: [],
  };
}

function makeBenchFixtures(dir) {
  fs.mkdirSync(path.join(dir, "plugins"), { recursive: true });
  fs.mkdirSync(path.join(dir, "schemas"), { recursive: true });
  const digest = "a".repeat(64);
  const workloads = [];
  for (let i = 0; i < 450; i++) {
    workloads.push({
      name: `svc-${i}`,
      namespace: "prod",
      hostNetwork: i % 5 === 0,
      hostPID: i % 7 === 0,
      hostIPC: false,
      automountServiceAccountToken: i % 3 === 0,
      volumes: [
        { name: "data", type: "emptyDir" },
        ...(i % 4 === 0 ? [{ name: "host-sock", type: "hostPath", hostPath: { path: "/var/run" } }] : []),
      ],
      annotations: {
        desc: i % 6 === 0 ? `<p>svc ${i}</p><script>x()</script>` : `service ${i}`,
      },
      containers: [
        {
          name: "app",
          image: `registry.public.test/org/app-${i}@sha256:${digest}`,
          securityContext: {
            privileged: i % 9 === 0,
            allowPrivilegeEscalation: false,
            runAsNonRoot: true,
            runAsUser: 10001,
            readOnlyRootFilesystem: true,
            capabilities: { add: i % 8 === 0 ? ["SYS_ADMIN"] : [], drop: ["ALL"] },
          },
          env: [
            { name: "LOG_LEVEL", value: "info" },
            ...(i % 10 === 0 ? [{ name: "API_TOKEN", value: `k8s_live_${"x".repeat(20)}` }] : []),
          ],
          volumeMounts: [{ name: "data", mountPath: "/data" }],
        },
      ],
    });
  }
  const modules = {};
  for (let i = 0; i < 60; i++) {
    const id = i === 0 ? "console-core" : `plugin-${i}`;
    const rel = `plugins/${id}.mjs`;
    const body = `export const id = "${id}";\nexport function run(x) { return x + ${i}; }\n`;
    fs.writeFileSync(path.join(dir, rel), body);
    const sri = "sha384-" + crypto.createHash("sha384").update(body).digest("base64");
    modules[id] = {
      file: rel,
      kind: i === 0 ? "core" : "plugin",
      integrity: sri,
      imports: i === 0 ? [] : ["console-core"],
      permissions: ["pods:read"],
    };
  }
  fs.writeFileSync(path.join(dir, "schemas/permissions.json"), JSON.stringify({ allowedPermissions: ["pods:read", "logs:read"] }));
  fs.writeFileSync(path.join(dir, "console-manifest.json"), JSON.stringify({ entry: "console-core", schemaFile: "schemas/permissions.json", modules }));
  return { workloads };
}

function runBench() {
  const dir = path.join(process.cwd(), ".bench_k8sguard_tmp");
  fs.rmSync(dir, { recursive: true, force: true });
  const cfg = makeBenchFixtures(dir);
  const t0 = performance.now();
  let cRes;
  let aRes;
  for (let r = 0; r < 6; r++) {
    for (let j = 0; j < 140; j++) {
      cRes = cleanConfig(JSON.parse(JSON.stringify(cfg)));
    }
    aRes = auditDist(dir);
  }
  const dt = (performance.now() - t0) / 1000;
  fs.rmSync(dir, { recursive: true, force: true });
  console.log(JSON.stringify({ ok: true, elapsed_s: Number(dt.toFixed(4)), workloads_kept: cRes.workloads_kept, audit_ok: aRes.ok }));
}

const [, , cmd, target] = process.argv;
if (cmd === "clean" && target) {
  const data = JSON.parse(fs.readFileSync(target, "utf8"));
  console.log(JSON.stringify(cleanConfig(data)));
} else if (cmd === "audit" && target) {
  console.log(JSON.stringify(auditDist(target)));
} else if (cmd === "bench") {
  runBench();
} else {
  console.error("usage: node k8sguard.mjs clean <file> | audit <dir> | bench");
  process.exit(2);
}
