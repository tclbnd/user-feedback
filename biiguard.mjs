import fs from "node:fs";
import path from "node:path";
import net from "node:net";
import crypto from "node:crypto";
import { performance } from "node:perf_hooks";
import { fileURLToPath } from "node:url";

const REDACTED_SECRET = "<REDACTED>";
const SECRET_REF_PREFIXES = ["vault:", "secretRef:", "kms:"];
const POLLUTION_KEYS = ["__proto__", "constructor", "prototype"];
const SENSITIVE_FIELDS = ["authHeader", "password", "token"];

const EXPRESSION_RE = /__proto__|constructor|prototype|Function\s*\(|eval\s*\(|process\s*\.|require\s*\(|import\s*\(|globalThis|child_process/;
const QUERY_DANGEROUS_RE = /;|DROP|DELETE|UPDATE|INSERT|ALTER|TRUNCATE|GRANT|COPY|LOAD_FILE|INTO\s+OUTFILE|EXEC|XP_CMDSHELL/i;

const urlSafetyCache = new Map();

function removePollutionKeys(obj) {
  if (!obj || typeof obj !== "object" || Array.isArray(obj)) return 0;
  let removed = 0;
  for (const key of POLLUTION_KEYS) {
    if (Object.prototype.hasOwnProperty.call(obj, key)) {
      delete obj[key];
      removed += 1;
    }
  }
  return removed;
}

function ipv4Int(ip) {
  const parts = String(ip).split(".");
  if (parts.length !== 4) return null;
  let value = 0;
  for (const part of parts) {
    if (!/^\d{1,3}$/.test(part)) return null;
    const octet = Number(part);
    if (octet > 255) return null;
    value = ((value << 8) | octet) >>> 0;
  }
  return value;
}

function isReservedIPv4(value) {
  const a = (value >>> 24) & 255;
  const b = (value >>> 16) & 255;
  const c = (value >>> 8) & 255;
  return (
    a === 0 ||
    a === 10 ||
    a === 127 ||
    (a === 169 && b === 254) ||
    (a === 172 && b >= 16 && b <= 31) ||
    (a === 192 && b === 168) ||
    (a === 100 && b >= 64 && b <= 127) ||
    (a === 192 && b === 0 && (c === 0 || c === 2)) ||
    (a === 192 && b === 88 && c === 99) ||
    (a === 198 && (b === 18 || b === 19)) ||
    (a === 198 && b === 51 && c === 100) ||
    (a === 203 && b === 0 && c === 113) ||
    a >= 224
  );
}

function parseIPv6Groups(ip) {
  let text = String(ip).toLowerCase();
  let embeddedV4 = null;
  const v4Match = text.match(/(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})$/);
  if (v4Match) {
    embeddedV4 = ipv4Int(v4Match[1]);
    if (embeddedV4 === null) return null;
    text = text.slice(0, v4Match.index).replace(/:$/, "");
  }

  let groups;
  if (text.includes("::")) {
    const [left, right] = text.split("::");
    const leftGroups = left ? left.split(":") : [];
    const rightGroups = right ? right.split(":") : [];
    const missing = 8 - leftGroups.length - rightGroups.length - (embeddedV4 === null ? 0 : 2);
    if (missing < 0) return null;
    groups = [...leftGroups, ...Array(missing).fill("0"), ...rightGroups];
  } else {
    groups = text.split(":");
  }

  if (embeddedV4 !== null) {
    groups.push(String((embeddedV4 >>> 16) & 0xffff), String(embeddedV4 & 0xffff));
  }
  if (groups.length !== 8) return null;

  const result = [];
  for (const group of groups) {
    if (!/^[0-9a-f]{1,4}$/.test(group)) return null;
    result.push(Number.parseInt(group, 16));
  }
  return result;
}

function isBlockedIPv6(ip) {
  const groups = parseIPv6Groups(ip);
  if (!groups) return true;
  const [g0, g1, g2, g3, g4, g5, g6, g7] = groups;
  if (groups.every((g) => g === 0)) return true;
  if (g0 === 0 && g1 === 0 && g2 === 0 && g3 === 0 && g4 === 0 && g5 === 0 && g6 === 0 && g7 === 1) return true;
  if ((g0 & 0xfe00) === 0xfc00) return true;
  if ((g0 & 0xffc0) === 0xfe80) return true;
  if ((g0 & 0xff00) === 0xff00) return true;
  if (g0 === 0 && g1 === 0 && g2 === 0 && g3 === 0 && g4 === 0 && g5 === 0xffff) {
    return isReservedIPv4(((g6 & 0xffff) << 16) | (g7 & 0xffff));
  }
  if (g0 === 0x2002) return isReservedIPv4(((g1 & 0xffff) << 16) | (g2 & 0xffff));
  return false;
}

function parseNumericHost(host) {
  const h = String(host).toLowerCase();
  let parts;
  if (/^\d+$/.test(h)) {
    const n = Number(h);
    if (!Number.isSafeInteger(n) || n > 0xffffffff) return null;
    parts = [n];
  } else if (/^0x[0-9a-f]+$/.test(h)) {
    const n = Number.parseInt(h.slice(2), 16);
    if (!Number.isSafeInteger(n) || n > 0xffffffff) return null;
    parts = [n];
  } else if (h.includes(".")) {
    parts = h.split(".").map((part) => {
      if (/^0x[0-9a-f]+$/.test(part)) return Number.parseInt(part, 16);
      if (/^0[0-7]+$/.test(part)) return Number.parseInt(part, 8);
      if (/^\d+$/.test(part)) return Number(part);
      return Number.NaN;
    });
    if (parts.some((part) => !Number.isInteger(part) || part < 0)) return null;
  } else {
    return null;
  }

  let value = 0;
  if (parts.length === 1) {
    if (parts[0] > 0xffffffff) return null;
    value = parts[0];
  } else if (parts.length === 2) {
    if (parts[0] > 255 || parts[1] > 0xffffff) return null;
    value = ((parts[0] << 24) | parts[1]) >>> 0;
  } else if (parts.length === 3) {
    if (parts[0] > 255 || parts[1] > 255 || parts[2] > 0xffff) return null;
    value = ((parts[0] << 24) | (parts[1] << 16) | parts[2]) >>> 0;
  } else if (parts.length === 4) {
    if (parts.some((p) => p > 255)) return null;
    value = ((parts[0] << 24) | (parts[1] << 16) | (parts[2] << 8) | parts[3]) >>> 0;
  } else {
    return null;
  }
  return ipv4FromInt(value);
}

function ipv4FromInt(value) {
  return [(value >>> 24) & 255, (value >>> 16) & 255, (value >>> 8) & 255, value & 255].join(".");
}

const BLOCKED_HOST_EXACT = new Set([
  "localhost",
  "localhost.localdomain",
  "ip6-localhost",
  "ip6-loopback",
  "metadata",
  "metadata.google.internal",
  "metadata.goog",
  "metadata.azure.com",
  "metadata.aliyun.com",
  "metadata.tencentyun.com",
  "instance-data",
  "instance-data.ec2.internal",
  "kubernetes.default.svc",
  "kubernetes.default.svc.cluster.local",
]);

const BLOCKED_HOST_SUFFIXES = [
  ".localhost",
  ".local",
  ".internal",
  ".lan",
  ".corp",
  ".home",
  ".home.arpa",
  ".svc",
  ".svc.cluster.local",
  ".cluster.local",
  ".metadata.google.internal",
  ".ec2.internal",
];

function isBlockedHost(hostname) {
  let host = String(hostname || "").trim().toLowerCase();
  if (!host) return true;
  if (host.startsWith("[") && host.endsWith("]")) host = host.slice(1, -1);
  host = host.replace(/\.$/, "");

  const ipType = net.isIP(host);
  if (ipType === 4) return isReservedIPv4(ipv4Int(host) ?? 0xffffffff);
  if (ipType === 6) return isBlockedIPv6(host);

  const numericIPv4 = parseNumericHost(host);
  if (numericIPv4) return isReservedIPv4(ipv4Int(numericIPv4));

  if (BLOCKED_HOST_EXACT.has(host)) return true;
  return BLOCKED_HOST_SUFFIXES.some((suffix) => host.endsWith(suffix));
}

function isSafeDataSourceUrl(rawUrl) {
  if (typeof rawUrl !== "string" || rawUrl.length === 0 || rawUrl.length > 4096) return false;
  const cached = urlSafetyCache.get(rawUrl);
  if (cached !== undefined) return cached;
  if (/[\\\s\u0000-\u001f\u007f]/.test(rawUrl)) {
    if (urlSafetyCache.size < 50000) urlSafetyCache.set(rawUrl, false);
    return false;
  }

  let safe = false;
  try {
    const url = new URL(rawUrl);
    safe =
      url.protocol === "https:" &&
      url.username === "" &&
      url.password === "" &&
      !isBlockedHost(url.hostname);
  } catch {
    safe = false;
  }

  if (urlSafetyCache.size < 50000) urlSafetyCache.set(rawUrl, safe);
  return safe;
}

function isSecretReference(value) {
  const lower = String(value || "").toLowerCase();
  return SECRET_REF_PREFIXES.some((prefix) => lower.startsWith(prefix));
}

const HTML_ENTITIES = {
  amp: "&",
  lt: "<",
  gt: ">",
  quot: '"',
  apos: "'",
  nbsp: " ",
  copy: "©",
  reg: "®",
  trade: "™",
  hellip: "…",
  ndash: "–",
  mdash: "—",
  lsquo: "‘",
  rsquo: "’",
  ldquo: "“",
  rdquo: "”",
  colon: ":",
  semi: ";",
  equals: "=",
  sol: "/",
  bsol: "\\",
  percent: "%",
  comma: ",",
  period: ".",
  lpar: "(",
  rpar: ")",
  lbrack: "[",
  rbrack: "]",
  lbrace: "{",
  rbrace: "}",
  pipe: "|",
  tilde: "~",
  grave: "`",
  excl: "!",
  quest: "?",
  commat: "@",
  num: "#",
  dollar: "$",
  astr: "*",
  plus: "+",
  minus: "-",
  lowbar: "_",
};

function decodeHtmlEntities(input) {
  return String(input).replace(/&(#x[0-9a-f]+|#\d+|[a-z][a-z0-9]+);/gi, (match, code) => {
    try {
      if (code[0] === "#") {
        const codePoint =
          code[1].toLowerCase() === "x"
            ? Number.parseInt(code.slice(2), 16)
            : Number.parseInt(code.slice(1), 10);
        if (!Number.isFinite(codePoint) || codePoint <= 0 || codePoint > 0x10ffff) return match;
        return String.fromCodePoint(codePoint);
      }
      return HTML_ENTITIES[code.toLowerCase()] ?? match;
    } catch {
      return match;
    }
  });
}

function isUnsafeUrlValue(rawValue) {
  const decoded = decodeHtmlEntities(rawValue)
    .replace(/[\s\u0000-\u001f\u007f]+/g, "")
    .replace(/\\/g, "/")
    .toLowerCase();
  const schemeMatch = /^([a-z][a-z0-9+.-]*):/.exec(decoded);
  if (!schemeMatch) return false;
  const scheme = schemeMatch[1];
  if (scheme === "http" || scheme === "https" || scheme === "mailto" || scheme === "tel" || scheme === "ftp") {
    return false;
  }
  if (scheme === "data") {
    return !/^data:image\/(?:png|jpe?g|gif|webp);/i.test(decoded);
  }
  return true;
}

function sanitizeCssValue(css) {
  const original = String(css ?? "");
  if (!original) return { value: "", changed: false };
  if (!/behavior\s*:|-moz-binding\s*:|@import|expression\s*\(|url\s*\(|javascript\s*:|vbscript\s*:/i.test(original)) {
    return { value: original, changed: false };
  }

  let cleaned = original.replace(/@import\b[^;{}]*(?:;|$)/gi, "");

  const isForbiddenDeclaration = (declaration) => {
    const compact = declaration.replace(/\/\*[\s\S]*?\*\//g, "").replace(/\s+/g, "").toLowerCase();
    return (
      /(?:^|[-_a-z])behavior:/.test(compact) ||
      /-moz-binding:/.test(compact) ||
      /@import/.test(compact) ||
      /expression\s*\(/.test(compact) ||
      /url\s*\(/.test(compact) ||
      /javascript:/.test(compact) ||
      /vbscript:/.test(compact)
    );
  };

  if (cleaned.includes("{")) {
    cleaned = cleaned.replace(/([^{}]*)\{([^{}]*)\}/g, (_match, selector, body) => {
      const declarations = body.split(";").map((declaration) => declaration.trim()).filter(Boolean);
      const kept = declarations.filter((declaration) => !isForbiddenDeclaration(declaration));
      return `${selector}{${kept.join("; ")}${kept.length > 0 ? "; " : ""}}`;
    });
  } else {
    const declarations = cleaned.split(";").map((declaration) => declaration.trim()).filter(Boolean);
    const kept = declarations.filter((declaration) => !isForbiddenDeclaration(declaration));
    cleaned = kept.join("; ");
    if (cleaned) cleaned += ";";
  }

  return { value: cleaned, changed: cleaned !== original };
}

const DANGEROUS_HTML_TAGS = new Set([
  "script", "style", "iframe", "object", "embed", "applet", "link", "meta", "base",
  "form", "input", "button", "textarea", "select", "template", "svg", "math",
  "noscript", "noembed", "noframes", "frame", "frameset",
]);

const URL_ATTRIBUTES = new Set(["href", "src", "action", "formaction", "data", "xlink:href", "poster", "cite", "longdesc", "background"]);

function escapeAttribute(value) {
  return String(value).replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;");
}

function scanHtmlTags(html) {
  const tags = [];
  for (let i = 0; i < html.length; ) {
    if (html[i] !== "<") {
      i += 1;
      continue;
    }
    let j = i + 1;
    let quote = null;
    while (j < html.length) {
      const ch = html[j];
      if (quote) {
        if (ch === quote) quote = null;
      } else if (ch === '"' || ch === "'") {
        quote = ch;
      } else if (ch === ">") {
        break;
      }
      j += 1;
    }
    if (j >= html.length) {
      tags.push({ start: i, end: html.length, raw: html.slice(i) });
      break;
    }
    tags.push({ start: i, end: j + 1, raw: html.slice(i, j + 1) });
    i = j + 1;
  }
  return tags;
}

function parseHtmlAttributes(attributeText) {
  const attrs = [];
  let i = 0;
  while (i < attributeText.length) {
    while (i < attributeText.length && /\s/.test(attributeText[i])) i += 1;
    if (i >= attributeText.length) break;

    const nameStart = i;
    while (i < attributeText.length && !/\s/.test(attributeText[i]) && attributeText[i] !== "=" && attributeText[i] !== "/") {
      i += 1;
    }
    const name = attributeText.slice(nameStart, i);
    while (i < attributeText.length && /\s/.test(attributeText[i])) i += 1;

    let value = "";
    let hasValue = false;
    if (attributeText[i] === "=") {
      i += 1;
      while (i < attributeText.length && /\s/.test(attributeText[i])) i += 1;
      if (attributeText[i] === '"' || attributeText[i] === "'") {
        const quote = attributeText[i];
        i += 1;
        const valueStart = i;
        while (i < attributeText.length && attributeText[i] !== quote) i += 1;
        value = attributeText.slice(valueStart, i);
        if (attributeText[i] === quote) i += 1;
        hasValue = true;
      } else {
        const valueStart = i;
        while (i < attributeText.length && !/\s/.test(attributeText[i])) i += 1;
        value = attributeText.slice(valueStart, i);
        hasValue = true;
      }
    }
    if (name) attrs.push({ name, value, hasValue });
  }
  return attrs;
}

function sanitizeHtmlTag(tagRaw) {
  const match = /^<\s*(\/)?\s*([a-zA-Z][a-zA-Z0-9-]*)([\s\S]*?)\/?\s*>$/.exec(tagRaw);
  if (!match) return { replacement: tagRaw, modified: false };

  const closing = Boolean(match[1]);
  const tagName = match[2].toLowerCase();
  const attributeText = match[3] || "";

  if (DANGEROUS_HTML_TAGS.has(tagName)) {
    return { replacement: "", modified: true };
  }
  if (closing) return { replacement: tagRaw, modified: false };

  const attrs = parseHtmlAttributes(attributeText);
  const safeAttrs = [];
  let modified = false;

  for (const attr of attrs) {
    const lowerName = attr.name.toLowerCase();
    if (/^on[a-z]/i.test(lowerName)) {
      modified = true;
      continue;
    }
    if (URL_ATTRIBUTES.has(lowerName) && isUnsafeUrlValue(attr.value)) {
      modified = true;
      continue;
    }
    if (lowerName === "style") {
      const styleResult = sanitizeCssValue(attr.value);
      if (styleResult.changed) {
        modified = true;
        if (styleResult.value.trim()) safeAttrs.push({ name: "style", value: styleResult.value, hasValue: true });
        continue;
      }
    }
    safeAttrs.push(attr);
  }

  if (!modified) return { replacement: tagRaw, modified: false };

  let rebuilt = `<${tagName}`;
  for (const attr of safeAttrs) {
    if (attr.hasValue) rebuilt += ` ${attr.name}="${escapeAttribute(attr.value)}"`;
    else rebuilt += ` ${attr.name}`;
  }
  rebuilt += ">";
  return { replacement: rebuilt, modified: true };
}

function sanitizeHtmlPass(html) {
  let result = html;

  result = result.replace(/<!--[\s\S]*?--!>/g, "");
  result = result.replace(/<!--[\s\S]*?-->/g, "");
  result = result.replace(/<!--[\s\S]*$/g, "");
  result = result.replace(/<!\[CDATA\[[\s\S]*?\]\]>/g, "");
  result = result.replace(/<![\s\S]*?>/g, "");
  result = result.replace(/<\?[\s\S]*?\?>/g, "");

  result = result.replace(
    /<(script|style|iframe|object|embed|applet|link|meta|base|form|input|button|textarea|select|template|svg|math|noscript|noembed|noframes|frame|frameset)\b[\s\S]*?<\/\1\s*>/gi,
    ""
  );

  const tags = scanHtmlTags(result);
  let output = "";
  let last = 0;
  for (const tag of tags) {
    output += result.slice(last, tag.start);
    const processed = sanitizeHtmlTag(tag.raw);
    output += processed.replacement;
    last = tag.end;
  }
  output += result.slice(last);
  return output;
}

const TOOLTIP_SUSPICIOUS_RE =
  /<!--|<!\[|<\?|<\/?(?:script|style|iframe|object|embed|applet|link|meta|base|form|input|button|textarea|select|template|svg|math|noscript|noembed|noframes|frame|frameset)\b|on[a-z]+\s*=|javascript\s*:|vbscript\s*:|data\s*:|expression\s*\(|behavior\s*:|-moz-binding\s*:|@import|url\s*\(|&#?[a-z0-9]+;/i;

function sanitizeTooltipHtml(value) {
  if (typeof value !== "string" || value.length === 0) return { value: value || "", changed: false };
  if (!TOOLTIP_SUSPICIOUS_RE.test(value)) return { value, changed: false };
  let current = value;
  for (let pass = 0; pass < 5; pass += 1) {
    const next = sanitizeHtmlPass(current);
    if (next === current) break;
    current = next;
  }
  return { value: current, changed: current !== value };
}

function cleanDashboard(input) {
  const dashboard = input && typeof input === "object" ? input : {};
  let blocked_datasources = 0;
  let blocked_expressions = 0;
  let hardened_policies = 0;
  let redacted_secrets = 0;
  let sanitized_panels = removePollutionKeys(dashboard);

  const keptDataSources = [];
  const blockedSourceIds = new Set();

  for (const source of Array.isArray(dashboard.dataSources) ? dashboard.dataSources : []) {
    if (!source || typeof source !== "object" || Array.isArray(source)) {
      blocked_datasources += 1;
      continue;
    }
    sanitized_panels += removePollutionKeys(source);

    if (!isSafeDataSourceUrl(source.url)) {
      blocked_datasources += 1;
      if (source.id !== undefined && source.id !== null) blockedSourceIds.add(String(source.id));
      continue;
    }

    if (source.tlsSkipVerify === true) {
      source.tlsSkipVerify = false;
      hardened_policies += 1;
    }

    for (const field of SENSITIVE_FIELDS) {
      const secret = source[field];
      if (
        typeof secret === "string" &&
        secret.length > 0 &&
        secret !== REDACTED_SECRET &&
        !isSecretReference(secret)
      ) {
        source[field] = REDACTED_SECRET;
        redacted_secrets += 1;
      }
    }

    keptDataSources.push(source);
  }
  dashboard.dataSources = keptDataSources;

  const originalPanels = Array.isArray(dashboard.panels) ? dashboard.panels : [];
  const keptPanels = [];
  for (const panel of originalPanels) {
    if (!panel || typeof panel !== "object" || Array.isArray(panel)) {
      blocked_datasources += 1;
      continue;
    }
    const sourceId = panel.dataSourceId === undefined || panel.dataSourceId === null ? null : String(panel.dataSourceId);
    if (sourceId !== null && blockedSourceIds.has(sourceId)) {
      blocked_datasources += 1;
      continue;
    }

    sanitized_panels += removePollutionKeys(panel);

    if (typeof panel.expression === "string" && EXPRESSION_RE.test(panel.expression)) {
      panel.expression = "";
      blocked_expressions += 1;
    }

    if (typeof panel.query === "string" && QUERY_DANGEROUS_RE.test(panel.query)) {
      panel.query = "";
      blocked_expressions += 1;
    }

    if (typeof panel.tooltipHtml === "string") {
      const tooltip = sanitizeTooltipHtml(panel.tooltipHtml);
      if (tooltip.changed) {
        panel.tooltipHtml = tooltip.value;
        sanitized_panels += 1;
      }
    }

    if (typeof panel.customCss === "string") {
      const css = sanitizeCssValue(panel.customCss);
      if (css.changed) {
        panel.customCss = css.value;
        sanitized_panels += 1;
      }
    }

    keptPanels.push(panel);
  }
  dashboard.panels = keptPanels;

  for (const variable of Array.isArray(dashboard.variables) ? dashboard.variables : []) {
    if (variable && typeof variable === "object" && !Array.isArray(variable)) {
      sanitized_panels += removePollutionKeys(variable);
    }
  }

  return {
    ok: true,
    datasources_kept: keptDataSources.length,
    panels_kept: keptPanels.length,
    blocked_datasources,
    blocked_expressions,
    hardened_policies,
    redacted_secrets,
    sanitized_panels,
    dashboard,
  };
}

function toPosixRelative(root, absolutePath) {
  return path.relative(root, absolutePath).split(path.sep).join("/");
}

function resolveInsideRoot(root, reference) {
  if (typeof reference !== "string" || reference.trim() === "") return null;
  if (path.isAbsolute(reference)) return null;
  const resolved = path.resolve(root, reference);
  const relative = path.relative(root, resolved);
  if (relative === "" || relative.startsWith("..") || path.isAbsolute(relative)) return null;
  return resolved;
}

function isRegularFile(absolutePath) {
  try {
    return fs.statSync(absolutePath).isFile();
  } catch {
    return false;
  }
}

function walkRelativeFiles(root) {
  const files = [];
  const stack = [""];
  while (stack.length > 0) {
    const relativeDir = stack.pop();
    const absoluteDir = relativeDir ? path.join(root, relativeDir) : root;
    let entries;
    try {
      entries = fs.readdirSync(absoluteDir, { withFileTypes: true });
    } catch {
      continue;
    }
    for (const entry of entries) {
      const relativePath = relativeDir ? `${relativeDir}/${entry.name}` : entry.name;
      if (entry.isDirectory()) {
        stack.push(relativePath);
      } else if (entry.isFile()) {
        files.push(relativePath.split(path.sep).join("/"));
      }
    }
  }
  return files.sort();
}

function normalizeWidgets(widgets) {
  const map = new Map();
  if (Array.isArray(widgets)) {
    widgets.forEach((widget, index) => {
      const id = widget && (widget.id ?? widget.name ?? widget.key) != null
        ? String(widget.id ?? widget.name ?? widget.key)
        : `widget-${index}`;
      map.set(id, widget);
    });
  } else if (widgets && typeof widgets === "object") {
    for (const [id, widget] of Object.entries(widgets)) map.set(id, widget);
  }
  return map;
}

function referenceId(value) {
  if (typeof value === "string" || typeof value === "number") return String(value);
  if (value && typeof value === "object") {
    const candidate = value.id ?? value.name ?? value.key ?? value.connector;
    if (candidate !== undefined && candidate !== null) return String(candidate);
  }
  return String(value);
}

function findCycles(nodeIds, widgets) {
  const nodes = [...nodeIds].sort();
  const adjacency = new Map();
  for (const id of nodes) {
    const widget = widgets.get(id);
    const uses = Array.isArray(widget?.uses) ? widget.uses : [];
    adjacency.set(
      id,
      [...new Set(uses.map((use) => referenceId(use)).filter((use) => widgets.has(use)))]
    );
  }

  const cycles = new Set();
  for (const start of nodes) {
    const pathNodes = [start];
    const onPath = new Set([start]);
    const visit = (current) => {
      for (const next of adjacency.get(current) || []) {
        if (next === start) {
          cycles.add(`${[...pathNodes, start].join("->")}`);
          continue;
        }
        if (next < start || onPath.has(next)) continue;
        pathNodes.push(next);
        onPath.add(next);
        visit(next);
        pathNodes.pop();
        onPath.delete(next);
      }
    };
    visit(start);
  }
  return [...cycles].sort();
}

function checkSriIssue(widgetId, widget, absoluteFile, issues) {
  const kind = String(widget?.kind || "").toLowerCase();
  if (kind !== "runtime" && kind !== "chart" && kind !== "connector") return;

  const integrity = widget?.integrity;
  if (typeof integrity !== "string" || integrity.trim() === "") {
    issues.push(`${widgetId}:missing`);
    return;
  }

  const token = integrity.trim().split(/\s+/)[0];
  const match = /^(sha256|sha384|sha512)-([A-Za-z0-9+/=_-]+)$/i.exec(token);
  if (!match) {
    issues.push(`${widgetId}:weak`);
    return;
  }
  const algorithm = match[1].toLowerCase();
  if (algorithm !== "sha384" && algorithm !== "sha512") {
    issues.push(`${widgetId}:weak`);
    return;
  }

  let buffer;
  try {
    buffer = fs.readFileSync(absoluteFile);
  } catch {
    return;
  }
  let expected;
  try {
    expected = Buffer.from(match[2], "base64");
  } catch {
    issues.push(`${widgetId}:mismatch`);
    return;
  }
  const actual = crypto.createHash(algorithm).update(buffer).digest();
  if (expected.length !== actual.length || !crypto.timingSafeEqual(expected, actual)) {
    issues.push(`${widgetId}:mismatch`);
  }
}

const VLQ_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
const VLQ_VALUE_BY_CHAR = new Map([...VLQ_ALPHABET].map((character, index) => [character, index]));

function decodeVlqAt(text, position) {
  let result = 0;
  let shift = 0;
  let digit;
  do {
    if (position >= text.length) throw new Error("truncated VLQ");
    digit = VLQ_VALUE_BY_CHAR.get(text[position]);
    if (digit === undefined) throw new Error("invalid VLQ character");
    position += 1;
    result |= (digit & 31) << shift;
    shift += 5;
  } while (digit & 32);

  const signed = (result >>> 1) * ((result & 1) ? -1 : 1);
  return { value: signed, next: position };
}

function decodeSourceMapMappings(mappings, sources, sourceRoot) {
  const segments = [];
  let generatedLine = 0;
  let generatedColumn = 0;
  let sourceIndex = 0;
  let originalLine = 0;
  let originalColumn = 0;

  for (const line of String(mappings || "").split(";")) {
    generatedColumn = 0;
    if (line.length > 0) {
      for (const segment of line.split(",")) {
        if (!segment) continue;
        let position = 0;
        const generatedDelta = decodeVlqAt(segment, position);
        generatedColumn += generatedDelta.value;
        position = generatedDelta.next;

        const fields = [];
        while (position < segment.length) {
          const decoded = decodeVlqAt(segment, position);
          fields.push(decoded.value);
          position = decoded.next;
        }

        const item = {
          genLine: generatedLine,
          genCol: generatedColumn,
          source: null,
          origLine: null,
          origCol: null,
        };

        if (fields.length >= 3) {
          sourceIndex += fields[0];
          originalLine += fields[1];
          originalColumn += fields[2];
          let source = Array.isArray(sources) ? sources[sourceIndex] : null;
          if (source && sourceRoot && !/^[a-z][a-z0-9+.-]*:/i.test(source) && !path.isAbsolute(source)) {
            source = path.posix.join(String(sourceRoot).replace(/\\/g, "/"), String(source).replace(/\\/g, "/"));
          }
          item.source = source == null ? null : String(source);
          item.origLine = originalLine;
          item.origCol = originalColumn;
        }
        segments.push(item);
      }
    }
    generatedLine += 1;
  }
  return segments;
}

function decodeSourceMapIndex(map) {
  let segments = [];
  if (map && Array.isArray(map.sections)) {
    for (const section of map.sections) {
      const offset = section?.offset || { line: 0, column: 0 };
      const sectionSegments = decodeSourceMapMappings(
        section?.map?.mappings,
        section?.map?.sources,
        section?.map?.sourceRoot
      );
      const offsetLine = Number(offset.line) || 0;
      const offsetColumn = Number(offset.column) || 0;
      for (const segment of sectionSegments) {
        segments.push({
          ...segment,
          genLine: segment.genLine + offsetLine,
          genCol: segment.genLine === 0 ? offsetColumn + segment.genCol : segment.genCol,
        });
      }
    }
  } else if (map && typeof map.mappings === "string") {
    segments = decodeSourceMapMappings(map.mappings, map.sources, map.sourceRoot);
  }
  segments.sort((a, b) => a.genLine - b.genLine || a.genCol - b.genCol);
  return segments;
}

function extractSourceMap(bundleText, bundleAbsolutePath) {
  const trimmed = String(bundleText).replace(/\s+$/, "");
  let match = /\/\/[#@]\s*sourceMappingURL=(\S+)\s*$/i.exec(trimmed);
  if (!match) match = /\/\*[#@]\s*sourceMappingURL\s*=\s*([^\s*]+)\s*\*\/\s*$/i.exec(trimmed);
  if (!match) return null;

  const sourceMappingUrl = match[1];
  try {
    if (sourceMappingUrl.startsWith("data:")) {
      const commaIndex = sourceMappingUrl.indexOf(",");
      const metadata = sourceMappingUrl.slice(5, commaIndex);
      const encoded = sourceMappingUrl.slice(commaIndex + 1);
      const json = /base64/i.test(metadata)
        ? Buffer.from(encoded, "base64").toString("utf8")
        : decodeURIComponent(encoded);
      return { map: JSON.parse(json) };
    }

    const mapPath = sourceMappingUrl.split(/[?#]/)[0];
    const mapAbsolutePath = path.resolve(path.dirname(bundleAbsolutePath), mapPath);
    return { map: JSON.parse(fs.readFileSync(mapAbsolutePath, "utf8")) };
  } catch {
    return null;
  }
}

function mapGeneratedPosition(segments, generatedLine1Based, generatedColumnZeroBased) {
  if (!Array.isArray(segments) || segments.length === 0) return null;
  const targetLine = generatedLine1Based - 1;
  const lineSegments = segments.filter((segment) => segment.genLine === targetLine && segment.source !== null);
  if (lineSegments.length > 0) {
    let best = lineSegments[0];
    for (const segment of lineSegments) {
      if (segment.genCol <= generatedColumnZeroBased && segment.genCol >= best.genCol) best = segment;
    }
    return best;
  }

  let low = 0;
  let high = segments.length;
  while (low < high) {
    const middle = (low + high) >> 1;
    const segment = segments[middle];
    const beforeTarget =
      segment.genLine < targetLine ||
      (segment.genLine === targetLine && segment.genCol <= generatedColumnZeroBased);
    if (beforeTarget) low = middle + 1;
    else high = middle;
  }
  const candidate = segments[low - 1];
  return candidate && candidate.source !== null ? candidate : null;
}

function lineColumnAt(text, index) {
  let line = 1;
  let lineStart = 0;
  for (let i = 0; i < index && i < text.length; i += 1) {
    if (text.charCodeAt(i) === 10) {
      line += 1;
      lineStart = i + 1;
    }
  }
  return { line, column: index - lineStart };
}

function kindFromCredentialKey(key) {
  const normalized = String(key || "").toLowerCase().replace(/[^a-z0-9]+/g, "");
  if (/privatekey|privatestamp|pem|openssh|rsa/.test(normalized)) return "private_key";
  if (/password|passwd|pwd/.test(normalized)) return "password";
  if (/awsaccesskeyid|awssecretaccesskey|awscredentials|accesskeyid|secretaccesskey/.test(normalized)) {
    return "aws_credential";
  }
  if (/apikey|apiaccesskey/.test(normalized)) return "api_key";
  if (/clientsecret|secretkey|secret|appsecret/.test(normalized)) return "secret";
  if (/accesstoken|authtoken|refreshtoken|token|jwt|bearer|authcredential/.test(normalized)) return "token";
  if (/credential/.test(normalized)) return "credential";
  return null;
}

function isPlaceholderSecret(value) {
  const secret = String(value || "").trim();
  if (secret.length < 5) return true;
  const lower = secret.toLowerCase();
  if (lower === REDACTED_SECRET.toLowerCase()) return true;
  if (SECRET_REF_PREFIXES.some((prefix) => lower.startsWith(prefix))) return true;
  if (/^(?:\$\{?|process\.env|import\.meta\.env|{{|<%|#\{|<[a-z_][\w-]*>)/.test(lower)) return true;
  if (/^(?:x{3,}|\*{3,}|\.+|-{3,}|_{3,})$/i.test(secret)) return true;
  if (/(?:example|placeholder|changeme|change-me|your[-_]|dummy|sample|fake|notreal)/.test(lower) && secret.length < 20) {
    return true;
  }
  return false;
}

const STRONG_SECRET_RULES = [
  {
    kind: "private_key",
    regex: /-----BEGIN (?:[A-Z0-9 ]+?)PRIVATE KEY-----/g,
    group: null,
  },
  {
    kind: "aws_access_key",
    regex: /\b(?:AKIA|ASIA|AGPA|AIDA|AROA|ANPA|ANVA|APKA)[0-9A-Z]{16}\b/g,
    group: null,
  },
  {
    kind: "github_token",
    regex: /\bgh[pousr]_[A-Za-z0-9]{36,}\b/g,
    group: null,
  },
  {
    kind: "gitlab_token",
    regex: /\bglpat-[A-Za-z0-9_-]{20}\b/g,
    group: null,
  },
  {
    kind: "slack_token",
    regex: /\bxox[baprs]-[A-Za-z0-9-]{10,}\b/g,
    group: null,
  },
  {
    kind: "google_api_key",
    regex: /\bAIza[0-9A-Za-z_-]{35}\b/g,
    group: null,
  },
  {
    kind: "stripe_key",
    regex: /\b(?:sk|pk|rk)_(?:live|test)_[A-Za-z0-9]{16,}\b/g,
    group: null,
  },
  {
    kind: "jwt",
    regex: /\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b/g,
    group: null,
  },
  {
    kind: "bearer_token",
    regex: /\bBearer\s+(?<secret>[A-Za-z0-9._~+/=-]{16,})/gi,
    group: "secret",
  },
  {
    kind: "connection_string",
    regex: /\b(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis|amqp|ftp|https?):\/\/(?<user>[^\s/@:]+):(?<secret>[^\s/@]+)@[^\s/]+/gi,
    group: "secret",
  },
];

const KEY_VALUE_SECRET_RE =
  /(?:(?<quotedKeyQuote>["'`])(?<quotedKey>[A-Za-z][A-Za-z0-9_.-]{0,80})\k<quotedKeyQuote>|(?<bareKey>[A-Za-z][A-Za-z0-9_.-]{0,80}))\s*[:=]\s*(?<quote>["'`])(?<value>(?:\\.|[^\\\r\n"'])*?)\k<quote>/gid;

function findSecretLeaks(bundleText, bundleFile, segments, output) {
  const candidates = [];
  const occupied = [];

  const addCandidate = (index, end, kind) => {
    candidates.push({ index, end, kind });
    occupied.push([index, end]);
  };

  for (const rule of STRONG_SECRET_RULES) {
    rule.regex.lastIndex = 0;
    for (const match of bundleText.matchAll(rule.regex)) {
      let index = match.index;
      if (rule.group && match.indices?.groups?.[rule.group]) {
        index = match.indices.groups[rule.group][0];
      }
      addCandidate(index, match.index + match[0].length, rule.kind);
    }
  }

  KEY_VALUE_SECRET_RE.lastIndex = 0;
  for (const match of bundleText.matchAll(KEY_VALUE_SECRET_RE)) {
    const key = match.groups?.quotedKey ?? match.groups?.bareKey ?? "";
    const kind = kindFromCredentialKey(key);
    if (!kind) continue;
    const value = match.groups?.value ?? "";
    if (isPlaceholderSecret(value)) continue;
    const valueIndex = match.indices?.groups?.value?.[0] ?? match.index;
    const valueEnd = valueIndex + value.length;
    const overlapsStrong = occupied.some(([start, end]) => valueIndex < end && valueEnd > start);
    if (overlapsStrong) continue;
    addCandidate(valueIndex, valueEnd, kind);
  }

  for (const candidate of candidates) {
    const position = lineColumnAt(bundleText, candidate.index);
    const mapped = mapGeneratedPosition(segments, position.line, position.column);
    output.push({
      bundleFile,
      genLine: position.line,
      genCol: position.column,
      origSource: mapped?.source ?? null,
      origLine: mapped ? mapped.origLine + 1 : null,
      origCol: mapped ? mapped.origCol : null,
      kind: candidate.kind,
    });
  }
}

function inspectBundle(bundleRelativePath, bundleAbsolutePath, secretLeaks) {
  let bundleText;
  try {
    bundleText = fs.readFileSync(bundleAbsolutePath, "utf8");
  } catch {
    return;
  }
  let segments = [];
  const sourceMap = extractSourceMap(bundleText, bundleAbsolutePath);
  if (sourceMap) {
    try {
      segments = decodeSourceMapIndex(sourceMap.map);
    } catch {
      segments = [];
    }
  }
  findSecretLeaks(bundleText, bundleRelativePath, segments, secretLeaks);
}

function auditDist(distDir) {
  const root = path.resolve(String(distDir || "."));
  const emptyResult = {
    ok: false,
    orphans: [],
    missing_files: [],
    missing_uses: [],
    unknown_connectors: [],
    sri_issues: [],
    cycles: [],
    secret_leaks: [],
  };

  let manifest;
  try {
    manifest = JSON.parse(fs.readFileSync(path.join(root, "widgets-manifest.json"), "utf8"));
  } catch {
    return { ...emptyResult, missing_files: ["widgets-manifest.json"] };
  }

  const widgets = normalizeWidgets(manifest.widgets);
  const missing_files = [];
  const missing_uses = [];
  const unknown_connectors = [];
  const sri_issues = [];
  const secret_leaks = [];

  const allFiles = walkRelativeFiles(root);
  const registeredFiles = new Set();
  const widgetRecords = [];

  for (const [widgetId, widget] of widgets) {
    if (!widget || typeof widget !== "object" || Array.isArray(widget)) {
      missing_files.push("");
      continue;
    }
    const reference = widget.file;
    const absoluteFile = resolveInsideRoot(root, reference);
    const exists = absoluteFile !== null && isRegularFile(absoluteFile);
    if (!exists) {
      missing_files.push(typeof reference === "string" ? reference : "");
    } else {
      const relativeFile = toPosixRelative(root, absoluteFile);
      registeredFiles.add(relativeFile);
      widgetRecords.push({ widgetId, widget, absoluteFile, relativeFile });
    }
  }

  const schemaReference = manifest.vizSchema;
  let schemaRelative = null;
  const allowedConnectors = new Set();
  if (typeof schemaReference === "string" && schemaReference.length > 0) {
    const schemaAbsolute = resolveInsideRoot(root, schemaReference);
    if (!schemaAbsolute || !isRegularFile(schemaAbsolute)) {
      missing_files.push(schemaReference);
    } else {
      schemaRelative = toPosixRelative(root, schemaAbsolute);
      try {
        const schema = JSON.parse(fs.readFileSync(schemaAbsolute, "utf8"));
        for (const connector of Array.isArray(schema?.allowedConnectors) ? schema.allowedConnectors : []) {
          allowedConnectors.add(referenceId(connector));
        }
      } catch {
        missing_files.push(schemaReference);
      }
    }
  } else {
    missing_files.push("vizSchema");
  }

  for (const [widgetId, widget] of widgets) {
    const uses = Array.isArray(widget?.uses) ? widget.uses : [];
    for (const use of uses) {
      const target = referenceId(use);
      if (!widgets.has(target)) missing_uses.push(`${widgetId}->${target}`);
    }

    const connectors = Array.isArray(widget?.connectors) ? widget.connectors : [];
    for (const connector of connectors) {
      const connectorId =
        typeof connector === "string" || typeof connector === "number"
          ? String(connector)
          : connector && (connector.id ?? connector.name ?? connector.connector) != null
            ? String(connector.id ?? connector.name ?? connector.connector)
            : "";
      if (!connectorId) continue;
      if (!allowedConnectors.has(connectorId)) unknown_connectors.push(`${widgetId}:${connectorId}`);
    }
  }

  const cycles = findCycles([...widgets.keys()], widgets);

  const orphans = allFiles.filter((relativeFile) => {
    if (relativeFile === "widgets-manifest.json") return false;
    if (!/\.(js|mjs|json)$/i.test(relativeFile) || relativeFile.endsWith(".map")) return false;
    if (schemaRelative && relativeFile === schemaRelative) return false;
    if (registeredFiles.has(relativeFile)) return false;
    return true;
  });

  const scannedBundles = new Set();
  for (const record of widgetRecords) {
    checkSriIssue(record.widgetId, record.widget, record.absoluteFile, sri_issues);
    if (/\.(js|mjs)$/i.test(record.relativeFile) && !scannedBundles.has(record.relativeFile)) {
      scannedBundles.add(record.relativeFile);
      inspectBundle(record.relativeFile, record.absoluteFile, secret_leaks);
    }
  }

  for (const relativeFile of allFiles) {
    if (/\.(js|mjs)$/i.test(relativeFile) && !scannedBundles.has(relativeFile)) {
      scannedBundles.add(relativeFile);
      inspectBundle(relativeFile, path.join(root, relativeFile.split("/").join(path.sep)), secret_leaks);
    }
  }

  missing_files.sort();
  missing_uses.sort();
  unknown_connectors.sort();
  sri_issues.sort();
  secret_leaks.sort((a, b) =>
    a.bundleFile.localeCompare(b.bundleFile) ||
    a.genLine - b.genLine ||
    a.genCol - b.genCol ||
    a.kind.localeCompare(b.kind)
  );

  const ok =
    orphans.length === 0 &&
    missing_files.length === 0 &&
    missing_uses.length === 0 &&
    unknown_connectors.length === 0 &&
    sri_issues.length === 0 &&
    cycles.length === 0 &&
    secret_leaks.length === 0;

  return {
    ok,
    orphans,
    missing_files,
    missing_uses,
    unknown_connectors,
    sri_issues,
    cycles,
    secret_leaks,
  };
}

function makeBenchFixtures(dir) {
  fs.mkdirSync(path.join(dir, "widgets"), { recursive: true });
  fs.mkdirSync(path.join(dir, "schemas"), { recursive: true });
  const boards = [];
  for (let i = 0; i < 400; i++) {
    boards.push({
      title: `board-${i}`,
      dataSources: [{ id: "ds1", url: `https://db-${i}.public.test/q`, tlsSkipVerify: i % 5 === 0, token: i % 8 === 0 ? "raw_tok" : "vault:bi/t" }],
      panels: [{
        id: "p1",
        dataSourceId: "ds1",
        query: "SELECT count(*) FROM metrics",
        expression: "sum(a) / count(a)",
        tooltipHtml: i % 9 === 0 ? `<p>v ${i}</p><script>x()</script>` : `<p>v ${i}</p>`,
        customCss: ".box { color: #333; }",
      }],
      variables: [{ name: "env", value: "prod" }],
    });
  }
  const widgets = {};
  for (let i = 0; i < 60; i++) {
    const id = i === 0 ? "viz-rt" : `chart-${i}`;
    const rel = `widgets/${id}.mjs`;
    const body = `export const id = "${id}";\nexport const n = ${i};\n`;
    fs.writeFileSync(path.join(dir, rel), body);
    const sri = "sha384-" + crypto.createHash("sha384").update(body).digest("base64");
    widgets[id] = { file: rel, kind: i === 0 ? "runtime" : "chart", integrity: sri, uses: i === 0 ? [] : ["viz-rt"], connectors: ["postgres"] };
  }
  fs.writeFileSync(path.join(dir, "schemas/viz.json"), JSON.stringify({ allowedConnectors: ["postgres", "clickhouse"] }));
  fs.writeFileSync(path.join(dir, "widgets-manifest.json"), JSON.stringify({ entry: "viz-rt", vizSchema: "schemas/viz.json", widgets }));
  return boards;
}

function runBench() {
  const dir = path.join(process.cwd(), ".bench_biiguard_tmp");
  fs.rmSync(dir, { recursive: true, force: true });
  const boards = makeBenchFixtures(dir);
  const t0 = performance.now();
  let lastC;
  let lastA;
  for (let r = 0; r < 6; r++) {
    for (let j = 0; j < 180; j++) {
      for (const b of boards) lastC = cleanDashboard(b);
    }
    lastA = auditDist(dir);
  }
  const elapsed_s = Number(((performance.now() - t0) / 1000).toFixed(4));
  fs.rmSync(dir, { recursive: true, force: true });
  console.log(JSON.stringify({ ok: true, elapsed_s, cleaned: boards.length, last_ok: lastC.ok, audit_ok: lastA.ok }));
}

async function main() {
  const [, , command, target] = process.argv;
  if (command === "clean" && target) {
    const input = JSON.parse(fs.readFileSync(target, "utf8"));
    console.log(JSON.stringify(cleanDashboard(input)));
  } else if (command === "audit" && target) {
    console.log(JSON.stringify(auditDist(target)));
  } else if (command === "bench") {
    runBench();
  } else {
    console.error("usage: node biiguard.mjs clean <file> | audit <dir> | bench");
    process.exitCode = 2;
  }
}

const invokedScript = process.argv[1] ? path.resolve(process.argv[1]) : "";
const moduleScript = fileURLToPath(import.meta.url);
if (invokedScript === moduleScript) {
  main().catch((error) => {
    console.error(error?.stack || error);
    process.exitCode = 1;
  });
}

export {
  cleanDashboard,
  auditDist,
  sanitizeTooltipHtml,
  sanitizeCssValue,
  isSafeDataSourceUrl,
  findCycles,
  decodeSourceMapIndex,
  decodeSourceMapMappings,
  findSecretLeaks,
};
