// 模块源文本扫描：注释消隐、顶层语句切分、声明与导入导出记录抽取。

const PURE_RE = /^\/\*\s*#__PURE__\s*\*\/$/;
const IDENT_HEAD = /[A-Za-z_$]/;
const IDENT_BODY = /[A-Za-z0-9_$]/;

const KEYWORD = new Set([
  'await', 'break', 'case', 'catch', 'class', 'const', 'continue',
  'default', 'delete', 'do', 'else', 'export', 'extends', 'finally', 'for',
  'function', 'if', 'import', 'in', 'instanceof', 'let', 'new', 'return',
  'static', 'super', 'switch', 'this', 'throw', 'try', 'typeof', 'var', 'void',
  'while', 'with', 'yield', 'async', 'of', 'as', 'from', 'true', 'false',
  'null', 'undefined',
]);

const BLOCK_HEAD = [
  'function', 'async function', 'class', 'if', 'for', 'while', 'do', 'try',
  'switch', 'export function', 'export async function', 'export class',
  'export default function', 'export default async function', 'export default class',
  '{', 'label',
];

// 把注释换成等长空白，字符串与模板字面量原样保留，并记下纯净标记的位置。
export function blank(source) {
  const total = source.length;
  const pureAt = [];
  const parts = [];
  let keep = 0;
  let at = 0;
  let touched = false;
  const spaces = (from, to) => {
    let out = '';
    for (let k = from; k < to; k += 1) out += source[k] === '\n' ? '\n' : ' ';
    return out;
  };
  while (at < total) {
    const ch = source[at];
    const ahead = source[at + 1];
    if (ch === '/' && (ahead === '/' || ahead === '*')) {
      let stop;
      if (ahead === '/') {
        stop = source.indexOf('\n', at);
        if (stop < 0) stop = total;
      } else {
        const close = source.indexOf('*/', at + 2);
        stop = close < 0 ? total : close + 2;
        if (PURE_RE.test(source.slice(at, stop))) pureAt.push(at);
      }
      if (at > keep) parts.push(source.slice(keep, at));
      parts.push(spaces(at, stop));
      keep = stop;
      at = stop;
      touched = true;
      continue;
    }
    if (ch === '"' || ch === "'" || ch === '`') {
      at += 1;
      while (at < total && source[at] !== ch) at += source[at] === '\\' ? 2 : 1;
      at += 1;
      continue;
    }
    at += 1;
  }
  if (!touched) return { code: source, pureAt };
  if (total > keep) parts.push(source.slice(keep, total));
  return { code: parts.join(''), pureAt };
}

function blockish(text) {
  const head = text.trimStart();
  for (const word of BLOCK_HEAD) {
    if (word === 'label' || word === '{') continue;
    if (head.startsWith(word) && !IDENT_BODY.test(head[word.length] || ' ')) return true;
  }
  return head.startsWith('{');
}

// 按顶层分号与顶层块收尾的右花括号切分语句，括号与字符串内部不切。
export function splitTop(code, pureAt) {
  const spans = [];
  const total = code.length;
  let depth = 0;
  let start = 0;
  let at = 0;
  let quote = null;
  const push = (from, to) => {
    const text = code.slice(from, to);
    if (!text.trim()) return;
    const pure = pureAt.some((spot) => spot >= from && spot < to);
    spans.push({ start: from, end: to, text, pure });
  };
  while (at < total) {
    const ch = code[at];
    if (quote) {
      if (ch === '\\') {
        at += 2;
        continue;
      }
      if (ch === quote) quote = null;
      at += 1;
      continue;
    }
    if (ch === '"' || ch === "'" || ch === '`') {
      quote = ch;
      at += 1;
      continue;
    }
    if (ch === '(' || ch === '[' || ch === '{') {
      depth += 1;
      at += 1;
      continue;
    }
    if (ch === ')' || ch === ']' || ch === '}') {
      depth -= 1;
      at += 1;
      if (depth === 0 && ch === '}' && blockish(code.slice(start, at))) {
        push(start, at);
        start = at;
      }
      continue;
    }
    if (ch === ';' && depth === 0) {
      at += 1;
      push(start, at);
      start = at;
      continue;
    }
    at += 1;
  }
  push(start, total);
  return spans;
}

// 字符串与模板内容清空，供标识符扫描使用，括号层次保持不变。
export function wipeText(code) {
  const total = code.length;
  let out = '';
  let at = 0;
  while (at < total) {
    const ch = code[at];
    if (ch === '"' || ch === "'") {
      out += ' ';
      at += 1;
      while (at < total && code[at] !== ch) {
        if (code[at] === '\\') {
          out += '  ';
          at += 2;
          continue;
        }
        out += code[at] === '\n' ? '\n' : ' ';
        at += 1;
      }
      if (at < total) {
        out += ' ';
        at += 1;
      }
      continue;
    }
    // 模板字面量的文本部分清空，内插表达式保留。
    if (ch === '`') {
      out += ' ';
      at += 1;
      while (at < total && code[at] !== '`') {
        if (code[at] === '\\') {
          out += '  ';
          at += 2;
          continue;
        }
        if (code[at] === '$' && code[at + 1] === '{') {
          out += '  ';
          at += 2;
          let depth = 1;
          while (at < total) {
            const inner = code[at];
            if (inner === '{') depth += 1;
            else if (inner === '}') {
              depth -= 1;
              if (depth === 0) {
                out += ' ';
                at += 1;
                break;
              }
            }
            out += inner;
            at += 1;
          }
          continue;
        }
        out += code[at] === '\n' ? '\n' : ' ';
        at += 1;
      }
      if (at < total) {
        out += ' ';
        at += 1;
      }
      continue;
    }
    out += ch;
    at += 1;
  }
  return out;
}

function prevVisible(text, at) {
  let k = at - 1;
  while (k >= 0 && /\s/.test(text[k])) k -= 1;
  return k >= 0 ? text[k] : '';
}

// 判定标识符前面的点号是成员访问还是三点展开。
function afterMemberDot(text, at) {
  let k = at - 1;
  while (k >= 0 && /\s/.test(text[k])) k -= 1;
  if (k < 0 || text[k] !== '.') return false;
  return text[k - 1] !== '.';
}

function nextVisible(text, at) {
  let k = at;
  while (k < text.length && /\s/.test(text[k])) k += 1;
  return k < text.length ? { ch: text[k], at: k } : { ch: '', at: k };
}

// 扫描语句里的自由标识符，跳过属性名、对象字面量键名与关键字。
export function freeNames(wiped) {
  const found = new Set();
  const total = wiped.length;
  let at = 0;
  while (at < total) {
    if (!IDENT_HEAD.test(wiped[at])) {
      at += 1;
      continue;
    }
    let end = at + 1;
    while (end < total && IDENT_BODY.test(wiped[end])) end += 1;
    const word = wiped.slice(at, end);
    const before = prevVisible(wiped, at);
    const after = nextVisible(wiped, end);
    const isProperty = afterMemberDot(wiped, at);
    const isKey = after.ch === ':' && (before === '{' || before === ',');
    if (!KEYWORD.has(word) && !isProperty && !isKey) found.add(word);
    at = end;
  }
  return found;
}

// 逐处记录命名空间对象上的属性访问与下标访问。
export function namespaceUse(wiped, names) {
  const report = new Map();
  for (const name of names) report.set(name, { props: new Set(), dynamic: false });
  if (names.size === 0) return report;
  const total = wiped.length;
  let at = 0;
  while (at < total) {
    if (!IDENT_HEAD.test(wiped[at])) {
      at += 1;
      continue;
    }
    let end = at + 1;
    while (end < total && IDENT_BODY.test(wiped[end])) end += 1;
    const word = wiped.slice(at, end);
    if (names.has(word) && !afterMemberDot(wiped, at)) {
      const slot = report.get(word);
      const after = nextVisible(wiped, end);
      let dotAt = -1;
      if (after.ch === '.') {
        dotAt = after.at;
      } else if (after.ch === '?' && wiped[after.at + 1] === '.') {
        dotAt = after.at + 1;
      }
      if (dotAt >= 0) {
        const tail = nextVisible(wiped, dotAt + 1);
        if (IDENT_HEAD.test(tail.ch)) {
          let stop = tail.at + 1;
          while (stop < total && IDENT_BODY.test(wiped[stop])) stop += 1;
          slot.props.add(wiped.slice(tail.at, stop));
        } else {
          // `ns.` followed by something that is not a plain identifier is
          // dynamic (for example `ns?.[key]` or malformed source).
          slot.dynamic = true;
        }
      } else {
        slot.dynamic = true;
      }
    }
    at = end;
  }
  return report;
}

function splitTopLevel(text, separator) {
  const parts = [];
  let depth = 0;
  let start = 0;
  let quote = null;
  for (let at = 0; at < text.length; at += 1) {
    const ch = text[at];
    if (quote) {
      if (ch === '\\') at += 1;
      else if (ch === quote) quote = null;
      continue;
    }
    if (ch === '"' || ch === "'" || ch === '`') {
      quote = ch;
      continue;
    }
    if (ch === '(' || ch === '[' || ch === '{') depth += 1;
    else if (ch === ')' || ch === ']' || ch === '}') depth -= 1;
    else if (ch === separator && depth === 0) {
      parts.push(text.slice(start, at));
      start = at + 1;
    }
  }
  parts.push(text.slice(start));
  return parts.filter((part) => part.trim());
}

function specifiers(body) {
  return splitTopLevel(body, ',').map((item) => {
    const words = item.trim().split(/\s+as\s+/);
    const outer = words[0].trim();
    const inner = (words[1] || words[0]).trim();
    return { outer, inner };
  });
}

function leadName(text) {
  const match = text.trim().match(/^([A-Za-z_$][A-Za-z0-9_$]*)/);
  return match ? match[1] : null;
}

const BARE_IMPORT = /^\s*import\s*(['"])([^'"]+)\1/;
const FROM_IMPORT = /^\s*import\b\s*([\s\S]+?)\s*from\s*(['"])([^'"]+)\2/;
const STAR_AS = /^\s*export\s*\*\s*as\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*from\s*(['"])([^'"]+)\2/;
const STAR_ALL = /^\s*export\s*\*\s*from\s*(['"])([^'"]+)\1/;
const NAMED_FROM = /^\s*export\s*\{([^}]*)\}\s*from\s*(['"])([^'"]+)\2/;
const NAMED_LOCAL = /^\s*export\s*\{([^}]*)\}\s*;?\s*$/;
const DEFAULT_EXPORT = /^\s*export\s+default\b/;
const EXPORT_DECL = /^\s*export\s+(const|let|var|function|class|async\s+function)\b([\s\S]*)$/;
const PLAIN_DECL = /^\s*(const|let|var|function|class|async\s+function)\b([\s\S]*)$/;

function declaredNames(kind, rest) {
  if (kind === 'function' || kind === 'class' || /async/.test(kind)) {
    const name = leadName(rest);
    return name ? [name] : [];
  }
  const body = rest.split('\n').join(' ');
  return splitTopLevel(body, ',')
    .map((part) => leadName(part))
    .filter((name) => name !== null);
}

// 标识符扫描用的无字符串文本按需生成，标准规模下不为每条语句常驻一份副本。
export function wipedOf(record) {
  if (record.wiped === null) record.wiped = wipeText(record.text);
  return record.wiped;
}

const CALL_KEYWORD_PREV = new Set(['function', 'class', 'if', 'for', 'while', 'switch', 'catch', 'with']);

// 轻量判断声明初始化文本里是否出现真正的调用括号。参数列表（包括 function
// 名称后的参数表）不会被当成调用；嵌套函数体内的调用仍按保守的副作用扫描处理。
export function declarationHasCall(record) {
  if (!record || record.kind !== 'decl') return false;
  const kind = record.initKind || '';
  if (kind === 'function' || kind === 'class' || /(?:async\s+)?(?:function|class)/.test(kind)) {
    return false;
  }
  const text = wipedOf(record);
  const tokens = [];
  let at = 0;
  while (at < text.length) {
    const ch = text[at];
    if (/\s/.test(ch)) {
      at += 1;
      continue;
    }
    if (IDENT_HEAD.test(ch)) {
      let end = at + 1;
      while (end < text.length && IDENT_BODY.test(text[end])) end += 1;
      tokens.push({ type: 'ident', text: text.slice(at, end) });
      at = end;
      continue;
    }
    if (ch === '/' && text[at + 1] === '/') {
      const end = text.indexOf('\n', at);
      at = end < 0 ? text.length : end;
      continue;
    }
    if (ch === '/' && text[at + 1] === '*') {
      const end = text.indexOf('*/', at + 2);
      at = end < 0 ? text.length : end + 2;
      continue;
    }
    tokens.push({ type: 'punct', text: ch });
    at += 1;
  }

  const bracketStack = [];
  for (let i = 0; i < tokens.length; i += 1) {
    const token = tokens[i];
    if (token.text === '{' ) {
      const previous = tokens[i - 1];
      const afterValue = previous && (
        previous.text === '=' || previous.text === '(' || previous.text === ','
        || previous.text === '[' || previous.text === ':' || previous.text === '?'
        || previous.text === '=>' || previous.text === 'return'
      );
      bracketStack.push({ kind: '{', context: afterValue ? 'object' : 'block' });
    } else if (token.text === '}') {
      if (bracketStack.length && bracketStack.at(-1).kind === '{') bracketStack.pop();
    } else if (token.text === '(') {
      const previous = tokens[i - 1];
      const before = tokens[i - 2];
      const top = bracketStack.at(-1);
      const propertyKeyPosition = previous
        && previous.type === 'ident'
        && before
        && before.type === 'punct'
        && (before.text === '{' || before.text === ',')
        && top
        && top.kind === '{'
        && top.context === 'object';
      const methodModifier = before
        && before.type === 'ident'
        && ['async', 'get', 'set'].includes(before.text)
        && top
        && top.kind === '{';
      if (propertyKeyPosition || methodModifier) {
        bracketStack.push({ kind: '(' });
        continue;
      }
      if (previous && previous.type === 'punct' && (previous.text === ')' || previous.text === ']' || previous.text === '.')) {
        return true;
      }
      if (previous && previous.type === 'ident') {
        if (CALL_KEYWORD_PREV.has(previous.text)) {
          bracketStack.push({ kind: '(' });
          continue;
        }
        if (before && before.type === 'ident' && before.text === 'function') {
          bracketStack.push({ kind: '(' });
          continue;
        }
        return true;
      }
      bracketStack.push({ kind: '(' });
    } else if (token.text === ')') {
      if (bracketStack.length && bracketStack.at(-1).kind === '(') bracketStack.pop();
    } else if (token.text === '[') {
      bracketStack.push({ kind: '[' });
    } else if (token.text === ']') {
      if (bracketStack.length && bracketStack.at(-1).kind === '[') bracketStack.pop();
    }
  }
  return false;
}

// 把一条顶层语句归类成导入、重导出、声明或副作用语句。
function shape(span) {
  const text = span.text;
  const base = { span, text, pure: span.pure, wiped: null };
  let match = text.match(STAR_AS);
  if (match) return { ...base, kind: 'star-as', local: match[1], source: match[3] };
  match = text.match(STAR_ALL);
  if (match) return { ...base, kind: 'star', source: match[2] };
  match = text.match(NAMED_FROM);
  if (match) {
    return { ...base, kind: 'reexport', source: match[3], items: specifiers(match[1]) };
  }
  match = text.match(NAMED_LOCAL);
  if (match) return { ...base, kind: 'export-list', items: specifiers(match[1]) };
  match = text.match(FROM_IMPORT);
  if (match) {
    const clause = match[1].trim();
    const source = match[3];
    const binds = [];
    const braced = clause.match(/\{([^}]*)\}/);
    const front = clause.replace(/\{[^}]*\}/, '').replace(/,\s*$/, '').trim();
    for (const piece of splitTopLevel(front, ',')) {
      const star = piece.match(/^\s*\*\s*as\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*$/);
      if (star) binds.push({ local: star[1], imported: '*' });
      else {
        const name = leadName(piece);
        if (name) binds.push({ local: name, imported: 'default' });
      }
    }
    if (braced) {
      for (const item of specifiers(braced[1])) {
        binds.push({ local: item.inner, imported: item.outer });
      }
    }
    return { ...base, kind: 'import', source, binds };
  }
  match = text.match(BARE_IMPORT);
  if (match) return { ...base, kind: 'bare', source: match[2] };
  if (DEFAULT_EXPORT.test(text)) {
    return { ...base, kind: 'decl', names: ['default'], exported: ['default'], initKind: 'default' };
  }
  match = text.match(EXPORT_DECL);
  if (match) {
    const names = declaredNames(match[1], match[2]);
    return { ...base, kind: 'decl', names, exported: names, initKind: match[1] };
  }
  match = text.match(PLAIN_DECL);
  if (match) {
    const names = declaredNames(match[1], match[2]);
    return { ...base, kind: 'decl', names, exported: [], initKind: match[1] };
  }
  return { ...base, kind: 'effect' };
}

export function classify(span) {
  return shape(span);
}

export function parseModule(source) {
  const { code, pureAt } = blank(source);
  const spans = splitTop(code, pureAt);
  return spans.map((span) => classify(span));
}
