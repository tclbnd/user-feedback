import { readFileSync } from "node:fs";
import { performance } from "node:perf_hooks";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";
import {
  cleanMarkup,
  httpsUrl,
  list,
  object,
  normalizeSenderDomains,
  validateSender,
  isEmailAddress,
  hasForbiddenChars,
  sanitizeStyle,
  stripReservedKeys,
  ID_RE,
  HEADER_NAME_RE,
} from "./presentation.mjs";
import { digest, diskCatalog, inspect } from "./publication.mjs";

export function clean(input) {
  if (!object(input)) throw new Error("Expected configuration object");
  const report = {
    ok: true,
    blocked_templates: 0,
    blocked_headers: 0,
    blocked_links: 0,
    rewritten_body_fields: 0,
    removed_keys: 0,
  };
  const violations = new Set();
  const note = (id, field, counter) => {
    report[counter] += 1;
    violations.add(`template:${id}:${field}`);
  };

  report.removed_keys = stripReservedKeys(input);
  const senderDomains = normalizeSenderDomains(input.senderDomains);
  const templates = [];
  const seenIds = new Set();

  for (const source of list(input.templates)) {
    if (!object(source) || typeof source.id !== "string" || !ID_RE.test(source.id)) {
      note("(invalid)", "id", "blocked_templates");
      continue;
    }
    const id = source.id;
    if (seenIds.has(id)) {
      note(id, "id", "blocked_templates");
      continue;
    }
    seenIds.add(id);

    const envelopeSource = object(source.envelope) ? source.envelope : {};
    const { from, replyTo, subject, headers } = envelopeSource;

    // Invalid sender removes the whole template and stops further checks.
    const sender = validateSender(from, senderDomains);
    if (!sender.ok) {
      note(id, "from", "blocked_headers");
      report.blocked_templates += 1;
      continue;
    }

    const envelope = { from };

    if (Object.hasOwn(envelopeSource, "replyTo")) {
      if (isEmailAddress(replyTo) && !hasForbiddenChars(replyTo)) {
        envelope.replyTo = replyTo;
      } else {
        note(id, "replyTo", "blocked_headers");
      }
    }

    if (Object.hasOwn(envelopeSource, "subject")) {
      if (typeof subject === "string" && !hasForbiddenChars(subject)) {
        envelope.subject = subject;
      } else {
        note(id, "subject", "blocked_headers");
      }
    }

    if (Object.hasOwn(envelopeSource, "headers")) {
      if (!object(headers)) {
        note(id, "headers", "blocked_headers");
      } else {
        const outputHeaders = {};
        for (const [rawName, rawValue] of Object.entries(headers)) {
          if (!HEADER_NAME_RE.test(rawName) || typeof rawValue !== "string" || hasForbiddenChars(rawValue)) {
            note(id, "headers", "blocked_headers");
            continue;
          }
          const name = rawName.toLowerCase();
          if (Object.hasOwn(outputHeaders, name)) continue; // keep first valid value
          outputHeaders[name] = rawValue;
        }
        envelope.headers = outputHeaders;
      }
    }

    const template = { ...source, envelope };

    if (Object.hasOwn(source, "links")) {
      if (!object(source.links)) {
        note(id, "links", "blocked_links");
        template.links = {};
      } else {
        const cleanLinks = {};
        for (const field of ["unsubscribe", "receipt"]) {
          if (!Object.hasOwn(source.links, field)) continue;
          const url = httpsUrl(source.links[field]);
          if (url) {
            cleanLinks[field] = url.href;
          } else {
            note(id, field, "blocked_links");
          }
        }
        template.links = cleanLinks;
      }
    }

    if (Object.hasOwn(source, "html")) {
      const cleanedHtml = cleanMarkup(source.html);
      template.html = cleanedHtml;
      if (cleanedHtml !== source.html) note(id, "html", "rewritten_body_fields");
    }

    if (Object.hasOwn(source, "style")) {
      const cleanedStyle = sanitizeStyle(source.style);
      template.style = cleanedStyle;
      if (cleanedStyle !== source.style) note(id, "style", "rewritten_body_fields");
    }

    templates.push(template);
  }

  return {
    ...report,
    config: { ...input, senderDomains, templates },
    mail_violations: [...violations].sort(),
  };
}

function manifestEntries(plan) {
  if (!object(plan)) throw new Error("Expected mail release object");
  const entries = [];
  for (const [group, kind] of [["templates", "template"], ["partials", "partial"], ["assets", "asset"]]) {
    for (const [id, spec] of Object.entries(plan[group] ?? {})) {
      const base = {
        key: `${kind}:${id}`,
        kind,
        id,
        file: object(spec) ? spec.file : spec?.file,
        integrity: object(spec) ? spec.integrity : spec?.integrity,
        prefix: "mail/",
        partials: object(spec) && Array.isArray(spec.partials) ? spec.partials : [],
        assets: object(spec) && Array.isArray(spec.assets) ? spec.assets : [],
      };
      entries.push(base);
    }
  }
  return entries;
}

export function bench() {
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
  return {
    ok: report.sri_failures.length === 0,
    elapsed_sec: (performance.now() - start) / 1000,
    retained,
    audited: files.length,
    findings: report.secret_findings.length,
  };
}

function main() {
  try {
    const [command, argument, ...extra] = process.argv.slice(2);
    let report;
    if (command === "clean" && argument && extra.length === 0) {
      report = clean(JSON.parse(readFileSync(argument, "utf8")));
    } else if (command === "audit" && argument && extra.length === 0) {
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
}

const entryPath = process.argv[1] ? resolve(process.argv[1]) : null;
if (entryPath && pathToFileURL(entryPath).href === import.meta.url) {
  main();
}
