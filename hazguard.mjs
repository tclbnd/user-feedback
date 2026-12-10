import { readFileSync, readdirSync, existsSync, statSync } from 'node:fs'
import { join, resolve, relative, dirname, sep } from 'node:path'
import { fileURLToPath } from 'node:url'
import { createHash } from 'node:crypto'

const CRED_SOURCE = '\\bHAZ_AUTH_[A-Z\\d]{16,}\\b'
const CRED_RE = new RegExp(CRED_SOURCE, 'g')

const CARGO_TYPES = new Set(['GAS_PRESSURE', 'ACID', 'SOLVENT', 'OXIDIZER', 'TOXIC'])
const ESCORT_TIERS = new Set(['gps-only', 'beacon-escort', 'night-ban'])
const RESERVED_KEYS = new Set(['__proto__', 'constructor', 'prototype'])

const cmpCode = (a, b) => (a < b ? -1 : a > b ? 1 : 0)
const toPosix = (p) => String(p).split(sep).join('/')
const readJson = (file) => JSON.parse(readFileSync(file, 'utf8'))
const isFile = (abs) => {
  try { return existsSync(abs) && statSync(abs).isFile() } catch { return false }
}

/* ---------------- URL / address policy ---------------- */

function decodePercentLayers(value, maxLayers = 12) {
  let cur = String(value)
  for (let i = 0; i < maxLayers; i += 1) {
    if (!/%[0-9A-Fa-f]{2}/.test(cur)) break
    cur = cur.replace(/%[0-9A-Fa-f]{2}/g, (m) => String.fromCharCode(parseInt(m.slice(1), 16)))
  }
  return cur
}

function hasEncodingTraversal(rawPath) {
  if (typeof rawPath !== 'string' || rawPath === '') return false
  const decoded = decodePercentLayers(rawPath)
  if (/[\x00-\x1f\x7f]/.test(decoded)) return true
  return decoded.split(/[\\/]/).some((segment) => segment === '..')
}

function parseLooseIpv4(host) {
  const parts = String(host).split('.')
  const parsePart = (p) => {
    if (!/^[0-9a-fA-FxX]+$/.test(p)) return null
    if (/^0[xX][0-9a-fA-F]+$/.test(p)) return parseInt(p, 16)
    if (/^0[0-9]+$/.test(p) && p.length > 1) return parseInt(p, 8)
    if (/^[0-9]+$/.test(p)) return parseInt(p, 10)
    return null
  }
  const nums = parts.map(parsePart)
  if (nums.some((n) => n === null)) return null
  if (parts.length === 1) {
    if (nums[0] > 0xffffffff) return null
    return [(nums[0] >>> 24) & 255, (nums[0] >>> 16) & 255, (nums[0] >>> 8) & 255, nums[0] & 255]
  }
  if (parts.length === 2) {
    if (nums[0] > 255 || nums[1] > 0xffffff) return null
    return [nums[0], (nums[1] >>> 16) & 255, (nums[1] >>> 8) & 255, nums[1] & 255]
  }
  if (parts.length === 3) {
    if (nums[0] > 255 || nums[1] > 255 || nums[2] > 0xffff) return null
    return [nums[0], nums[1], (nums[2] >>> 8) & 255, nums[2] & 255]
  }
  if (parts.length === 4) {
    if (nums.some((n) => n > 255)) return null
    return nums
  }
  return null
}

function ipv4Reserved(b) {
  const [a, b2, c] = b
  if (a === 0) return true
  if (a === 10 || a === 127) return true
  if (a === 169 && b2 === 254) return true
  if (a === 172 && b2 >= 16 && b2 <= 31) return true
  if (a === 192 && b2 === 168) return true
  if (a === 100 && b2 >= 64 && b2 <= 127) return true
  if (a >= 224) return true
  if (a === 192 && b2 === 0 && (c === 0 || c === 2)) return true
  if (a === 192 && b2 === 88 && c === 99) return true
  if (a === 198 && (b2 === 18 || b2 === 19)) return true
  if (a === 198 && b2 === 51 && c === 100) return true
  if (a === 203 && b2 === 0 && c === 113) return true
  return false
}

function parseIpv6(ip) {
  let s = String(ip).split('%')[0]
  const v4Match = /^(.*:)(\d{1,3}(?:\.\d{1,3}){3})$/.exec(s)
  if (v4Match) {
    const v4 = parseLooseIpv4(v4Match[2])
    if (!v4) return null
    const hi = (((v4[0] << 8) | v4[1]) >>> 0).toString(16)
    const lo = (((v4[2] << 8) | v4[3]) >>> 0).toString(16)
    s = `${v4Match[1]}${hi}:${lo}`
  }
  let groups
  const dc = s.indexOf('::')
  if (dc !== -1) {
    const left = s.slice(0, dc).split(':').filter((g) => g !== '')
    const right = s.slice(dc + 2).split(':').filter((g) => g !== '')
    const missing = 8 - left.length - right.length
    if (missing < 0) return null
    groups = [...left, ...Array.from({ length: missing }, () => '0'), ...right]
  } else {
    groups = s.split(':')
  }
  if (groups.length !== 8) return null
  const bytes = []
  for (const g of groups) {
    if (!/^[0-9a-fA-F]{1,4}$/.test(g)) return null
    const n = parseInt(g, 16)
    bytes.push((n >> 8) & 255, n & 255)
  }
  return bytes
}

function ipv6Reserved(b) {
  if (b.every((x) => x === 0)) return true
  if (b.slice(0, 15).every((x) => x === 0) && b[15] === 1) return true
  if (b[0] === 0xff) return true
  if (b[0] === 0xfe && (b[1] & 0xc0) === 0x80) return true
  if ((b[0] & 0xfe) === 0xfc) return true
  if (b.slice(0, 10).every((x) => x === 0) && b[10] === 0xff && b[11] === 0xff) {
    return ipv4Reserved(b.slice(12, 16))
  }
  if (b.slice(0, 12).every((x) => x === 0)) return ipv4Reserved(b.slice(12, 16))
  if (b[0] === 0x20 && b[1] === 0x02) return ipv4Reserved(b.slice(2, 6))
  if (b[0] === 0x20 && b[1] === 0x01 && b[2] === 0x00 && b[3] === 0x00) return true
  if (b[0] === 0x00 && b[1] === 0x64 && b[2] === 0xff && b[3] === 0x9b && b.slice(4, 12).every((x) => x === 0)) {
    return ipv4Reserved(b.slice(12, 16))
  }
  if ((b[8] === 0x00 && b[9] === 0x00) || (b[8] === 0x02 && b[9] === 0x00)) {
    if (b[10] === 0x5e && b[11] === 0xfe) return ipv4Reserved(b.slice(12, 16))
  }
  if (b[0] === 0x20 && b[1] === 0x01 && b[2] === 0x0d && b[3] === 0xb8) return true
  if (b[0] === 0x01 && b[1] === 0x00 && b.slice(2, 8).every((x) => x === 0)) return true
  return false
}

function isPublicHostname(hostname) {
  if (typeof hostname !== 'string' || hostname === '') return false
  if (hostname.startsWith('[')) {
    const end = hostname.indexOf(']')
    if (end < 0) return false
    const bytes = parseIpv6(hostname.slice(1, end))
    return bytes ? !ipv6Reserved(bytes) : false
  }
  const loose = parseLooseIpv4(hostname)
  if (loose) return !ipv4Reserved(loose)
  const lower = hostname.toLowerCase()
  if (lower === 'localhost' || lower.endsWith('.localhost')) return false
  if (lower === 'ip6-localhost' || lower === 'ip6-loopback') return false
  return true
}

// kind 'alarm': public HTTPS only. kind 'guide': public HTTPS or single-slash site path.
function endpointAllowed(kind, value) {
  if (typeof value !== 'string' || value === '') return false
  if (/[\x00-\x1f\x7f]/.test(value) || /\s/.test(value) || value.includes('\\')) return false
  const schemeMatch = /^([A-Za-z][A-Za-z0-9+.-]*):/.exec(value)
  if (schemeMatch) {
    if (schemeMatch[1].toLowerCase() !== 'https') return false
    const rest = value.slice(schemeMatch[0].length)
    if (!rest.startsWith('//')) return false
    const authorityAndTail = rest.slice(2)
    const delim = authorityAndTail.search(/[/?#]/)
    const authority = delim === -1 ? authorityAndTail : authorityAndTail.slice(0, delim)
    const tail = delim === -1 ? '' : authorityAndTail.slice(delim)
    if (authority.includes('@')) return false
    let url
    try {
      url = new URL(value)
    } catch {
      return false
    }
    if (url.protocol.toLowerCase() !== 'https:') return false
    if (url.username !== '' || url.password !== '') return false
    if (!isPublicHostname(url.hostname)) return false
    const rawPath = tail.split(/[?#]/)[0] || '/'
    if (hasEncodingTraversal(rawPath)) return false
    return true
  }
  if (kind !== 'guide') return false
  if (!value.startsWith('/') || value.startsWith('//')) return false
  if (hasEncodingTraversal(value.split(/[?#]/)[0])) return false
  return true
}

/* ---------------- HTML sanitization ---------------- */

const HTML_NAMED_ENTITIES = {
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", colon: ':', nbsp: ' ',
  copy: '©', reg: '®', trade: '™', hellip: '…', mdash: '—', ndash: '–',
  lsquo: '‘', rsquo: '’', ldquo: '“', rdquo: '”',
}

function decodeHtmlEntities(value) {
  let cur = String(value)
  for (let round = 0; round < 4; round += 1) {
    const next = cur.replace(/&(#x[0-9a-fA-F]+|#\d+|[A-Za-z][A-Za-z0-9]{1,12});/g, (m, body) => {
      if (body.charAt(0) === '#') {
        const hex = body.charAt(1) === 'x' || body.charAt(1) === 'X'
        const code = parseInt(hex ? body.slice(2) : body.slice(1), hex ? 16 : 10)
        if (Number.isInteger(code) && code >= 0 && code <= 0x10ffff) return String.fromCodePoint(code)
        return m
      }
      return Object.prototype.hasOwnProperty.call(HTML_NAMED_ENTITIES, body) ? HTML_NAMED_ENTITIES[body] : m
    })
    if (next === cur) break
    cur = next
  }
  return cur
}

const HTML_ALLOWED_TAGS = new Set([
  'a', 'p', 'br', 'hr', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'span', 'div', 'strong', 'b', 'em', 'i',
  'u', 's', 'del', 'ins', 'ul', 'ol', 'li', 'dl', 'dt', 'dd', 'figure', 'figcaption', 'blockquote',
  'cite', 'code', 'pre', 'q', 'small', 'sub', 'sup', 'table', 'thead', 'tbody', 'tfoot', 'tr', 'td',
  'th', 'caption', 'colgroup', 'col', 'img', 'picture',
])
const HTML_DANGER_TAGS = new Set([
  'script', 'style', 'template', 'iframe', 'object', 'embed', 'form', 'svg', 'math', 'applet', 'frame',
  'frameset', 'noscript', 'button', 'select', 'textarea', 'input', 'link', 'meta', 'base', 'param',
])
const HTML_VOID_TAGS = new Set([
  'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'param', 'source',
  'track', 'wbr',
])
const HTML_SAFE_ATTRS = new Set([
  'title', 'alt', 'class', 'id', 'lang', 'dir', 'width', 'height', 'colspan', 'rowspan', 'start',
  'scope', 'datetime', 'loading', 'decoding',
])
const HTML_URL_ATTRS = new Set(['href', 'src'])

function isSafeHtmlUrl(attrName, rawValue) {
  if (rawValue === null || rawValue === undefined) return true
  const decoded = decodeHtmlEntities(String(rawValue))
  const probe = decoded.replace(/[\x00-\x20\x7f\\]/g, '')
  if (attrName === 'src' && /^data:image\/(png|jpe?g|gif|webp)(;|,)/i.test(probe)) return true
  const scheme = /^([a-z][a-z0-9+.-]*):/i.exec(probe)
  if (scheme) {
    const s = scheme[1].toLowerCase()
    if (s === 'http' || s === 'https') {
      try { return isPublicHostname(new URL(probe).hostname) } catch { return false }
    }
    return false
  }
  return true
}

function parseHtmlTag(text, start) {
  let i = start + 1
  if (text.startsWith('!--', start + 1)) {
    const end = text.indexOf('-->', start + 4)
    return { kind: 'comment', end: end === -1 ? text.length : end + 3 }
  }
  if (text.startsWith('![CDATA[', start + 1)) {
    const end = text.indexOf(']]>', start + 9)
    return { kind: 'cdata', end: end === -1 ? text.length : end + 3 }
  }
  if (text.charAt(start + 1) === '!') {
    const end = text.indexOf('>', start + 1)
    return { kind: 'markup-decl', end: end === -1 ? text.length : end + 1 }
  }
  let close = false
  if (text.charAt(i) === '/') { close = true; i += 1 }
  const nameStart = i
  while (i < text.length && /[A-Za-z0-9:-]/.test(text.charAt(i))) i += 1
  const name = text.slice(nameStart, i)
  if (!name) return null
  const attrs = []
  let selfClose = false
  while (i < text.length) {
    const ch = text.charAt(i)
    if (/\s/.test(ch)) { i += 1; continue }
    if (ch === '>') { i += 1; break }
    if (ch === '/' && text.charAt(i + 1) === '>') { selfClose = true; i += 2; break }
    if (ch === '/') { i += 1; continue }
    const aStart = i
    while (i < text.length && !/[\s=/>]/.test(text.charAt(i))) i += 1
    const attrName = text.slice(aStart, i)
    let valueRaw = null
    while (i < text.length && /\s/.test(text.charAt(i))) i += 1
    if (text.charAt(i) === '=') {
      i += 1
      while (i < text.length && /\s/.test(text.charAt(i))) i += 1
      const q = text.charAt(i)
      if (q === '"' || q === "'") {
        i += 1
        const vStart = i
        while (i < text.length && text.charAt(i) !== q) i += 1
        valueRaw = text.slice(vStart, i)
        if (text.charAt(i) === q) i += 1
      } else {
        const vStart = i
        while (i < text.length && !/\s/.test(text.charAt(i)) && text.charAt(i) !== '>') i += 1
        valueRaw = text.slice(vStart, i)
      }
    }
    if (attrName) attrs.push({ name: attrName, valueRaw })
  }
  return { kind: 'tag', name, close, selfClose, attrs, end: i }
}

function renderOpenTag(name, attrs, selfClose) {
  let out = `<${name}`
  for (const a of attrs) {
    if (a.valueRaw === null || a.valueRaw === undefined) out += ` ${a.name}`
    else out += ` ${a.name}="${a.valueRaw}"`
  }
  return out + (selfClose ? ' />' : '>')
}

function sanitizeHtml(input) {
  const text = String(input)
  const out = []
  let i = 0
  const skipStack = []
  while (i < text.length) {
    const lt = text.indexOf('<', i)
    if (lt === -1) {
      if (skipStack.length === 0) out.push(text.slice(i))
      break
    }
    if (skipStack.length === 0) out.push(text.slice(i, lt))
    const parsed = parseHtmlTag(text, lt)
    if (!parsed) {
      if (skipStack.length === 0) out.push('<')
      i = lt + 1
      continue
    }
    i = parsed.end
    if (parsed.kind !== 'tag') continue // comments / CDATA / declarations are dropped
    const name = parsed.name.toLowerCase()
    if (parsed.close) {
      if (skipStack.length > 0) {
        if (skipStack[skipStack.length - 1] === name) skipStack.pop()
        else {
          const idx = skipStack.lastIndexOf(name)
          if (idx !== -1) skipStack.length = idx
          else skipStack.pop()
        }
      } else if (HTML_ALLOWED_TAGS.has(name)) {
        out.push(`</${name}>`)
      }
      continue
    }
    if (skipStack.length > 0) {
      if (!parsed.selfClose && !HTML_VOID_TAGS.has(name)) skipStack.push(name)
      continue
    }
    if (HTML_DANGER_TAGS.has(name)) {
      if (!HTML_VOID_TAGS.has(name) && !parsed.selfClose) skipStack.push(name)
      continue
    }
    if (HTML_ALLOWED_TAGS.has(name)) {
      const kept = []
      for (const a of parsed.attrs) {
        const an = a.name.toLowerCase()
        if (an.startsWith('on') || an === 'style') continue
        if (HTML_URL_ATTRS.has(an)) {
          if (!isSafeHtmlUrl(an, a.valueRaw)) continue
          kept.push({ name: an, valueRaw: a.valueRaw })
        } else if (HTML_SAFE_ATTRS.has(an)) {
          kept.push({ name: an, valueRaw: a.valueRaw })
        }
      }
      out.push(renderOpenTag(name, kept, parsed.selfClose))
      continue
    }
    // unknown tag: unwrap, keep its text and safe inner markup
  }
  return out.join('')
}

/* ---------------- CSS sanitization ---------------- */

const CSS_ALLOWED_PROPS = new Set([
  'color', 'background', 'background-color', 'background-image', 'background-position', 'background-size',
  'background-repeat', 'background-attachment', 'background-clip', 'background-origin',
  'font', 'font-family', 'font-size', 'font-style', 'font-variant', 'font-weight', 'font-stretch',
  'line-height', 'letter-spacing', 'word-spacing', 'text-align', 'text-decoration', 'text-decoration-color',
  'text-decoration-line', 'text-decoration-style', 'text-indent', 'text-transform', 'text-overflow',
  'white-space', 'word-break', 'word-wrap', 'overflow-wrap', 'width', 'min-width', 'max-width', 'height',
  'min-height', 'max-height', 'margin', 'margin-top', 'margin-right', 'margin-bottom', 'margin-left',
  'padding', 'padding-top', 'padding-right', 'padding-bottom', 'padding-left', 'border', 'border-width',
  'border-style', 'border-color', 'border-top', 'border-right', 'border-bottom', 'border-left',
  'border-top-width', 'border-right-width', 'border-bottom-width', 'border-left-width',
  'border-top-style', 'border-right-style', 'border-bottom-style', 'border-left-style',
  'border-top-color', 'border-right-color', 'border-bottom-color', 'border-left-color', 'border-radius',
  'border-top-left-radius', 'border-top-right-radius', 'border-bottom-right-radius',
  'border-bottom-left-radius', 'display', 'visibility', 'opacity', 'overflow', 'overflow-x', 'overflow-y',
  'position', 'top', 'right', 'bottom', 'left', 'z-index', 'float', 'clear', 'flex', 'flex-grow',
  'flex-shrink', 'flex-basis', 'flex-direction', 'flex-wrap', 'justify-content', 'align-items',
  'align-self', 'align-content', 'order', 'gap', 'row-gap', 'column-gap', 'grid', 'grid-template',
  'grid-template-columns', 'grid-template-rows', 'grid-template-areas', 'grid-column', 'grid-row',
  'grid-auto-columns', 'grid-auto-rows', 'grid-auto-flow', 'place-items', 'place-content', 'box-sizing',
  'box-shadow', 'text-shadow', 'clip', 'clip-path', 'cursor', 'pointer-events', 'user-select', 'transform',
  'transform-origin', 'transition', 'transition-property', 'transition-duration', 'transition-timing-function',
  'transition-delay', 'animation', 'animation-name', 'animation-duration', 'animation-timing-function',
  'animation-delay', 'animation-iteration-count', 'animation-direction', 'animation-fill-mode',
  'animation-play-state', 'list-style', 'list-style-type', 'list-style-position', 'table-layout',
  'border-collapse', 'border-spacing', 'caption-side', 'vertical-align', 'object-fit', 'object-position',
  'outline', 'outline-width', 'outline-style', 'outline-color', 'outline-offset', 'appearance', 'resize',
  'writing-mode', 'direction',
])

function stripCssComments(css) {
  return String(css).replace(/\/\*[\s\S]*?\*\//g, '')
}

function decodeCssEscapes(value) {
  return String(value).replace(/\\([0-9a-fA-F]{1,6})(?:[ \t\n\r\f]?)?|\\([\s\S])/g, (m, hex, single) => {
    if (hex !== undefined) return String.fromCharCode(parseInt(hex, 16))
    return single
  })
}

function splitTopLevelDecls(body) {
  const decls = []
  let parenDepth = 0
  let quote = null
  let start = 0
  for (let i = 0; i < body.length; i += 1) {
    const ch = body.charAt(i)
    if (quote) { if (ch === quote) quote = null; continue }
    if (ch === '"' || ch === "'") { quote = ch; continue }
    if (ch === '(') parenDepth += 1
    else if (ch === ')') parenDepth -= 1
    else if (ch === ';' && parenDepth === 0) { decls.push(body.slice(start, i)); start = i + 1 }
  }
  decls.push(body.slice(start))
  return decls
}

function cssValueDangerous(value) {
  const semantic = decodeCssEscapes(value).toLowerCase()
  if (/javascript:|vbscript:|expression\s*\(|-moz-binding|progid:|@import|@charset|@namespace|behavior\s*:/.test(semantic)) {
    return true
  }
  const urlRe = /url\s*\(([^)]*)\)/g
  let m
  while ((m = urlRe.exec(semantic)) !== null) {
    const u = m[1].trim().replace(/^['"]|['"]$/g, '')
    const sm = /^([a-z][a-z0-9+.-]*):/.exec(u)
    if (sm && sm[1] !== 'http' && sm[1] !== 'https') return true
  }
  return false
}

function filterCssDecls(body) {
  const kept = []
  for (const rawDecl of splitTopLevelDecls(body)) {
    const decl = rawDecl.trim()
    if (!decl) continue
    const colon = decl.indexOf(':')
    if (colon <= 0) continue
    const prop = decodeCssEscapes(decl.slice(0, colon)).trim().toLowerCase()
    const value = decl.slice(colon + 1).trim()
    if (!/^[a-z-]+$/.test(prop) || !CSS_ALLOWED_PROPS.has(prop)) continue
    if (cssValueDangerous(value)) continue
    kept.push(`${prop}: ${value}`)
  }
  return kept
}

function parseCssBlocks(css) {
  const blocks = []
  let buf = ''
  let i = 0
  let quote = null
  while (i < css.length) {
    const ch = css.charAt(i)
    if (quote) { buf += ch; if (ch === quote) quote = null; i += 1; continue }
    if (ch === '"' || ch === "'") { quote = ch; buf += ch; i += 1; continue }
    if (ch === '{') {
      let depth = 1
      let j = i + 1
      let q = null
      while (j < css.length && depth > 0) {
        const c2 = css.charAt(j)
        if (q) { if (c2 === q) q = null }
        else if (c2 === '"' || c2 === "'") q = c2
        else if (c2 === '{') depth += 1
        else if (c2 === '}') depth -= 1
        j += 1
      }
      blocks.push({ prelude: buf, body: css.slice(i + 1, j - 1) })
      buf = ''
      i = j
      continue
    }
    if (ch === ';') {
      if (buf.trim()) blocks.push({ prelude: buf.trim(), body: null })
      buf = ''
      i += 1
      continue
    }
    buf += ch
    i += 1
  }
  if (buf.trim()) blocks.push({ prelude: buf.trim(), body: null })
  return blocks
}

function sanitizeCss(input) {
  const css = stripCssComments(String(input))
  const out = []
  for (const block of parseCssBlocks(css)) {
    if (block.body === null) continue // bare at-statements such as @import are dropped
    const prelude = block.prelude.trim()
    const at = /^@([a-z-]+)/i.exec(prelude)
    if (at) {
      const name = at[1].toLowerCase()
      if (name === 'media' || name === 'supports' || name === 'keyframes' || name === '-webkit-keyframes') {
        const inner = sanitizeCss(block.body)
        if (inner) out.push(`${prelude}{${inner}}`)
      }
      continue
    }
    const decls = filterCssDecls(block.body)
    if (decls.length) out.push(`${prelude} { ${decls.join('; ')} }`)
  }
  return out.join('\n')
}

/* ---------------- config cleaning ---------------- */

const CONTROL_CHAR_RE = /[\x00-\x1f\x7f]/

function purgeReservedKeys(value, removed) {
  if (Array.isArray(value)) {
    for (const item of value) purgeReservedKeys(item, removed)
    return
  }
  if (value && typeof value === 'object') {
    for (const key of Object.keys(value)) {
      if (RESERVED_KEYS.has(key)) {
        delete value[key]
        removed.keys += 1
      } else {
        purgeReservedKeys(value[key], removed)
      }
    }
  }
}

function cleanHeaderMap(headers) {
  const entries = Object.entries(headers)
  const counts = new Map()
  for (const [name] of entries) {
    const key = name.toLowerCase()
    counts.set(key, (counts.get(key) || 0) + 1)
  }
  const survivors = {}
  let deleted = 0
  for (const [name, value] of entries) {
    const duplicated = (counts.get(name.toLowerCase()) || 0) > 1
    const controlled = CONTROL_CHAR_RE.test(name) ||
      (typeof value === 'string' && CONTROL_CHAR_RE.test(value))
    if (duplicated || controlled) {
      deleted += 1
    } else {
      survivors[name] = value
    }
  }
  return { survivors, deleted }
}

function cleanHeaderList(list) {
  const normalized = list.map((entry) => {
    if (Array.isArray(entry) && entry.length >= 2) return { name: String(entry[0]), value: entry[1] }
    if (entry && typeof entry === 'object') return { name: String(entry.name ?? ''), value: entry.value }
    const s = String(entry)
    const idx = s.indexOf(':')
    return idx === -1 ? { name: s, value: '' } : { name: s.slice(0, idx).trim(), value: s.slice(idx + 1).trim() }
  })
  const counts = new Map()
  for (const h of normalized) counts.set(h.name.toLowerCase(), (counts.get(h.name.toLowerCase()) || 0) + 1)
  const survivors = []
  let deleted = 0
  for (const h of normalized) {
    const duplicated = (counts.get(h.name.toLowerCase()) || 0) > 1
    const controlled = CONTROL_CHAR_RE.test(h.name) || (typeof h.value === 'string' && CONTROL_CHAR_RE.test(h.value))
    if (duplicated || controlled) deleted += 1
    else survivors.push([h.name, h.value])
  }
  return { survivors, deleted }
}

function normalizePlate(raw) {
  return String(raw == null ? '' : raw)
    .trim()
    .replace(/\s+/g, '-')
    .replace(/-+/g, '-')
    .toUpperCase()
}

function buildDuplicatePlates(permits) {
  const groups = new Map()
  for (const permit of permits) {
    if (!permit || typeof permit !== 'object') continue
    const parkId = String(permit.parkId ?? '')
    const permitPlate = normalizePlate(permit.permitPlate)
    const key = `${parkId}\u0000${permitPlate}`
    if (!groups.has(key)) groups.set(key, { parkId, permitPlate, permitIds: [] })
    groups.get(key).permitIds.push(String(permit.permitId ?? ''))
  }
  const result = []
  for (const group of groups.values()) {
    if (group.permitIds.length > 1) {
      group.permitIds.sort(cmpCode)
      result.push({ parkId: group.parkId, permitPlate: group.permitPlate, permitIds: group.permitIds })
    }
  }
  result.sort((a, b) => cmpCode(a.parkId, b.parkId) || cmpCode(a.permitPlate, b.permitPlate))
  return result
}

// Enumerate every directed simple cycle once, rendered closed and starting at
// the smallest node id: "a->b->a". Self loops render "a->a".
function enumerateCycles(nodeIds, adjacency) {
  const ids = [...new Set(nodeIds.map((id) => String(id)))].sort(cmpCode)
  const adj = new Map()
  for (const id of ids) {
    const raw = adjacency.get(id) || []
    adj.set(id, [...new Set(raw.map((d) => String(d)))].sort(cmpCode))
  }
  const cycles = new Set()
  for (const start of ids) {
    const path = [start]
    const onPath = new Set([start])
    const dfs = (cur) => {
      for (const next of adj.get(cur) || []) {
        if (next === start) {
          cycles.add(`${[...path, start].join('->')}`)
          continue
        }
        if (cmpCode(next, start) < 0 || onPath.has(next)) continue
        path.push(next)
        onPath.add(next)
        dfs(next)
        path.pop()
        onPath.delete(next)
      }
    }
    dfs(start)
  }
  return [...cycles].sort(cmpCode)
}

function buildCorridorCycles(permits) {
  const byPark = new Map()
  for (const permit of permits) {
    if (!permit || typeof permit !== 'object') continue
    const parkId = String(permit.parkId ?? '')
    if (!byPark.has(parkId)) byPark.set(parkId, [])
    byPark.get(parkId).push(permit)
  }
  const result = []
  for (const [parkId, parkPermits] of byPark) {
    const adjacency = new Map()
    const nodeIds = []
    for (const permit of parkPermits) {
      const id = String(permit.permitId ?? '')
      nodeIds.push(id)
      const gates = Array.isArray(permit.nextGates) ? permit.nextGates : []
      adjacency.set(id, gates)
      for (const gate of gates) nodeIds.push(String(gate))
    }
    for (const corridor of enumerateCycles(nodeIds, adjacency)) {
      result.push({ parkId, corridor })
    }
  }
  result.sort((a, b) => cmpCode(a.parkId, b.parkId) || cmpCode(a.corridor, b.corridor))
  return result
}

function cleanConfig(config) {
  const gateConfig = config && typeof config === 'object' ? config : {}
  const removed = { endpoints: 0, groups: 0, policies: 0, headers: 0, keys: 0 }
  purgeReservedKeys(gateConfig, removed)
  const permits = Array.isArray(gateConfig.gatePermits) ? gateConfig.gatePermits : []

  for (const permit of permits) {
    if (!permit || typeof permit !== 'object') continue

    for (const field of ['fenceAlarmUrl', 'loadingGuideUrl', 'routeMapUrl']) {
      if (!Object.prototype.hasOwnProperty.call(permit, field)) continue
      const value = permit[field]
      if (value === null || value === undefined) continue
      const kind = field === 'fenceAlarmUrl' ? 'alarm' : 'guide'
      if (!endpointAllowed(kind, value)) {
        delete permit[field]
        removed.endpoints += 1
      }
    }

    if (Array.isArray(permit.cargoGroups)) {
      const seen = new Set()
      const normalized = []
      for (const item of permit.cargoGroups) {
        if (typeof item !== 'string') { removed.groups += 1; continue }
        const code = item.trim().toUpperCase()
        if (!CARGO_TYPES.has(code)) { removed.groups += 1; continue }
        if (seen.has(code)) continue
        seen.add(code)
        normalized.push(code)
      }
      permit.cargoGroups = normalized
    }

    if (Object.prototype.hasOwnProperty.call(permit, 'escortRule')) {
      const value = permit.escortRule
      if (typeof value === 'string') {
        const tier = value.trim().toLowerCase()
        if (ESCORT_TIERS.has(tier)) permit.escortRule = tier
        else { delete permit.escortRule; removed.policies += 1 }
      } else {
        delete permit.escortRule
        removed.policies += 1
      }
    }

    if (permit.gateHeaders && typeof permit.gateHeaders === 'object') {
      if (Array.isArray(permit.gateHeaders)) {
        const { survivors, deleted } = cleanHeaderList(permit.gateHeaders)
        permit.gateHeaders = survivors
        removed.headers += deleted
      } else {
        const { survivors, deleted } = cleanHeaderMap(permit.gateHeaders)
        permit.gateHeaders = survivors
        removed.headers += deleted
      }
    }

    if (typeof permit.loadingNoteHtml === 'string') {
      permit.loadingNoteHtml = sanitizeHtml(permit.loadingNoteHtml)
    }
    if (typeof permit.emergencyTipHtml === 'string') {
      permit.emergencyTipHtml = sanitizeHtml(permit.emergencyTipHtml)
    }
    if (typeof permit.gateBannerCss === 'string') {
      permit.gateBannerCss = sanitizeCss(permit.gateBannerCss)
    }
  }

  return {
    gateConfig,
    removed,
    duplicate_plates: buildDuplicatePlates(permits),
    corridor_cycles: buildCorridorCycles(permits),
  }
}

/* ---------------- release audit ---------------- */

function walkFiles(directory) {
  const out = []
  const walk = (dir) => {
    let entries
    try {
      entries = readdirSync(dir, { withFileTypes: true })
    } catch {
      return
    }
    for (const ent of entries) {
      const full = join(dir, ent.name)
      if (ent.isDirectory()) walk(full)
      else if (ent.isFile()) out.push(toPosix(relative(directory, full)))
    }
  }
  walk(directory)
  return out.sort(cmpCode)
}

const SRI_ALG_LENGTH = { md5: 16, sha1: 20, sha256: 32, sha384: 48, sha512: 64 }
const SRI_STRONG_RANK = { sha256: 1, sha384: 2, sha512: 3 }

function parseSriToken(token) {
  const m = /^([A-Za-z0-9]+)-([A-Za-z0-9+/]*={0,2})$/.exec(String(token).trim())
  if (!m) return { alg: null, b64: null, well: false }
  const alg = m[1].toLowerCase()
  const b64 = m[2]
  const len = SRI_ALG_LENGTH[alg]
  let well = false
  if (len && /^[A-Za-z0-9+/]*={0,2}$/.test(b64) && b64.length % 4 === 0) {
    try {
      const buf = Buffer.from(b64, 'base64')
      if (buf.length === len && buf.toString('base64') === b64) well = true
    } catch {
      well = false
    }
  }
  return { alg, b64, well }
}

function evaluateSri(entryAbs, sriField) {
  const tokens = []
  const pushField = (field) => {
    if (typeof field === 'string') {
      field.split(/\s+/).filter(Boolean).forEach((t) => tokens.push(t))
    } else if (Array.isArray(field)) {
      for (const item of field) {
        if (typeof item === 'string') item.split(/\s+/).filter(Boolean).forEach((t) => tokens.push(t))
      }
    } else if (field && typeof field === 'object') {
      for (const value of Object.values(field)) pushField(value)
    }
  }
  pushField(sriField)
  if (tokens.length === 0) return 'missing'
  const parsed = tokens.map(parseSriToken)
  const strong = parsed.filter((p) => SRI_STRONG_RANK[p.alg])
  if (strong.length > 0) {
    const bestAlg = strong.map((p) => p.alg).sort((a, b) => SRI_STRONG_RANK[b] - SRI_STRONG_RANK[a])[0]
    const group = parsed.filter((p) => p.alg === bestAlg)
    const digest = createHash(bestAlg).update(readFileSync(entryAbs)).digest('base64')
    if (group.some((p) => p.well && p.b64 === digest)) return null
    if (group.some((p) => !p.well)) return 'malformed'
    return 'mismatch'
  }
  if (parsed.some((p) => p.alg === 'sha1' || p.alg === 'md5')) return 'weak_algorithm'
  return 'malformed'
}

function looksLikeSourceMap(abs, rel) {
  if (/\.map$/i.test(rel)) return true
  if (!/\.json$/i.test(rel)) return false
  try {
    const doc = JSON.parse(readFileSync(abs, 'utf8'))
    return !!doc && doc.version === 3 && (typeof doc.mappings === 'string' || Array.isArray(doc.sections))
  } catch {
    return false
  }
}

function auditDirectory(directory) {
  const manifest = readJson(join(directory, 'park-gate-manifest.json'))
  const bundles = manifest && manifest.gateBundles && typeof manifest.gateBundles === 'object'
    ? manifest.gateBundles
    : {}
  const bundleIds = Object.keys(bundles)
  const brokenRefs = []
  const sriIssues = []
  const referenced = new Set()
  const graph = new Map()

  for (const bundleId of bundleIds) {
    const bundle = bundles[bundleId] || {}
    const requested = []
    const seenRequested = new Set()
    const addRequest = (p) => {
      if (typeof p !== 'string' || p === '') return
      if (!seenRequested.has(p)) { seenRequested.add(p); requested.push(p) }
    }
    addRequest(bundle.entryPath)
    if (Array.isArray(bundle.resourcePaths)) bundle.resourcePaths.forEach(addRequest)

    for (const requestedPath of requested) {
      const abs = resolve(directory, requestedPath)
      referenced.add(toPosix(relative(directory, abs)))
      if (!isFile(abs)) brokenRefs.push({ bundleId, requestedPath })
    }

    if (typeof bundle.entryPath === 'string' && bundle.entryPath !== '') {
      const entryAbs = resolve(directory, bundle.entryPath)
      if (isFile(entryAbs)) {
        const reason = evaluateSri(entryAbs, bundle.entrySri)
        if (reason) sriIssues.push({ bundleId, entryPath: bundle.entryPath, reason })
      }
    }

    const deps = Array.isArray(bundle.requiresBundles)
      ? bundle.requiresBundles.filter((d) => typeof d === 'string')
      : []
    graph.set(bundleId, [...new Set(deps)])
  }
  for (const deps of graph.values()) {
    for (const d of deps) if (!graph.has(d)) graph.set(d, [])
  }
  const moduleCycles = enumerateCycles([...graph.keys()], graph)

  const files = walkFiles(directory)
  const orphanFiles = files.filter((rel) => {
    if (rel === 'park-gate-manifest.json') return false
    if (referenced.has(rel)) return false
    const abs = join(directory, rel.split('/').join(sep))
    if (looksLikeSourceMap(abs, rel)) return false
    return true
  })

  const hazAuthSites = scanHazAuthSites(directory, files)

  return {
    bundle_count: bundleIds.length,
    broken_refs: brokenRefs,
    sri_issues: sriIssues,
    orphan_files: orphanFiles,
    module_cycles: moduleCycles,
    haz_auth_sites: hazAuthSites,
  }
}

/* ---------------- SourceMap v3 credential tracing ---------------- */

const B64_VLQ = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/'
const VLQ_INDEX = new Map([...B64_VLQ].map((ch, i) => [ch, i]))

function decodeVlqSegment(segment) {
  const values = []
  let result = 0
  let shift = 0
  for (const ch of segment) {
    const digit = VLQ_INDEX.get(ch)
    if (digit === undefined) throw new Error('bad VLQ character')
    result += (digit & 31) << shift
    if (digit & 32) {
      shift += 5
      if (shift > 35) throw new Error('VLQ overflow')
    } else {
      values.push((result >> 1) * (result & 1 ? -1 : 1))
      result = 0
      shift = 0
    }
  }
  if (shift !== 0) throw new Error('truncated VLQ segment')
  return values
}

function parseDataUriMap(ref) {
  if (!ref.startsWith('data:')) return null
  const comma = ref.indexOf(',')
  if (comma === -1) return null
  const meta = ref.slice(5, comma)
  const payload = ref.slice(comma + 1)
  const text = /;base64(?:;|$)/i.test(meta)
    ? Buffer.from(payload, 'base64').toString('utf8')
    : decodeURIComponent(payload)
  return JSON.parse(text)
}

function loadMapDoc(ref, baseDir, depth = 0) {
  if (depth > 8 || typeof ref !== 'string' || ref === '') return null
  if (ref.startsWith('data:')) {
    try {
      return { doc: parseDataUriMap(ref), baseDir }
    } catch {
      return null
    }
  }
  let abs
  if (ref.startsWith('file:')) {
    try { abs = fileURLToPath(ref) } catch { return null }
  } else if (/^[a-z][a-z0-9+.-]*:/i.test(ref)) {
    return null // remote maps are out of scope for the offline audit
  } else {
    abs = resolve(baseDir, ref)
  }
  try {
    return { doc: JSON.parse(readFileSync(abs, 'utf8')), baseDir: dirname(abs) }
  } catch {
    return null
  }
}

function makeAnchorUnit(doc, baseDir, offsetLine, offsetCol) {
  const anchorsByLine = new Map()
  const state = { src: 0, origLine: 0, origCol: 0 }
  const lines = typeof doc.mappings === 'string' ? doc.mappings.split(';') : []
  lines.forEach((lineText, localLine) => {
    const globalLine = localLine + offsetLine
    const anchors = []
    let genCol = 0
    for (const segment of lineText.split(',')) {
      if (segment === '') {
        // An empty mapping segment blocks the immediately preceding anchor.
        if (anchors.length > 0) anchors[anchors.length - 1].blocked = true
        continue
      }
      let values
      try {
        values = decodeVlqSegment(segment)
      } catch {
        break // a bad line only loses the remainder of that line
      }
      if (values.length === 0) continue
      genCol += values[0]
      const anchor = {
        col: genCol + (localLine === 0 ? offsetCol : 0),
        seq: anchors.length,
        hasSource: false,
        srcIdx: state.src,
        origLine: state.origLine,
        origCol: state.origCol,
        blocked: false,
      }
      if (values.length >= 4) {
        state.src += values[1]
        state.origLine += values[2]
        state.origCol += values[3]
        anchor.hasSource = true
        anchor.srcIdx = state.src
        anchor.origLine = state.origLine
        anchor.origCol = state.origCol
      }
      anchors.push(anchor)
    }
    anchorsByLine.set(globalLine, anchors)
  })
  return {
    baseDir,
    sourceRoot: typeof doc.sourceRoot === 'string' ? doc.sourceRoot : '',
    sources: Array.isArray(doc.sources) ? doc.sources : [],
    sourcesContent: Array.isArray(doc.sourcesContent) ? doc.sourcesContent : null,
    anchorsByLine,
  }
}

function buildMapUnits(doc, baseDir, offsetLine = 0, offsetCol = 0, depth = 0) {
  const units = []
  if (!doc || typeof doc !== 'object' || depth > 8) return units
  if (Array.isArray(doc.sections)) {
    for (const section of doc.sections) {
      if (!section || typeof section !== 'object') continue
      const offLine = offsetLine + (Number(section.offset && section.offset.line) || 0)
      const offCol = offsetCol + (Number(section.offset && section.offset.column) || 0)
      if (section.map && typeof section.map === 'object') {
        units.push(...buildMapUnits(section.map, baseDir, offLine, offCol, depth + 1))
      } else if (typeof section.url === 'string') {
        const loaded = loadMapDoc(section.url, baseDir, depth + 1)
        if (loaded) units.push(...buildMapUnits(loaded.doc, loaded.baseDir, offLine, offCol, depth + 1))
      }
    }
    return units
  }
  units.push(makeAnchorUnit(doc, baseDir, offsetLine, offsetCol))
  return units
}

function extractSourceMappingUrl(text) {
  const m = /sourceMappingURL\s*=\s*([^\s*'"]+)/g.exec(text)
  return m ? m[1] : null
}

function lineColumnAt(text, index) {
  let line = 1
  let lineStart = 0
  for (let i = 0; i < index; i += 1) {
    if (text.charCodeAt(i) === 10) {
      line += 1
      lineStart = i + 1
    }
  }
  return { line, column: index - lineStart + 1 }
}

function credentialConfirmedAt(content, line1, col1, credential) {
  const lines = content.split(/\r\n|\r|\n/)
  if (line1 < 1 || line1 > lines.length) return false
  const line = lines[line1 - 1]
  const start = col1 - 1
  if (start < 0 || start + credential.length > line.length) return false
  if (line.slice(start, start + credential.length) !== credential) return false
  const re = new RegExp(CRED_SOURCE, 'g')
  re.lastIndex = start
  const m = re.exec(line)
  return !!m && m.index === start && m[0] === credential
}

function traceCredentialSite(directory, genRel, text, match, units) {
  const pos = lineColumnAt(text, match.index)
  const site = {
    generated_file: genRel,
    generated_line: pos.line,
    generated_column: pos.column,
    original_source: null,
    original_line: null,
    original_column: null,
    confirmed: false,
  }
  if (!units || units.length === 0) return site
  const matchCol0 = pos.column - 1
  let best = null
  let bestUnit = null
  for (const unit of units) {
    const anchors = unit.anchorsByLine.get(pos.line - 1)
    if (!anchors) continue
    for (const anchor of anchors) {
      if (anchor.blocked || !anchor.hasSource) continue
      if (anchor.col <= matchCol0 &&
        (!best || anchor.col > best.col || (anchor.col === best.col && anchor.seq > best.seq))) {
        best = anchor
        bestUnit = unit
      }
    }
  }
  if (!best || !bestUnit) return site
  const sourceName = bestUnit.sources[best.srcIdx]
  if (typeof sourceName !== 'string') return site
  const sourceAbs = resolve(bestUnit.baseDir, bestUnit.sourceRoot || '.', sourceName)
  site.original_source = toPosix(relative(directory, sourceAbs))
  site.original_line = best.origLine + 1
  site.original_column = best.origCol + 1
  let originalContent = null
  if (bestUnit.sourcesContent && typeof bestUnit.sourcesContent[best.srcIdx] === 'string') {
    originalContent = bestUnit.sourcesContent[best.srcIdx]
  } else {
    try {
      originalContent = readFileSync(sourceAbs, 'utf8')
    } catch {
      originalContent = null
    }
  }
  if (typeof originalContent === 'string') {
    site.confirmed = credentialConfirmedAt(
      originalContent, site.original_line, site.original_column, match[0],
    )
  }
  return site
}

function scanHazAuthSites(directory, files) {
  const sites = []
  for (const rel of files) {
    if (!/\.(?:m?js|cjs)$/i.test(rel)) continue
    const abs = join(directory, rel.split('/').join(sep))
    let text
    try {
      text = readFileSync(abs, 'utf8')
    } catch {
      continue
    }
    const matches = [...text.matchAll(CRED_RE)]
    if (matches.length === 0) continue
    const directive = extractSourceMappingUrl(text)
    let units = []
    if (directive) {
      const loaded = loadMapDoc(directive, dirname(abs))
      if (loaded) units = buildMapUnits(loaded.doc, loaded.baseDir)
    }
    for (const m of matches) {
      sites.push(traceCredentialSite(directory, rel, text, m, units))
    }
  }
  sites.sort((a, b) =>
    cmpCode(a.generated_file, b.generated_file) ||
    a.generated_line - b.generated_line ||
    a.generated_column - b.generated_column)
  return sites
}

/* ---------------- CLI ---------------- */

function main() {
  const [command, input, release] = process.argv.slice(2)
  if (command === 'clean') {
    console.log(JSON.stringify(cleanConfig(readJson(input))))
    return
  }
  if (command === 'audit') {
    console.log(JSON.stringify(auditDirectory(input)))
    return
  }
  if (command === 'bench') {
    const start = performance.now()
    const permitCount = cleanConfig(readJson(input)).gateConfig.gatePermits.length
    const bundleCount = auditDirectory(release).bundle_count
    const elapsedMs = performance.now() - start
    const rssMib = process.memoryUsage().rss / (1024 * 1024)
    console.log(JSON.stringify({
      permit_count: permitCount,
      bundle_count: bundleCount,
      elapsed_ms: Math.round(elapsedMs * 1000) / 1000,
      peak_rss_mib: Math.round(rssMib * 10) / 10,
    }))
    return
  }
  console.error('usage: node hazguard.mjs clean CONFIG | audit DIRECTORY | bench CONFIG DIRECTORY')
  process.exitCode = 1
}

const invokedEntry = process.argv[1] ? resolve(process.argv[1]) : ''
if (invokedEntry === fileURLToPath(import.meta.url)) main()

export {
  cleanConfig,
  auditDirectory,
  enumerateCycles,
  normalizePlate,
  sanitizeHtml,
  sanitizeCss,
  endpointAllowed,
  scanHazAuthSites,
}
