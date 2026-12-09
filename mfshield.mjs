import fs from "node:fs";
import path from "node:path";
import os from "node:os";
import crypto from "node:crypto";
import { isIP } from "node:net";

const list = (value) => Array.isArray(value) ? value : [];
const record = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
const reserved = new Set(["__proto__", "constructor", "prototype"]);
const safeName = (name) => typeof name === "string" &&
  /^[A-Za-z][A-Za-z0-9_-]{0,63}$/.test(name) && !reserved.has(name.toLowerCase());
const compare = (a, b) => a < b ? -1 : a > b ? 1 : 0;

function stripReserved(value, stats) {
  if (Array.isArray(value)) return value.map((item) => stripReserved(item, stats));
  if (!record(value)) return value;
  const entries = [];
  for (const [key, item] of Object.entries(value)) {
    if (reserved.has(key)) {
      stats.removed_keys++;
    } else {
      entries.push([key, stripReserved(item, stats)]);
    }
  }
  return Object.fromEntries(entries);
}

function publicHttps(value) {
  if (typeof value !== "string" || !/^https:\/\//i.test(value) ||
      /[\p{White_Space}\p{Cc}\\]/u.test(value)) return null;
  const authority = value.slice(8).split(/[/?#]/, 1)[0];
  if (!authority || /[@%*]/.test(authority)) return null;
  const rawPath = value.slice(8 + authority.length).split(/[?#]/, 1)[0];
  if (/(?:^|\/)(?:\.|%2e){1,2}(?=\/|$)|%(?:2f|5c)/i.test(rawPath)) return null;
  let url;
  try {
    url = new URL(value);
  } catch {
    return null;
  }
  const host = url.hostname.toLowerCase().replace(/\.$/, "");
  const ip = host.startsWith("[") ? host.slice(1, -1) : host;
  if (isIP(ip) === 6) {
    // Only global-unicast literals are admitted. IPv4 mappings and local scopes are outside it.
    const special = /^(?:2001:(?:[01]?[0-9a-f]{1,2}|db8)?:|2002:|3fff:[0-9a-f]{0,3}:)/.test(ip);
    return /^[23][0-9a-f]{3}:/.test(ip) && !special ? url : null;
  }
  if (isIP(ip) === 4) {
    const [a, b, c] = ip.split(".").map(Number);
    const privateIp = a === 0 || a === 10 || a === 127 || a >= 224 ||
      (a === 100 && b >= 64 && b <= 127) || (a === 169 && b === 254) ||
      (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168) ||
      (a === 198 && (b === 18 || b === 19 || b === 51 && c === 100)) ||
      (a === 192 && b === 0 && (c === 0 || c === 2)) ||
      (a === 192 && b === 31 && c === 196) || (a === 192 && b === 52 && c === 193) ||
      (a === 192 && b === 88 && c === 99) || (a === 192 && b === 175 && c === 48) ||
      (a === 203 && b === 0 && c === 113);
    return privateIp ? null : url;
  }
  if (!/^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(host) ||
      /(?:^|\.)(?:localhost|local|internal|lan|home|corp)$/.test(host)) return null;
  return url;
}

const entities = new Map(Object.entries({
  amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: "\u00a0", colon: ":",
  tab: "\t", newline: "\n", sol: "/", bsol: "\\", lpar: "(", rpar: ")", semi: ";",
}));
function decodeEntities(value) {
  for (let round = 0; round < 8 && value.includes("&"); round++) {
    const decoded = value.replace(/&(#(?:x[\da-f]+|\d+);?|[a-z][a-z\d]*;)/gi, (full, entity) => {
      const code = entity.replace(/;$/, "").toLowerCase();
      if (code[0] !== "#") return entities.get(code) ?? full;
      const number = code[1] === "x" ? parseInt(code.slice(2), 16) : Number(code.slice(1));
      return number > 0 && number <= 0x10ffff && (number < 0xd800 || number > 0xdfff)
        ? String.fromCodePoint(number) : "\ufffd";
    });
    if (decoded === value) break;
    value = decoded;
  }
  return value;
}

const safeTags = new Set("a article b br button code dd div dl dt em footer h1 h2 h3 h4 header hr i img li main nav ol p pre section small span strong ul".split(" "));
const dropTags = new Set("script style iframe object embed svg math form template base meta link noscript textarea xmp plaintext noembed title".split(" "));
const voidTags = new Set("br hr img embed base meta link".split(" "));
const rawTags = new Set("script style iframe textarea xmp noembed title noscript".split(" "));
const textAttrs = new Set(["title", "alt", "role", "class", "aria-label", "aria-hidden"]);
const escapeText = (text) => text.replace(/[&<>]/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[ch]));
const escapeAttr = (text) => escapeText(text).replace(/"/g, "&quot;");
const label = (value) => typeof value === "string" ? value : "(invalid)";
const safeLink = (value) => value === value.trim() && !/[\p{White_Space}\p{Cc}\\&]/u.test(value) &&
  (publicHttps(value) !== null || /^(?:#[a-z0-9_-]+|(?:\/(?!\/)|\.\/)?[\w./-]+)$/i.test(value) &&
   !value.includes("//") && !value.split("/").includes(".."));

function cleanStyles(value) {
  const declarations = [];
  for (const raw of decodeEntities(value).split(";")) {
    const match = /^\s*(color|background-color|font-weight|text-align)\s*:\s*([^\s]+)\s*$/i.exec(raw);
    if (!match) continue;
    const [, key, content] = match;
    if (key.toLowerCase().endsWith("color") ? /^(?:#[\da-f]{3,8}|[a-z]+)$/i.test(content)
      : key.toLowerCase() === "font-weight" ? /^(?:normal|bold|[1-9]00)$/i.test(content)
      : /^(?:left|right|center|start|end)$/i.test(content)) {
      declarations.push(`${key.toLowerCase()}: ${content.toLowerCase()}`);
    }
  }
  return declarations.join("; ");
}

function safeAttributes(tag, raw) {
  const attrs = new Map();
  const attr = /([^\s"'<>/=]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?/g;
  for (const [, name, quoted, single, bare] of raw.matchAll(attr)) {
    const key = name.toLowerCase();
    if (attrs.has(key)) continue;
    const value = decodeEntities(quoted ?? single ?? bare ?? "");
    if (textAttrs.has(key)) attrs.set(key, value);
    if ((tag === "a" && key === "href" || tag === "img" && key === "src") && safeLink(value)) {
      attrs.set(key, value);
    }
    if (key === "style") {
      const style = cleanStyles(value);
      if (style) attrs.set(key, style);
    }
  }
  if (tag === "button") attrs.set("type", "button");
  return [...attrs].map(([key, value]) => ` ${key}="${escapeAttr(value)}"`).join("");
}

function cleanMarkup(input) {
  const result = [];
  const blocked = [];
  const tokens = /<!--[\s\S]*?(?:--!?>|$)|<![^>]*(?:>|$)|<\?[^>]*(?:>|$)|<(\/?)([a-z][a-z\d:-]*)(?=[\s/>])((?:[^<>"']|"[^"]*"|'[^']*')*)>|</gi;
  let cursor = 0;
  let token;
  while ((token = tokens.exec(input)) !== null) {
    const [text, closing, name, rawAttrs] = token;
    if (!blocked.length) result.push(escapeText(decodeEntities(input.slice(cursor, token.index))));
    cursor = token.index + text.length;
    const tag = name?.toLowerCase();
    const parent = blocked[blocked.length - 1];
    if (parent === "plaintext") continue;
    if (dropTags.has(tag)) {
      if (!closing && rawTags.has(tag)) {
        const end = new RegExp(`</${tag}(?=[\\s/>])[^<>]*>`, "gi");
        end.lastIndex = cursor;
        const close = end.exec(input);
        cursor = close ? end.lastIndex : input.length;
        tokens.lastIndex = cursor;
      } else if (!closing && !voidTags.has(tag)) {
        blocked.push(tag);
      }
      if (closing && tag === parent) blocked.pop();
      continue;
    }
    if (blocked.length) continue;
    if (safeTags.has(tag)) {
      if (!closing) result.push(`<${tag}${safeAttributes(tag, rawAttrs)}>`);
      else if (!voidTags.has(tag)) result.push(`</${tag}>`);
    } else if (text === "<") {
      result.push("&lt;");
    }
  }
  if (!blocked.length) result.push(escapeText(decodeEntities(input.slice(cursor))));
  return result.join("");
}

const versionPattern = /^(0|[1-9]\d{0,8})\.(0|[1-9]\d{0,8})\.(0|[1-9]\d{0,8})$/;
function version(value) {
  const match = typeof value === "string" && versionPattern.exec(value);
  return match ? match.slice(1).map(Number) : null;
}

const rangePattern = /^(\^|~)?(0|[1-9]\d{0,8})\.(0|[1-9]\d{0,8})\.(0|[1-9]\d{0,8})$/;
function admits(range, allowed) {
  const match = typeof range === "string" && rangePattern.exec(range);
  if (!match || !Array.isArray(allowed)) return false;
  const base = match.slice(2).map(Number);
  const atLeast = allowed[0] > base[0] || allowed[0] === base[0] &&
    (allowed[1] > base[1] || allowed[1] === base[1] && allowed[2] >= base[2]);
  if (!atLeast) return false;
  if (match[1] === "^") return allowed[0] === base[0];
  if (match[1] === "~") return allowed[0] === base[0] && allowed[1] === base[1];
  return allowed.every((part, index) => part === base[index]);
}

const packageName = (name) => typeof name === "string" &&
  /^(?:@[a-z0-9][a-z0-9_.-]*\/)?[a-z0-9][a-z0-9_.-]*$/.test(name) && !reserved.has(name);

const browserGlobals = new Set(("window document globalThis self top parent location frames name event status " +
  "history navigator screen alert confirm prompt open close closed opener length origin console fetch " +
  "localStorage sessionStorage indexedDB caches crypto performance external scroll stop focus blur print " +
  "postMessage atob btoa eval innerWidth innerHeight outerWidth outerHeight scrollX scrollY screenX screenY " +
  "devicePixelRatio visualViewport customElements speechSynthesis navigation scheduler").toLowerCase().split(" "));

function cleanConfig(input) {
  const stats = { blocked_remotes: 0, blocked_shares: 0, sanitized_mounts: 0, removed_keys: 0 };
  const config = stripReserved(record(input) ? input : {}, stats);
  const violations = new Set();
  const pins = new Map();
  config.hostShares = list(config.hostShares).filter((pin) => {
    const parsed = version(pin?.version);
    if (!packageName(pin?.package) || !parsed || pins.has(pin.package)) {
      stats.blocked_shares++;
      violations.add(`host:${label(pin?.package)}:invalid_pin`);
      return false;
    }
    pins.set(pin.package, parsed);
    return true;
  });

  const names = new Set();
  const mountKeys = new Set();
  config.remotes = list(config.remotes).filter((remote) => {
    const name = remote?.name;
    const isolated = remote?.shareScope === `isolated:${name}`;
    const mount = remote?.mountKey;
    const url = publicHttps(remote?.remoteEntry);
    let reason;
    if (!safeName(name) || names.has(name)) reason = "invalid_name";
    else if (!url || !/\/remoteEntry\.(?:js|mjs)$/.test(url.pathname) || url.hash) reason = "unsafe_entry";
    else if (!safeName(mount) || browserGlobals.has(mount.toLowerCase()) ||
        mountKeys.has(mount)) reason = "unsafe_mount";
    else if (!isolated && remote.shareScope !== "default") reason = "foreign_scope";
    if (reason) {
      stats.blocked_remotes++;
      violations.add(`remote:${label(name)}:${reason}`);
      return false;
    }
    names.add(name);
    mountKeys.add(mount);
    const seen = new Set();
    remote.shared = list(remote.shared).filter((share) => {
      const pkg = share?.package;
      const provided = version(share?.providedVersion);
      const valid = packageName(pkg) && !seen.has(pkg) &&
        (isolated ? typeof share.singleton === "boolean" && admits(share.requiredVersion, provided)
          : share.singleton === true && share.providedVersion === undefined &&
            admits(share.requiredVersion, pins.get(pkg))) &&
        (share.singleton !== true || share.strictVersion === true);
      if (!valid) {
        stats.blocked_shares++;
        violations.add(`share:${name}:${label(pkg)}:out_of_policy`);
        return false;
      }
      seen.add(pkg);
      return true;
    });
    for (const [key, clean] of [["mountMarkup", cleanMarkup], ["mountStyles", cleanStyles]]) {
      if (!Object.hasOwn(remote, key)) continue;
      const cleaned = typeof remote[key] === "string" ? clean(remote[key]) : "";
      if (cleaned !== remote[key]) {
        remote[key] = cleaned;
        stats.sanitized_mounts++;
        violations.add(`remote:${name}:${key}`);
      }
    }
    return true;
  });
  return { ok: true, config, federation_violations: [...violations].sort(), ...stats };
}

function inventory(root) {
  const files = new Set();
  function walk(folder) {
    for (const item of fs.readdirSync(path.join(root, folder), { withFileTypes: true })) {
      const relative = path.posix.join(folder, item.name);
      if (item.isDirectory()) walk(relative);
      else if (item.isFile()) files.add(relative);
    }
  }
  walk("");
  return files;
}

function relativeFile(file) {
  return typeof file === "string" && /^(?:[\w@.-]+\/)*[\w@.-]+$/.test(file) &&
    !file.split("/").some((part) => part === "." || part === "..");
}

function sortedCycles(graph) {
  const edges = new Map([...graph].map(([node, targets]) => [node, [...new Set(targets)].sort()]));
  const cycles = [];
  for (const start of [...graph.keys()].sort()) {
    const visited = new Set([start]);
    const trail = [start];
    const walk = (current) => {
      for (const next of edges.get(current) ?? []) {
        if (next === start) {
          cycles.push([...trail, start]);
        } else if (next > start && edges.has(next) && !visited.has(next)) {
          visited.add(next);
          trail.push(next);
          walk(next);
          trail.pop();
          visited.delete(next);
        }
      }
    };
    walk(start);
  }
  const seen = new Set();
  return cycles
    .filter((cycle) => {
      const key = cycle.join("\0");
      return !seen.has(key) && seen.add(key);
    })
    .sort((a, b) => {
      for (let index = 0; index < Math.min(a.length, b.length); index++) {
        const order = compare(a[index], b[index]);
        if (order) return order;
      }
      return a.length - b.length;
    });
}

const base64Digits = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
const digitValues = new Int8Array(128).fill(-1);
for (let index = 0; index < base64Digits.length; index++) {
  digitValues[base64Digits.charCodeAt(index)] = index;
}

function readSegment(segment) {
  const values = [];
  let number = 0;
  let scale = 1;
  for (let index = 0; index < segment.length; index++) {
    const digit = digitValues[segment.charCodeAt(index)] ?? -1;
    if (digit < 0 || scale > 2 ** 30) return [];
    number += (digit % 32) * scale;
    if (digit >= 32) {
      scale *= 32;
    } else {
      if (number >= 2 ** 32) return [];
      values.push(Math.floor(number / 2) * (number % 2 ? -1 : 1));
      scale = 1;
      number = 0;
    }
  }
  return scale === 1 ? values : [];
}

const credentialKinds = [
  ["aws_key", /\bAKIA[A-Z0-9]{8,16}\b/],
  ["github_token", /\bghp_[a-z0-9]{12,36}\b/i],
  ["stripe_key", /\bsk_live_[a-z0-9]{12,64}\b/i],
  ["private_key", /-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----/],
];

function sourceName(root, source) {
  if (typeof source !== "string" || !source) return null;
  if (/^[a-z][a-z\d+.-]*:/i.test(source)) return source;
  if (typeof root === "string" && /^[a-z][a-z\d+.-]*:/i.test(root)) {
    try {
      return new URL(source, root.endsWith("/") ? root : root + "/").href;
    } catch {
      return null;
    }
  }
  return source.startsWith("/") ? path.posix.normalize(source) : path.posix.join(typeof root === "string" ? root : "", source);
}

function mappedFindings(map, file, lineOffset, columnOffset, results, depth = 0) {
  if (map?.version !== 3 || depth > 16) return;
  if (Array.isArray(map.sections)) {
    for (const section of map.sections) {
      const offset = section?.offset;
      if (!record(offset) || !Number.isInteger(offset.line) || !Number.isInteger(offset.column) ||
          offset.line < 0 || offset.column < 0 || !record(section.map)) continue;
      mappedFindings(section.map, file, lineOffset + offset.line,
        (offset.line === 0 ? columnOffset : 0) + offset.column, results, depth + 1);
    }
    return;
  }
  if (typeof map.mappings !== "string" || !Array.isArray(map.sourcesContent) || !Array.isArray(map.sources)) return;
  const flagged = map.sourcesContent.map((content, index) => {
    const identity = sourceName(map.sourceRoot, map.sources[index]);
    const lines = new Map();
    if (typeof content === "string" && identity) {
      content.split(/\r\n|[\r\n\u2028\u2029]/).forEach((line, index) => {
        const kinds = credentialKinds.filter(([, pattern]) => pattern.test(line)).map(([kind]) => kind);
        if (kinds.length) lines.set(index, kinds);
      });
    }
    return { identity, lines };
  });
  if (!flagged.some(({ lines }) => lines.size)) return;

  let sourceIndex = 0;
  let originalLine = 0;
  let originalColumn = 0;
  for (const [line, mappedLine] of map.mappings.split(";").entries()) {
    let column = 0;
    for (const segment of mappedLine.split(",")) {
      const values = readSegment(segment);
      if (values.length !== 1 && values.length !== 4 && values.length !== 5) continue;
      column += values[0];
      if (values.length === 1) continue;
      sourceIndex += values[1];
      originalLine += values[2];
      originalColumn += values[3];
      if (column < 0 || originalLine < 0 || originalColumn < 0) continue;
      const source = flagged[sourceIndex];
      const kinds = source?.lines.get(originalLine);
      if (!kinds) continue;
      const genLine = lineOffset + line + 1;
      const genCol = (line === 0 ? columnOffset : 0) + column + 1;
      for (const kind of kinds) {
        const key = JSON.stringify([source.identity, originalLine, kind]);
        const previous = results.get(key);
        if (!previous || genLine < previous.gen_line ||
            genLine === previous.gen_line && genCol < previous.gen_col) {
          results.set(key, {
            gen_file: file, gen_line: genLine, gen_col: genCol,
            orig_source: source.identity, orig_line: originalLine + 1, kind,
          });
        }
      }
    }
  }
}

function getMap(file, read) {
  const text = read(file).toString("utf8");
  const directives = /^\s*\/\/[#@][ \t]*sourceMappingURL[ \t]*=[ \t]*([^\s]+)[ \t]*\r?$|^\s*\/\*[#@][ \t]*sourceMappingURL[ \t]*=[ \t]*([^\s]+)\s*\*\/[ \t]*\r?$/gm;
  let link;
  for (const match of text.matchAll(directives)) link = match[1] || match[2];
  if (!link) return null;
  const inline = /^data:application\/json(?:;charset=[-\w]+)?;base64,([a-z\d+/]+={0,2})$/i.exec(link);
  if (inline) return JSON.parse(Buffer.from(inline[1], "base64").toString("utf8"));
  const name = decodeURIComponent(link.split(/[?#]/, 1)[0]);
  if (!name || name.startsWith("/") || /[\\:\x00-\x1f]/.test(name)) return null;
  const relative = path.posix.join(path.posix.dirname(file), name);
  if (!relativeFile(relative)) return null;
  const bytes = read(relative);
  return bytes ? JSON.parse(bytes.toString("utf8")) : null;
}

function auditRelease(root) {
  const files = inventory(root);
  const referenced = new Set();
  const graph = new Map();
  const broken = new Map();
  const sri = new Map();
  const cache = new Map();
  const digestCache = new Map();
  const releaseFile = "federation-release.json";
  const read = (file) => {
    if (!files.has(file)) return null;
    if (!cache.has(file)) cache.set(file, fs.readFileSync(path.join(root, file)));
    return cache.get(file);
  };
  const addBroken = (entry, ref, reason) => {
    broken.set(JSON.stringify([entry, ref, reason]), { entry, ref, reason });
  };
  const releaseBytes = read(releaseFile);
  const release = releaseBytes ? JSON.parse(releaseBytes.toString("utf8")) : {};
  if (!releaseBytes) addBroken("release", releaseFile, "missing_file");

  function inspectFile(entry, owner, spec, strong) {
    const file = spec?.path;
    if (!relativeFile(file) || !file.startsWith(`publish/${owner}/`)) {
      addBroken(entry, typeof file === "string" ? file : "", "invalid_path");
      return;
    }
    referenced.add(file);
    const bytes = read(file);
    if (!bytes) {
      addBroken(entry, file, "missing_file");
      return;
    }
    const integrity = typeof spec.integrity === "string" ? spec.integrity.trim() : "";
    const match = /^(sha256|sha384|sha512)-(.*)$/s.exec(integrity);
    const addSri = (reason) => sri.set(JSON.stringify([entry, file, reason]), { entry, file, reason });
    if (match) {
      const [, algorithm, declared] = match;
      const key = `${algorithm}\0${file}`;
      if (!digestCache.has(key)) digestCache.set(key, crypto.createHash(algorithm).update(bytes).digest("base64"));
      if (digestCache.get(key) !== declared) {
        addSri("mismatch");
        return;
      }
    }
    if (strong && (!match || match[1] === "sha256")) addSri("weak_or_missing_sri");
  }

  const owners = new Set();
  for (const container of list(release?.containers)) {
    const owner = container?.name;
    if (!safeName(owner)) continue;
    if (owners.has(owner)) {
      addBroken(owner, owner, "duplicate_key");
      continue;
    }
    owners.add(owner);
    const entry = `${owner}#@entry`;
    const entryEdges = [];
    graph.set(entry, entryEdges);
    inspectFile(entry, owner, container.entry, true);
    if (record(container.exposes)) {
      for (const [exposed, request] of Object.entries(container.exposes)) {
        if (!exposed.startsWith("./") || !safeName(request)) {
          addBroken(entry, exposed, "invalid_expose");
        } else {
          entryEdges.push(`${owner}#${request}`);
        }
      }
    }
    for (const fragment of list(container.fragments)) {
      if (!safeName(fragment?.id)) continue;
      const key = `${owner}#${fragment.id}`;
      if (graph.has(key)) {
        addBroken(key, key, "duplicate_key");
        continue;
      }
      graph.set(key, list(fragment.requires).filter((value) => typeof value === "string"));
      inspectFile(key, owner, fragment, fragment.critical === true);
    }
  }
  for (const [entry, edges] of graph) {
    for (const edge of edges) {
      if (!graph.has(edge)) addBroken(entry, edge, "missing_key");
    }
  }

  const orphanAssets = [];
  const secretFindings = [];
  for (const file of [...files].sort()) {
    if (file.startsWith("publish/") && !/\.map$/i.test(file) && !referenced.has(file)) orphanAssets.push(file);
    if (!/\.[cm]?js$/i.test(file)) continue;
    try {
      const findings = new Map();
      mappedFindings(getMap(file, read), file, 0, 0, findings);
      secretFindings.push(...findings.values());
    } catch (error) {
      if (!(error instanceof SyntaxError || error instanceof URIError)) throw error;
    }
  }
  return {
    ok: true,
    orphan_assets: orphanAssets,
    broken_refs: [...broken.values()].sort((a, b) => compare(a.entry, b.entry) || compare(a.ref, b.ref) || compare(a.reason, b.reason)),
    sri_failures: [...sri.values()].sort((a, b) => compare(a.entry, b.entry) || compare(a.file, b.file) || compare(a.reason, b.reason)),
    import_cycles: sortedCycles(graph),
    secret_findings: secretFindings.sort((a, b) => compare(a.gen_file, b.gen_file) || a.gen_line - b.gen_line ||
      a.gen_col - b.gen_col || compare(a.kind, b.kind) || compare(a.orig_source, b.orig_source) || a.orig_line - b.orig_line),
  };
}

function bench() {
  const start = performance.now();
  const hostShares = [{ package: "react", version: "18.3.1" }];
  const remotes = Array.from({ length: 480 }, (_, index) => ({
    name: `portal${index}`,
    remoteEntry: `https://${index % 8 ? "cdn.example.test" : "localhost"}/${index}/remoteEntry.js`,
    mountKey: `portalMount${index}`, shareScope: "default",
    shared: [{ package: "react", singleton: true, strictVersion: true, requiredVersion: index % 5 ? "^18.2.0" : "^19.0.0" }],
    mountMarkup: "<section><strong>Monthly sales</strong><!-- draft --><img alt='logo'></section>",
    mountStyles: "color: navy; text-align: left",
  }));
  let retained = 0;
  for (let iteration = 0; iteration < 6; iteration++) retained += cleanConfig({ hostShares, remotes }).config.remotes.length;

  const root = fs.mkdtempSync(path.join(os.tmpdir(), "mfshield-bench-"));
  let audited = 0;
  let findings = 0;
  try {
    const sourceMap = { version: 3, sources: ["summary.ts"], sourcesContent: ["const k = 'ghp_000000000000';"], mappings: "AAAA" };
    const mapRef = Buffer.from(JSON.stringify(sourceMap)).toString("base64");
    const entry = Buffer.from(`export const amount = 0;\n//# sourceMappingURL=data:application/json;base64,${mapRef}\n`);
    const fragment = Buffer.from("export const total = 1;\n");
    const integrity = (body) => "sha384-" + crypto.createHash("sha384").update(body).digest("base64");
    const entryHash = integrity(entry);
    const fragmentHash = integrity(fragment);
    const containers = [];
    for (let i = 0; i < 26; i++) {
      const name = `sales${i}`;
      const folder = `publish/${name}`;
      fs.mkdirSync(path.join(root, folder), { recursive: true });
      const entryPath = `${folder}/remoteEntry.js`;
      fs.writeFileSync(path.join(root, entryPath), entry);
      const fragments = [];
      for (let j = 0; j < 7; j++) {
        const file = `${folder}/view${j}.mjs`;
        fs.writeFileSync(path.join(root, file), fragment);
        fragments.push({
          id: `view${j}`, path: file, integrity: fragmentHash,
          requires: j > 0 ? [`${name}#view${j - 1}`] : i > 0 ? [`sales${i - 1}#view6`] : [],
        });
      }
      containers.push({ name, entry: { path: entryPath, integrity: entryHash }, exposes: { "./Summary": "view6" }, fragments });
    }
    fs.writeFileSync(path.join(root, "federation-release.json"), JSON.stringify({ containers }));
    for (let iteration = 0; iteration < 2; iteration++) {
      const report = auditRelease(root);
      if (report.broken_refs.length || report.sri_failures.length || report.orphan_assets.length || report.import_cycles.length) {
        throw new Error("invalid benchmark release");
      }
      audited += 208;
      findings += report.secret_findings.length;
    }
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
  return { ok: true, elapsed_sec: Number(((performance.now() - start) / 1000).toFixed(4)), retained, audited, findings };
}

const [, , command, argument] = process.argv;
if (command === "clean" && argument) {
  console.log(JSON.stringify(cleanConfig(JSON.parse(fs.readFileSync(argument, "utf8")))));
} else if (command === "audit" && argument) {
  console.log(JSON.stringify(auditRelease(argument)));
} else if (command === "bench" && !argument) {
  console.log(JSON.stringify(bench()));
} else {
  console.error("usage: node mfshield.mjs <clean|audit|bench> [path]");
  process.exitCode = 2;
}
