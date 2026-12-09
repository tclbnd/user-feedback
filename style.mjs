function endpoint(value) {
  return typeof value === "string" && (/^https:\/\//i.test(value) || /^\/(?!\/)/.test(value));
}

export function cleanStyle(input) {
  const id = typeof input?.id === "string" ? input.id : null;
  if (id === null || input.version !== 8 || !input.sources || !Array.isArray(input.layers)) {
    return { id, accepted: false, reasons: ["shape"] };
  }
  for (const source of Object.values(input.sources)) {
    if (!source || (source.url && !endpoint(source.url)) ||
        (source.tiles && (!Array.isArray(source.tiles) || !source.tiles.every(endpoint)))) {
      return { id, accepted: false, reasons: ["tile-url"] };
    }
  }
  return { id, accepted: true, reasons: [], style: structuredClone(input) };
}
