import crypto from "node:crypto";

export class C14nError extends Error {
  constructor(message) {
    super(message);
    this.name = "C14nError";
  }
}

const ALG_BASE = "http://www.w3.org/2001/10/xml-exc-c14n#";
const ALG_COMMENTS = "http://www.w3.org/2001/10/xml-exc-c14n#WithComments";

function formatStartTag(tagName, attrStr, selfClose) {
  const attrs = [];
  const rx = /([^\s=]+)\s*=\s*(?:"([^"]*)"|'([^']*)')/g;
  let m;
  while ((m = rx.exec(attrStr)) !== null) {
    attrs.push([m[1], m[2] !== undefined ? m[2] : m[3]]);
  }
  attrs.sort((a, b) => (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0));
  const joined = attrs.map(([k, v]) => ` ${k}="${v}"`).join("");
  return selfClose ? `<${tagName}${joined}></${tagName}>` : `<${tagName}${joined}>`;
}

export function canonicalizeXml(xml, options = {}) {
  if (typeof xml !== "string" || !xml.trim()) {
    throw new C14nError("Empty XML document");
  }
  let s = xml.replace(/^\uFEFF/, "").replace(/\r\n?/g, "\n");
  s = s.replace(/<\?xml[\s\S]*?\?>/g, "").trim();

  const stack = [];
  let out = "";
  const tokenRe = /<(\/?)([A-Za-z_][\w:.-]*)([^>]*?)(\/?)>|([^<]+)/g;
  let match;
  let lastIdx = 0;

  while ((match = tokenRe.exec(s)) !== null) {
    if (match.index !== lastIdx) {
      throw new C14nError(`Unexpected syntax at offset ${lastIdx}`);
    }
    lastIdx = tokenRe.lastIndex;
    const [, slash, name, rawAttrs, selfClose, text] = match;
    if (text !== undefined) {
      out += text;
    } else if (slash) {
      const top = stack.pop();
      if (top !== name) throw new C14nError(`Mismatched closing tag </${name}>`);
      out += `</${name}>`;
    } else {
      out += formatStartTag(name, rawAttrs, Boolean(selfClose));
      if (!selfClose) stack.push(name);
    }
  }
  if (lastIdx !== s.length || stack.length > 0) {
    throw new C14nError("Unclosed or malformed XML tag");
  }
  return out;
}

export function evaluateCase(caseObj) {
  const name = String(caseObj?.name || "unnamed");
  try {
    const withComments = Boolean(caseObj?.with_comments ?? false);
    const canonical = canonicalizeXml(caseObj?.xml, caseObj);
    const bytes = Buffer.from(canonical, "utf8");
    const digest = crypto.createHash("sha256").update(bytes).digest();
    return {
      name,
      valid: true,
      error: null,
      algorithm: withComments ? ALG_COMMENTS : ALG_BASE,
      canonical_xml: canonical,
      sha256_b64: digest.toString("base64"),
      sha256_hex: digest.toString("hex"),
      byte_length: bytes.length,
    };
  } catch (err) {
    return { name, valid: false, error: err?.message ?? String(err) };
  }
}
