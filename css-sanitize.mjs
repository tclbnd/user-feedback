const CONTROL_RE = /[\x00-\x1F\x7F]/;
const DANGEROUS_CSS = /(?:url|expression|import|behavior|binding|javascript|vbscript|data)\s*(?:\(|:|$)/i;

export function decodeCssEscapesOnce(input) {
  const s = String(input ?? '');
  let out = '';
  for (let i = 0; i < s.length; i++) {
    if (s[i] !== '\\' || i + 1 >= s.length) { out += s[i]; continue; }
    let j = i + 1;
    let hex = '';
    while (j < s.length && hex.length < 6 && /[0-9a-fA-F]/.test(s[j])) { hex += s[j++]; }
    if (hex) {
      const code = Number.parseInt(hex, 16);
      if (/^[\t\n\r\f ]$/.test(s[j] || '')) j++;
      try { out += String.fromCodePoint(code); } catch { out += s.slice(i, j); }
      i = j - 1;
    } else {
      out += s[j];
      i = j;
    }
  }
  return out;
}

function deepDecodeCss(input) {
  let cur = String(input ?? '');
  for (let i = 0; i < 8; i++) {
    const next = decodeCssEscapesOnce(cur);
    if (next === cur) break;
    cur = next;
  }
  return cur;
}

function stripComments(source) {
  let out = '';
  let quote = null;
  for (let i = 0; i < source.length; i++) {
    const ch = source[i];
    if (quote) {
      out += ch;
      if (ch === '\\') { out += source[++i] ?? ''; continue; }
      if (ch === quote) quote = null;
      continue;
    }
    if (ch === '"' || ch === "'") { quote = ch; out += ch; continue; }
    if (ch === '/' && source[i + 1] === '*') {
      const end = source.indexOf('*/', i + 2);
      i = end < 0 ? source.length : end + 1;
      out += ' ';
      continue;
    }
    out += ch;
  }
  return out;
}

function splitDeclarations(block) {
  const parts = [];
  let start = 0, quote = null, depth = 0;
  for (let i = 0; i < block.length; i++) {
    const ch = block[i];
    if (quote) {
      if (ch === '\\') i++;
      else if (ch === quote) quote = null;
      continue;
    }
    if (ch === '"' || ch === "'") quote = ch;
    else if (ch === '(') depth++;
    else if (ch === ')') depth--;
    else if (ch === ';' && depth === 0) { parts.push(block.slice(start, i)); start = i + 1; }
  }
  parts.push(block.slice(start));
  return parts;
}

function safeValue(value) {
  if (!value || CONTROL_RE.test(value) || /[<>{}]/.test(value)) return false;
  if (/url\s*\(/i.test(value) || /expression\s*\(/i.test(value)) return false;
  if (/javascript\s*:|vbscript\s*:|data\s*:|@import|behavior\s*:|-moz-binding|binding\s*:?/i.test(value)) return false;
  let depth = 0, quote = null;
  for (let i = 0; i < value.length; i++) {
    const ch = value[i];
    if (quote) {
      if (ch === '\\') i++;
      else if (ch === quote) quote = null;
      continue;
    }
    if (ch === '"' || ch === "'") quote = ch;
    else if (ch === '(') depth++;
    else if (ch === ')') { depth--; if (depth < 0) return false; }
  }
  if (depth !== 0 || quote) return false;
  return /^[\p{L}\p{N}#%.,_\-+/:;!?()'"\s[\]=*]+$/u.test(value);
}

function sanitizeDeclarations(block) {
  const kept = [];
  for (const rawPart of splitDeclarations(block)) {
    const part = rawPart.trim();
    if (!part) continue;
    const colon = part.indexOf(':');
    if (colon <= 0) continue;
    const prop = deepDecodeCss(part.slice(0, colon)).trim().toLowerCase();
    const value = deepDecodeCss(part.slice(colon + 1)).trim().replace(/\s+/g, ' ');
    if (!/^(?:--[a-z0-9_-]+|[a-z][a-z0-9-]*)$/.test(prop)) continue;
    if (['behavior', '-moz-binding', 'binding', 'src', 'expression'].includes(prop)) continue;
    if (!safeValue(value)) continue;
    kept.push(`${prop}: ${value}`);
  }
  return kept.join('; ');
}

function findBlockEnd(source, openIndex) {
  let depth = 0, quote = null;
  for (let i = openIndex; i < source.length; i++) {
    const ch = source[i];
    if (quote) {
      if (ch === '\\') i++;
      else if (ch === quote) quote = null;
      continue;
    }
    if (ch === '"' || ch === "'") quote = ch;
    else if (ch === '{') depth++;
    else if (ch === '}') { depth--; if (depth === 0) return i; }
  }
  return -1;
}

function safeSelector(selector) {
  const s = deepDecodeCss(selector).replace(/\s+/g, ' ').trim();
  if (!s || s.startsWith('@') || /[<>@\\]|url\s*\(/i.test(s)) return null;
  if (!/^[a-z0-9_\-.#:*[\]=>~|+(),'"^$\s/]+$/i.test(s)) return null;
  return s;
}

function lastTopLevelSemicolon(text) {
  let quote = null, depth = 0, last = -1;
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (quote) {
      if (ch === '\\') i++;
      else if (ch === quote) quote = null;
      continue;
    }
    if (ch === '"' || ch === "'") quote = ch;
    else if (ch === '(') depth++;
    else if (ch === ')') depth--;
    else if (ch === ';' && depth === 0) last = i;
  }
  return last;
}

export function sanitizeCss(input) {
  const source = stripComments(String(input ?? ''));
  if (!source.includes('{')) return sanitizeDeclarations(source);
  const rules = [];
  let i = 0;
  while (i < source.length) {
    const open = source.indexOf('{', i);
    if (open < 0) break;
    const beforeBlock = source.slice(i, open);
    const semi = lastTopLevelSemicolon(beforeBlock);
    const prelude = (semi >= 0 ? beforeBlock.slice(semi + 1) : beforeBlock).trim();
    const end = findBlockEnd(source, open);
    if (end < 0) break;
    const body = source.slice(open + 1, end);
    i = end + 1;
    if (!prelude || prelude.startsWith('@')) continue;
    const selector = safeSelector(prelude);
    if (!selector) continue;
    const declarations = sanitizeDeclarations(body);
    if (declarations) rules.push(`${selector} { ${declarations}; }`);
  }
  return rules.join(' ');
}
