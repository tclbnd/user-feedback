// Marker-sign stylesheet purification.
// Strips comments and at-rules/blocks, restores CSS backslash escapes
// (hex and character escapes), whitelists appearance properties and safe
// value characters/functions, and blocks expression/url/binding vectors.

const WHITELIST_EXACT = new Set([
  'align-items', 'background', 'background-color', 'border', 'border-color',
  'border-radius', 'border-style', 'border-width', 'border-top', 'border-right',
  'border-bottom', 'border-left', 'border-top-color', 'border-right-color',
  'border-bottom-color', 'border-left-color', 'border-top-style',
  'border-right-style', 'border-bottom-style', 'border-left-style',
  'border-top-width', 'border-right-width', 'border-bottom-width',
  'border-left-width', 'border-top-left-radius', 'border-top-right-radius',
  'border-bottom-left-radius', 'border-bottom-right-radius', 'box-shadow',
  'box-sizing', 'color', 'display', 'flex', 'font', 'gap',
  'grid-template-columns', 'height', 'justify-content', 'letter-spacing',
  'line-height', 'list-style-type', 'max-height', 'max-width', 'min-height',
  'min-width', 'margin', 'opacity', 'overflow', 'padding', 'text-align',
  'text-decoration', 'text-overflow', 'text-transform', 'vertical-align',
  'white-space', 'word-break',
]);
const WHITELIST_PREFIX = ['flex-', 'font-', 'margin-', 'padding-', 'overflow-'];
const BORDER_FAMILY = /^border(-(top|right|bottom|left))?(-(color|radius|style|width))?$/;
const BORDER_CORNER = /^border-(top|bottom)-(left|right)-radius$/;

function propertyAllowed(p) {
  if (WHITELIST_EXACT.has(p)) return true;
  if (WHITELIST_PREFIX.some((pre) => p.startsWith(pre))) return true;
  if (BORDER_FAMILY.test(p)) return true;
  if (BORDER_CORNER.test(p)) return true;
  return false;
}

const SAFE_FUNCTIONS = new Set(['calc', 'clamp', 'hsl', 'hsla', 'max', 'min', 'repeat', 'rgb', 'rgba']);
// Safe character set for declaration values (covers colors, lengths, units,
// arithmetic, gradients-free function args and quoted font names).
const VALUE_CHARSET = /^[A-Za-z0-9\s#.,()%/_:'"+-]*$/;
const DANGER_VALUE = /(expression|image-set|-moz-binding|javascript:|vbscript:|data:|\burl\b|behavior)/i;

// Restore CSS escapes per CSS Syntax: \HHHHHH[ws] or \X.
export function decodeCssEscapes(s) {
  const src = String(s);
  let out = '';
  let i = 0;
  const n = src.length;
  while (i < n) {
    const c = src[i];
    if (c !== '\\') { out += c; i += 1; continue; }
    i += 1;
    if (i >= n) break;
    let hex = '';
    while (i < n && hex.length < 6 && /[0-9a-fA-F]/.test(src[i])) {
      hex += src[i];
      i += 1;
    }
    if (hex.length > 0) {
      if (i < n && /\s/u.test(src[i])) i += 1; // one whitespace terminator consumed
      const code = parseInt(hex, 16);
      if (code > 0 && code <= 0x10FFFF && !(code >= 0xD800 && code <= 0xDFFF)) {
        out += String.fromCodePoint(code);
      } else {
        out += '�';
      }
    } else {
      const ec = src[i];
      if (ec === '\n' || ec === '\r' || ec === ' ' || ec === ' ') {
        i += 1; // escaped line continuation
      } else {
        out += ec;
        i += 1;
      }
    }
  }
  return out;
}

function valueIsSafe(val) {
  if (!VALUE_CHARSET.test(val)) return false;
  let depth = 0;
  for (const c of val) {
    if (c === '(') depth += 1;
    else if (c === ')') { depth -= 1; if (depth < 0) return false; }
  }
  if (depth !== 0) return false;
  const fnRe = /([A-Za-z][A-Za-z0-9-]*)\s*\(/g;
  let m;
  while ((m = fnRe.exec(val)) !== null) {
    if (!SAFE_FUNCTIONS.has(m[1].toLowerCase())) return false;
  }
  if (DANGER_VALUE.test(val)) return false;
  return true;
}

// Extract raw declaration chunks while skipping at-rule blocks/statements
// and ordinary selector blocks (only declarations are retained).
function extractDeclarationChunks(css) {
  const chunks = [];
  const n = css.length;
  let i = 0;
  let buf = '';
  let braceDepth = 0;
  let parenDepth = 0;
  const flush = (chunk) => {
    const t = chunk.trim();
    if (t && !t.startsWith('@')) chunks.push(t);
  };
  while (i < n) {
    const c = css[i];
    if (c === '\\') {
      buf += c;
      if (i + 1 < n) { buf += css[i + 1]; i += 2; } else i += 1;
      continue;
    }
    if (c === '(') { parenDepth += 1; buf += c; i += 1; continue; }
    if (c === ')') { if (parenDepth > 0) parenDepth -= 1; buf += c; i += 1; continue; }
    if (c === ';') {
      if (parenDepth === 0) { flush(buf); buf = ''; }
      else buf += c;
      i += 1;
      continue;
    }
    if (c === '{') {
      if (braceDepth === 0 && buf.trim().startsWith('@')) {
        // Skip the entire at-rule block with brace matching.
        let depth = 1;
        let j = i + 1;
        while (j < n && depth > 0) {
          const cj = css[j];
          if (cj === '\\') { j += 2; continue; }
          if (cj === '{') depth += 1;
          else if (cj === '}') depth -= 1;
          j += 1;
        }
        i = j;
        buf = '';
        parenDepth = 0;
        continue;
      }
      braceDepth += 1;
      buf = '';
      i += 1;
      continue;
    }
    if (c === '}') {
      if (braceDepth > 0) flush(buf);
      braceDepth = Math.max(0, braceDepth - 1);
      buf = '';
      i += 1;
      continue;
    }
    buf += c;
    i += 1;
  }
  flush(buf);
  return chunks;
}

export function cleanMarkerCss(text) {
  if (typeof text !== 'string') return '';
  // Strip comments (closed and unterminated) before declaration splitting.
  const css = text.replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\*[\s\S]*$/, '');
  const chunks = extractDeclarationChunks(css);
  const kept = [];
  for (const raw of chunks) {
    const decoded = decodeCssEscapes(raw);
    const colon = decoded.indexOf(':');
    if (colon <= 0) continue;
    const prop = decoded.slice(0, colon).trim().toLowerCase();
    let val = decoded.slice(colon + 1).trim();
    if (!propertyAllowed(prop)) continue;
    if (!valueIsSafe(val)) continue;
    val = val.replace(/\s+/g, ' ').trim();
    kept.push(`${prop}: ${val}`);
  }
  return kept.join('; ');
}
