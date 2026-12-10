const SAFE_PROPS = new Set([
  'color', 'background-color', 'font-size', 'font-weight', 'font-style',
  'font-family', 'text-align', 'text-decoration', 'text-transform',
  'line-height', 'letter-spacing', 'word-spacing', 'direction', 'white-space',
  'margin', 'margin-top', 'margin-right', 'margin-bottom', 'margin-left',
  'padding', 'padding-top', 'padding-right', 'padding-bottom', 'padding-left',
  'border', 'border-top', 'border-right', 'border-bottom', 'border-left',
  'border-color', 'border-style', 'border-width', 'border-radius',
  'border-collapse', 'width', 'height', 'min-width', 'min-height',
  'max-width', 'max-height', 'display', 'visibility', 'opacity', 'float',
  'clear', 'vertical-align', 'overflow', 'overflow-x', 'overflow-y',
  'box-sizing', 'flex', 'flex-direction', 'flex-wrap', 'flex-grow',
  'flex-shrink', 'flex-basis', 'justify-content', 'align-items',
  'align-content', 'align-self', 'gap', 'row-gap', 'column-gap',
  'grid-template-columns', 'grid-template-rows', 'grid-column', 'grid-row',
  'order', 'position', 'top', 'right', 'bottom', 'left', 'z-index',
  'list-style-type', 'list-style-position', 'cursor', 'pointer-events',
  'transition', 'transform', 'box-shadow', 'text-shadow', 'outline',
  'outline-color', 'outline-style', 'outline-width', 'table-layout',
  'empty-cells', 'caption-side', 'text-indent', 'text-overflow',
  'user-select', 'filter', 'backdrop-filter',
]);

const DANGEROUS_FUNCS = /expression\s*\(|url\s*\(|image-set\s*\(|image\s*\(|element\s*\(|-moz-binding|behavior|@import|javascript:|vbscript:|data\s*:|binding\s*\(|src\s*\(/i;

function decodeEscapes(s) {
  // CSS backslash escapes: \HHHHHH (1-6 hex) optional whitespace, or \c literal.
  return s.replace(/\\([0-9a-f]{1,6})(\r\n|[ \t\n\r\f]?)/gi, (m, hex, ws) => {
    const code = parseInt(hex, 16);
    if (code === 0 || code > 0x10ffff) return '';
    try {
      return String.fromCodePoint(code) + (ws && ws !== '\n' ? '' : '');
    } catch {
      return '';
    }
  }).replace(/\\([^\n\r\f0-9a-f])/gi, '$1');
}

function stripComments(s) {
  let cur = s;
  for (let i = 0; i < 50; i++) {
    const next = cur.replace(/\/\*[\s\S]*?(\*\/|$)/g, '');
    if (next === cur) break;
    cur = next;
  }
  return cur;
}

function splitTopLevel(s, sep) {
  const out = [];
  let depth = 0;
  let cur = '';
  let quote = null;
  for (let i = 0; i < s.length; i++) {
    const ch = s[i];
    if (quote) {
      cur += ch;
      if (ch === quote && s[i - 1] !== '\\') quote = null;
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
      cur += ch;
      continue;
    }
    if (ch === '(') depth++;
    if (ch === ')') depth = Math.max(0, depth - 1);
    if (ch === sep && depth === 0) {
      out.push(cur);
      cur = '';
      continue;
    }
    cur += ch;
  }
  out.push(cur);
  return out;
}

function valueIsSafe(prop, value) {
  if (DANGEROUS_FUNCS.test(value)) return false;
  if (/[\u0000-\u0008\u000b\u000e-\u001f\u007f]/.test(value)) return false;
  if (/</.test(value)) return false;
  return true;
}

export function cleanCss(input) {
  if (typeof input !== 'string') return input;
  let s = stripComments(input);
  s = stripComments(s);
  s = decodeEscapes(s);
  s = stripComments(decodeEscapes(s));
  s = s.replace(/[^\s{};][^{};]*\{/g, '');
  s = s.replace(/[{}]/g, ';');
  const declared = [];
  const blocks = splitTopLevel(s, ';');
  for (const rawDecl of blocks) {
    const decl = rawDecl.trim();
    if (!decl) continue;
    const colon = decl.indexOf(':');
    if (colon < 0) continue;
    const prop = decl.slice(0, colon).trim().toLowerCase();
    const value = decl.slice(colon + 1).trim();
    if (!SAFE_PROPS.has(prop)) continue;
    if (!value) continue;
    if (!valueIsSafe(prop, value)) continue;
    declared.push(prop + ': ' + value);
  }
  return declared.join('; ');
}
