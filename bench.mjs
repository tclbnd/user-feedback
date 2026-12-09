import { mkdtempSync, rmSync, writeFileSync, mkdirSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { createHash } from "node:crypto";
import { auditPackage, cleanStyle } from "./mapshield.mjs";

const root = mkdtempSync(join(tmpdir(), "mapshield-bench-"));
try {
  const dist = join(root, "dist");
  mkdirSync(dist);
  const modules = {};
  const style = {
    id: "zone", version: 8,
    sources: { base: { type: "vector", tiles: ["/tiles/{z}/{x}/{y}.pbf"] } },
    sprite: "/icons/district",
    glyphs: "/fonts/{fontstack}/{range}.pbf",
    layers: [{
      id: "museums", type: "symbol", source: "base", minzoom: 8, maxzoom: 22,
      filter: ["==", ["get", "class"], "museum"],
      popup: "<strong>Museum</strong><iframe>x</iframe><a href=\"/r\">route</a>",
    }],
  };

  for (let i = 0; i < 320; i++) {
    const dir = join(dist, "zone-" + i);
    mkdirSync(dir);
    const entry = `zone-${i}/entry.mjs`;
    const withMap = i < 60;
    const body = "// MAP_MARK_ZONE_" + i + "\n" +
      (withMap ? "//# sourceMappingURL=entry.mjs.map\n" : "");
    writeFileSync(join(dir, "entry.mjs"), body);
    writeFileSync(join(dir, "style.json"), JSON.stringify({ version: 8 }));
    writeFileSync(join(dir, "district.json"), "{}");
    writeFileSync(join(dir, "district.png"), Buffer.alloc(8));
    if (withMap) {
      writeFileSync(join(dir, "entry.mjs.map"), JSON.stringify({
        version: 3, sources: ["route.ts"], names: [], mappings: "GAGE",
      }));
    }
    modules["zone-" + i] = {
      entry,
      style: `zone-${i}/style.json`,
      sprite: `zone-${i}/district`,
      integrity: {
        [entry]: "sha256-" + createHash("sha256").update(body).digest("base64"),
      },
    };
  }
  writeFileSync(join(root, "map-package.json"), JSON.stringify({ modules }));

  const start = performance.now();
  const styles = Array.from({ length: 1600 }, () => cleanStyle(style));
  const release = auditPackage(root);
  const seconds = (performance.now() - start) / 1000;
  console.log(JSON.stringify({
    styles: styles.length,
    accepted: styles.filter(item => item.accepted).length,
    modules: Object.keys(modules).length,
    markers: release.markers.length,
    mapped: release.markers.filter(item => item.original).length,
    issues: release.issues.length,
    cycles: release.cycles.length,
    rss_bytes: process.resourceUsage().maxRSS * 1024,
    seconds,
  }));
} finally {
  rmSync(root, { recursive: true, force: true });
}
