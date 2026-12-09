import assert from "node:assert/strict";
import { test } from "node:test";
import { cleanStyle, sanitizeHtml, safeEndpoint } from "../style.mjs";

const base = (over = {}) => ({
  id: "walk",
  version: 8,
  sources: { ground: { type: "vector", tiles: ["/tiles/{z}/{x}/{y}.pbf"] } },
  layers: [],
  ...over,
});

test("well-formed style is accepted and returned as a sanitized copy", () => {
  const input = base();
  const result = cleanStyle(input);
  assert.equal(result.accepted, true);
  assert.deepEqual(result.reasons, []);
  assert.notEqual(result.style, input);
  assert.deepEqual(result.style, input);
});

test("non-object input yields a null id and shape failure", () => {
  assert.deepEqual(cleanStyle(null), { id: null, accepted: false, reasons: ["shape"] });
  assert.deepEqual(cleanStyle("x"), { id: null, accepted: false, reasons: ["shape"] });
  assert.deepEqual(cleanStyle(42), { id: null, accepted: false, reasons: ["shape"] });
});

test("a missing identifier is reported as null while the body is still validated", () => {
  const result = cleanStyle({ version: 8, sources: base().sources, layers: [] });
  assert.equal(result.id, null);
  assert.equal(result.accepted, true);
  const broken = cleanStyle({
    version: 8, sources: { s: { type: "vector", url: "http://x/y" } }, layers: [],
  });
  assert.equal(broken.id, null);
  assert.deepEqual(broken.reasons, ["tile-url"]);
});

test("wrong version or missing top-level members is a shape failure", () => {
  assert.deepEqual(cleanStyle(base({ version: 7 })).reasons, ["shape"]);
  assert.deepEqual(cleanStyle({ ...base(), sources: null }).reasons, ["shape"]);
  assert.deepEqual(cleanStyle({ ...base(), layers: {} }).reasons, ["shape"]);
});

test("cleartext and malformed tile endpoints are rejected", () => {
  const http = base({ sources: { s: { type: "vector", url: "http://tiles.example.org/x" } } });
  assert.deepEqual(cleanStyle(http).reasons, ["tile-url"]);
  const privateHost = base({ sources: { s: { type: "raster", url: "https://router.home/x" } } });
  assert.deepEqual(cleanStyle(privateHost).reasons, ["tile-url"]);
  const traversal = base({ sources: { s: { type: "vector", tiles: ["/a/%2e%2e/b"] } } });
  assert.deepEqual(cleanStyle(traversal).reasons, ["tile-url"]);
  const empty = base({ sources: { s: { type: "vector", tiles: [] } } });
  assert.deepEqual(cleanStyle(empty).reasons, ["tile-url"]);
  const badType = base({ sources: { s: { type: "geojson", tiles: ["/x"] } } });
  assert.deepEqual(cleanStyle(badType).reasons, ["tile-url"]);
});

test("public and in-site endpoints pass while private addresses fail", () => {
  for (const good of [
    "https://tiles.example.org/a/{z}.pbf",
    "/tiles/a/b.pbf",
    "https://8.8.8.8/tile",
    "https://[2606:4700:4700::1111]/tile",
  ]) assert.equal(safeEndpoint(good), true, good);
  for (const bad of [
    "//tiles.example.org/x",
    "https://10.0.0.1/x",
    "https://192.168.0.1/x",
    "https://172.20.0.1/x",
    "https://127.0.0.1/x",
    "https://169.254.1.1/x",
    "https://[::1]/x",
    "https://[fe80::1]/x",
    "https://[::ffff:127.0.0.1]/x",
    "https://intranet/x",
    "https://u@h.example.org/x",
    "/a/../b",
    "https://h.example.org\\@evil.example.org/x",
  ]) assert.equal(safeEndpoint(bad), false, bad);
});

test("sprite and glyphs failures get their own reason codes", () => {
  assert.deepEqual(cleanStyle(base({ sprite: "http://icons.example.org/x" })).reasons, ["sprite-url"]);
  assert.deepEqual(
    cleanStyle(base({ sprite: [{ id: "a", url: "/a" }, { id: "a", url: "/b" }] })).reasons,
    ["sprite-url"],
  );
  assert.deepEqual(cleanStyle(base({ glyphs: "https://fonts.local/g" })).reasons, ["glyphs-url"]);
});

test("reserved keys anywhere trigger reserved-key", () => {
  const input = base({ layers: [{ id: "x", type: "background", paint: { __proto__: 1 } }] });
  assert.deepEqual(cleanStyle(input).reasons, ["reserved-key"]);
  const spriteId = base({ sprite: [{ id: "constructor", url: "/icons/x" }] });
  assert.deepEqual(cleanStyle(spriteId).reasons, ["reserved-key"]);
  const sourceKey = base({ sources: { prototype: { type: "vector", tiles: ["/t"] } } });
  assert.deepEqual(cleanStyle(sourceKey).reasons, ["reserved-key", "tile-url"]);
});

test("layers need unique ids, existing sources, and a valid shape", () => {
  const dup = base({ layers: [
    { id: "a", type: "background" },
    { id: "a", type: "background" },
  ] });
  assert.deepEqual(cleanStyle(dup).reasons, ["shape"]);
  const unknownSource = base({ layers: [{ id: "a", type: "symbol", source: "ghost" }] });
  assert.deepEqual(cleanStyle(unknownSource).reasons, ["layer-source"]);
  const missingSource = base({ layers: [{ id: "a", type: "symbol" }] });
  assert.deepEqual(cleanStyle(missingSource).reasons, ["layer-source"]);
  const backgroundOk = base({ layers: [{ id: "bg", type: "background" }] });
  assert.equal(cleanStyle(backgroundOk).accepted, true);
});

test("zoom values must stay within 0..24 and be ordered", () => {
  assert.deepEqual(cleanStyle(base({ minzoom: 25 })).reasons, ["zoom"]);
  assert.deepEqual(cleanStyle(base({ maxzoom: -1 })).reasons, ["zoom"]);
  assert.deepEqual(cleanStyle(base({ minzoom: 20, maxzoom: 10 })).reasons, ["zoom"]);
  const layerZoom = base({ layers: [{ id: "bg", type: "background", minzoom: "a" }] });
  assert.deepEqual(cleanStyle(layerZoom).reasons, ["zoom"]);
});

test("filters are bounded expression trees with known operators", () => {
  const ok = base({ layers: [{ id: "bg", type: "background",
    filter: ["all", ["==", ["get", "class"], "museum"], ["has", "open"]] }] });
  assert.equal(cleanStyle(ok).accepted, true);
  const unknown = base({ layers: [{ id: "bg", type: "background",
    filter: ["eval", "1+1"] }] });
  assert.deepEqual(cleanStyle(unknown).reasons, ["filter"]);
  const nest = (n) => {
    let node = ["==", 1, 1];
    for (let k = 1; k < n; k++) node = ["all", node];
    return node;
  };
  assert.equal(cleanStyle(base({ layers: [{ id: "bg", type: "background",
    filter: nest(12) }] })).accepted, true);
  assert.deepEqual(
    cleanStyle(base({ layers: [{ id: "bg", type: "background", filter: nest(13) }] })).reasons,
    ["filter"],
  );
  const literal = base({ layers: [{ id: "bg", type: "background",
    filter: ["literal", ["anything-goes", ["nested"]]] }] });
  assert.equal(cleanStyle(literal).accepted, true);
});

test("multiple reasons are deduplicated and sorted", () => {
  const input = {
    id: "mix", version: 8,
    sources: { s: { type: "vector", url: "http://x.local/y" } },
    glyphs: "https://g.local/z",
    layers: [{ id: "l", type: "symbol", source: "missing", minzoom: 30 }],
  };
  assert.deepEqual(cleanStyle(input).reasons,
    ["glyphs-url", "layer-source", "tile-url", "zoom"]);
});

test("popup and attribution sanitization keeps safe formatting only", () => {
  const input = base({
    sources: {
      ground: {
        type: "vector", tiles: ["/t.pbf"],
        attribution: "<small>地图 &copy; 城市</small><script>x</script>",
      },
    },
    layers: [{ id: "p", type: "background",
      popup: '<b>馆</b><iframe>secret</iframe><a href="/routes/x">路线</a>' +
             '<a href="javascript:alert(1)" onclick="x()">bad</a>' }],
  });
  const result = cleanStyle(input);
  assert.equal(result.accepted, true);
  assert.equal(result.style.sources.ground.attribution, "<small>地图 © 城市</small>");
  assert.equal(result.style.layers[0].popup,
    "<b>馆</b><a href=\"/routes/x\">路线</a><a>bad</a>");
  assert.equal(input.layers[0].popup.includes("iframe"), true); // original untouched
});

test("sanitizeHtml handles comments, entities, and inline styles", () => {
  assert.equal(sanitizeHtml("a<!-- c -->b"), "ab");
  assert.equal(sanitizeHtml('<a href="&#106;avascript:1">x</a>'), "<a>x</a>");
  assert.equal(
    sanitizeHtml('<p style="color: #ff0000; position: fixed; font-weight: 700">x</p>'),
    '<p style="color: #ff0000; font-weight: 700">x</p>',
  );
  assert.equal(sanitizeHtml("<em>keep</em> <unknown>text</unknown>"), "<em>keep</em> text");
});
