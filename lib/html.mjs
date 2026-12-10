import { isSafeUrlLike, isSafeAnchor } from './address.mjs';

const ENTITIES = {
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ',
  colon: ':', sol: '/', lpar: '(', rpar: ')', num: '#',
};

function decodeEntitiesOnce(s) {
  return s.replace(/&#(x[0-9a-f]+|[0-9]+);?|&([a-z][a-z0-9]{1,31});?/gi, (m, num, name) => {
    if (num) {
      let v;
      if (num[0] === 'x' || num[0] === 'X') v = parseInt(num.slice(1), 16);
      else v = parseInt(num, 10);
      if (!Number.isFinite(v) || v < 0 || v > 0x10ffff) return m;
      try {
        return String.fromCodePoint(v);
      } catch {
        return m;
      }
    }
    const key = name.toLowerCase();
    return Object.prototype.hasOwnProperty.call(ENTITIES, key) ? ENTITIES[key] : m;
  });
}

export function decodeEntities(s, rounds) {
  let cur = String(s);
  for (let i = 0; i < rounds; i++) {
    const next = decodeEntitiesOnce(cur);
    if (next === cur) break;
    cur = next;
  }
  return cur;
}

const DANGEROUS_TAGS = new Set([
  'script', 'style', 'iframe', 'frame', 'framesset', 'object', 'embed', 'applet',
  'form', 'input', 'button', 'select', 'textarea', 'option', 'base', 'link',
  'meta', 'svg', 'math', 'template', 'noscript', 'title', 'html', 'head', 'body',
  'audio', 'video', 'source', 'track', 'canvas', 'map', 'area', 'dialog',
  'marquee', 'bgsoof', 'xml', 'xss', 'slot', 'param',
]);

const SELF_CLOSING = new Set([
  'img', 'br', 'hr', 'wbr', 'input', 'source', 'track', 'area', 'base', 'link', 'meta',
]);

const ALLOWED_TAGS = new Set([
  'p', 'span', 'div', 'section', 'article', 'header', 'footer', 'main', 'aside',
  'ul', 'ol', 'li', 'dl', 'dt', 'dd', 'table', 'thead', 'tbody', 'tfoot', 'tr',
  'td', 'th', 'caption', 'strong', 'b', 'i', 'u', 'em', 'small', 'abbr', 'code',
  'pre', 'blockquote', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'a', 'img', 'br',
  'hr', 'wbr', 'time', 'figure', 'figcaption', 'q', 's', 'mark', 'sub', 'sup',
]);

const GLOBAL_ATTRS = new Set(['class', 'lang', 'title']);
const TAG_ATTRS = {
  img: new Set(['alt', 'src']),
  a: new Set(['href']),
  time: new Set(['datetime']),
};

function safeAttrValue(name, tag, value) {
  const v = decodeEntities(value, 20);
  if (/[\u0000-\u001f\u007f]/.test(v)) return null;
  if (name === 'href') {
    if (isSafeAnchor(v) || isSafeUrlLike(v)) return v;
    return null;
  }
  if (name === 'src') {
    if (isSafeUrlLike(v)) return v;
    return null;
  }
  return v;
}

function cleanTag(tag, attrsText) {
  const parts = [];
  if (attrsText) {
    const re = /([^\s"'>\/=]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?/g;
    let m;
    while ((m = re.exec(attrsText))) {
      const name = m[1].toLowerCase();
      if (name.startsWith('on')) continue;
      if (name === 'style') continue;
      if (name === 'srcdoc') continue;
      const allowed = GLOBAL_ATTRS.has(name) || (TAG_ATTRS[tag] && TAG_ATTRS[tag].has(name));
      if (!allowed) continue;
      const raw = m[2] ?? m[3] ?? m[4] ?? '';
      const val = safeAttrValue(name, tag, raw);
      if (val === null) continue;
      parts.push(name + '="' + val.replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;').replace(/>/g, '&gt;') + '"');
    }
  }
  return parts.length ? '<' + tag + ' ' + parts.join(' ') + '>' : '<' + tag + '>';
}

function _unusedStripDangerous() {}

const ALL_DANGEROUS = {
  script: 1, iframe: 1, frame: 1, frameset: 1, object: 1, embed: 1, applet: 1,
  form: 1, svg: 1, math: 1, template: 1, noscript: 1, title: 1, style: 1,
  meta: 1, base: 1, link: 1, audio: 1, video: 1, source: 1, canvas: 1,
  dialog: 1, slot: 1, textarea: 1, select: 1, option: 1, input: 1,
  button: 1, param: 1, xmp: 1, plaintext: 1,
};

// Single pass removing any dangerous-tag subtree.
function stripDangerousTags(s) {
  if (!/[<]/.test(s)) return s;
  let out = '';
  let i = 0;
  let guard = 0;
  while (i < s.length && guard++ < 200000) {
    const lt = s.indexOf('<', i);
    if (lt < 0) {
      out += s.slice(i);
      break;
    }
    out += s.slice(i, lt);
    const m = /^<([a-zA-Z][a-zA-Z0-9:_-]*)/.exec(s.slice(lt, lt + 40));
    if (!m) {
      out += '<';
      i = lt + 1;
      continue;
    }
    const tag = m[1].toLowerCase();
    const gt = s.indexOf('>', lt);
    if (gt < 0) {
      out += s.slice(lt);
      break;
    }
    const isClose = s[lt + 1] === '/';
    if (!ALL_DANGEROUS[tag]) {
      out += s.slice(lt, gt + 1);
      i = gt + 1;
      continue;
    }
    i = gt + 1;
    if (isClose) continue;
    const selfClose = s[gt - 1] === '/';
    if (selfClose) continue;
    // remove matching close with nesting
    let depth = 1;
    let scan = i;
    const openRe = new RegExp('<' + tag + '(?=[\\s/>])', 'gi');
    const closeRe = new RegExp('</' + tag + '(?=[\\s>])', 'gi');
    let result = -1;
    while (depth > 0) {
      openRe.lastIndex = scan;
      closeRe.lastIndex = scan;
      const om = openRe.exec(s);
      const cm = closeRe.exec(s);
      if (!cm) break;
      if (om && om.index < cm.index) {
        const oe = s.indexOf('>', om.index);
        if (oe < 0) break;
        if (s[oe - 1] !== '/') depth++;
        scan = oe + 1;
      } else {
        depth--;
        const ce = s.indexOf('>', cm.index);
        scan = ce < 0 ? s.length : ce + 1;
        if (depth === 0) result = scan;
      }
    }
    if (result < 0) {
      // unterminated dangerous subtree: drop only its open tag body remainder
      continue;
    }
    i = result;
  }
  return out;
}

function removeComments(s) {
  let cur = s;
  for (let i = 0; i < 30; i++) {
    const next = cur
      .replace(/<!--[\s\S]*?(?:-->|$)/g, '')
      .replace(/<![^-][\s\S]*?(?:>|$)/g, '')
      .replace(/<\?[\s\S]*?(?:\?>|>|$)/g, '');
    if (next === cur) break;
    cur = next;
  }
  return cur;
}

export function cleanHtml(input) {
  if (typeof input !== 'string') return input;
  let s = decodeEntities(input, 20);
  s = stripDangerousTags(s);
  s = removeComments(s);
  s = stripDangerousTags(s);
  // tokenize remaining tags
  let out = '';
  let i = 0;
  while (i < s.length) {
    const lt = s.indexOf('<', i);
    if (lt < 0) {
      out += s.slice(i);
      break;
    }
    out += s.slice(i, lt);
    const gt = s.indexOf('>', lt);
    if (gt < 0) {
      out += escapeLt(s.slice(lt));
      break;
    }
    const raw = s.slice(lt + 1, gt);
    const closeM = /^\s*\/\s*([a-zA-Z0-9:_-]+)\s*$/.exec(raw);
    if (closeM) {
      const tag = closeM[1].toLowerCase();
      if (ALLOWED_TAGS.has(tag) && !SELF_CLOSING.has(tag)) out += '</' + tag + '>';
      i = gt + 1;
      continue;
    }
    const openM = /^([a-zA-Z0-9:_-]+)([\s\S]*)$/.exec(raw);
    if (!openM) {
      out += escapeLt(s.slice(lt, gt + 1));
      i = gt + 1;
      continue;
    }
    let tag = openM[1].toLowerCase();
    let attrsText = openM[2];
    const selfClose = /\/\s*$/.test(attrsText);
    if (selfClose) attrsText = attrsText.replace(/\/\s*$/, '');
    if (ALLOWED_TAGS.has(tag)) {
      if (SELF_CLOSING.has(tag)) {
        out += cleanTag(tag, attrsText);
      } else {
        out += cleanTag(tag, attrsText);
      }
    }
    i = gt + 1;
  }
  return out;
}

function escapeLt(s) {
  return s.replace(/</g, '&lt;');
}
