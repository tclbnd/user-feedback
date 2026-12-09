import { mkdtempSync, rmSync, writeFileSync, mkdirSync } from "node:fs";
import { join } from "node:path";
import { auditPackage, cleanStyle } from "./mapshield.mjs";

const root = mkdtempSync(join(process.cwd(), ".mapshield-bench-"));
try {
  const dist = join(root, "dist");
  mkdirSync(dist);
  const modules = {};
  for (let i = 0; i < 320; i++) {
    const entry = `zone-${i}.mjs`;
    modules[i] = { entry };
    writeFileSync(join(dist, entry), `// MAP_MARK_ZONE_${i}\n`);
  }
  writeFileSync(join(root, "map-package.json"), JSON.stringify({ modules }));

  const input = { id: "zone", version: 8, layers: [], sources: { base: { tiles: ["/tiles/{z}/{x}/{y}.pbf"] } } };
  const start = performance.now();
  const styles = Array.from({ length: 1600 }, () => cleanStyle(input));
  const release = auditPackage(root);
  console.log(JSON.stringify({
    styles: styles.length, accepted: styles.filter(item => item.accepted).length,
    markers: release.markers.length, mapped: release.markers.filter(item => item.original).length,
    issues: release.issues.length, rss_bytes: process.resourceUsage().maxRSS * 1024,
    seconds: (performance.now() - start) / 1000,
  }));
} finally {
  rmSync(root, { recursive: true, force: true });
}
