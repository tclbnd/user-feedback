import { safeMedia } from "./policy.mjs";

const MAX_DEPTH = 8;
const MAX_TOKENS = 128;
const OPEN = new Set(["note", "quote"]);

function findClose(text, from) {
  let quote = null;
  for (let i = from; i < text.length - 2; i++) {
    const ch = text[i];
    if (quote) {
      if (ch === "\\") i++;
      else if (ch === quote) quote = null;
    } else if (ch === '"') {
      quote = ch;
    } else if (ch === ">" && text[i + 1] === "}" && text[i + 2] === "}") {
      return i;
    }
  }
  return -1;
}

function unescapeQuoted(value) {
  return value.replace(/\\(.)/g, (match, ch) => (ch === '"' || ch === "\\") ? ch : match);
}

function parseToken(inner) {
  const trimmed = inner.trim();
  const wrap = /^(\/?)(note|quote)$/.exec(trimmed);
  if (wrap) {
    return wrap[1] ? { type: "close", name: wrap[2] } : { type: "open", name: wrap[2] };
  }
  const figure = /^figure\s+"((?:[^"\\]|\\.)*)"\s+"((?:[^"\\]|\\.)*)"\s*\/?$/.exec(trimmed);
  if (figure) {
    return { type: "figure", src: unescapeQuoted(figure[1]), caption: unescapeQuoted(figure[2]) };
  }
  return { type: "bad" };
}

function escapeAttr(value) {
  return value.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

// 记号在正文净化前解析；返回中间标记和被拒绝的记号数。
export function expandShortcodes(body) {
  let output = "";
  const stack = [];
  let tokens = 0;
  let refused = 0;
  let pos = 0;

  while (pos < body.length) {
    const start = body.indexOf("{{<", pos);
    if (start === -1) {
      output += body.slice(pos);
      break;
    }
    output += body.slice(pos, start);
    const end = findClose(body, start + 3);
    if (end === -1) {
      output += body.slice(start);
      break;
    }
    const inner = body.slice(start + 3, end);
    pos = end + 3;
    tokens++;
    if (tokens > MAX_TOKENS) { // 超额记号剔除
      refused++;
      continue;
    }
    const token = parseToken(inner);
    if (token.type === "bad") {
      refused++;
    } else if (token.type === "open") {
      if (!OPEN.has(token.name) || stack.length >= MAX_DEPTH) {
        refused++;
      } else {
        stack.push(token.name);
        output += "<blockquote>";
      }
    } else if (token.type === "close") {
      if (stack.length === 0 || stack[stack.length - 1] !== token.name) {
        refused++;
      } else {
        stack.pop();
        output += "</blockquote>";
      }
    } else if (token.type === "figure") {
      if (!safeMedia(token.src)) {
        refused++;
      } else {
        const caption = escapeAttr(token.caption);
        output += '<figure><img src="' + escapeAttr(token.src) + '" alt="' + caption + '">' +
          "<figcaption>" + token.caption + "</figcaption></figure>";
      }
    }
  }
  while (stack.length) {
    stack.pop();
    output += "</blockquote>";
  }
  return { markup: output, refused };
}
