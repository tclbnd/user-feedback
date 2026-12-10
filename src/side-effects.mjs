// package.json `sideEffects` 规则：布尔值、字符串通配或字符串数组。
// `*` 不跨越 `/`，`**` 可以跨越任意目录层级；无分隔符的模式同时匹配文件名。

function escapeRegExpChar(ch) {
  return `\\${ch}`;
}

export function globToRegExp(pattern) {
  let source = '^';
  for (let i = 0; i < pattern.length; i += 1) {
    const ch = pattern[i];
    if (ch === '*' && pattern[i + 1] === '*') {
      i += 1;
      if (pattern[i + 1] === '/') {
        // `**/` matches zero or more path segments.
        source += '(?:.*/)?';
        i += 1;
      } else {
        source += '.*';
      }
    } else if (ch === '*') {
      source += '[^/]*';
    } else if (ch === '?') {
      source += '[^/]';
    } else if ('\\^$.|+()[]{}'.includes(ch)) {
      source += escapeRegExpChar(ch);
    } else {
      source += ch;
    }
  }
  return new RegExp(`${source}$`);
}

export function normalizeSideEffectPattern(pattern) {
  let value = String(pattern);
  while (value.startsWith('./')) value = value.slice(2);
  return value;
}

export function createSideEffectPredicate(manifest) {
  const declared = manifest
    && Object.prototype.hasOwnProperty.call(manifest, 'sideEffects')
    ? manifest.sideEffects
    : true;

  if (declared === undefined || declared === true) return () => true;
  if (declared === false) return () => false;

  const patterns = Array.isArray(declared) ? declared : [declared];
  const matchers = patterns
    .filter((pattern) => typeof pattern === 'string' && pattern.length > 0)
    .map((pattern) => globToRegExp(normalizeSideEffectPattern(pattern)));

  return (path) => {
    const base = path.slice(path.lastIndexOf('/') + 1);
    return matchers.some((matcher) => matcher.test(path) || matcher.test(base));
  };
}

// Backwards-compatible name used by the initial implementation.
export const sideEffectRule = createSideEffectPredicate;
