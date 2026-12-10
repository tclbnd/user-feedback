// Zero-dependency implementation of the accname document model.
export const NEUTRAL_STATE = Object.freeze({
  displayNone: false,
  ariaHidden: false,
  visHidden: false,
  inert: false,
});

const BLOCK_TAGS = new Set([
  "div", "p", "section", "article", "header", "footer", "main", "nav",
  "aside", "ul", "ol", "li", "table", "tr", "td", "th", "h1", "h2", "h3",
  "h4", "h5", "h6", "br", "hr", "fieldset", "legend", "caption",
]);

const TEXT_INPUT_TYPES = new Set([
  "", "text", "search", "email", "password", "tel", "url", "number",
  "date", "time", "datetime-local", "month", "week",
]);

const GLOBAL_ARIA = new Set([
  "aria-label", "aria-labelledby", "aria-describedby", "aria-live",
  "aria-roledescription", "aria-atomic", "aria-busy", "aria-controls",
  "aria-current", "aria-details", "aria-errormessage", "aria-flowto",
  "aria-haspopup", "aria-invalid", "aria-keyshortcuts", "aria-owns",
  "aria-relevant",
]);

const ARIA_ROLES = new Set([
  "alert", "alertdialog", "application", "article", "banner", "blockquote",
  "button", "caption", "cell", "checkbox", "code", "columnheader",
  "combobox", "comment", "complementary", "contentinfo", "definition",
  "deletion", "dialog", "directory", "document", "feed", "figure", "form",
  "generic", "grid", "gridcell", "group", "heading", "img", "insertion",
  "landmark", "link", "list", "listbox", "listitem", "log", "main",
  "marquee", "math", "menu", "menubar", "menuitem", "menuitemcheckbox",
  "menuitemradio", "meter", "navigation", "none", "note", "option",
  "presentation", "progressbar", "radio", "radiogroup", "region", "row",
  "rowgroup", "rowheader", "scrollbar", "search", "searchbox", "separator",
  "slider", "spinbutton", "status", "strong", "subscript", "superscript",
  "switch", "tab", "table", "tablist", "tabpanel", "term", "textbox",
  "time", "timer", "tooltip", "tree", "treegrid", "treeitem",
]);

const NAME_CONTENT_ROLES = new Set([
  "button", "link", "menuitem", "tab", "checkbox", "radio", "option",
  "heading", "cell", "columnheader", "rowheader", "tooltip", "treeitem",
  "switch", "label", "legend", "caption", "summary",
]);

export function normWs(value) {
  return String(value ?? "").replace(/\s+/g, " ").trim();
}

function attrValue(node, key) {
  const value = node?.attrs?.[key];
  return value === undefined || value === null ? null : value;
}

function attrString(node, key) {
  const value = attrValue(node, key);
  return value === null ? null : String(value);
}

function hasAttr(node, key) {
  const value = attrValue(node, key);
  return value !== null && value !== false;
}

export function parseTabindex(value) {
  if (value === undefined || value === null) return null;
  if (typeof value === "number") return Number.isInteger(value) ? value : null;
  const text = String(value).trim();
  return /^-?\d+$/.test(text) ? Number(text) : null;
}

function firstRoleToken(node) {
  const raw = attrString(node, "role");
  if (!raw) return null;
  for (const token of raw.trim().split(/\s+/)) {
    const role = token.toLowerCase();
    if (ARIA_ROLES.has(role)) return role;
  }
  return null;
}

export function implicitRole(node) {
  const tag = node.tag;
  const a = node.attrs || {};
  switch (tag) {
    case "button": return "button";
    case "a": return a.href !== undefined && a.href !== null ? "link" : "generic";
    case "area": return a.href !== undefined && a.href !== null ? "link" : "generic";
    case "img": return attrString(node, "alt") === "" ? "presentation" : "img";
    case "input": {
      const type = (attrString(node, "type") || "text").toLowerCase();
      if (type === "checkbox") return "checkbox";
      if (type === "radio") return "radio";
      if (type === "range") return "slider";
      if (type === "number") return "spinbutton";
      if (type === "button" || type === "submit" || type === "reset") return "button";
      if (type === "hidden") return "generic";
      return "textbox";
    }
    case "select":
      return a.multiple !== undefined || a.size !== undefined ? "listbox" : "combobox";
    case "textarea": return "textbox";
    case "table": return "table";
    case "tr": return "row";
    case "td": return "cell";
    case "th":
      return (attrString(node, "scope") || "").toLowerCase() === "row"
        ? "rowheader" : "columnheader";
    case "ul":
    case "ol": return "list";
    case "li": return "listitem";
    case "h1": case "h2": case "h3": case "h4": case "h5": case "h6":
      return "heading";
    case "label": return "label";
    case "legend": return "legend";
    case "caption": return "caption";
    case "summary": return "summary";
    case "option": return "option";
    case "nav": return "navigation";
    case "main": return "main";
    case "header": return "banner";
    case "footer": return "contentinfo";
    case "aside": return "complementary";
    case "section":
      return attrString(node, "aria-label") || attrString(node, "aria-labelledby")
        ? "region" : "generic";
    case "form": return "form";
    case "dialog": return "dialog";
    default: return "generic";
  }
}

export class AccEngine {
  constructor() {
    this.rootId = null;
    this.nodes = new Map();
    this.scopes = new Map();
    this.scopeOf = new Map();
    this.idIndexes = new Map();
    this.parentOf = new Map();
    this.labelByFor = new Map();
    this.nameCache = new Map();
    this.nameDependents = new Map();
    this.flatModel = null;
    this.focusCache = null;
    this.stats = { name_computes: 0, focus_rebuilds: 0 };
  }

  load(doc) {
    this.rootId = doc.root;
    this.nodes.clear();
    for (const [id, raw] of Object.entries(doc.nodes || {})) {
      this.nodes.set(id, {
        id,
        tag: (raw.tag || "div").toLowerCase(),
        attrs: raw.attrs ? { ...raw.attrs } : {},
        style: raw.style ? { ...raw.style } : {},
        inert: Boolean(raw.inert),
        text: raw.text ?? "",
        children: Array.isArray(raw.children) ? [...raw.children] : [],
        shadowRoot: raw.shadowRoot
          ? {
              ...raw.shadowRoot,
              children: Array.isArray(raw.shadowRoot.children)
                ? [...raw.shadowRoot.children] : [],
            }
          : null,
      });
    }
    this.nameCache.clear();
    this.nameDependents.clear();
    this.buildIndexes();
    this.flatModel = null;
    this.focusCache = null;
  }

  buildIndexes() {
    this.scopes.clear();
    this.scopeOf.clear();
    this.idIndexes.clear();
    this.parentOf.clear();
    this.labelByFor.clear();

    const documentScope = { id: "doc", hostId: null, rootIds: [this.rootId] };
    this.scopes.set("doc", documentScope);
    const scopeQueue = [documentScope];

    while (scopeQueue.length) {
      const scope = scopeQueue.shift();
      const idIndex = new Map();
      const labelsByFor = new Map();
      this.idIndexes.set(scope.id, idIndex);
      this.labelByFor.set(scope.id, labelsByFor);

      const queue = scope.rootIds.map((id) => ({ id, parent: null }));
      let head = 0;
      while (head < queue.length) {
        const { id, parent } = queue[head++];
        const node = this.nodes.get(id);
        if (!node) continue;

        if (!this.scopeOf.has(id)) this.scopeOf.set(id, scope.id);
        if (parent !== null && parent !== undefined) this.parentOf.set(id, parent);

        if (node.attrs.id !== undefined && node.attrs.id !== null) {
          const domId = String(node.attrs.id);
          if (!idIndex.has(domId)) idIndex.set(domId, node.id);
        }

        if (node.tag === "label") {
          const forId = attrString(node, "for");
          if (forId !== null) {
            if (!labelsByFor.has(forId)) labelsByFor.set(forId, []);
            labelsByFor.get(forId).push(node.id);
          }
        }

        for (const childId of node.children) queue.push({ id: childId, parent: node.id });

        if (node.shadowRoot) {
          const scopeId = `shadow:${node.id}`;
          if (!this.scopes.has(scopeId)) {
            const childScope = {
              id: scopeId,
              hostId: node.id,
              rootIds: node.shadowRoot.children || [],
            };
            this.scopes.set(scopeId, childScope);
            scopeQueue.push(childScope);
          }
        }
      }
    }

    // The JSON node map is sometimes used as a flat ID registry in compact
    // fixtures.  Real documents are reachable from root/shadow roots; keep
    // unreachable IDs resolvable in the document scope without merging shadow
    // indexes.
    const docIndex = this.idIndexes.get("doc");
    const docLabelsByFor = this.labelByFor.get("doc");
    for (const node of this.nodes.values()) {
      if (this.scopeOf.has(node.id)) continue;
      this.scopeOf.set(node.id, "doc");
      if (node.attrs.id !== undefined && node.attrs.id !== null) {
        const domId = String(node.attrs.id);
        if (docIndex && !docIndex.has(domId)) docIndex.set(domId, node.id);
      }
      if (node.tag === "label") {
        const forId = attrString(node, "for");
        if (forId !== null && docLabelsByFor) {
          if (!docLabelsByFor.has(forId)) docLabelsByFor.set(forId, []);
          docLabelsByFor.get(forId).push(node.id);
        }
      }
    }
  }

  invalidateNameNode(nodeId) {
    const roots = this.nameDependents.get(nodeId);
    if (!roots || roots.size === 0) return;
    for (const rootId of [...roots]) {
      const entry = this.nameCache.get(rootId);
      if (entry) {
        for (const dep of entry.deps) this.nameDependents.get(dep)?.delete(rootId);
        this.nameCache.delete(rootId);
      }
    }
    this.nameDependents.delete(nodeId);
  }

  clearNameCache() {
    this.nameCache.clear();
    this.nameDependents.clear();
  }

  markFlatDirty() {
    this.flatModel = null;
    this.focusCache = null;
  }

  effectiveState(node, parent = NEUTRAL_STATE) {
    const a = node.attrs || {};
    const style = node.style || {};
    const hiddenPresent = a.hidden !== undefined && a.hidden !== null && a.hidden !== false;
    const displayNone =
      parent.displayNone || hiddenPresent ||
      String(style.display ?? "").trim().toLowerCase() === "none";

    const ariaHiddenValue = a["aria-hidden"];
    const ariaHidden =
      parent.ariaHidden || ariaHiddenValue === true ||
      String(ariaHiddenValue ?? "").trim().toLowerCase() === "true";

    let visHidden = parent.visHidden;
    const visibility = style.visibility === undefined
      ? null : String(style.visibility).trim().toLowerCase();
    if (visibility === "visible") visHidden = false;
    else if (visibility === "hidden") visHidden = true;

    const inertAttr = a.inert;
    const inert =
      parent.inert || node.inert === true || inertAttr === true ||
      inertAttr === "" || String(inertAttr ?? "").trim().toLowerCase() === "true";

    return { displayNone, ariaHidden, visHidden, inert };
  }

  isHardHiddenState(state) {
    return Boolean(state && (state.displayNone || state.ariaHidden || state.visHidden));
  }

  isBlockNode(node) {
    if (BLOCK_TAGS.has(node.tag)) return true;
    const display = String(node.style?.display ?? "").trim().toLowerCase();
    return display === "block" || display === "flex" || display === "grid" || display === "list-item";
  }

  getSlotAssigned(slot, host) {
    const slotName = slot.attrs.name === undefined || slot.attrs.name === null
      ? "" : String(slot.attrs.name);
    return (host.children || []).filter((childId) => {
      const child = this.nodes.get(childId);
      if (!child) return false;
      const childSlot = child.attrs.slot === undefined || child.attrs.slot === null
        ? "" : String(child.attrs.slot);
      return childSlot === slotName;
    });
  }

  renderedSpec(node, activeShadowHostId = null) {
    if (node.tag === "slot" && activeShadowHostId) {
      const host = this.nodes.get(activeShadowHostId);
      if (host) {
        const assigned = this.getSlotAssigned(node, host);
        if (assigned.length > 0) return { ids: assigned, context: null };
      }
      return { ids: node.children || [], context: activeShadowHostId };
    }
    if (node.shadowRoot) return { ids: node.shadowRoot.children || [], context: node.id };
    return { ids: node.children || [], context: activeShadowHostId };
  }

  getFlatModel() {
    if (this.flatModel) return this.flatModel;
    const state = new Map();
    const flatIndex = new Map();
    const order = [];
    const visited = new Set();
    let index = 0;
    const stack = [{ id: this.rootId, parent: NEUTRAL_STATE, activeHost: null }];

    while (stack.length) {
      const task = stack.pop();
      const node = this.nodes.get(task.id);
      if (!node || visited.has(node.id)) continue;
      visited.add(node.id);

      const nodeState = this.effectiveState(node, task.parent);
      state.set(node.id, nodeState);
      flatIndex.set(node.id, index++);
      order.push(node.id);

      const spec = this.renderedSpec(node, task.activeHost);
      const childTasks = spec.ids.map((id) => ({
        id, parent: nodeState, activeHost: spec.context,
      })).reverse();
      stack.push(...childTasks);
    }

    this.flatModel = { state, flatIndex, order };
    return this.flatModel;
  }

  isDisabled(node) {
    if (!["button", "input", "select", "textarea", "optgroup"].includes(node.tag)) return false;
    return hasAttr(node, "disabled");
  }

  isNativeFocusable(node) {
    switch (node.tag) {
      case "button":
      case "select":
      case "textarea":
        return !this.isDisabled(node);
      case "input": {
        if (this.isDisabled(node)) return false;
        const type = (attrString(node, "type") || "text").toLowerCase();
        return type !== "hidden";
      }
      case "a":
      case "area":
        return attrValue(node, "href") !== null;
      case "summary":
        return true;
      case "audio":
      case "video":
        return hasAttr(node, "controls");
      default: {
        const contentEditable = attrString(node, "contenteditable");
        return contentEditable !== null &&
          contentEditable.trim().toLowerCase() !== "false";
      }
    }
  }

  roleConflict(node) {
    const model = this.getFlatModel();
    const state = model.state.get(node.id);
    const hardHidden = this.isHardHiddenState(state);
    const inert = Boolean(state?.inert || node.inert);
    const tabindex = parseTabindex(node.attrs.tabindex);
    const nativeFocusable =
      this.isNativeFocusable(node) && !this.isDisabled(node) && !hardHidden && !inert;
    const hasGlobalAria = [...GLOBAL_ARIA].some((key) => hasAttr(node, key));
    return nativeFocusable || tabindex !== null || hasGlobalAria;
  }

  closestCascadeAncestor(node, tags) {
    let parentId = this.parentOf.get(node.id);
    while (parentId) {
      const parent = this.nodes.get(parentId);
      if (parent && tags.has(parent.tag)) return parent;
      parentId = this.parentOf.get(parentId);
    }
    return null;
  }

  hasPresentationCascade(node) {
    if (node.tag === "tr" || node.tag === "td" || node.tag === "th") {
      const table = this.closestCascadeAncestor(node, new Set(["table"]));
      return table ? this.computeRole(table.id) === "none" : false;
    }
    if (node.tag === "li") {
      const list = this.closestCascadeAncestor(node, new Set(["ul", "ol"]));
      return list ? this.computeRole(list.id) === "none" : false;
    }
    return false;
  }

  computeRole(nid) {
    const node = this.nodes.get(nid);
    if (!node) return "generic";

    const token = firstRoleToken(node);
    if (token) {
      if (token === "none" || token === "presentation") {
        return this.roleConflict(node) ? implicitRole(node) : "none";
      }
      return token;
    }

    if (
      (node.tag === "tr" || node.tag === "td" || node.tag === "th" || node.tag === "li") &&
      this.hasPresentationCascade(node)
    ) {
      return this.roleConflict(node) ? implicitRole(node) : "none";
    }

    return implicitRole(node);
  }

  isTextLikeInput(node) {
    if (node.tag !== "input") return false;
    const type = (attrString(node, "type") || "").toLowerCase();
    return TEXT_INPUT_TYPES.has(type);
  }

  isEmbeddedControl(node) {
    if (this.isTextLikeInput(node)) return true;
    if (node.tag === "select") return true;
    const role = firstRoleToken(node);
    return role === "spinbutton" || role === "slider" || role === "combobox";
  }

  optionText(option) {
    const pieces = [];
    if (option.text) pieces.push(option.text);
    const stack = [...(option.children || [])];
    while (stack.length) {
      const id = stack.shift();
      const child = this.nodes.get(id);
      if (!child) continue;
      if (child.tag === "#text") pieces.push(child.text ?? "");
      else {
        if (child.text) pieces.push(child.text);
        stack.push(...(child.children || []));
      }
    }
    return normWs(pieces.join(" "));
  }

  selectValue(node) {
    const options = [];
    const walk = (id) => {
      const n = this.nodes.get(id);
      if (!n) return;
      if (n.tag === "option") options.push(n);
      for (const childId of n.children || []) walk(childId);
    };
    for (const childId of node.children || []) walk(childId);
    const selected = options.find((option) => hasAttr(option, "selected"));
    const chosen = selected || options[0];
    return chosen ? this.optionText(chosen) : "";
  }

  embeddedControlValue(node) {
    if (this.isTextLikeInput(node)) return normWs(node.attrs.value ?? "");
    if (node.tag === "select") return this.selectValue(node);
    const role = firstRoleToken(node);
    if (role === "spinbutton" || role === "slider" || role === "combobox") {
      const text = attrString(node, "aria-valuetext");
      if (text && text.trim()) return normWs(text);
      const now = attrString(node, "aria-valuenow");
      if (now !== null && now.trim()) return normWs(now);
      return normWs(node.attrs.value ?? "");
    }
    return "";
  }

  findLabelsForControl(control, deps) {
    const scopeId = this.scopeOf.get(control.id) || "doc";
    const byFor = this.labelByFor.get(scopeId);
    const domId = attrString(control, "id");
    const labels = [];
    const seen = new Set();
    const add = (id) => {
      if (!id || seen.has(id)) return;
      seen.add(id);
      labels.push(id);
      deps?.add(id);
    };

    if (domId !== null && byFor?.has(domId)) {
      for (const labelId of byFor.get(domId)) add(labelId);
    }

    let parentId = this.parentOf.get(control.id);
    while (parentId) {
      const parent = this.nodes.get(parentId);
      if (parent?.tag === "label") {
        const forValue = attrString(parent, "for");
        if (forValue === null || forValue === domId) add(parent.id);
      }
      parentId = this.parentOf.get(parentId);
    }
    return labels;
  }

  contentAllowed(node, ctx) {
    if (ctx.viaRef || ctx.inLabel || ctx.inContent) return true;
    const role = this.computeRole(node.id);
    if (NAME_CONTENT_ROLES.has(role)) return true;
    return NAME_CONTENT_ROLES.has(implicitRole(node));
  }

  shouldUseChildName(child) {
    if (attrValue(child, "aria-label") !== null) return true;
    if (attrValue(child, "aria-labelledby") !== null) return true;
    if (child.tag === "img") return true;
    if (child.tag === "fieldset" || child.tag === "table") return true;
    return false;
  }

  collectContent(rootId, ctx, deps) {
    const tokens = [];
    const stack = [{
      kind: "node", id: rootId, parent: NEUTRAL_STATE, activeHost: null,
      root: true, rootBypass: Boolean(ctx.viaRef),
    }];

    while (stack.length) {
      const task = stack.pop();

      if (task.kind === "exit") {
        if (task.after) tokens.push(task.after);
        if (task.block) tokens.push(" ");
        continue;
      }
      if (task.kind === "text") {
        if (task.value) tokens.push(task.value);
        continue;
      }
      if (task.kind === "token") {
        if (task.block) tokens.push(" ");
        if (task.value) tokens.push(task.value);
        if (task.block) tokens.push(" ");
        continue;
      }
      if (task.kind === "control") {
        const control = this.nodes.get(task.id);
        if (!control) continue;
        if (task.block) tokens.push(" ");
        const before = control.style?.before === undefined ? "" : String(control.style.before);
        const after = control.style?.after === undefined ? "" : String(control.style.after);
        if (before) tokens.push(before);
        tokens.push(this.embeddedControlValue(control));
        if (after) tokens.push(after);
        if (task.block) tokens.push(" ");
        continue;
      }
      if (task.kind === "name") {
        if (task.block) tokens.push(" ");
        const value = this.evalName(task.id, { inContent: true }, deps);
        if (value) tokens.push(value);
        if (task.block) tokens.push(" ");
        continue;
      }

      const node = this.nodes.get(task.id);
      if (!node) continue;
      deps.add(node.id);

      const state = this.effectiveState(node, task.parent);
      const hardHidden = this.isHardHiddenState(state);
      // display:none/hidden and aria-hidden cannot be overridden.  A plain
      // visibility:hidden node is retained so a nested visibility:visible
      // subtree can contribute.
      if ((state.displayNone || state.ariaHidden) && !task.rootBypass) continue;

      const block = this.isBlockNode(node);
      // A direct aria-labelledby root is explicitly entered despite its own
      // hidden state.  Ordinary visibility:hidden containers still allow a
      // deeper visibility:visible descendant to become visible.
      const emitOwnText = !state.visHidden || task.rootBypass;
      const before = emitOwnText && node.style?.before !== undefined ? String(node.style.before) : "";
      const after = emitOwnText && node.style?.after !== undefined ? String(node.style.after) : "";

      if (block) tokens.push(" ");
      if (before) tokens.push(before);
      stack.push({ kind: "exit", after, block });

      const spec = this.renderedSpec(node, task.activeHost);
      const childParent = task.rootBypass && hardHidden
        ? { ...state, displayNone: false, ariaHidden: false, visHidden: false }
        : state;

      const childTasks = [];
      for (const childId of spec.ids) {
        const child = this.nodes.get(childId);
        if (!child) continue;
        deps.add(childId);

        if (child.tag === "#text") {
          if (emitOwnText) childTasks.push({ kind: "text", value: child.text ?? "" });
        } else if (this.isEmbeddedControl(child)) {
          childTasks.push({
            kind: "control",
            id: childId,
            block: this.isBlockNode(child),
          });
        } else if (this.shouldUseChildName(child)) {
          childTasks.push({ kind: "name", id: childId, block: this.isBlockNode(child) });
        } else {
          childTasks.push({
            kind: "node", id: childId, parent: childParent,
            activeHost: spec.context, root: false, rootBypass: false,
          });
        }
      }

      for (let i = childTasks.length - 1; i >= 0; i--) stack.push(childTasks[i]);
    }

    return normWs(tokens.join(""));
  }

  hostLanguageName(node, ctx, deps) {
    const labelable = ["input", "select", "textarea", "button", "meter", "output", "progress"];
    if (labelable.includes(node.tag)) {
      const labelIds = this.findLabelsForControl(node, deps);
      const parts = [];
      for (const labelId of labelIds) {
        const labelName = this.evalName(labelId, { inLabel: true }, deps);
        if (labelName) parts.push(labelName);
      }
      if (parts.length) return normWs(parts.join(" "));
    }

    if (node.tag === "img" && attrValue(node, "alt") !== null) {
      return normWs(attrString(node, "alt"));
    }

    if (node.tag === "fieldset") {
      const legendId = (node.children || []).find((id) => this.nodes.get(id)?.tag === "legend");
      if (legendId) return this.evalName(legendId, { inLabel: true }, deps);
    }

    if (node.tag === "table") {
      const captionId = (node.children || []).find((id) => this.nodes.get(id)?.tag === "caption");
      if (captionId) return this.evalName(captionId, { inLabel: true }, deps);
    }

    if (node.tag === "input") {
      const type = (attrString(node, "type") || "text").toLowerCase();
      const value = normWs(node.attrs.value ?? "");
      if (type === "submit") return value || "Submit";
      if (type === "reset") return value || "Reset";
      if (type === "button") return value || null;
    }

    return null;
  }

  evalName(id, ctx = {}, deps = new Set()) {
    this.stats.name_computes += 1;
    const node = this.nodes.get(id);
    if (!node) return "";
    deps.add(id);

    if (node.tag === "#text") return normWs(node.text ?? "");

    if (!ctx.allowHidden) {
      const state = this.getFlatModel().state.get(id);
      if (this.isHardHiddenState(state)) return "";
    }

    if (ctx.viaRef && !ctx.selfReference && this.isEmbeddedControl(node)) {
      return this.embeddedControlValue(node);
    }

    if (!ctx.suppressAriaBy && attrValue(node, "aria-labelledby") !== null) {
      const refs = String(node.attrs["aria-labelledby"]).trim().split(/\s+/).filter(Boolean);
      const parts = [];
      const seenTargets = new Set();
      for (const ref of refs) {
        const scopeId = this.scopeOf.get(node.id) || "doc";
        const targetId = this.idIndexes.get(scopeId)?.get(ref);
        const target = targetId ? this.nodes.get(targetId) : null;
        if (!target || seenTargets.has(target.id)) continue;
        seenTargets.add(target.id);
        deps.add(target.id);

        const selfEntry = target.id === node.id;
        const part = this.evalName(target.id, {
          viaRef: true,
          suppressAriaBy: true,
          allowHidden: true,
          selfReference: selfEntry,
        }, deps);
        if (part) parts.push(part);
      }
      if (parts.length) return normWs(parts.join(" "));
    }

    const ariaLabel = attrString(node, "aria-label");
    if (ariaLabel && ariaLabel.trim()) return normWs(ariaLabel);

    const hostName = this.hostLanguageName(node, ctx, deps);
    if (hostName) return hostName;

    if (this.contentAllowed(node, ctx)) {
      const content = this.collectContent(node.id, ctx, deps);
      if (content) return content;
    }

    const title = attrString(node, "title");
    if (title && title.trim()) return normWs(title);
    if (this.isTextLikeInput(node)) {
      const placeholder = attrString(node, "placeholder");
      if (placeholder && placeholder.trim()) return normWs(placeholder);
    }

    return "";
  }

  computeName(id) {
    const cached = this.nameCache.get(id);
    if (cached) return cached.value;
    const deps = new Set([id]);
    const value = this.evalName(id, {}, deps);
    const entry = { value, deps };
    this.nameCache.set(id, entry);
    for (const dep of deps) {
      let dependents = this.nameDependents.get(dep);
      if (!dependents) {
        dependents = new Set();
        this.nameDependents.set(dep, dependents);
      }
      dependents.add(id);
    }
    return value;
  }

  focusSortKey(node, model) {
    const tabindex = parseTabindex(node.attrs.tabindex);
    const flat = model.flatIndex.get(node.id) ?? Number.MAX_SAFE_INTEGER;
    if (tabindex !== null && tabindex > 0) return [0, tabindex, flat];
    return [1, 0, flat];
  }

  compareFocusKey(a, b) {
    for (let i = 0; i < a.length; i++) {
      if (a[i] !== b[i]) return a[i] - b[i];
    }
    return 0;
  }

  isSequentialFocusable(node, state) {
    if (this.isHardHiddenState(state) || state?.inert) return false;
    if (this.isDisabled(node)) return false;
    const tabindex = parseTabindex(node.attrs.tabindex);
    if (tabindex !== null) return tabindex >= 0;
    return this.isNativeFocusable(node);
  }

  rebuildFocusOrder() {
    this.stats.focus_rebuilds += 1;
    const model = this.getFlatModel();
    const scopeOrders = new Map();

    const buildScope = (scopeId) => {
      if (scopeOrders.has(scopeId)) return scopeOrders.get(scopeId);
      const scope = this.scopes.get(scopeId);
      if (!scope) return [];

      const items = [];
      for (const id of model.order) {
        if (this.scopeOf.get(id) !== scopeId) continue;
        const node = this.nodes.get(id);
        if (!node) continue;
        if (node.shadowRoot) items.push({ kind: "host", id });
        else if (this.isSequentialFocusable(node, model.state.get(id))) {
          items.push({ kind: "node", id });
        }
      }

      items.sort((a, b) => this.compareFocusKey(
        this.focusSortKey(this.nodes.get(a.id), model),
        this.focusSortKey(this.nodes.get(b.id), model),
      ));

      const result = [];
      for (const item of items) {
        const node = this.nodes.get(item.id);
        const state = model.state.get(node.id) || NEUTRAL_STATE;

        if (item.kind === "node") {
          result.push(node.id);
          continue;
        }

        const shadowScopeId = `shadow:${node.id}`;
        const shadowOrder = this.scopes.has(shadowScopeId)
          ? buildScope(shadowScopeId) : [];

        const hostExcluded = this.isHardHiddenState(state) || state.inert;
        if (hostExcluded) continue;

        const tabindex = parseTabindex(node.attrs.tabindex);
        const delegates = node.shadowRoot.delegatesFocus === true ||
          String(node.shadowRoot.delegatesFocus ?? "").toLowerCase() === "true";

        if (tabindex !== null && tabindex >= 0) {
          if (!delegates && !this.isDisabled(node)) result.push(node.id);
          result.push(...shadowOrder);
        } else if (tabindex !== null && tabindex < 0 && delegates) {
          continue;
        } else {
          result.push(...shadowOrder);
        }
      }

      scopeOrders.set(scopeId, result);
      return result;
    };

    this.focusCache = buildScope("doc");
    return this.focusCache;
  }

  computeFocusOrder() {
    if (!this.focusCache) this.rebuildFocusOrder();
    return this.focusCache;
  }

  applyOp(op) {
    switch (op.op) {
      case "LOAD":
        this.load(op.doc);
        return null;

      case "SET_ATTR": {
        const node = this.nodes.get(op.id);
        if (node) {
          if (op.value === null || op.value === undefined) delete node.attrs[op.key];
          else node.attrs[op.key] = op.value;
          this.buildIndexes();
          this.markFlatDirty();
          this.clearNameCache();
        }
        return null;
      }

      case "SET_STYLE": {
        const node = this.nodes.get(op.id);
        if (node) {
          if (op.value === null || op.value === undefined) delete node.style[op.key];
          else node.style[op.key] = op.value;
          if (op.key === "display" || op.key === "visibility") this.markFlatDirty();
          this.invalidateNameNode(op.id);
        }
        return null;
      }

      case "SET_TEXT": {
        const node = this.nodes.get(op.id);
        if (node) {
          node.text = op.text ?? "";
          this.invalidateNameNode(op.id);
        }
        return null;
      }

      case "SET_VALUE": {
        const node = this.nodes.get(op.id);
        if (node) {
          node.attrs.value = op.value ?? "";
          this.invalidateNameNode(op.id);
        }
        return null;
      }

      case "SET_INERT": {
        const node = this.nodes.get(op.id);
        if (node) {
          node.inert = Boolean(op.inert);
          this.markFlatDirty();
          this.invalidateNameNode(op.id);
        }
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
          op: "stats", nodes: this.nodes.size,
          name_computes: this.stats.name_computes,
          focus_rebuilds: this.stats.focus_rebuilds,
        };
      default:
        throw new Error(`Unknown op: ${op.op}`);
    }
  }
}

export function buildBenchDoc(groupCount = 1200) {
  const nodes = {};
  const rootKids = [];
  for (let g = 0; g < groupCount; g++) {
    const hostId = `w${g}`;
    const btnId = `b${g}`;
    const txtId = `t${g}`;
    const tipId = `h${g}`;
    const tipTxt = `ht${g}`;
    const inpId = `i${g}`;
    const sWrap = `sw${g}`;
    const sSlot = `sl${g}`;
    const sClose = `sc${g}`;
    const sCloseTxt = `sct${g}`;
    rootKids.push(hostId);
    nodes[hostId] = {
      id: hostId, tag: "div",
      attrs: { id: `host_${g}`, tabindex: g % 7 === 0 ? "0" : undefined },
      children: [btnId, tipId, inpId],
      shadowRoot: { mode: "open", delegatesFocus: g % 3 === 0, children: [sWrap] },
    };
    nodes[sWrap] = { id: sWrap, tag: "section", attrs: {}, children: [sSlot, sClose] };
    nodes[sSlot] = { id: sSlot, tag: "slot", attrs: { name: "" }, children: [] };
    nodes[sClose] = { id: sClose, tag: "button", attrs: { tabindex: "0" }, children: [sCloseTxt] };
    nodes[sCloseTxt] = { id: sCloseTxt, tag: "#text", text: `Close ${g}` };
    nodes[btnId] = {
      id: btnId, tag: "button",
      attrs: { "aria-labelledby": `lbl_${g} tip_${g}` },
      children: [txtId],
    };
    nodes[txtId] = { id: txtId, tag: "#text", text: `Item ${g}` };
    nodes[tipId] = { id: tipId, tag: "span", attrs: { id: `tip_${g}`, hidden: true }, children: [tipTxt] };
    nodes[tipTxt] = { id: tipTxt, tag: "#text", text: `Hint ${g}` };
    nodes[inpId] = {
      id: inpId, tag: "input",
      attrs: { id: `lbl_${g}`, type: "text", value: `V${g}` },
      children: [],
    };
  }
  nodes.root = { id: "root", tag: "main", attrs: {}, children: rootKids };
  return { root: "root", nodes };
}

export function benchmark() {
  const now = globalThis.performance?.now ? () => globalThis.performance.now() : () => Date.now();
  const t0 = now();
  const eng = new AccEngine();
  const groupCount = 1200;
  eng.load(buildBenchDoc(groupCount));

  let checksum = 0;
  for (let g = 0; g < groupCount; g++) {
    checksum = (checksum * 31 + eng.computeName(`b${g}`).length) >>> 0;
  }
  const f0 = eng.computeFocusOrder();
  checksum = (checksum * 31 + f0.length) >>> 0;

  let mutations = 0;
  let queries = 0;
  for (let step = 0; step < 4000; step++) {
    const g = (step * 37) % groupCount;
    if (step % 2 === 0) {
      eng.applyOp({ op: "SET_VALUE", id: `i${g}`, value: `Val_${step}` });
      mutations++;
    } else {
      eng.applyOp({ op: "SET_TEXT", id: `ht${g}`, text: `Note_${step}` });
      mutations++;
    }
    for (let k = 0; k < 4; k++) {
      const gg = (g + k) % groupCount;
      const nm = eng.computeName(`b${gg}`);
      checksum = (checksum * 31 + nm.length + (nm.charCodeAt(0) || 0)) >>> 0;
      queries++;
    }
    const fo = eng.computeFocusOrder();
    checksum = (checksum * 31 + fo.length) >>> 0;
  }

  const elapsedMs = Number((now() - t0).toFixed(2));
  const rssMb = typeof process !== "undefined" && process.memoryUsage
    ? Number((process.memoryUsage().rss / 1048576).toFixed(2)) : null;
  return {
    nodes: eng.nodes.size, mutations, queries,
    name_computes: eng.stats.name_computes,
    focus_rebuilds: eng.stats.focus_rebuilds,
    focus_len: f0.length, checksum, elapsed_ms: elapsedMs, rss_mb: rssMb,
  };
}
