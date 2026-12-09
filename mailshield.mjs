import { readFileSync } from "node:fs";
import { performance } from "node:perf_hooks";
import { cleanMarkup, httpsUrl, list, object } from "./presentation.mjs";
import { digest, diskCatalog, inspect } from "./publication.mjs";

function clean(input) {
  if (!object(input)) throw new Error("Expected configuration object");
  const report = { ok: true, blocked_templates: 0, blocked_headers: 0, blocked_links: 0,
    rewritten_body_fields: 0, removed_keys: 0 };
  const violations = new Set();
  function note(id, field, counter) {
    report[counter]++;
    violations.add(`template:${id}:${field}`);
  }

  const senderDomains = list(input.senderDomains).filter((value) => typeof value === "string" && value);
  const templates = [];
  for (const source of list(input.templates)) {
    const id = source?.id;
    if (typeof id !== "string" || !id) {
      note("(invalid)", "id", "blocked_templates");
      continue;
    }
    const { from, replyTo, subject, headers } = source.envelope ?? {};
    if (typeof from !== "string" || !from.includes("@") || !senderDomains.includes(from.split("@").at(-1))) {
      note(id, "from", "blocked_headers");
      report.blocked_templates++;
      continue;
    }
    const envelope = { from };
    if (typeof replyTo === "string") envelope.replyTo = replyTo;
    if (typeof subject === "string") envelope.subject = subject;
    if (object(headers)) {
      envelope.headers = Object.fromEntries(Object.entries(headers)
        .filter(([key, value]) => /^x-/i.test(key) && typeof value === "string")
        .map(([key, value]) => [key.toLowerCase(), value]));
    }
    const template = { ...source, envelope };
    if (object(source.links)) {
      template.links = {};
      for (const key of ["unsubscribe", "receipt"]) {
        if (!Object.hasOwn(source.links, key)) continue;
        const url = httpsUrl(source.links[key]);
        if (url) template.links[key] = url.href;
        else note(id, key, "blocked_links");
      }
    }
    if (Object.hasOwn(source, "html")) {
      template.html = cleanMarkup(source.html);
      if (template.html !== source.html) note(id, "html", "rewritten_body_fields");
    }
    templates.push(template);
  }
  return { ...report, config: { ...input, senderDomains, templates }, mail_violations: [...violations].sort() };
}

function manifestEntries(plan) {
  if (!object(plan)) throw new Error("Expected mail release object");
  const entries = [];
  for (const [group, kind] of [["templates", "template"], ["partials", "partial"], ["assets", "asset"]]) {
    for (const [id, spec] of Object.entries(plan[group] ?? {})) {
      entries.push({ key: kind + ":" + id, file: spec?.file, integrity: spec?.integrity, prefix: "mail/" });
    }
  }
  return entries;
}

function bench() {
  const start = performance.now();
  const templates = Array.from({ length: 5600 }, (_, i) => ({
    id: `notice-${i}`,
    envelope: { from: i % 8 ? "billing@example.test" : "billing@other.test" },
    html: "<p>Receipt</p><!-- draft -->",
  }));
  const retained = clean({ senderDomains: ["example.test"], templates }).config.templates.length;
  const body = Buffer.from("<p>Receipt</p>".repeat(75000));
  const integrity = digest(body);
  const assets = Object.fromEntries(Array.from({ length: 672 }, (_, i) =>
    [`asset-${i}`, { file: `mail/receipt-${i}.html`, integrity }]));
  const files = Object.values(assets).map((spec) => spec.file);
  const report = inspect({ files, read: () => body }, manifestEntries({ assets }));
  return { ok: report.sri_failures.length === 0, elapsed_sec: (performance.now() - start) / 1000,
    retained, audited: files.length, findings: report.secret_findings.length };
}

try {
  const [command, argument, ...extra] = process.argv.slice(2);
  let report;
  if (command === "clean" && argument && !extra.length) {
    report = clean(JSON.parse(readFileSync(argument, "utf8")));
  } else if (command === "audit" && argument && !extra.length) {
    const catalog = diskCatalog(argument, "mail", "mail-release.json");
    report = inspect(catalog, manifestEntries(catalog.plan));
  } else if (command === "bench" && !argument) {
    report = bench();
  } else {
    throw new Error("usage: node mailshield.mjs clean FILE | audit DIRECTORY | bench");
  }
  console.log(JSON.stringify(report));
} catch (error) {
  console.error(error.message);
  process.exitCode = 2;
}
