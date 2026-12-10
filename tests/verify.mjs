import { AccEngine, benchmark } from "../src/engine.mjs";

const print = globalThis.print ?? ((...args) => console.log(...args));
let passed = 0;
function eq(actual, expected, label) {
  const a = JSON.stringify(actual);
  const e = JSON.stringify(expected);
  if (a !== e) {
    print(`FAIL ${label}\n  expected: ${e}\n  actual:   ${a}`);
    globalThis.__failed = true;
  } else {
    passed++;
    print(`ok ${label}`);
  }
}
function ok(condition, label) {
  if (!condition) {
    print(`FAIL ${label}`);
    globalThis.__failed = true;
  } else {
    passed++;
    print(`ok ${label}`);
  }
}

function engine(input) {
  const e = new AccEngine();
  if (input && input.nodes) {
    e.load(input);
  } else {
    const rootNode = input.root;
    const nodes = { ...input };
    if (rootNode?.id && !nodes[rootNode.id]) nodes[rootNode.id] = rootNode;
    e.load({ root: rootNode?.id || "root", nodes });
  }
  return e;
}
function doc(nodes, root = "root") {
  return { root, nodes: { root: { id: "root", tag: "main", children: Object.keys(nodes).filter((k) => k !== "root") }, ...nodes } };
}

// Basic CLI example semantics.
{
  const e = engine({
    root: { id: "r", tag: "main", children: ["b1", "b2"] },
    b1: { id: "b1", tag: "button", attrs: { "aria-label": "Save" }, children: [] },
    b2: { id: "b2", tag: "button", children: ["t2"] },
    t2: { id: "t2", tag: "#text", text: "Cancel" },
  });
  eq(e.computeName("b1"), "Save", "basic aria-label");
  eq(e.computeName("b2"), "Cancel", "basic contents");
  eq(e.computeRole("b1"), "button", "basic role");
  eq(e.computeFocusOrder(), ["b1", "b2"], "basic focus");
}

// The CLI command boundary returns the documented response envelopes.
{
  const e = new AccEngine();
  const ops = [
    { op: "LOAD", doc: {
      root: "r",
      nodes: {
        r: { id: "r", tag: "main", children: ["b1", "b2"] },
        b1: { id: "b1", tag: "button", attrs: { "aria-label": "Save" }, children: [] },
        b2: { id: "b2", tag: "button", children: ["t2"] },
        t2: { id: "t2", tag: "#text", text: "Cancel" },
      },
    } },
    { op: "NAME", id: "b1" },
    { op: "ROLE", id: "b1" },
    { op: "FOCUS" },
    { op: "STATS" },
  ];
  const responses = [];
  for (const op of ops) {
    const response = e.applyOp(op);
    if (response !== null) responses.push(response);
  }
  eq(responses.slice(0, 3), [
    { op: "name", id: "b1", name: "Save" },
    { op: "role", id: "b1", role: "button" },
    { op: "focus", order: ["b1", "b2"] },
  ], "applyOp response envelopes");
  ok(responses[3].op === "stats" && responses[3].nodes === 4, "STATS envelope and node count");
}

// Direct aria-labelledby reaches a hidden target.
{
  const e = engine({
    root: { id: "root", tag: "main", children: ["inp", "desc"] },
    inp: { id: "inp", tag: "input", attrs: { id: "email", type: "email", "aria-labelledby": "desc" }, children: [] },
    desc: { id: "desc", tag: "p", attrs: { id: "desc", hidden: true }, children: ["dt"] },
    dt: { id: "dt", tag: "#text", text: "Email help" },
  });
  eq(e.computeName("inp"), "Email help", "hidden direct labelledby target");
}

// Chained aria-labelledby is not expanded; self reference terminates safely.
{
  const e = engine({
    root: { id: "root", tag: "main", children: ["chain", "self"] },
    chain: { id: "chain", tag: "button", attrs: { "aria-labelledby": "a" }, children: [] },
    a: { id: "a", tag: "span", attrs: { id: "a", "aria-labelledby": "b" }, children: ["at"] },
    at: { id: "at", tag: "#text", text: "A" },
    b: { id: "b", tag: "span", attrs: { id: "b" }, children: ["bt"] },
    bt: { id: "bt", tag: "#text", text: "B" },
    self: { id: "self", tag: "button", attrs: { id: "self", "aria-labelledby": "self" }, children: ["st"] },
    st: { id: "st", tag: "#text", text: "Self" },
  });
  eq(e.computeName("chain"), "A", "no chained labelledby expansion");
  eq(e.computeName("self"), "Self", "self labelledby falls through to contents");
}

// A self entry resumes normal precedence, including aria-label on the same node.
{
  const e = engine({
    root: { id: "root", tag: "main", children: ["selfInput"] },
    selfInput: {
      id: "selfInput", tag: "input",
      attrs: { id: "selfInput", type: "text", value: "Value", "aria-labelledby": "selfInput", "aria-label": "Self Label" },
      children: [],
    },
  });
  eq(e.computeName("selfInput"), "Self Label", "self reference does not force embedded value over aria-label");
}

// IDs are scoped to document versus shadow root.
{
  const e = engine({
    root: { id: "root", tag: "main", children: ["r", "host"] },
    r: { id: "r", tag: "button", attrs: { "aria-labelledby": "x" }, children: [] },
    x: { id: "x", tag: "span", attrs: { id: "x" }, children: ["xt"] },
    xt: { id: "xt", tag: "#text", text: "Doc X" },
    host: {
      id: "host", tag: "div", attrs: {},
      children: [],
      shadowRoot: { children: ["sx", "sb"] },
    },
    sx: { id: "sx", tag: "span", attrs: { id: "x" }, children: ["sxt"] },
    sxt: { id: "sxt", tag: "#text", text: "Shadow X" },
    sb: { id: "sb", tag: "button", attrs: { "aria-labelledby": "x" }, children: [] },
  });
  eq(e.computeName("r"), "Doc X", "document id scope");
  eq(e.computeName("sb"), "Shadow X", "shadow id scope");
}

// Embedded controls, selected options, ARIA values and pseudo text.
{
  const e = engine({
    root: { id: "root", tag: "main", children: ["lab1", "lab2", "lab3"] },
    lab1: {
      id: "lab1", tag: "label", style: { before: "[", after: "]" },
      children: ["lt1", "val", "lt2"],
    },
    lt1: { id: "lt1", tag: "#text", text: "Prefix" },
    val: { id: "val", tag: "input", attrs: { type: "text", value: "Ada" }, style: { before: "$" }, children: [] },
    lt2: { id: "lt2", tag: "#text", text: "Suffix" },
    lab2: {
      id: "lab2", tag: "label", children: ["l2t", "sel"],
    },
    l2t: { id: "l2t", tag: "#text", text: "Color: " },
    sel: { id: "sel", tag: "select", children: ["opt1", "opt2"] },
    opt1: { id: "opt1", tag: "option", attrs: {}, children: ["o1t"] },
    o1t: { id: "o1t", tag: "#text", text: "Red" },
    opt2: { id: "opt2", tag: "option", attrs: { selected: true }, children: ["o2t"] },
    o2t: { id: "o2t", tag: "#text", text: "Blue" },
    lab3: { id: "lab3", tag: "label", children: ["sp"] },
    sp: {
      id: "sp", tag: "div", attrs: { role: "spinbutton", "aria-valuetext": "42 degrees", "aria-valuenow": "42" },
      children: [],
    },
  });
  eq(e.computeName("lab1"), "[Prefix$AdaSuffix]", "inline embedded value, control pseudo and wrapper pseudo without inserted spaces");
  eq(e.computeName("lab2"), "Color: Blue", "selected select option value");
  eq(e.computeName("lab3"), "42 degrees", "spinbutton aria-valuetext");
}

// Block boundaries introduce normalized spaces.
{
  const e = engine({
    root: { id: "root", tag: "main", children: ["b"] },
    b: { id: "b", tag: "button", children: ["beforeText", "d1", "inline", "d2"] },
    beforeText: { id: "beforeText", tag: "#text", text: "Start" },
    d1: { id: "d1", tag: "div", children: ["d1t"] },
    d1t: { id: "d1t", tag: "#text", text: "Line1" },
    inline: { id: "inline", tag: "span", children: ["it"] },
    it: { id: "it", tag: "#text", text: "Middle" },
    d2: { id: "d2", tag: "p", style: { display: "block" }, children: ["d2t"] },
    d2t: { id: "d2t", tag: "#text", text: "Line2" },
  });
  eq(e.computeName("b"), "Start Line1 Middle Line2", "block separators and inline concatenation");
}

// visibility:visible can restore a nested subtree; display:none cannot.
{
  const e = engine({
    root: { id: "root", tag: "main", children: ["visButton", "displayButton"] },
    visButton: { id: "visButton", tag: "button", children: ["hiddenVis"] },
    hiddenVis: {
      id: "hiddenVis", tag: "span", style: { visibility: "hidden" },
      children: ["hiddenText", "visibleVis"],
    },
    hiddenText: { id: "hiddenText", tag: "#text", text: "Hidden text" },
    visibleVis: {
      id: "visibleVis", tag: "span", style: { visibility: "visible" },
      children: ["visibleText"],
    },
    visibleText: { id: "visibleText", tag: "#text", text: "Visible text" },
    displayButton: { id: "displayButton", tag: "button", children: ["displayNone"] },
    displayNone: {
      id: "displayNone", tag: "div", style: { display: "none" },
      children: ["displayVisible"],
    },
    displayVisible: {
      id: "displayVisible", tag: "span", style: { visibility: "visible" },
      children: ["displayText"],
    },
    displayText: { id: "displayText", tag: "#text", text: "Cannot appear" },
  });
  eq(e.computeName("visButton"), "Visible text", "nested visibility:visible overrides ancestor hidden");
  eq(e.computeName("displayButton"), "", "visibility:visible cannot override display:none");
}

// Presentational role conflict resolution.
{
  const e = engine({
    root: { id: "root", tag: "main", children: ["pb", "pl", "pg", "pt", "pn", "tbl", "ul", "liok"] },
    pb: { id: "pb", tag: "button", attrs: { role: "presentation" }, children: [] },
    pl: { id: "pl", tag: "a", attrs: { href: "#", role: "none" }, children: [] },
    pg: { id: "pg", tag: "div", attrs: { role: "presentation", "aria-label": "Global" }, children: [] },
    pt: { id: "pt", tag: "div", attrs: { role: "none", tabindex: "-1" }, children: [] },
    pn: { id: "pn", tag: "div", attrs: { role: "presentation" }, children: [] },
    tbl: {
      id: "tbl", tag: "table", attrs: { role: "presentation" },
      children: ["tr", "outerTd", "nestedTable"],
    },
    tr: { id: "tr", tag: "tr", children: ["td"] },
    td: { id: "td", tag: "td", children: ["tdt"] },
    tdt: { id: "tdt", tag: "#text", text: "Cell" },
    outerTd: { id: "outerTd", tag: "td", attrs: {}, children: [] },
    nestedTable: {
      id: "nestedTable", tag: "table", children: ["ntr"],
    },
    ntr: { id: "ntr", tag: "tr", children: ["ntd"] },
    ntd: { id: "ntd", tag: "td", children: [] },
    ul: { id: "ul", tag: "ul", attrs: { role: "none" }, children: ["li1", "li2"] },
    li1: { id: "li1", tag: "li", children: [] },
    li2: { id: "li2", tag: "li", attrs: { tabindex: "0" }, children: [] },
    liok: { id: "liok", tag: "li", attrs: {}, children: [] },
  });
  eq(e.computeRole("pb"), "button", "presentation on focusable button restores button");
  eq(e.computeRole("pl"), "link", "none on focusable link restores link");
  eq(e.computeRole("pg"), "generic", "presentation with global aria restores implicit generic");
  eq(e.computeRole("pt"), "generic", "presentation with integer tabindex restores implicit generic");
  eq(e.computeRole("pn"), "none", "presentation without conflict stays none");
  eq(e.computeRole("tbl"), "none", "table presentation resolves none");
  eq(e.computeRole("tr"), "none", "owned row cascades none");
  eq(e.computeRole("td"), "none", "owned cell cascades none");
  eq(e.computeRole("outerTd"), "none", "direct table cell cascades none");
  eq(e.computeRole("nestedTable"), "table", "nested table stops outer cascade");
  eq(e.computeRole("ntd"), "cell", "nested table cell keeps native role");
  eq(e.computeRole("ul"), "none", "list presentation resolves none");
  eq(e.computeRole("li1"), "none", "owned list item cascades none");
  eq(e.computeRole("li2"), "listitem", "list item with tabindex conflicts");
  eq(e.computeRole("liok"), "listitem", "ordinary list item keeps role");
}

// Focus scope and shadow host branch ordering.
function focusCase(attrs, shadowDelegates, hostTabindex, extra = []) {
  const nodes = {
    root: { id: "root", tag: "main", children: ["h", "outside", ...extra.map((x) => x.id)] },
    h: {
      id: "h", tag: "div", attrs: { ...(hostTabindex === undefined ? {} : { tabindex: hostTabindex }), ...attrs },
      children: [],
      shadowRoot: { delegatesFocus: shadowDelegates, children: ["sb"] },
    },
    sb: { id: "sb", tag: "button", children: ["sbt"] },
    sbt: { id: "sbt", tag: "#text", text: "Shadow" },
    outside: { id: "outside", tag: "button", children: ["ot"] },
    ot: { id: "ot", tag: "#text", text: "Outside" },
  };
  for (const x of extra) nodes[x.id] = x;
  return engine({ root: "root", nodes });
}
eq(focusCase({}, false, "0").computeFocusOrder(), ["h", "sb", "outside"], "host tabindex0 non-delegating emits host then shadow");
eq(focusCase({}, true, "0").computeFocusOrder(), ["sb", "outside"], "host tabindex0 delegating skips host");
eq(focusCase({}, false, undefined).computeFocusOrder(), ["sb", "outside"], "host no tabindex emits shadow at zero position");
eq(focusCase({}, true, "-1").computeFocusOrder(), ["outside"], "negative delegating host suppresses shadow");
eq(focusCase({}, false, "-1").computeFocusOrder(), ["sb", "outside"], "negative non-delegating host emits shadow");

// Positive tabindex sorting inside a scope.
{
  const e = engine({
    root: { id: "root", tag: "main", children: ["host", "pos2", "zero"] },
    host: {
      id: "host", tag: "div", attrs: { tabindex: "1" },
      children: [], shadowRoot: { delegatesFocus: false, children: ["sh"] },
    },
    sh: { id: "sh", tag: "button", attrs: { tabindex: "2" }, children: [] },
    pos2: { id: "pos2", tag: "button", attrs: { tabindex: "2" }, children: [] },
    zero: { id: "zero", tag: "button", children: [] },
  });
  eq(e.computeFocusOrder(), ["host", "sh", "pos2", "zero"], "scope tabindex grouping and shadow block");
}

// Slotted control projected into an inert flat subtree is excluded.
{
  const e = engine({
    root: { id: "root", tag: "main", children: ["h", "ok"] },
    h: {
      id: "h", tag: "div", attrs: {}, children: ["light"],
      shadowRoot: { children: ["wrap", "slot"] },
    },
    wrap: { id: "wrap", tag: "div", inert: true, children: ["slot"] },
    slot: { id: "slot", tag: "slot", attrs: { name: "" }, children: [] },
    light: { id: "light", tag: "input", attrs: { type: "text" }, children: [] },
    ok: { id: "ok", tag: "button", children: [] },
  });
  eq(e.computeFocusOrder(), ["ok"], "slotted control in inert area excluded");
}

// ContentEditable regions are natively focusable.
{
  const e = engine({
    root: { id: "root", tag: "main", children: ["editable", "locked"] },
    editable: { id: "editable", tag: "div", attrs: { contenteditable: "true" }, children: [] },
    locked: { id: "locked", tag: "div", attrs: { contenteditable: "false" }, children: [] },
  });
  eq(e.computeFocusOrder(), ["editable"], "contenteditable focusability");
  eq(e.computeRole("editable"), "generic", "contenteditable implicit role remains generic without explicit role");
}

// Targeted value/text invalidation and stable focus cache.
{
  const e = engine({
    root: { id: "root", tag: "main", children: ["b"] },
    b: { id: "b", tag: "button", attrs: { "aria-labelledby": "i d" }, children: [] },
    i: { id: "i", tag: "input", attrs: { id: "i", type: "text", value: "old" }, children: [] },
    d: { id: "d", tag: "span", attrs: { id: "d", hidden: true }, children: ["dt"] },
    dt: { id: "dt", tag: "#text", text: "desc" },
  });
  eq(e.computeName("b"), "old desc", "initial referenced value and hidden text");
  const firstFocus = e.computeFocusOrder();
  eq(e.stats.focus_rebuilds, 1, "first focus builds once");
  e.applyOp({ op: "SET_VALUE", id: "i", value: "new" });
  eq(e.computeName("b"), "new desc", "value mutation invalidates dependent name");
  e.applyOp({ op: "SET_TEXT", id: "dt", text: "updated" });
  eq(e.computeName("b"), "new updated", "text mutation invalidates dependent name");
  eq(e.computeFocusOrder(), firstFocus, "value/text mutation does not rebuild focus");
  eq(e.stats.focus_rebuilds, 1, "focus cache remains warm");
}

// Built-in stress benchmark runs and stays structurally sane.
{
  const result = benchmark();
  print(`benchmark ${JSON.stringify(result)}`);
  ok(result.nodes === 12001, "bench node count");
  ok(result.mutations === 4000 && result.queries === 16000, "bench workload counts");
  ok(result.focus_rebuilds === 1, "bench focus is cached across value/text mutations");
  ok(result.elapsed_ms < 1200, `benchmark under 1.2s in JSC (got ${result.elapsed_ms}ms; Node target is stricter runtime)`);
}

print(`\n${passed} assertions passed`);
if (globalThis.__failed) {
  print("VERIFY_FAILED");
  throw new Error("verification failed");
}
print("VERIFY_OK");
