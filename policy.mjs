export const idPattern = /^[A-Za-z][A-Za-z0-9_-]{0,63}$/;
export const record = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
export const object = (value) => record(value) ? value : {};
export const list = (value) => Array.isArray(value) ? value : [];

export function scrubKeys(config, count) {
  for (const name of ["__proto__", "constructor", "prototype"]) {
    if (!Object.hasOwn(config, name)) continue;
    delete config[name];
    count.removed_keys++;
  }
}

export function safeUrl(value, relative = false) {
  return typeof value === "string" &&
    (/^https:\/\//i.test(value) || (relative && value.startsWith("/")));
}

export function cleanHtml(input) {
  return typeof input === "string"
    ? input.replace(/<!--[\s\S]*?-->/g, "").replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi, "") : "";
}

export function cleanStyle(input) {
  return typeof input === "string" ? input.trim() : "";
}
