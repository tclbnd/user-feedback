import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

function writable(dir) {
  try {
    const probe = fs.mkdtempSync(path.join(dir, "svgshield-probe-"));
    fs.rmSync(probe, { recursive: true, force: true });
    return true;
  } catch { return false; }
}

if (!process.env.SHIELD_TMP) {
  const candidates = [os.tmpdir(), path.dirname(fileURLToPath(import.meta.url))];
  for (const dir of candidates) {
    if (writable(dir)) { process.env.SHIELD_TMP = dir; break; }
  }
  if (!process.env.SHIELD_TMP) process.env.SHIELD_TMP = os.tmpdir();
}
