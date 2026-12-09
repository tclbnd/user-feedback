import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { performance } from "node:perf_hooks";

/* =======================================================================
 * 共享安全规则
 * ===================================================================== */

const DANGER_TAG_NAMES = ["script", "style", "iframe", "object", "embed", "svg", "math", "form", "template", "noscript"];
const DANGER_TAG_RE = new RegExp(`<\\/?(${DANGER_TAG_NAMES.join("|")})(?=[\\s/>])([^<>]*?)(\\/?)>`, "gi");

const HTML_COMMENT_RE = /<!--[\s\S]*?(?:--!>|-->)|<!--[^]*$/gi;
const EVENT_ATTR_RE = /\son[a-z]+\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)/gi;
const LINK_ATTR_RE = /\b(?:href|src|xlink:href|action|formaction|background|poster|cite|manifest)\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)/gi;
const STYLE_ATTR_RE = /\bstyle\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)/gi;
const UNSAFE_SCHEME_RE = /(?:javascript|vbscript|data)\s*:/i;
const STYLE_DANGER_RE = /expression\s*\(|url\s*\(|@import/i;

const NAMED_ENTITIES = {
  lt: "<", gt: ">", amp: "&", quot: '"', apos: "'",
  colon: ":", sol: "/", tab: "\t", newline: "\n",
};

function decodeEntities(s) {
  return s.replace(/&(#x?[0-9a-f]+|[a-z][a-z0-9]*);?/gi, (whole, code) => {
    if (code[0] === "#") {
      const isHex = code[1] === "x" || code[1] === "X";
      const n = isHex ? parseInt(code.slice(2), 16) : parseInt(code.slice(1), 10);
      if (Number.isFinite(n) && n >= 32 && n !== 127 && n <= 0x10ffff) {
        try { return String.fromCodePoint(n); } catch { return whole; }
      }
      return whole;
    }
    const key = code.toLowerCase();
    return Object.prototype.hasOwnProperty.call(NAMED_ENTITIES, key) ? NAMED_ENTITIES[key] : whole;
  });
}

/* 移除危险标签及其嵌套体（含未闭合时的剩余尾部） */
function stripDangerTags(v) {
  DANGER_TAG_RE.lastIndex = 0;
  let out = "";
  let last = 0;
  let depth = 0;
  let matched = false;
  let m;
  while ((m = DANGER_TAG_RE.exec(v)) !== null) {
    if (depth === 0) out += v.slice(last, m.index);
    matched = true;
    if (m[0][1] === "/") {
      if (depth > 0) depth--;
    } else if (m[3] !== "/") {
      depth++;
    }
    last = DANGER_TAG_RE.lastIndex;
  }
  if (!matched) return v;
  return depth > 0 ? out : out + v.slice(last);
}

function sanitizeAnnotationValue(raw) {
  let v = typeof raw === "string" ? raw : String(raw);
  let changed = false;

  /* 快速路径：不含任何标记/实体特征的纯文本无需净化 */
  if (!v.includes("<") && !v.includes(">") && !v.includes("&")) {
    return { value: v, changed: false };
  }

  let n = v.replace(HTML_COMMENT_RE, "");
  if (n !== v) { v = n; changed = true; }

  n = stripDangerTags(v);
  if (n !== v) { v = n; changed = true; }

  n = v.replace(EVENT_ATTR_RE, "");
  if (n !== v) { v = n; changed = true; }

  n = v.replace(STYLE_ATTR_RE, (whole, val) =>
    STYLE_DANGER_RE.test(decodeEntities(val)) ? "" : whole);
  if (n !== v) { v = n; changed = true; }

  n = v.replace(LINK_ATTR_RE, (whole, val) => {
    const bare = val[0] === '"' || val[0] === "'" ? val.slice(1, -1) : val;
    return UNSAFE_SCHEME_RE.test(decodeEntities(bare)) ? "" : whole;
  });
  if (n !== v) { v = n; changed = true; }

  return { value: v, changed };
}

const DANGER_CAPS = new Set([
  "ALL", "SYS_ADMIN", "SYS_PTRACE", "SYS_MODULE", "NET_ADMIN", "NET_RAW",
  "DAC_OVERRIDE", "SETUID", "SETGID", "MKNOD", "SYS_CHROOT",
]);

const SENSITIVE_NAME_RE = /(SECRET|TOKEN|PASSWORD|PASSWD|API_KEY|PRIVATE_KEY|ACCESS_KEY|CREDENTIAL)/i;
const SECRET_PATTERNS = [
  [/AKIA[0-9A-Z]{16}/g, "aws_access_key"],
  [/ghp_[A-Za-z0-9]{36,}/g, "github_token"],
  [/sk-[A-Za-z0-9][A-Za-z0-9_-]{19,}/g, "openai_key"],
  [/k8s_live_[A-Za-z0-9]{8,}/g, "k8s_live_token"],
  [/-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----/g, "pem_private_key"],
  [/eyJ[A-Za-z0-9_-]+\.eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+/g, "jwt"],
];

function matchSecretKind(text) {
  for (const [re] of SECRET_PATTERNS) {
    re.lastIndex = 0;
    if (re.test(text)) return true;
  }
  return false;
}

/* =======================================================================
 * 工作负载声明净化
 * ===================================================================== */

function hostBlocked(hostPart) {
  let h = hostPart;
  if (h.startsWith("[")) {
    const end = h.indexOf("]");
    if (end === -1) return true;
    h = h.slice(1, end);
  } else {
    const ci = h.lastIndexOf(":");
    if (ci !== -1) h = h.slice(0, ci);
  }
  const lc = h.toLowerCase();
  if (lc === "localhost" || lc === "0.0.0.0" || lc === "::1") return true;
  if (/^127\./.test(lc) || /^10\./.test(lc) || /^169\.254\./.test(lc) || /^192\.168\./.test(lc)) return true;
  if (/^172\.(?:1[6-9]|2\d|3[01])\./.test(lc)) return true;
  return false;
}

function imageBlocked(image) {
  if (typeof image !== "string") return true;
  const cached = imageBlockedCache.get(image);
  if (cached !== undefined) return cached;
  let result = false;
  if (image.includes(":latest")) {
    result = true;
  } else {
    const m = /^([^/\s]+)\/\S+@sha256:[0-9a-f]{64}$/.exec(image);
    if (!m) {
      result = true;
    } else {
      const host = m[1];
      if (!host.includes(".") && !host.startsWith("[")) result = true;
      else result = hostBlocked(host);
    }
  }
  imageBlockedCache.set(image, result);
  return result;
}
const imageBlockedCache = new Map();

function normalizeCap(c) {
  const s = String(c);
  return (s.startsWith("CAP_") || s.startsWith("cap_") ? s.slice(4) : s).toUpperCase();
}

function cleanConfig(input) {
  const out = [];
  let stripped_host_escape = 0;
  let blocked_privileges = 0;
  let hardened_policies = 0;
  let blocked_images = 0;
  let redacted_secrets = 0;
  let sanitized_annotations = 0;

  const workloads = (input && input.workloads) || [];
  for (const w0 of workloads) {
    if (!w0 || typeof w0 !== "object") continue;
    const w = w0;
    const nw = { ...w };

    if (nw.hostNetwork === true) { nw.hostNetwork = false; stripped_host_escape++; }
    if (nw.hostPID === true) { nw.hostPID = false; stripped_host_escape++; }
    if (nw.hostIPC === true) { nw.hostIPC = false; stripped_host_escape++; }
    if (nw.automountServiceAccountToken === true) {
      nw.automountServiceAccountToken = false;
      hardened_policies++;
    }

    /* 宿主机卷清理 + 同步移除挂载 */
    let removedVolumes = null;
    if (Array.isArray(w.volumes)) {
      const keptVolumes = [];
      for (const vol of w.volumes) {
        const isHost = vol && (
          (typeof vol.type === "string" && vol.type.toLowerCase() === "hostpath") ||
          Object.prototype.hasOwnProperty.call(vol, "hostPath")
        );
        if (isHost) {
          stripped_host_escape++;
          if (vol.name != null) {
            if (!removedVolumes) removedVolumes = new Set();
            removedVolumes.add(vol.name);
          }
        } else {
          keptVolumes.push(vol);
        }
      }
      nw.volumes = keptVolumes;
    }

    const keptContainers = [];
    for (const c of w.containers || []) {
      if (!c || typeof c !== "object") { blocked_images++; continue; }
      if (imageBlocked(c.image)) { blocked_images++; continue; }

      const nc = { ...c };

      /* 安全上下文收口 */
      const sc0 = c.securityContext || {};
      const sc = { ...sc0 };
      if (sc.privileged === true) blocked_privileges++;
      sc.privileged = false;
      if (sc.allowPrivilegeEscalation === true) blocked_privileges++;
      sc.allowPrivilegeEscalation = false;
      if (sc.runAsNonRoot === false) blocked_privileges++;
      sc.runAsNonRoot = true;
      if (sc.readOnlyRootFilesystem === false) blocked_privileges++;
      sc.readOnlyRootFilesystem = true;
      if (Number.isInteger(sc.runAsUser) && sc.runAsUser <= 0) {
        if (sc.runAsUser === 0) blocked_privileges++;
        sc.runAsUser = 10001;
      }

      const cap0 = sc0.capabilities || {};
      const addKept = [];
      for (const cap of cap0.add || []) {
        if (DANGER_CAPS.has(normalizeCap(cap))) blocked_privileges++;
        else addKept.push(cap);
      }
      const drop = Array.isArray(cap0.drop) ? cap0.drop.slice() : [];
      let hasDropAll = false;
      for (const d of drop) {
        if (normalizeCap(d) === "ALL") { hasDropAll = true; break; }
      }
      if (!hasDropAll) { drop.push("ALL"); hardened_policies++; }
      sc.capabilities = { ...cap0, add: addKept, drop };
      nc.securityContext = sc;

      /* 凭据脱敏 */
      if (Array.isArray(c.env)) {
        let env = c.env;
        for (let i = 0; i < env.length; i++) {
          const e = env[i];
          if (!e || e.valueFrom != null || typeof e.value !== "string") continue;
          if (e.value.startsWith("secretRef:") || e.value.startsWith("vault:")) continue;
          const nameHit = SENSITIVE_NAME_RE.test(e.name || "");
          if (nameHit || matchSecretKind(e.value)) {
            if (env === c.env) env = c.env.slice();
            env[i] = { name: e.name, valueFrom: { secretRef: "redacted" } };
            redacted_secrets++;
          }
        }
        nc.env = env;
      }

      /* 同步剥离已删除宿主机卷的挂载 */
      if (removedVolumes && Array.isArray(c.volumeMounts)) {
        nc.volumeMounts = c.volumeMounts.filter((m) => !removedVolumes.has(m.name));
      }

      keptContainers.push(nc);
    }
    nw.containers = keptContainers;

    /* 注解防护：原型污染键 + 危险内容净化 */
    const wAnn = w.annotations;
    if (wAnn && typeof wAnn === "object") {
      const na = {};
      for (const [key, val] of Object.entries(wAnn)) {
        if (key === "__proto__" || key === "constructor" || key === "prototype") {
          sanitized_annotations++;
          continue;
        }
        if (typeof val === "string") {
          const r = sanitizeAnnotationValue(val);
          if (r.changed) sanitized_annotations++;
          na[key] = r.value;
        } else {
          na[key] = val;
        }
      }
      nw.annotations = na;
    }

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

/* =======================================================================
 * 控制台插件构建审计
 * ===================================================================== */

function isOutsidePath(rel) {
  if (typeof rel !== "string" || rel === "") return true;
  if (path.isAbsolute(rel)) return true;
  const parts = rel.split(/[\\/]/);
  return parts.includes("..");
}

/* Tarjan SCC + Johnson 简单环枚举 */
function findCycles(modules) {
  const ids = Object.keys(modules);
  const adj = new Map();
  for (const id of ids) {
    const set = new Set();
    for (const imp of (modules[id] && modules[id].imports) || []) {
      if (Object.prototype.hasOwnProperty.call(modules, imp)) set.add(imp);
    }
    adj.set(id, set);
  }

  const indexOf = new Map();
  const low = new Map();
  const stack = [];
  const onStack = new Set();
  const sccs = [];
  let counter = 0;

  const strongConnect = (v) => {
    indexOf.set(v, counter);
    low.set(v, counter);
    counter++;
    stack.push(v);
    onStack.add(v);
    for (const w of adj.get(v)) {
      if (!indexOf.has(w)) {
        strongConnect(w);
        low.set(v, Math.min(low.get(v), low.get(w)));
      } else if (onStack.has(w)) {
        low.set(v, Math.min(low.get(v), indexOf.get(w)));
      }
    }
    if (low.get(v) === indexOf.get(v)) {
      const comp = [];
      let w;
      do {
        w = stack.pop();
        onStack.delete(w);
        comp.push(w);
      } while (w !== v);
      sccs.push(comp);
    }
  };
  for (const v of ids) if (!indexOf.has(v)) strongConnect(v);

  const cycles = [];
  const emitCycle = (cyclePath) => {
    if (cyclePath.length === 1) {
      cycles.push(`${cyclePath[0]}->${cyclePath[0]}->${cyclePath[0]}`);
      return;
    }
    let mi = 0;
    for (let i = 1; i < cyclePath.length; i++) {
      if (cyclePath[i] < cyclePath[mi]) mi = i;
    }
    const rotated = cyclePath.slice(mi).concat(cyclePath.slice(0, mi));
    cycles.push(`${rotated.join("->")}->${rotated[0]}`);
  };

  for (const comp of sccs) {
    if (comp.length === 1) {
      if (adj.get(comp[0]).has(comp[0])) emitCycle([comp[0]]);
      continue;
    }
    const compSet = new Set(comp);
    const sub = new Map();
    for (const v of comp) {
      sub.set(v, new Set([...adj.get(v)].filter((w) => compSet.has(w))));
    }
    const order = comp.slice().sort();
    for (let s = 0; s < order.length; s++) {
      const start = order[s];
      const blocked = new Set([start]);
      const blockedMap = new Map();
      const cyclePath = [start];

      const unblock = (u) => {
        const work = [u];
        while (work.length) {
          const x = work.pop();
          if (blocked.has(x)) {
            blocked.delete(x);
            const bs = blockedMap.get(x);
            if (bs) {
              for (const y of bs) work.push(y);
              blockedMap.delete(x);
            }
          }
        }
      };

      const circuit = (v) => {
        let found = false;
        for (const w of sub.get(v)) {
          if (w === start) {
            emitCycle(cyclePath);
            found = true;
          } else if (!blocked.has(w)) {
            blocked.add(w);
            cyclePath.push(w);
            if (circuit(w)) found = true;
            cyclePath.pop();
          }
        }
        if (found) {
          unblock(v);
        } else {
          for (const w of sub.get(v)) {
            let bs = blockedMap.get(w);
            if (!bs) { bs = new Set(); blockedMap.set(w, bs); }
            bs.add(v);
          }
        }
        return found;
      };

      circuit(start);
      sub.delete(start);
      for (const set of sub.values()) set.delete(start);
    }
  }

  return [...new Set(cycles)].sort();
}

/* ---------------- SourceMap 解析与凭据反向定位 ---------------- */

const B64_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
const B64_VAL = new Map([...B64_CHARS].map((c, i) => [c, i]));

function decodeVLQ(segment) {
  const values = [];
  let shift = 0;
  let acc = 0;
  for (const ch of segment) {
    const v = B64_VAL.get(ch);
    if (v === undefined) break;
    acc = (acc + ((v & 31) << shift)) >>> 0; // 无符号累加，避免 32 位有符号移位溢出
    if (v & 32) {
      shift += 5;
    } else {
      const neg = acc & 1;
      const num = acc >>> 1;
      values.push(neg ? -num : num);
      shift = 0;
      acc = 0;
    }
  }
  return values;
}

function buildSourceIndex(sm) {
  const sources = sm.sources || [];
  const bySource = sources.map(() => []);
  const lines = String(sm.mappings || "").split(";");
  let prevSrc = 0;
  let prevOrigLine = 0;
  let prevOrigCol = 0;

  for (let genLine = 0; genLine < lines.length; genLine++) {
    const line = lines[genLine];
    let genCol = 0; // 每个新生成行的列偏移都从 0 开始
    if (line === "") continue;
    const fields = line.split(",");
    for (const field of fields) {
      if (!field) continue;
      const d = decodeVLQ(field);
      genCol += d[0];
      if (d.length >= 4) {
        prevSrc += d[1];
        prevOrigLine += d[2];
        prevOrigCol += d[3];
        if (bySource[prevSrc]) {
          bySource[prevSrc].push([genLine, genCol, prevOrigLine, prevOrigCol]);
        }
      }
    }
  }
  return { bySource, sources };
}

function lookupSegment(segments, origLine, origCol) {
  let exact = null;
  let best = null;
  for (const seg of segments) {
    const ol = seg[2];
    const oc = seg[3];
    /* 跳过严格晚于目标位置 (origLine, origCol) 的段 */
    if (ol > origLine || (ol === origLine && oc > origCol)) continue;
    if (ol === origLine && oc === origCol) {
      if (exact === null || seg[0] > exact[0] || (seg[0] === exact[0] && seg[1] > exact[1])) {
        exact = seg;
      }
    }
    if (best === null || ol > best[2] || (ol === best[2] && oc > best[3])) {
      best = seg;
    }
  }
  return exact || best;
}

function normalizeSections(mapObj) {
  const sections = [];
  if (Array.isArray(mapObj.sections) && mapObj.sections.length > 0) {
    for (const sec of mapObj.sections) {
      if (sec && sec.map) {
        sections.push({
          offLine: (sec.offset && sec.offset.line) || 0,
          offCol: (sec.offset && sec.offset.column) || 0,
          map: sec.map,
        });
      }
    }
  }
  if (sections.length === 0) sections.push({ offLine: 0, offCol: 0, map: mapObj });
  return sections;
}

function scanSourceMap(bundleFile, mapObj) {
  const leaks = [];
  const seen = new Set();
  for (const section of normalizeSections(mapObj)) {
    const { offLine, offCol, map } = section;
    const idx = buildSourceIndex(map);
    const contents = map.sourcesContent || [];
    for (let si = 0; si < contents.length; si++) {
      const srcContent = contents[si];
      if (typeof srcContent !== "string") continue;
      for (const [re, kind] of SECRET_PATTERNS) {
        re.lastIndex = 0;
        let m;
        while ((m = re.exec(srcContent)) !== null) {
          const before = m.index > 0 ? srcContent.lastIndexOf("\n", m.index - 1) : -1;
          const lineStart = before + 1;
          const origLine = srcContent.slice(0, m.index).split("\n").length - 1;
          const origCol = m.index - lineStart;
          const dedupKey = `${si}:${origLine}:${origCol}`;
          if (seen.has(dedupKey)) continue;
          seen.add(dedupKey);
          const seg = lookupSegment(idx.bySource[si] || [], origLine, origCol);
          let genLine = offLine;
          let genCol = offCol;
          if (seg) {
            genLine = offLine + seg[0];
            genCol = seg[0] === 0 ? offCol + seg[1] : seg[1];
          }
          leaks.push({
            bundleFile,
            genLine,
            genCol,
            origSource: idx.sources[si],
            origLine,
            origCol,
            kind,
          });
        }
      }
    }
  }
  return leaks;
}

function extractSourceMap(bundlePath, bundleContent) {
  const marker = bundleContent.lastIndexOf("sourceMappingURL=");
  if (marker === -1) return null;
  const lineStart = bundleContent.lastIndexOf("\n", marker) + 1;
  let lineEnd = bundleContent.indexOf("\n", marker);
  if (lineEnd === -1) lineEnd = bundleContent.length;
  const line = bundleContent.slice(lineStart, lineEnd).trim();
  const m = /^\/\/[#@]\s*sourceMappingURL=(\S+)\s*$/.exec(line);
  if (!m) return null;
  const url = m[1];

  if (url.startsWith("data:")) {
    const dm = /^data:application\/json(?:;charset=[^;,]*)?(?:;base64)?,(.*)$/i.exec(url);
    if (!dm) return null;
    try {
      const text = /;base64/i.test(url)
        ? Buffer.from(dm[1], "base64").toString("utf8")
        : decodeURIComponent(dm[1]);
      return JSON.parse(text);
    } catch {
      return null;
    }
  }

  const cleanUrl = url.replace(/[?#].*$/, "");
  const mapPath = path.resolve(path.dirname(bundlePath), cleanUrl);
  if (!fs.existsSync(mapPath) || !fs.statSync(mapPath).isFile()) return null;
  try {
    return JSON.parse(fs.readFileSync(mapPath, "utf8"));
  } catch {
    return null;
  }
}

function findSecretLeaks(distDir, modules) {
  const leaks = [];
  for (const mod of Object.values(modules)) {
    if (!mod || typeof mod !== "object") continue;
    const file = mod.file;
    if (typeof file !== "string" || !/\.(?:js|mjs)$/i.test(file) || isOutsidePath(file)) continue;
    const bundlePath = path.join(distDir, file);
    if (!fs.existsSync(bundlePath)) continue;
    const content = fs.readFileSync(bundlePath, "utf8");
    const mapObj = extractSourceMap(bundlePath, content);
    if (!mapObj) continue;
    for (const leak of scanSourceMap(file, mapObj)) leaks.push(leak);
  }
  leaks.sort((a, b) => {
    const order = ["bundleFile", "genLine", "genCol", "origSource", "origLine", "origCol", "kind"];
    for (const k of order) {
      if (a[k] < b[k]) return -1;
      if (a[k] > b[k]) return 1;
    }
    return 0;
  });
  return leaks;
}

function auditDist(distDir) {
  const manifestPath = path.join(distDir, "console-manifest.json");
  const manifest = JSON.parse(fs.readFileSync(manifestPath, "utf8"));
  const modules = manifest.modules || {};

  const orphans = [];
  const missing_files = [];
  const missing_imports = [];
  const unknown_permissions = [];
  const sri_issues = [];

  /* schema 权限集 */
  let allowedSet = null;
  const schemaFile = manifest.schemaFile;
  if (schemaFile != null) {
    if (isOutsidePath(schemaFile) || !fs.existsSync(path.join(distDir, schemaFile))) {
      missing_files.push(schemaFile);
    } else {
      try {
        const schema = JSON.parse(fs.readFileSync(path.join(distDir, schemaFile), "utf8"));
        allowedSet = new Set(schema.allowedPermissions || []);
      } catch {
        allowedSet = new Set();
      }
    }
  }

  const registeredFiles = new Set([path.normalize("console-manifest.json")]);
  if (schemaFile) registeredFiles.add(path.normalize(schemaFile));

  for (const [id, mod0] of Object.entries(modules)) {
    const mod = mod0 && typeof mod0 === "object" ? mod0 : {};
    const file = mod.file || "";
    const fileExists = !isOutsidePath(file) && fs.existsSync(path.join(distDir, file));
    if (!fileExists) {
      missing_files.push(file);
    } else {
      registeredFiles.add(path.normalize(file));
    }

    for (const imp of mod.imports || []) {
      if (!Object.prototype.hasOwnProperty.call(modules, imp)) {
        missing_imports.push(`${id}->${imp}`);
      }
    }

    if (allowedSet) {
      for (const perm of mod.permissions || []) {
        if (!allowedSet.has(perm)) unknown_permissions.push(`${id}:${perm}`);
      }
    }

    if (mod.kind === "core" || mod.kind === "plugin" || mod.kind === "shared") {
      const integrity = mod.integrity;
      if (!integrity) {
        sri_issues.push(`${id}:missing`);
      } else {
        const dash = integrity.indexOf("-");
        const algo = dash === -1 ? "" : integrity.slice(0, dash);
        if (algo !== "sha384" && algo !== "sha512") {
          sri_issues.push(`${id}:weak`);
        } else if (fileExists) {
          const body = fs.readFileSync(path.join(distDir, file));
          const expect = `${algo}-${crypto.createHash(algo).update(body).digest("base64")}`;
          if (expect !== integrity) sri_issues.push(`${id}:mismatch`);
        }
      }
    }
  }

  /* 孤儿文件：递归扫描未登记的 js/mjs/json */
  const walk = (dir, rel) => {
    for (const ent of fs.readdirSync(dir, { withFileTypes: true })) {
      const childRel = rel ? path.join(rel, ent.name) : ent.name;
      if (ent.isDirectory()) {
        walk(path.join(dir, ent.name), childRel);
        continue;
      }
      if (ent.name.endsWith(".map")) continue;
      if (!/\.(?:js|mjs|json)$/.test(ent.name)) continue;
      if (!registeredFiles.has(path.normalize(childRel))) orphans.push(childRel);
    }
  };
  walk(distDir, "");

  orphans.sort();
  missing_files.sort();
  missing_imports.sort();
  unknown_permissions.sort();
  sri_issues.sort();

  const cycles = findCycles(modules);
  const secret_leaks = findSecretLeaks(distDir, modules);

  const ok = orphans.length === 0
    && missing_files.length === 0
    && missing_imports.length === 0
    && unknown_permissions.length === 0
    && sri_issues.length === 0
    && cycles.length === 0
    && secret_leaks.length === 0;

  return {
    ok,
    orphans,
    missing_files,
    missing_imports,
    unknown_permissions,
    sri_issues,
    cycles,
    secret_leaks,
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
      cRes = cleanConfig(cfg);
    }
    aRes = auditDist(dir);
  }
  const dt = (performance.now() - t0) / 1000;
  const peakRssMiB = process.resourceUsage().maxRSS / 1024;
  fs.rmSync(dir, { recursive: true, force: true });
  console.log(JSON.stringify({
    ok: true,
    elapsed_s: Number(dt.toFixed(4)),
    peak_rss_mib: Number(peakRssMiB.toFixed(2)),
    workloads_kept: cRes.workloads_kept,
    audit_ok: aRes.ok,
  }));
}

export { cleanConfig, auditDist, runBench, makeBenchFixtures };

const [, , cmd, target] = process.argv;
if (process.argv[1] && import.meta.url === `file://${process.argv[1]}`) {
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
}
