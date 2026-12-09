export const list = (value) => Array.isArray(value) ? value : [];
export const object = (value) => value && typeof value === "object" && !Array.isArray(value);

export function httpsUrl(value) {
  if (typeof value !== "string" || !/^https:\/\//i.test(value)) return null;
  try {
    const url = new URL(value);
    return url.username || url.password ? null : url;
  } catch {
    return null;
  }
}

export function cleanMarkup(value) {
  return typeof value === "string" ? value.replace(/<!--[\s\S]*?-->/g, "") : "";
}
