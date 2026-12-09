import { readFileSync } from "node:fs";
import { performance } from "node:perf_hooks";
import { compare, identifier, list, object, copyConfig, httpsUrl,
  cleanMarkup, cleanStyle, cardTags } from "./presentation.mjs";
import { diskCatalog, inspect, digest, fixtureBundle } from "./publication.mjs";

const known = new Set(["document.read", "document.write", "board.selection", "view.resize", "storage.local"]);
const needsRead = "document.write";
const readDocument = "document.read";

function origin(value) {
  const url = httpsUrl(value);
  if (!url || !/^https:\/\/[^/?#]+\/?$/i.test(value)) return null;
  return url.origin;
}
function target(value) {
  const url = httpsUrl(value);
  return url && !value.includes("#") ? url.href : null;
}

function clean(input) {
  const result = { ok: true, blocked_cards: 0, blocked_capabilities: 0, blocked_origins: 0,
    blocked_targets: 0, rewritten_view_fields: 0, removed_keys: 0 };
  const config = copyConfig(input, result);
  const policy = object(config.hostPolicy) ? config.hostPolicy : {};
  const granted = new Set(list(policy.capabilities).filter((item) => known.has(item)));
  granted.delete(needsRead);
  const trusted = new Set(list(policy.origins).map(origin).filter(Boolean));
  config.hostPolicy = { capabilities: [...granted].sort(compare), origins: [...trusted].sort(compare) };
  const ids = new Set();
  const violations = new Set();
  function note(id, reason, count) {
    result[count]++;
    violations.add(`card:${id}:${reason}`);
  }
  config.cards = list(config.cards).flatMap((card) => {
    const id = identifier(card?.id) ? card.id : "(invalid)";
    if (id === "(invalid)" || ids.has(id)) {
      note(id, "id", "blocked_cards");
      return [];
    }
    ids.add(id);
    const requested = list(card.capabilities);
    const hasRead = granted.has(readDocument) && requested.includes(readDocument);
    const enabled = new Set();
    card.capabilities = requested.filter((claim) => {
      if (granted.has(claim) && !enabled.has(claim) && (claim !== needsRead || hasRead)) {
        enabled.add(claim);
        return true;
      }
      note(id, "capability", "blocked_capabilities");
      return false;
    });
    const origins = new Set();
    for (const claim of list(card.messageOrigins)) {
      const normalized = origin(claim);
      if (trusted.has(normalized) && !origins.has(normalized)) origins.add(normalized);
      else note(id, "origin", "blocked_origins");
    }
    card.messageOrigins = [...origins];
    if (Object.hasOwn(card, "thumbnail")) {
      const thumbnail = target(card.thumbnail);
      if (thumbnail) card.thumbnail = thumbnail;
      else {
        delete card.thumbnail;
        note(id, "thumbnail", "blocked_targets");
      }
    }
    const actionIds = new Set();
    card.actions = list(card.actions).flatMap((action) => {
      const endpoint = target(action?.url);
      if (!identifier(action?.id) || actionIds.has(action.id) || !enabled.has(action.capability) || !endpoint) {
        note(id, "action", "blocked_targets");
        return [];
      }
      actionIds.add(action.id);
      return [{ id: action.id, capability: action.capability, url: endpoint }];
    });
    for (const [field, render] of [["view", (text) => cleanMarkup(text, cardTags)], ["style", cleanStyle]]) {
      if (!Object.hasOwn(card, field)) continue;
      const rendered = render(card[field]);
      if (rendered !== card[field]) note(id, field, "rewritten_view_fields");
      card[field] = rendered;
    }
    return [card];
  });
  return { ...result, config, card_violations: [...violations].sort(compare) };
}

function manifestEntries(plan) {
  const entries = new Map();
  const plugins = new Set();
  for (const plugin of list(plan.plugins)) {
    const id = plugin?.id;
    if (!identifier(id) || plugins.has(id)) continue;
    plugins.add(id);
    const prefix = `plugins/${id}/`;
    function add(key, spec, required) {
      const refs = list(spec.imports).filter((ref) => typeof ref === "string")
        .map((ref) => ref.includes("#") ? ref : `${id}#${ref}`);
      entries.set(`${id}#${key}`, { spec, required, refs, prefix });
    }
    add("@entry", object(plugin.entry) ? plugin.entry : {}, true);
    if (!object(plugin.chunks)) continue;
    for (const [key, spec] of Object.entries(plugin.chunks)) {
      if (identifier(key) && object(spec)) add(key, spec, spec.critical === true);
    }
  }
  return entries;
}

function bench() {
  const start = performance.now();
  const cards = Array.from({ length: 5760 }, (_, index) => ({
    id: `card-${index}`, capabilities: ["document.read", index % 8 ? "view.resize" : "storage.local"],
    messageOrigins: ["https://board.example.test"],
    thumbnail: "https://media.example.test/cover.png",
    actions: [{ id: "open", capability: "document.read", url: "https://collab.example.test/open" }],
    view: '<figure><figcaption style="color: teal">Board</figcaption></figure><!-- proof -->',
  }));
  const cleaned = clean({ hostPolicy: { capabilities: ["document.read", "view.resize"],
    origins: ["https://board.example.test"] }, cards });
  const retained = cleaned.config.cards.reduce((sum, card) => sum + card.capabilities.length, 0);
  const files = new Map();
  const plan = { plugins: [] };
  const normal = Buffer.from("export const compact = true;\n");
  const mapped = fixtureBundle("snapshot.ts", "const fixture = 'sk_live_00000000000000000000';");
  const entryIntegrity = digest("sha384", normal);
  const mappedIntegrity = digest("sha512", mapped);
  for (let index = 0; index < 240; index++) {
    const id = `notes-${index}`;
    const entry = `plugins/${id}/index.js`;
    const pane = `plugins/${id}/chunks/pane.mjs`;
    const state = `plugins/${id}/chunks/state.mjs`;
    const tagged = index % 4 === 0;
    files.set(entry, normal);
    files.set(pane, tagged ? mapped : normal);
    files.set(state, normal);
    plan.plugins.push({ id, entry: { file: entry, integrity: entryIntegrity, imports: ["pane"] },
      chunks: { pane: { file: pane, integrity: tagged ? mappedIntegrity : entryIntegrity, imports: ["state"] },
        state: { file: state, integrity: entryIntegrity } } });
  }
  const report = inspect({ files: new Set(files.keys()), read: (file) => files.get(file) }, manifestEntries(plan));
  if (report.broken_refs.length || report.sri_failures.length || report.orphan_assets.length ||
      report.import_cycles.length) throw new Error("benchmark publication did not validate");
  return { ok: true, elapsed_sec: (performance.now() - start) / 1000, retained,
    audited: files.size, findings: report.secret_findings.length };
}

try {
  const [command, argument, ...extra] = process.argv.slice(2);
  let report;
  if (command === "clean" && argument && !extra.length) {
    report = clean(JSON.parse(readFileSync(argument, "utf8")));
  } else if (command === "audit" && argument && !extra.length) {
    const catalog = diskCatalog(argument, "plugins", "card-release.json");
    report = inspect(catalog, manifestEntries(catalog.plan));
  } else if (command === "bench" && !argument) {
    report = bench();
  } else {
    throw new Error("usage: node cardshield.mjs clean FILE | audit DIRECTORY | bench");
  }
  console.log(JSON.stringify(report));
} catch (error) {
  console.error(error.message);
  process.exitCode = 2;
}
