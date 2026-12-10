import fs from "node:fs";
import { performance } from "node:perf_hooks";

function normWs(s) {
  return s.replace(/\s+/g, " ").trim();
}

function implicitRole(node) {
  const a = node.attrs || {};
  switch (node.tag) {
    case "button": return "button";
    case "a": return a.href !== undefined ? "link" : "generic";
    case "img": return a.alt === "" ? "presentation" : "img";
    case "input": return a.type === "checkbox" ? "checkbox" : "textbox";
    case "select": return "combobox";
    case "table": return "table";
    case "tr": return "row";
    case "td": return "cell";
    case "th": return "columnheader";
    case "ul":
    case "ol": return "list";
    case "li": return "listitem";
    case "h1": case "h2": case "h3": case "h4": case "h5": case "h6": return "heading";
    default: return "generic";
  }
}

class AccEngine {
  constructor() {
    this.rootId = null;
    this.nodes = new Map();
    this.stats = { name_computes: 0, focus_rebuilds: 0 };
  }

  load(doc) {
    this.rootId = doc.root;
    this.nodes.clear();
    for (const [id, raw] of Object.entries(doc.nodes)) {
      this.nodes.set(id, {
        id,
        tag: (raw.tag || "div").toLowerCase(),
        attrs: raw.attrs ? { ...raw.attrs } : {},
        style: raw.style ? { ...raw.style } : {},
        inert: Boolean(raw.inert),
        text: raw.text ?? "",
        children: Array.isArray(raw.children) ? [...raw.children] : [],
        shadowRoot: raw.shadowRoot || null,
      });
    }
  }

  _findByDomId(domId) {
    for (const n of this.nodes.values()) {
      if (n.attrs.id === domId) return n;
    }
    return null;
  }

  _isHidden(n) {
    return Boolean(n.attrs.hidden || n.style.display === "none" || n.attrs["aria-hidden"] === "true");
  }

  computeRole(nid) {
    const n = this.nodes.get(nid);
    if (!n) return "generic";
    if (n.attrs.role) {
      const r = String(n.attrs.role).trim().toLowerCase().split(/\s+/)[0];
      if (r === "presentation") return "none";
      return r;
    }
    return implicitRole(n);
  }

  computeName(nid, depth = 0) {
    this.stats.name_computes += 1;
    if (depth > 8) return "";
    const n = this.nodes.get(nid);
    if (!n || this._isHidden(n)) return "";
    if (n.tag === "#text") return n.text || "";

    // Bug: allows chained aria-labelledby, misses hidden traversal exception & scope isolation
    if (n.attrs["aria-labelledby"]) {
      const parts = [];
      for (const ref of String(n.attrs["aria-labelledby"]).trim().split(/\s+/)) {
        const target = this._findByDomId(ref);
        if (target) {
          const s = this.computeName(target.id, depth + 1);
          if (s) parts.push(s);
        }
      }
      if (parts.length) return normWs(parts.join(" "));
    }

    if (n.attrs["aria-label"]) {
      return normWs(String(n.attrs["aria-label"]));
    }

    if (n.tag === "img" && n.attrs.alt) {
      return normWs(String(n.attrs.alt));
    }

    // Simple text collection without flat tree / pseudo-elements / embedded controls
    const parts = [];
    for (const cid of n.children) {
      const s = this.computeName(cid, depth + 1);
      if (s) parts.push(s);
    }
    if (parts.length) return normWs(parts.join(" "));
    return normWs(String(n.attrs.title || ""));
  }

  computeFocusOrder() {
    this.stats.focus_rebuilds += 1;
    const out = [];
    const walk = (nid) => {
      const n = this.nodes.get(nid);
      if (!n || this._isHidden(n)) return;
      const ti = n.attrs.tabindex !== undefined ? Number(n.attrs.tabindex) : null;
      const focusable = (ti !== null && ti >= 0) || ["button", "input", "select", "textarea"].includes(n.tag) || (n.tag === "a" && n.attrs.href);
      if (focusable && !n.attrs.disabled) out.push(nid);
      for (const cid of n.children) walk(cid);
    };
    if (this.rootId) walk(this.rootId);
    return out;
  }

  applyOp(op) {
    switch (op.op) {
      case "LOAD":
        this.load(op.doc);
        return null;
      case "SET_ATTR": {
        const n = this.nodes.get(op.id);
        if (n) {
          if (op.value === null || op.value === undefined) delete n.attrs[op.key];
          else n.attrs[op.key] = op.value;
        }
        return null;
      }
      case "SET_STYLE": {
        const n = this.nodes.get(op.id);
        if (n) {
          if (op.value === null || op.value === undefined) delete n.style[op.key];
          else n.style[op.key] = op.value;
        }
        return null;
      }
      case "SET_TEXT": {
        const n = this.nodes.get(op.id);
        if (n) n.text = op.text ?? "";
        return null;
      }
      case "SET_VALUE": {
        const n = this.nodes.get(op.id);
        if (n) n.attrs.value = op.value ?? "";
        return null;
      }
      case "SET_INERT": {
        const n = this.nodes.get(op.id);
        if (n) n.inert = Boolean(op.inert);
        return null;
      }
      case "NAME":
        return { op: "name", id: op.id, name: this.computeName(op.id) };
      case "ROLE":
        return { op: "role", id: op.id, role: this.computeRole(op.id) };
      case "FOCUS":
        return { op: "focus", order: this.computeFocusOrder() };
      case "STATS":
        return {
          op: "stats",
          nodes: this.nodes.size,
          name_computes: this.stats.name_computes,
          focus_rebuilds: this.stats.focus_rebuilds,
        };
      default:
        throw new Error(`Unknown op: ${op.op}`);
    }
  }
}

function buildBenchDoc(groupCount = 1200) {
  const nodes = {};
  const rootKids = [];
  for (let g = 0; g < groupCount; g++) {
    const hostId = `w${g}`, btnId = `b${g}`, txtId = `t${g}`, tipId = `h${g}`, tipTxt = `ht${g}`, inpId = `i${g}`;
    const sWrap = `sw${g}`, sSlot = `sl${g}`, sClose = `sc${g}`, sCloseTxt = `sct${g}`;
    rootKids.push(hostId);
    nodes[hostId] = { id: hostId, tag: "div", attrs: { id: `host_${g}`, tabindex: g % 7 === 0 ? "0" : undefined }, children: [btnId, tipId, inpId], shadowRoot: { mode: "open", delegatesFocus: g % 3 === 0, children: [sWrap] } };
    nodes[sWrap] = { id: sWrap, tag: "section", attrs: {}, children: [sSlot, sClose] };
    nodes[sSlot] = { id: sSlot, tag: "slot", attrs: { name: "" }, children: [] };
    nodes[sClose] = { id: sClose, tag: "button", attrs: { tabindex: "0" }, children: [sCloseTxt] };
    nodes[sCloseTxt] = { id: sCloseTxt, tag: "#text", text: `Close ${g}` };
    nodes[btnId] = { id: btnId, tag: "button", attrs: { "aria-labelledby": `lbl_${g} tip_${g}` }, children: [txtId] };
    nodes[txtId] = { id: txtId, tag: "#text", text: `Item ${g}` };
    nodes[tipId] = { id: tipId, tag: "span", attrs: { id: `tip_${g}`, hidden: true }, children: [tipTxt] };
    nodes[tipTxt] = { id: tipTxt, tag: "#text", text: `Hint ${g}` };
    nodes[inpId] = { id: inpId, tag: "input", attrs: { id: `lbl_${g}`, type: "text", value: `V${g}` }, children: [] };
  }
  nodes.root = { id: "root", tag: "main", attrs: {}, children: rootKids };
  return { root: "root", nodes };
}

function runBench() {
  const t0 = performance.now();
  const eng = new AccEngine();
  const groupCount = 1200;
  eng.load(buildBenchDoc(groupCount));
  let checksum = 0;
  for (let g = 0; g < groupCount; g++) checksum = (checksum * 31 + eng.computeName(`b${g}`).length) >>> 0;
  const f0 = eng.computeFocusOrder();
  checksum = (checksum * 31 + f0.length) >>> 0;
  let muts = 0, queries = 0;
  for (let step = 0; step < 4000; step++) {
    const g = (step * 37) % groupCount;
    if (step % 2 === 0) { eng.applyOp({ op: "SET_VALUE", id: `i${g}`, value: `Val_${step}` }); muts++; }
    else { eng.applyOp({ op: "SET_TEXT", id: `ht${g}`, text: `Note_${step}` }); muts++; }
    for (let k = 0; k < 4; k++) {
      const gg = (g + k) % groupCount;
      const nm = eng.computeName(`b${gg}`);
      checksum = (checksum * 31 + nm.length + (nm.charCodeAt(0) || 0)) >>> 0;
      queries++;
    }
    const fo = eng.computeFocusOrder();
    checksum = (checksum * 31 + fo.length) >>> 0;
  }
  const elapsedMs = performance.now() - t0;
  console.log(JSON.stringify({ nodes: eng.nodes.size, mutations: muts, queries, name_computes: eng.stats.name_computes, focus_rebuilds: eng.stats.focus_rebuilds, focus_len: f0.length, checksum, elapsed_ms: Number(elapsedMs.toFixed(2)) }));
}

function main() {
  const args = process.argv.slice(2);
  if (args[0] === "bench") { runBench(); return; }
  if (args[0] === "run" && args[1]) {
    const lines = fs.readFileSync(args[1], "utf8").split(/\r?\n/).filter((l) => l.trim());
    const eng = new AccEngine();
    for (const line of lines) {
      const res = eng.applyOp(JSON.parse(line));
      if (res !== null) console.log(JSON.stringify(res));
    }
    return;
  }
  process.exit(1);
}

main();
