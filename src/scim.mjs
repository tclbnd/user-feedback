// Basic top-level SCIM replace helper.
export class ScimError extends Error {
  constructor(scimType, message) {
    super(message);
    this.name = "ScimError";
    this.scimType = scimType;
  }
}

export function parseFilter(expr) {
  throw new ScimError("invalidFilter", `Filter parsing not implemented: ${expr}`);
}

export function evaluateFilter(expr, target) {
  throw new ScimError("invalidFilter", `Filter evaluation not implemented: ${expr}`);
}

export function parsePath(raw) {
  if (typeof raw !== "string" || !raw.trim() || raw.includes("[") || raw.includes(":")) {
    throw new ScimError("invalidPath", `Unsupported path: ${raw}`);
  }
  return { uri: null, attr: raw.trim(), subAttr: null, filter: null, tailSubAttr: null };
}

export function applyPatch(resource, patch) {
  if (!patch || !Array.isArray(patch.Operations)) {
    throw new ScimError("invalidSyntax", "Operations must be an array");
  }
  const out = structuredClone(resource);
  for (const item of patch.Operations) {
    if (String(item.op || "").toLowerCase() !== "replace" || !item.path) {
      throw new ScimError("invalidSyntax", `Unsupported operation: ${item.op}`);
    }
    const p = parsePath(item.path);
    out[p.attr] = structuredClone(item.value);
  }
  return out;
}

export function evaluateCase(c) {
  const name = String(c?.name ?? "case");
  const orig = c?.resource ? structuredClone(c.resource) : null;
  try {
    const outRes = c?.patch ? applyPatch(orig, c.patch, c.schema) : structuredClone(orig);
    const filter_results = (c?.filters || []).map((f) => evaluateFilter(f, outRes, c.schema));
    return { name, valid: true, scimType: null, error: null, resource: outRes, filter_results };
  } catch (err) {
    const scimType = err instanceof ScimError ? err.scimType : "invalidSyntax";
    return { name, valid: false, scimType, error: err?.message ?? String(err), resource: orig, filter_results: [] };
  }
}
