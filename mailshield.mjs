import { readFileSync } from "node:fs";
import { performance } from "node:perf_hooks";
import { compare, identifier, list, object, copyConfig, publicName, httpsUrl,
  cleanMarkup, cleanStyle, mailTags } from "./presentation.mjs";
import { diskCatalog, inspect, digest, fixtureBundle } from "./publication.mjs";

const atom = "[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+";
const mailbox = new RegExp(`^(${atom}(?:\\.${atom})*)@([a-z0-9.-]+)$`, "i");
const controls = /[\p{Cc}\p{Cf}\u2028\u2029]/u;
const allowedHeader = /^x-[a-z\d]+(?:-[a-z\d]+)*$/i;
const transportHeader = /^x-(?:original|envelope|forwarded|sender|authentication|transport)(?:-|$)/i;

function domain(value) {
  return typeof value === "string" && !/[\p{Cc}\p{Cf}\s]/u.test(value) &&
    /^[a-z\d.-]+$/i.test(value) && !value.endsWith(".") && publicName(value) ? value.toLowerCase() : null;
}
function authorized(host, domains) {
  for (const domain of domains) {
    if (host === domain || host.endsWith("." + domain)) return true;
  }
  return false;
}
function address(value, domains) {
  if (typeof value !== "string" || value.length > 254 || controls.test(value)) return null;
  const match = mailbox.exec(value);
  if (!match || match[1].length > 64) return null;
  const host = domain(match[2]);
  return host && authorized(host, domains) ? match[1] + "@" + host : null;
}

function clean(input) {
  const result = { ok: true, blocked_templates: 0, blocked_headers: 0, blocked_links: 0,
    rewritten_body_fields: 0, removed_keys: 0 };
  const config = copyConfig(input, result);
  const violations = new Set();
  const approved = new Set(list(config.senderDomains).map(domain).filter(Boolean));
  config.senderDomains = [...approved].sort(compare);
  const ids = new Set();
  function note(id, field, counter) {
    result[counter]++;
    violations.add(`template:${id}:${field}`);
  }
  config.templates = list(config.templates).flatMap((template) => {
    const id = identifier(template?.id) ? template.id : "(invalid)";
    if (id === "(invalid)" || ids.has(id)) {
      note(id, "id", "blocked_templates");
      return [];
    }
    const source = object(template.envelope) ? template.envelope : {};
    const from = address(source.from, approved);
    if (!from) {
      note(id, "from", "blocked_headers");
      result.blocked_templates++;
      return [];
    }
    ids.add(id);
    const envelope = { from };
    if (Object.hasOwn(source, "replyTo")) {
      const reply = address(source.replyTo, approved);
      if (reply) envelope.replyTo = reply;
      else note(id, "replyTo", "blocked_headers");
    }
    if (Object.hasOwn(source, "subject")) {
      if (typeof source.subject === "string" && !controls.test(source.subject)) envelope.subject = source.subject;
      else note(id, "subject", "blocked_headers");
    }
    if (Object.hasOwn(source, "headers")) {
      const headers = {};
      if (!object(source.headers)) {
        note(id, "headers", "blocked_headers");
      } else {
        for (const [name, value] of Object.entries(source.headers)) {
          const key = name.toLowerCase();
          if (!allowedHeader.test(name) || controls.test(name) || transportHeader.test(name) ||
              typeof value !== "string" || controls.test(value) || Object.hasOwn(headers, key)) {
            note(id, "headers", "blocked_headers");
          } else {
            headers[key] = value;
          }
        }
      }
      envelope.headers = headers;
    }
    template.envelope = envelope;
    if (Object.hasOwn(template, "links")) {
      const links = {};
      if (!object(template.links)) note(id, "links", "blocked_links");
      for (const [key, raw] of Object.entries(object(template.links) ? template.links : {})) {
        const supported = key === "unsubscribe" || key === "receipt";
        const url = supported && httpsUrl(raw);
        if (url) links[key] = url.href;
        else note(id, supported ? key : "links", "blocked_links");
      }
      template.links = links;
    }
    for (const [field, render] of [["html", (text) => cleanMarkup(text, mailTags)], ["style", cleanStyle]]) {
      if (!Object.hasOwn(template, field)) continue;
      const rendered = render(template[field]);
      if (rendered !== template[field]) {
        note(id, field, "rewritten_body_fields");
        template[field] = rendered;
      }
    }
    return [template];
  });
  return { ...result, config, mail_violations: [...violations].sort(compare) };
}

function manifestEntries(plan) {
  const entries = new Map();
  for (const [group, kind, required] of [["templates", "template", true], ["partials", "partial", true],
    ["assets", "asset", false]]) {
    if (!object(plan[group])) continue;
    for (const [key, spec] of Object.entries(plan[group])) {
      if (!identifier(key) || !object(spec)) continue;
      const refs = [];
      if (kind !== "asset") {
        for (const partial of list(spec.partials)) if (typeof partial === "string") refs.push("partial:" + partial);
        for (const asset of list(spec.assets)) if (typeof asset === "string") refs.push("asset:" + asset);
      }
      entries.set(`${kind}:${key}`, { spec, refs, required, prefix: "mail/" });
    }
  }
  return entries;
}

function bench() {
  const start = performance.now();
  const templates = Array.from({ length: 5600 }, (_, index) => ({
    id: `notice-${index}`, envelope: { from: index % 8 ? "billing@example.test" : "billing@other.test",
      replyTo: "support@example.test", headers: { "X-Department": "Finance" } },
    links: { unsubscribe: "https://preferences.example.test/optout" },
    html: '<table><tr><td style="color: navy">Receipt</td></tr></table><!-- draft -->',
    style: "padding: 8px; font-weight: bold",
  }));
  const kept = clean({ senderDomains: ["example.test"], templates }).config.templates.length;
  const files = new Map();
  const regular = Buffer.from("<p>Receipt</p>");
  const mapped = fixtureBundle("receipt.ts", "const fixture = 'AKIA0000000000000000';");
  const normalIntegrity = digest("sha384", regular);
  const mappedIntegrity = digest("sha512", mapped);
  const plan = { templates: {}, partials: {}, assets: {} };
  for (let index = 0; index < 224; index++) {
    const file = `mail/notices/${index}.html`;
    const partial = `mail/parts/${index}.html`;
    const script = `mail/static/${index}.js`;
    const tagged = index % 4 === 0;
    files.set(file, regular);
    files.set(partial, regular);
    files.set(script, tagged ? mapped : regular);
    plan.templates[`notice-${index}`] = { file, integrity: normalIntegrity, partials: [`part-${index}`] };
    plan.partials[`part-${index}`] = { file: partial, integrity: normalIntegrity, assets: [`static-${index}`] };
    plan.assets[`static-${index}`] = { file: script, integrity: tagged ? mappedIntegrity : normalIntegrity };
  }
  const report = inspect({ files: new Set(files.keys()), read: (file) => files.get(file) }, manifestEntries(plan));
  if (report.broken_refs.length || report.sri_failures.length || report.orphan_assets.length ||
      report.import_cycles.length) throw new Error("benchmark publication did not validate");
  return { ok: true, elapsed_sec: (performance.now() - start) / 1000, retained: kept,
    audited: files.size, findings: report.secret_findings.length };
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
