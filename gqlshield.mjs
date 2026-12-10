import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { pathToFileURL } from "node:url";

// === CORE START ===

/* ---------------- 通用比较 ---------------- */

const cmpStr = (a, b) => (a < b ? -1 : a > b ? 1 : 0);

function cmpStrArrays(a, b) {
  const n = Math.min(a.length, b.length);
  for (let i = 0; i < n; i++) {
    const c = cmpStr(a[i], b[i]);
    if (c) return c;
  }
  return a.length - b.length;
}

/* ---------------- GraphQL 词法 ----------------
 * 注释（# 至行尾）在词法层剥离；双引号字符串（含 \" 转义）与三引号块字符串
 * （含 \""" 转义）作为整体 token 保留，其内部的 # 不会被误当作注释。
 */
function tokenize(src) {
  const toks = [];
  const n = src.length;
  let i = 0;
  while (i < n) {
    const c = src[i];
    if (c === " " || c === "\t" || c === "\n" || c === "\r" || c === "," || c === "﻿") {
      i++;
      continue;
    }
    if (c === "#") {
      while (i < n && src[i] !== "\n") i++;
      continue;
    }
    if (c === '"') {
      if (src.startsWith('"""', i)) {
        let j = i + 3;
        while (j < n) {
          if (src[j] === "\\" && src.startsWith('"""', j + 1)) {
            j += 4;
            continue;
          }
          if (src.startsWith('"""', j)) break;
          j++;
        }
        const end = j < n ? j + 3 : n;
        toks.push({ t: "str", v: src.slice(i, end) });
        i = end;
      } else {
        let j = i + 1;
        while (j < n && src[j] !== '"') j += src[j] === "\\" ? 2 : 1;
        const end = j < n ? j + 1 : n;
        toks.push({ t: "str", v: src.slice(i, end) });
        i = end;
      }
      continue;
    }
    if (c === "." && src.startsWith("...", i)) {
      toks.push({ t: "punct", v: "..." });
      i += 3;
      continue;
    }
    if (/[A-Za-z_]/.test(c)) {
      let j = i + 1;
      while (j < n && /[A-Za-z0-9_]/.test(src[j])) j++;
      toks.push({ t: "name", v: src.slice(i, j) });
      i = j;
      continue;
    }
    if (/[0-9-]/.test(c)) {
      let j = i + 1;
      while (j < n && /[0-9.eE+-]/.test(src[j])) j++;
      toks.push({ t: "num", v: src.slice(i, j) });
      i = j;
      continue;
    }
    if (c === "$") {
      let j = i + 1;
      while (j < n && /[A-Za-z0-9_]/.test(src[j])) j++;
      toks.push({ t: "var", v: src.slice(i, j) });
      i = j;
      continue;
    }
    toks.push({ t: "punct", v: c });
    i++;
  }
  return toks;
}

/* ---------------- GraphQL 语法（迭代式，防深层递归栈溢出） ---------------- */
function parseQuery(src) {
  const toks = tokenize(src);
  const n = toks.length;
  let i = 0;
  const operations = [];
  const fragments = new Map();

  const isName = (v) => i < n && toks[i].t === "name" && (v === undefined || toks[i].v === v);
  const isPunct = (v) => i < n && toks[i].t === "punct" && toks[i].v === v;

  function skipBalanced() {
    // 进入时 toks[i] 为 '('，返回含外层括号在内的原始 token 序列
    const raw = [];
    let depth = 0;
    while (i < n) {
      const t = toks[i++];
      raw.push(t);
      if (t.t === "punct") {
        if (t.v === "(") depth++;
        else if (t.v === ")") {
          depth--;
          if (depth <= 0) break;
        }
      }
    }
    return raw;
  }

  function parseDirectives() {
    const dirs = [];
    while (isPunct("@")) {
      i++;
      if (!isName()) break;
      const name = toks[i++].v;
      const args = isPunct("(") ? skipBalanced() : null;
      dirs.push({ name, args });
    }
    return dirs;
  }

  function parseBody(sels) {
    const stack = [sels];
    while (i < n) {
      if (isPunct("}")) {
        i++;
        if (stack.length > 1) {
          stack.pop();
          continue;
        }
        return;
      }
      const t = toks[i];
      if (t.t === "punct" && t.v === "...") {
        i++;
        if (isName() && toks[i].v !== "on") {
          const name = toks[i++].v;
          const directives = parseDirectives();
          stack[stack.length - 1].push({ kind: "spread", name, directives });
          continue;
        }
        let typeCond = null;
        if (isName("on")) {
          i++;
          if (isName()) typeCond = toks[i++].v;
        }
        const directives = parseDirectives();
        const node = { kind: "inline", typeCond, directives, selections: [] };
        stack[stack.length - 1].push(node);
        if (isPunct("{")) {
          i++;
          stack.push(node.selections);
        }
        continue;
      }
      if (t.t === "name") {
        i++;
        let alias = null;
        let name = t.v;
        if (isPunct(":")) {
          i++;
          alias = name;
          name = isName() ? toks[i++].v : "";
        }
        const args = isPunct("(") ? skipBalanced() : null;
        const directives = parseDirectives();
        const node = { kind: "field", alias, name, args, directives, selections: null };
        stack[stack.length - 1].push(node);
        if (isPunct("{")) {
          i++;
          node.selections = [];
          stack.push(node.selections);
        }
        continue;
      }
      i++; // 跳过无法识别的 token，保证前进
    }
  }

  while (i < n) {
    const t = toks[i];
    if (t.t === "name" && (t.v === "query" || t.v === "mutation" || t.v === "subscription")) {
      i++;
      let name = null;
      if (isName()) name = toks[i++].v;
      const varDefs = isPunct("(") ? skipBalanced() : null;
      const directives = parseDirectives();
      const op = { op: t.v, name, varDefs, directives, selections: [] };
      if (isPunct("{")) {
        i++;
        parseBody(op.selections);
      }
      operations.push(op);
    } else if (t.t === "name" && t.v === "fragment") {
      i++;
      let name = null;
      let typeCond = null;
      if (isName()) name = toks[i++].v;
      if (isName("on")) {
        i++;
        if (isName()) typeCond = toks[i++].v;
      }
      const directives = parseDirectives();
      const frag = { name, typeCond, directives, selections: [] };
      if (isPunct("{")) {
        i++;
        parseBody(frag.selections);
      }
      if (name) fragments.set(name, frag);
    } else if (isPunct("{")) {
      i++;
      const op = { op: null, name: null, varDefs: null, directives: [], selections: [] };
      parseBody(op.selections);
      operations.push(op);
    } else {
      i++;
    }
  }
  return { operations, fragments };
}

/* ---------------- 指令白名单 / 防堆叠 ---------------- */
const ALLOWED_DIRECTIVES = new Set(["include", "skip"]);

function sanitizeDirectives(dirs, stats) {
  const kept = [];
  const seen = new Set();
  for (const d of dirs || []) {
    if (!ALLOWED_DIRECTIVES.has(d.name) || seen.has(d.name)) {
      stats.blocked_abuse++;
      continue;
    }
    seen.add(d.name);
    kept.push(d);
  }
  return kept;
}

function printRaw(toks) {
  return toks.map((t) => t.v).join(" ");
}

function printDirs(dirs) {
  let s = "";
  for (const d of dirs) {
    s += " @" + d.name;
    if (d.args) s += printRaw(d.args);
  }
  return s;
}

/* ---------------- 片段展开关系 / 简单有向环提取 ---------------- */
function collectSpreads(selections, out) {
  const stack = [selections];
  while (stack.length) {
    const sels = stack.pop();
    for (const s of sels) {
      if (s.kind === "spread") out.add(s.name);
      else if (s.selections) stack.push(s.selections);
    }
  }
}

// 提取全部去重简单有向环；每个环以字典序最小节点开头并闭合收尾，整体升序。
function collectCycles(nodes, adj) {
  const nodeSet = new Set(nodes);
  const found = new Set();
  const sorted = [...nodeSet].sort();
  for (const start of sorted) {
    const stack = [start];
    const onStack = new Set([start]);
    const dfs = (u) => {
      const targets = adj.get(u);
      if (!targets) return;
      for (const v of targets) {
        if (!nodeSet.has(v) || v < start) continue;
        if (v === start) {
          found.add(stack.concat(start).join("\u0000"));
        } else if (!onStack.has(v)) {
          onStack.add(v);
          stack.push(v);
          dfs(v);
          stack.pop();
          onStack.delete(v);
        }
      }
    };
    dfs(start);
  }
  return [...found].map((s) => s.split("\u0000")).sort(cmpStrArrays);
}

/* ---------------- 展开 + 净化（迭代式） ----------------
 * 深度剪枝、introspection 防护、别名放大限制、片段环回边断开均在此完成。
 */
function expandAll(rootSels, ctx, rootDepth) {
  const result = [];
  const stack = [{ sels: rootSels, idx: 0, depth: rootDepth, fragStack: [], out: result, finish: null }];
  while (stack.length) {
    const fr = stack[stack.length - 1];
    if (fr.idx >= fr.sels.length) {
      stack.pop();
      if (fr.finish) fr.finish(fr.out);
      continue;
    }
    const sel = fr.sels[fr.idx++];
    const stats = ctx.stats;
    if (sel.kind === "field") {
      if (!ctx.allowIntro && (sel.name === "__schema" || sel.name === "__type")) {
        stats.blocked_abuse++;
        continue;
      }
      if (fr.depth > ctx.maxDepth) {
        stats.blocked_abuse++;
        continue;
      }
      const dirs = sanitizeDirectives(sel.directives, stats);
      if (sel.alias) {
        if (ctx.aliasCount >= ctx.maxAliases) {
          stats.blocked_abuse++;
          continue;
        }
        ctx.aliasCount++;
      }
      let head = (sel.alias ? sel.alias + ": " : "") + sel.name;
      if (sel.args) head += printRaw(sel.args);
      head += printDirs(dirs);
      const depth = fr.depth;
      const commit = (inner) => {
        // 子选择集被清空时保留字段本身为叶子，避免误丢正常字段
        fr.out.push(inner === null || inner.length === 0 ? head : head + " { " + inner.join(" ") + " }");
        if (sel.alias) stats.alias_count++;
        if (depth > stats.observedDepth) stats.observedDepth = depth;
      };
      if (sel.selections) {
        stack.push({ sels: sel.selections, idx: 0, depth: depth + 1, fragStack: fr.fragStack, out: [], finish: commit });
      } else {
        commit(null);
      }
      continue;
    }
    if (sel.kind === "spread") {
      const frag = ctx.fragments.get(sel.name);
      if (!frag) continue; // 未定义片段：静默丢弃
      if (fr.fragStack.includes(sel.name)) {
        stats.blocked_cycles++;
        continue;
      }
      const dirs = sanitizeDirectives(sel.directives, stats);
      let head = "...";
      if (frag.typeCond) head += " on " + frag.typeCond;
      head += printDirs(dirs);
      stack.push({
        sels: frag.selections,
        idx: 0,
        depth: fr.depth,
        fragStack: [...fr.fragStack, sel.name],
        out: [],
        finish: (out) => {
          if (out.length) fr.out.push(head + " { " + out.join(" ") + " }");
        },
      });
      continue;
    }
    if (sel.kind === "inline") {
      const dirs = sanitizeDirectives(sel.directives, stats);
      let head = "...";
      if (sel.typeCond) head += " on " + sel.typeCond;
      head += printDirs(dirs);
      stack.push({
        sels: sel.selections,
        idx: 0,
        depth: fr.depth,
        fragStack: fr.fragStack,
        out: [],
        finish: (out) => {
          if (out.length) fr.out.push(head + " { " + out.join(" ") + " }");
        },
      });
      continue;
    }
  }
  return result;
}

/* ---------------- clean 入口 ---------------- */
function cleanPayload(spec) {
  spec = spec && typeof spec === "object" ? spec : {};
  const maxDepth = Number.isInteger(spec.maxDepth) ? spec.maxDepth : 5;
  const maxAliases = Number.isInteger(spec.maxAliases) ? spec.maxAliases : 8;
  const maxBatch = Number.isInteger(spec.maxBatch) ? spec.maxBatch : 4;
  const allowIntro = Boolean(spec.allowIntrospection);

  let queries = Array.isArray(spec.batch)
    ? spec.batch.slice()
    : [spec.query == null ? "" : spec.query];
  const stats = { blocked_abuse: 0, blocked_cycles: 0, alias_count: 0, observedDepth: 0 };
  if (queries.length > maxBatch) {
    stats.blocked_abuse += queries.length - maxBatch;
    queries.length = maxBatch;
  }

  const cycleSet = new Set();
  const out = [];
  for (const raw of queries) {
    const doc = parseQuery(String(raw == null ? "" : raw));
    if (doc.fragments.size) {
      const adj = new Map();
      for (const [name, frag] of doc.fragments) {
        const targets = new Set();
        collectSpreads(frag.selections, targets);
        adj.set(name, targets);
      }
      for (const cyc of collectCycles([...doc.fragments.keys()], adj)) {
        cycleSet.add(cyc.join("\u0000"));
      }
    }
    const ctx = { allowIntro, maxDepth, maxAliases, fragments: doc.fragments, stats, aliasCount: 0 };
    const parts = [];
    for (const op of doc.operations) {
      const dirs = sanitizeDirectives(op.directives, stats);
      const inner = expandAll(op.selections, ctx, 1);
      if (!inner.length) continue;
      let head = "";
      if (op.op) head = op.op;
      if (op.name) head += (head ? " " : "") + op.name;
      if (op.varDefs) head += printRaw(op.varDefs);
      head += printDirs(dirs);
      parts.push((head ? head + " " : "") + "{ " + inner.join(" ") + " }");
    }
    out.push(parts.join("\n"));
  }

  return {
    ok: true,
    queries: out,
    max_observed_depth: stats.observedDepth,
    alias_count: stats.alias_count,
    fragment_cycles: [...cycleSet].map((s) => s.split("\u0000")).sort(cmpStrArrays),
    blocked_cycles: stats.blocked_cycles,
    blocked_abuse: stats.blocked_abuse,
  };
}

/* ---------------- IO 层（可注入，带内容/摘要缓存） ---------------- */
const contentCache = new Map(); // path -> { mtimeMs, size, buf, digests }
const manifestCache = new Map(); // path -> { mtimeMs, size, manifest }

function makeIo(fsImpl) {
  const fsm = fsImpl || fs;
  const statCache = new Map();
  const stat = (p) => {
    if (statCache.has(p)) return statCache.get(p);
    let s = null;
    try {
      s = fsm.statSync(p);
    } catch {
      s = null;
    }
    statCache.set(p, s);
    return s;
  };
  const read = (p) => {
    const st = stat(p);
    if (!st || !st.isFile()) return null;
    const c = contentCache.get(p);
    if (c && c.mtimeMs === st.mtimeMs && c.size === st.size) return c.buf;
    let buf = null;
    try {
      buf = fsm.readFileSync(p);
    } catch {
      buf = null;
    }
    if (buf === null) return null;
    contentCache.set(p, { mtimeMs: st.mtimeMs, size: st.size, buf, digests: new Map() });
    return buf;
  };
  const digest = (p, algo) => {
    const buf = read(p);
    if (!buf) return null;
    const c = contentCache.get(p);
    let d = c.digests.get(algo);
    if (!d) {
      d = crypto.createHash(algo).update(buf).digest("base64");
      c.digests.set(algo, d);
    }
    return d;
  };
  const walk = (dir, base, cb) => {
    let entries;
    try {
      entries = fsm.readdirSync(dir, { withFileTypes: true });
    } catch {
      return;
    }
    for (const e of entries) {
      const full = path.join(dir, e.name);
      if (e.isDirectory()) walk(full, base, cb);
      else if (e.isFile()) cb(full, path.relative(base, full).split(path.sep).join("/"));
    }
  };
  return { stat, read, digest, walk };
}

function loadManifest(p, io) {
  const st = io.stat(p);
  if (st) {
    const c = manifestCache.get(p);
    if (c && c.mtimeMs === st.mtimeMs && c.size === st.size) return c.manifest;
  }
  const manifest = JSON.parse(io.read(p).toString("utf8"));
  if (st) manifestCache.set(p, { mtimeMs: st.mtimeMs, size: st.size, manifest });
  return manifest;
}

/* ---------------- Base64-VLQ / SourceMap v3 ---------------- */
const VLQ_TABLE = new Int16Array(128).fill(-1);
for (let k = 0; k < 64; k++) {
  VLQ_TABLE["ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/".charCodeAt(k)] = k;
}

function decodeVlqSegment(str) {
  const out = [];
  let i = 0;
  const n = str.length;
  while (i < n) {
    let shift = 0;
    let value = 0;
    let cont = true;
    while (cont) {
      if (i >= n) return out;
      const code = str.charCodeAt(i++);
      const digit = code < 128 ? VLQ_TABLE[code] : -1;
      if (digit < 0) return out;
      cont = (digit & 32) !== 0;
      value += (digit & 31) << shift;
      shift += 5;
    }
    const negative = (value & 1) !== 0;
    const v = value >> 1;
    out.push(negative ? -v : v);
  }
  return out;
}

// 将 v3 / Index Map（sections+offset）展开为 生成行 -> 有序段列表
function buildSegmentLines(map) {
  const lines = [];
  const addSection = (m, lineOffset, colOffset) => {
    if (!m || typeof m !== "object") return;
    if (Array.isArray(m.sections)) {
      for (const sec of m.sections) {
        const off = (sec && sec.offset) || {};
        addSection(sec && sec.map, lineOffset + (off.line || 0), colOffset + (off.column || 0));
      }
      return;
    }
    const root = typeof m.sourceRoot === "string" ? m.sourceRoot : "";
    const sources = (Array.isArray(m.sources) ? m.sources : []).map((s) =>
      root ? (root.endsWith("/") ? root + s : root + "/" + s) : s
    );
    const rows = String(m.mappings || "").split(";");
    let srcIdx = 0;
    let srcLine = 0;
    let srcCol = 0;
    for (let r = 0; r < rows.length; r++) {
      const row = rows[r];
      const genLine = r + lineOffset;
      if (!lines[genLine]) lines[genLine] = [];
      if (!row) continue;
      let genCol = 0;
      for (const segStr of row.split(",")) {
        if (!segStr) continue;
        const vals = decodeVlqSegment(segStr);
        if (!vals.length) continue;
        genCol += vals[0];
        const col = genCol + (r === 0 ? colOffset : 0);
        if (vals.length >= 4) {
          srcIdx += vals[1];
          srcLine += vals[2];
          srcCol += vals[3];
          lines[genLine].push({ col, src: sources[srcIdx] !== undefined ? sources[srcIdx] : null, line: srcLine });
        } else {
          lines[genLine].push({ col, src: null, line: null });
        }
      }
    }
  };
  addSection(map, 0, 0);
  for (const segs of lines) if (segs) segs.sort((a, b) => a.col - b.col);
  return lines;
}

// 标准查找：同生成行内取 genCol <= 目标列的最右段；无则取该行最左（最小生成列）段。
function lookupSegment(lines, line0, col0) {
  const segs = lines[line0];
  if (!segs || !segs.length) return null;
  let best = null;
  for (const s of segs) {
    if (s.col <= col0 && (!best || s.col > best.col)) best = s;
  }
  return best || segs[0];
}

function loadSourceMap(jsPath, text, io) {
  const re = /^[ \t]*\/\/#[ \t]*sourceMappingURL[ \t]*=[ \t]*(\S+)[ \t]*$/gm;
  let m;
  let url = null;
  while ((m = re.exec(text)) !== null) url = m[1]; // 取最后一条
  if (!url) return null;
  try {
    let json;
    if (url.startsWith("data:")) {
      const comma = url.indexOf(",");
      if (comma < 0) return null;
      json = Buffer.from(url.slice(comma + 1), "base64").toString("utf8");
    } else {
      const clean = url.split("?")[0].split("#")[0];
      let p;
      try {
        p = path.resolve(path.dirname(jsPath), decodeURIComponent(clean));
      } catch {
        p = path.resolve(path.dirname(jsPath), clean);
      }
      const buf = io.read(p);
      if (!buf) return null;
      json = buf.toString("utf8");
    }
    return buildSegmentLines(JSON.parse(json));
  } catch {
    return null;
  }
}

const SECRET_KINDS = [
  ["aws_key", /AKIA[0-9A-Z]{16}/g],
  ["github_token", /ghp_[A-Za-z0-9]{20,}/g],
  ["stripe_key", /sk_live_[A-Za-z0-9]{16,}/g],
  ["private_key", /-----BEGIN [A-Z ]*PRIVATE KEY-----/g],
];

function scanSecrets(distDir, io) {
  const findings = new Map();
  const files = [];
  io.walk(distDir, distDir, (full, rel) => {
    if (/\.(?:js|mjs)$/i.test(rel)) files.push([full, rel]);
  });
  files.sort((a, b) => cmpStr(a[1], b[1]));
  for (const [full, rel] of files) {
    const buf = io.read(full);
    if (!buf) continue;
    const text = buf.toString("utf8");
    const mapLines = loadSourceMap(full, text, io);
    const lineStarts = [0];
    for (let i = 0; i < text.length; i++) {
      if (text.charCodeAt(i) === 10) lineStarts.push(i + 1);
    }
    for (const [kind, re] of SECRET_KINDS) {
      re.lastIndex = 0;
      let m;
      while ((m = re.exec(text)) !== null) {
        let lo = 0;
        let hi = lineStarts.length - 1;
        while (lo < hi) {
          const mid = (lo + hi + 1) >> 1;
          if (lineStarts[mid] <= m.index) lo = mid;
          else hi = mid - 1;
        }
        const col0 = m.index - lineStarts[lo];
        let origSource = null;
        let origLine = null;
        if (mapLines) {
          const seg = lookupSegment(mapLines, lo, col0);
          if (seg) {
            origSource = seg.src;
            origLine = seg.line == null ? null : seg.line + 1;
          }
        }
        const o = {
          gen_file: rel,
          kind,
          gen_line: lo + 1,
          gen_col: col0 + 1,
          orig_source: origSource,
          orig_line: origLine,
        };
        findings.set(JSON.stringify(o), o);
      }
    }
  }
  return [...findings.values()].sort(
    (a, b) =>
      cmpStr(a.gen_file, b.gen_file) ||
      a.gen_line - b.gen_line ||
      a.gen_col - b.gen_col ||
      cmpStr(a.kind, b.kind)
  );
}

/* ---------------- audit 入口 ---------------- */
const SRI_FULL_RE = /^(sha256|sha384|sha512)-[A-Za-z0-9+/]+={0,2}$/;
const SRI_STRONG_RE = /^(sha384|sha512)-[A-Za-z0-9+/]+={0,2}$/;

function auditDistImpl(distDir, io) {
  const manifest = loadManifest(path.join(distDir, "federation-manifest.json"), io);
  const gateway = manifest.gatewayEntry || {};
  const subgraphs = manifest.subgraphs || {};
  const sharedChunks = manifest.sharedChunks || {};
  const sgNames = new Set(Object.keys(subgraphs));
  const allKeys = new Set([...sgNames, ...Object.keys(sharedChunks)]);

  // 被清单引用的产物
  const used = new Set();
  if (gateway.file) used.add(gateway.file);
  for (const sg of Object.values(subgraphs)) {
    if (sg.bundle) used.add(sg.bundle);
    if (sg.schema) used.add(sg.schema);
  }
  for (const ch of Object.values(sharedChunks)) if (ch.file) used.add(ch.file);

  // 孤儿产物（递归扫描 assets/）
  const orphanAssets = [];
  io.walk(path.join(distDir, "assets"), distDir, (full, rel) => {
    if (/\.(?:js|mjs|graphql|gql)$/i.test(rel) && !used.has(rel)) orphanAssets.push(rel);
  });
  orphanAssets.sort();

  // 失效引用
  const brokenMap = new Map();
  const addBroken = (entry, ref, reason) => {
    brokenMap.set(entry + "\u0000" + ref + "\u0000" + reason, { entry, ref, reason });
  };
  const existsRel = (rel) => {
    const st = io.stat(path.join(distDir, rel));
    return !!(st && st.isFile());
  };
  if (gateway.file && !existsRel(gateway.file)) addBroken("gatewayEntry", gateway.file, "missing_file");
  for (const [name, sg] of Object.entries(subgraphs)) {
    if (sg.bundle && !existsRel(sg.bundle)) addBroken(name, sg.bundle, "missing_file");
    if (sg.schema && !existsRel(sg.schema)) addBroken(name, sg.schema, "missing_file");
    for (const imp of sg.imports || []) {
      if (!allKeys.has(imp)) addBroken(name, imp, "missing_key");
    }
    if (sg.schema && existsRel(sg.schema)) {
      const buf = io.read(path.join(distDir, sg.schema));
      if (buf) {
        for (const line of buf.toString("utf8").split("\n")) {
          const m = /^\s*#\s*@requires-subgraph:\s*(\S+)/.exec(line);
          if (m && !sgNames.has(m[1])) addBroken(name, m[1], "missing_subgraph");
        }
      }
    }
  }
  for (const [k, ch] of Object.entries(sharedChunks)) {
    if (ch.file && !existsRel(ch.file)) addBroken(k, ch.file, "missing_file");
    for (const imp of ch.imports || []) {
      if (!allKeys.has(imp)) addBroken(k, imp, "missing_key");
    }
  }
  const brokenRefs = [...brokenMap.values()].sort(
    (a, b) => cmpStr(a.entry, b.entry) || cmpStr(a.ref, b.ref) || cmpStr(a.reason, b.reason)
  );

  // SRI 校验
  const sriMap = new Map();
  const addSri = (entry, file, reason) => {
    sriMap.set(entry + "\u0000" + file + "\u0000" + reason, { entry, file, reason });
  };
  const checkEntry = (entry, file, integrity, strongRequired) => {
    if (file && typeof integrity === "string" && SRI_FULL_RE.test(integrity)) {
      const dash = integrity.indexOf("-");
      const actual = io.digest(path.join(distDir, file), integrity.slice(0, dash));
      if (actual !== null && actual !== integrity.slice(dash + 1)) addSri(entry, file, "mismatch");
    }
    if (strongRequired && !(typeof integrity === "string" && SRI_STRONG_RE.test(integrity))) {
      addSri(entry, file || null, "weak_or_missing_sri");
    }
  };
  checkEntry("gatewayEntry", gateway.file, gateway.integrity, true);
  for (const [name, sg] of Object.entries(subgraphs)) checkEntry(name, sg.bundle, sg.integrity, true);
  for (const [k, ch] of Object.entries(sharedChunks)) {
    checkEntry(k, ch.file, ch.integrity, ch.isCritical === true);
  }
  const sriFailures = [...sriMap.values()].sort(
    (a, b) => cmpStr(a.entry, b.entry) || cmpStr(a.reason, b.reason) || cmpStr(a.file || "", b.file || "")
  );

  // 模块间循环引用
  const adj = new Map();
  for (const k of allKeys) adj.set(k, new Set());
  for (const [name, sg] of Object.entries(subgraphs)) {
    for (const imp of sg.imports || []) if (allKeys.has(imp)) adj.get(name).add(imp);
  }
  for (const [k, ch] of Object.entries(sharedChunks)) {
    for (const imp of ch.imports || []) if (allKeys.has(imp)) adj.get(k).add(imp);
  }
  const importCycles = collectCycles([...allKeys], adj);

  // 凭据溯源
  const secretFindings = scanSecrets(distDir, io);

  return {
    ok: true,
    orphan_assets: orphanAssets,
    broken_refs: brokenRefs,
    sri_failures: sriFailures,
    import_cycles: importCycles,
    secret_findings: secretFindings,
  };
}

// 同一目录内容未变化时的整结果备忘（指纹：清单与目录的 mtime/size）
const auditMemo = new Map();

function auditDist(distDir, io) {
  if (io) return auditDistImpl(distDir, io); // 注入 IO 时不走备忘（测试/嵌入场景）
  const key = path.resolve(distDir);
  let fp = "";
  try {
    const st = fs.statSync(path.join(key, "federation-manifest.json"));
    fp = "m" + st.mtimeMs + ":" + st.size;
  } catch {
    fp = "m?";
  }
  try {
    const st = fs.statSync(path.join(key, "assets"));
    fp += "|a" + st.mtimeMs;
  } catch {
    fp += "|a?";
  }
  try {
    const st = fs.statSync(key);
    fp += "|d" + st.mtimeMs;
  } catch {
    fp += "|d?";
  }
  const hit = auditMemo.get(key);
  if (hit && hit.fp === fp) return hit.result;
  const result = auditDistImpl(key, makeIo());
  auditMemo.set(key, { fp, result });
  return result;
}

// === CORE END ===

function runBench() {
  const t0 = performance.now();
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "gqlshield-bench-"));
  try {
    const batch = [];
    for (let i = 0; i < 4; i++) {
      const fields = [];
      for (let j = 0; j < 20; j++) fields.push(`a${j}: item(id: "${j}") { id name }`);
      batch.push(`query Q${i} { ${fields.join(" ")} bad: __schema { types { name } } }`);
    }
    const cleaned = cleanPayload({ batch, maxDepth: 4, maxAliases: 8, maxBatch: 4 });
    for (let r = 0; r < 60; r++) cleanPayload({ batch, maxDepth: 4, maxAliases: 8, maxBatch: 4 });

    const assetsDir = path.join(dir, "assets");
    fs.mkdirSync(assetsDir, { recursive: true });
    const sharedChunks = {};
    for (let i = 0; i < 420; i++) {
      const f = `assets/s${i}.js`;
      const body = `export const s=${i};\n`;
      fs.writeFileSync(path.join(dir, f), body);
      sharedChunks[`sc_${i}`] = {
        file: f,
        isCritical: i < 4,
        imports: i < 3 ? [`sc_${(i + 1) % 3}`] : (i % 6 === 0 ? [`missing_${i}`] : []),
        integrity: "sha384-" + crypto.createHash("sha384").update(body).digest("base64"),
      };
    }
    const gwBody = "export const gw=1;\n";
    fs.writeFileSync(path.join(dir, "assets/gw.js"), gwBody);
    fs.writeFileSync(path.join(dir, "assets/stray.gql"), "type Stray { id: ID }\n");
    fs.writeFileSync(
      path.join(dir, "federation-manifest.json"),
      JSON.stringify({
        gatewayEntry: {
          file: "assets/gw.js",
          integrity: "sha384-" + crypto.createHash("sha384").update(gwBody).digest("base64"),
        },
        subgraphs: {},
        sharedChunks,
      })
    );
    let audited = null;
    for (let r = 0; r < 180; r++) audited = auditDist(dir);
    const seconds = (performance.now() - t0) / 1000;
    return {
      ok: true,
      queries: cleaned.queries.length,
      orphans: audited.orphan_assets.length,
      cycles: audited.import_cycles.length,
      broken: audited.broken_refs.length,
      seconds,
      max_rss: process.memoryUsage().rss,
    };
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
}

/* ---------------- CLI ---------------- */
function main() {
  const [cmd, target] = process.argv.slice(2);
  if (cmd === "clean" && target) {
    console.log(JSON.stringify(cleanPayload(JSON.parse(fs.readFileSync(target, "utf8")))));
  } else if (cmd === "audit" && target) {
    console.log(JSON.stringify(auditDist(target)));
  } else if (cmd === "bench") {
    console.log(JSON.stringify(runBench()));
  } else {
    console.error("usage: node gqlshield.mjs <clean|audit|bench> [path]");
    process.exit(2);
  }
}

const invokedAsScript =
  typeof process !== "undefined" &&
  process.argv[1] &&
  import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href;
if (invokedAsScript) main();

export { cleanPayload, auditDist, runBench };
