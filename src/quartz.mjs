// Basic 6-field UTC cron schedule helper.
export class CronError extends Error {
  constructor(msg) { super(msg); this.name = "CronError"; }
}

function parseField(raw, min, max) {
  if (raw === "*" || raw === "?") {
    const a = [];
    for (let i = min; i <= max; i++) a.push(i);
    return a;
  }
  const out = new Set();
  for (const part of raw.split(",")) {
    if (part.startsWith("*/")) {
      const step = Number(part.slice(2));
      if (!Number.isInteger(step) || step < 1) throw new CronError(`Invalid step: ${part}`);
      for (let v = min; v <= max; v += step) out.add(v);
    } else if (part.includes("-")) {
      const [s, e] = part.split("-").map(Number);
      if (!Number.isInteger(s) || !Number.isInteger(e) || s < min || e > max || s > e) {
        throw new CronError(`Invalid range: ${part}`);
      }
      for (let v = s; v <= e; v++) out.add(v);
    } else {
      const n = Number(part);
      if (!Number.isInteger(n) || n < min || n > max) throw new CronError(`Invalid value: ${part}`);
      out.add(n);
    }
  }
  return [...out].sort((a, b) => a - b);
}

export function parseCron(expression) {
  if (typeof expression !== "string" || !expression.trim()) throw new CronError("Empty expression");
  const parts = expression.trim().split(/\s+/);
  if (parts.length !== 6) throw new CronError("Only 6-field cron expressions are supported");
  return {
    seconds: new Set(parseField(parts[0], 0, 59)),
    minutes: new Set(parseField(parts[1], 0, 59)),
    hours: new Set(parseField(parts[2], 0, 23)),
    dom: new Set(parseField(parts[3], 1, 31)),
    months: new Set(parseField(parts[4], 1, 12)),
    dow: new Set(parseField(parts[5], 0, 6)),
  };
}

const p2 = (n) => String(n).padStart(2, "0");

export function nextRuns(expression, afterIso, count = 5, timezone = "UTC") {
  const start = Date.parse(afterIso);
  if (!Number.isFinite(start)) throw new CronError(`Invalid timestamp: ${afterIso}`);
  const cron = parseCron(expression);
  const runs = [];
  let sec = Math.floor(start / 1000) + 1;
  const limit = sec + 366 * 86400;
  while (runs.length < count && sec <= limit) {
    const d = new Date(sec * 1000);
    if (
      cron.months.has(d.getUTCMonth() + 1) &&
      cron.dom.has(d.getUTCDate()) &&
      cron.dow.has(d.getUTCDay()) &&
      cron.hours.has(d.getUTCHours()) &&
      cron.minutes.has(d.getUTCMinutes()) &&
      cron.seconds.has(d.getUTCSeconds())
    ) {
      const iso = `${d.getUTCFullYear()}-${p2(d.getUTCMonth() + 1)}-${p2(d.getUTCDate())}T${p2(d.getUTCHours())}:${p2(d.getUTCMinutes())}:${p2(d.getUTCSeconds())}`;
      runs.push({ utc: `${iso}Z`, local: `${iso}+00:00`, epoch_sec: sec });
    }
    sec += 1;
  }
  return runs;
}

export function evaluateCase(c) {
  const name = String(c?.name ?? "case");
  const timezone = typeof c?.timezone === "string" && c.timezone ? c.timezone : "UTC";
  try {
    return { name, valid: true, error: null, timezone, runs: nextRuns(c?.expression, c?.after, c?.count ?? 5, timezone) };
  } catch (err) {
    return { name, valid: false, error: err?.message ?? String(err), timezone, runs: [] };
  }
}
