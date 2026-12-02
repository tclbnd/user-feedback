// Quartz CronExpression-compatible parser and IANA-timezone-aware next-run planner.
// Zero runtime dependencies: IANA wall-clock <-> UTC mapping is done with Intl so
// that spring-forward gaps are skipped and fall-back overlaps fire once (first pass).

export class CronError extends Error {
  constructor(msg) {
    super(msg);
    this.name = "CronError";
  }
}

const p2 = (n) => String(n).padStart(2, "0");

const MONTH_NAMES = {
  JAN: 1, FEB: 2, MAR: 3, APR: 4, MAY: 5, JUN: 6,
  JUL: 7, AUG: 8, SEP: 9, OCT: 10, NOV: 11, DEC: 12,
};

// Quartz day-of-week numbering: 1 = Sunday ... 7 = Saturday
// (maps directly to JS Date.getUTCDay() via q - 1: 1->0 Sun, 7->6 Sat).
const DOW_NAMES = {
  SUN: 1, MON: 2, TUE: 3, WED: 4, THU: 5, FRI: 6, SAT: 7,
};

const MIN_YEAR = 1970;
const MAX_YEAR = 2299;

function toInteger(token, label) {
  const n = typeof token === "number" ? token : Number(token);
  if (!Number.isInteger(n)) throw new CronError(`Invalid ${label}: ${String(token)}`);
  return n;
}

function resolveName(token, names, label) {
  const key = String(token).trim().toUpperCase();
  if (names && Object.prototype.hasOwnProperty.call(names, key)) return names[key];
  const n = Number(key);
  if (Number.isInteger(n)) return n;
  throw new CronError(`Invalid ${label} value: ${String(token)}`);
}

/**
 * Expand a plain (non-special) cron field into a sorted list of integers.
 * Supports `*`, single values, comma lists, `a-b` ranges, wrap-around ranges
 * (start > end, except when wrap is disabled, e.g. the year field), wildcard
 * steps such as star-slash-n, `a-b/step` and `a/step`. Month/DOW name maps
 * are applied when provided.
 */
function expandPlain(raw, min, max, names = null, options = {}) {
  const allowWrap = options.wrap !== false;
  const out = new Set();

  const addValue = (tok, label) => {
    const v = resolveName(tok, names, label);
    if (v < min || v > max) {
      throw new CronError(`Value "${tok}" out of range [${min}, ${max}] in field "${raw}"`);
    }
    out.add(v);
  };

  const addRange = (startTok, endTok, label) => {
    const s = resolveName(startTok, names, label);
    const e = resolveName(endTok, names, label);
    if (s < min || e > max) {
      throw new CronError(`Range "${startTok}-${endTok}" out of [${min}, ${max}] in field "${raw}"`);
    }
    if (s <= e) {
      for (let v = s; v <= e; v += 1) out.add(v);
    } else if (allowWrap) {
      // Wrap-around range, e.g. DOW FRI-MON (6-2) or month DEC-FEB (12-2).
      for (let v = s; v <= max; v += 1) out.add(v);
      for (let v = min; v <= e; v += 1) out.add(v);
    } else {
      throw new CronError(`Invalid range "${startTok}-${endTok}" (start greater than end) in field "${raw}"`);
    }
  };

  for (const seg of String(raw).split(",")) {
    if (seg === "") throw new CronError(`Empty list segment in field "${raw}"`);

    const stepMatch = /^(.+)\/(\d+)$/.exec(seg);
    if (stepMatch) {
      const step = toInteger(stepMatch[2], "step");
      if (step < 1) throw new CronError(`Invalid step in "${seg}"`);
      const base = stepMatch[1];
      const rangeMatch = /^(.+)-(.+)$/.exec(base);
      if (base === "*") {
        for (let v = min; v <= max; v += step) out.add(v);
      } else if (rangeMatch) {
        const s = resolveName(rangeMatch[1], names, "range");
        const e = resolveName(rangeMatch[2], names, "range");
        if (s < min || e > max || s > e) {
          throw new CronError(`Invalid stepped range "${seg}"`);
        }
        for (let v = s; v <= e; v += step) out.add(v);
      } else {
        const s = resolveName(base, names, "value");
        if (s < min || s > max) throw new CronError(`Invalid step base in "${seg}"`);
        for (let v = s; v <= max; v += step) out.add(v);
      }
      continue;
    }

    if (seg === "*") {
      for (let v = min; v <= max; v += 1) out.add(v);
      continue;
    }

    if (seg.includes("-")) {
      const cut = seg.indexOf("-");
      addRange(seg.slice(0, cut), seg.slice(cut + 1), "range");
      continue;
    }

    addValue(seg, "value");
  }

  return [...out].sort((a, b) => a - b);
}

/**
 * Parse the day-of-month field (only used when DOW is `?`).
 * Terms: `*`, plain values/ranges/steps/lists, `L`, `L-n`, `nL`, `LW`,
 * `L-nW` and `nW` (Quartz nearest-weekday). Terms may be comma-mixed
 * (e.g. `1W,LW`).
 */
function parseDomField(raw) {
  const terms = [];
  for (const seg of raw.split(",")) {
    if (seg === "") throw new CronError(`Empty day-of-month segment in "${raw}"`);

    let m;
    if (/^L$/i.test(seg)) {
      terms.push({ kind: "last" });
      continue;
    }
    if ((m = /^L-(\d+)$/i.exec(seg))) {
      const n = toInteger(m[1], "L offset");
      if (n < 1 || n > 31) throw new CronError(`Invalid L offset in "${seg}"`);
      terms.push({ kind: "lastMinus", n });
      continue;
    }
    if ((m = /^(\d+)L$/i.exec(seg))) {
      // `nL` is accepted as the spelling of "n days before the last day".
      const n = toInteger(m[1], "nL");
      if (n < 1 || n > 31) throw new CronError(`Invalid nL value in "${seg}"`);
      terms.push({ kind: "lastMinus", n });
      continue;
    }
    if (/^LW$/i.test(seg)) {
      terms.push({ kind: "lastWeekday" });
      continue;
    }
    if ((m = /^L-(\d+)W$/i.exec(seg))) {
      const n = toInteger(m[1], "L-W offset");
      if (n < 1 || n > 31) throw new CronError(`Invalid L-nW value in "${seg}"`);
      terms.push({ kind: "lastMinusWeekday", n });
      continue;
    }
    if ((m = /^(\d+)W$/i.exec(seg))) {
      const n = toInteger(m[1], "W day");
      if (n < 1 || n > 31) throw new CronError(`Invalid W day in "${seg}"`);
      terms.push({ kind: "nearestWeekday", n });
      continue;
    }

    if (seg === "*") {
      terms.push({ kind: "all" });
    } else {
      terms.push({ kind: "values", values: expandPlain(seg, 1, 31, null) });
    }
  }
  return { raw, terms };
}

/**
 * Parse the day-of-week field (only used when DOM is `?`).
 * Terms: `*`, plain 1-7 / SUN-SAT values, wrap ranges, steps, lists and
 * `n#k` (k-th weekday of the month, 1 <= k <= 5; names allowed on the left).
 */
function parseDowField(raw) {
  const terms = [];
  for (const seg of raw.split(",")) {
    if (seg === "") throw new CronError(`Empty day-of-week segment in "${raw}"`);

    const hashMatch = /^(.+)#(\d+)$/.exec(seg);
    if (hashMatch) {
      const dow = resolveName(hashMatch[1], DOW_NAMES, "day-of-week");
      const k = toInteger(hashMatch[2], "week occurrence");
      if (dow < 1 || dow > 7) throw new CronError(`Invalid day-of-week in "${seg}"`);
      if (k < 1 || k > 5) throw new CronError(`Invalid "#k" occurrence (must be 1..5) in "${seg}"`);
      terms.push({ kind: "nthWeekday", dow, k });
      continue;
    }

    if (seg === "*") {
      terms.push({ kind: "values", values: [1, 2, 3, 4, 5, 6, 7] });
    } else {
      terms.push({ kind: "values", values: expandPlain(seg, 1, 7, DOW_NAMES) });
    }
  }
  return { raw, terms };
}

export function parseCron(expression) {
  if (typeof expression !== "string" || expression.trim() === "") {
    throw new CronError("Empty cron expression");
  }
  const fields = expression.trim().split(/\s+/);
  if (fields.length !== 6 && fields.length !== 7) {
    throw new CronError(`Cron expression must have 6 or 7 fields (got ${fields.length})`);
  }

  const [secRaw, minRaw, hourRaw, domRaw, monthRaw, dowRaw, yearRaw] = fields;

  // `?` is only meaningful in DOM/DOW and must stand alone in its field.
  const otherFields = `${secRaw} ${minRaw} ${hourRaw} ${monthRaw} ${yearRaw ?? ""}`;
  if (otherFields.includes("?")) {
    throw new CronError("'?' is only allowed in the day-of-month or day-of-week field");
  }
  const domIsQuestion = domRaw === "?";
  const dowIsQuestion = dowRaw === "?";
  if (domIsQuestion === dowIsQuestion) {
    throw new CronError(
      "Exactly one of day-of-month and day-of-week must be '?' (the other field carries the day rule)",
    );
  }
  if ((domRaw.includes("?") && !domIsQuestion) || (dowRaw.includes("?") && !dowIsQuestion)) {
    throw new CronError("'?' must be the only token in its field");
  }

  const seconds = expandPlain(secRaw, 0, 59);
  const minutes = expandPlain(minRaw, 0, 59);
  const hours = expandPlain(hourRaw, 0, 23);
  const months = expandPlain(monthRaw, 1, 12, MONTH_NAMES);
  const years = yearRaw === undefined ? null : expandPlain(yearRaw, MIN_YEAR, MAX_YEAR, null, { wrap: false });

  return {
    expression: expression.trim(),
    fieldCount: fields.length,
    seconds,
    minutes,
    hours,
    months,
    years,
    // Which day field is the active constraint; the other is the `?` marker.
    daySource: domIsQuestion ? "dow" : "dom",
    domSpec: domIsQuestion ? null : parseDomField(domRaw),
    dowSpec: dowIsQuestion ? null : parseDowField(dowRaw),
  };
}

/* ----------------------------- calendar math ----------------------------- */

export function isLeapYear(year) {
  return (year % 4 === 0 && year % 100 !== 0) || year % 400 === 0;
}

export function daysInMonth(year, month) {
  const lengths = [31, isLeapYear(year) ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
  if (month < 1 || month > 12) throw new CronError(`Invalid month: ${month}`);
  return lengths[month - 1];
}

/**
 * Quartz `nW` adjustment: move day `n` to the nearest Monday-Friday, never
 * crossing a month boundary. A Saturday target moves back to Friday (or, for
 * the 1st being Saturday, forward to the 3rd = Monday); a Sunday target moves
 * forward to Monday (or, for the last day being Sunday, back to the 2nd-last
 * day = Friday).
 */
function applyNearestWeekday(day, year, month) {
  const dim = daysInMonth(year, month);
  let d = Math.min(Math.max(day, 1), dim);
  const jsDow = new Date(Date.UTC(year, month - 1, d)).getUTCDay(); // 0=Sun .. 6=Sat
  if (jsDow === 6) {
    if (d - 1 >= 1) return d - 1; // Saturday -> Friday
    return d + 2; // 1st is Saturday -> Monday the 3rd
  }
  if (jsDow === 0) {
    if (d + 1 <= dim) return d + 1; // Sunday -> Monday
    return d - 2; // Last day is Sunday -> Friday two days earlier
  }
  return d;
}

/** Resolve the day-of-month spec for one (year, month) to sorted day numbers. */
export function resolveDomDays(spec, year, month) {
  const dim = daysInMonth(year, month);
  const days = new Set();
  for (const term of spec.terms) {
    switch (term.kind) {
      case "all":
        for (let d = 1; d <= dim; d += 1) days.add(d);
        break;
      case "values":
        for (const v of term.values) {
          if (v >= 1 && v <= dim) days.add(v);
        }
        break;
      case "last":
        days.add(dim);
        break;
      case "lastMinus": {
        const d = dim - term.n;
        if (d >= 1) days.add(d);
        break;
      }
      case "lastWeekday":
        days.add(applyNearestWeekday(dim, year, month));
        break;
      case "lastMinusWeekday": {
        const target = dim - term.n;
        if (target >= 1) days.add(applyNearestWeekday(target, year, month));
        break;
      }
      case "nearestWeekday":
        days.add(applyNearestWeekday(term.n, year, month));
        break;
      default:
        throw new CronError(`Unsupported DOM term: ${JSON.stringify(term)}`);
    }
  }
  return [...days].sort((a, b) => a - b);
}

/** Resolve the day-of-week spec for one (year, month) to sorted day numbers. */
export function resolveDowDays(spec, year, month) {
  const dim = daysInMonth(year, month);
  const days = new Set();
  for (const term of spec.terms) {
    if (term.kind === "values") {
      for (const q of term.values) {
        const jsDow = q - 1; // Quartz 1=SUN..7=SAT -> JS 0=SUN..6=SAT
        for (let d = 1; d <= dim; d += 1) {
          if (new Date(Date.UTC(year, month - 1, d)).getUTCDay() === jsDow) days.add(d);
        }
      }
    } else if (term.kind === "nthWeekday") {
      const jsDow = term.dow - 1;
      const occurrences = [];
      for (let d = 1; d <= dim; d += 1) {
        if (new Date(Date.UTC(year, month - 1, d)).getUTCDay() === jsDow) occurrences.push(d);
      }
      if (term.k <= occurrences.length) days.add(occurrences[term.k - 1]);
      // k-th occurrence does not exist in this month (e.g. 5th Friday in a
      // month with only four Fridays) -> the term matches no day.
    } else {
      throw new CronError(`Unsupported DOW term: ${JSON.stringify(term)}`);
    }
  }
  return [...days].sort((a, b) => a - b);
}

/* --------------------------- IANA timezone math -------------------------- */

const formatterCache = new Map();

function getFormatter(timezone) {
  let fmt = formatterCache.get(timezone);
  if (!fmt) {
    try {
      fmt = new Intl.DateTimeFormat("en-US", {
        timeZone: timezone,
        hourCycle: "h23",
        year: "numeric",
        month: "2-digit",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
      });
    } catch {
      throw new CronError(`Invalid IANA timezone: ${String(timezone)}`);
    }
    formatterCache.set(timezone, fmt);
  }
  return fmt;
}

/** Wall-clock components of the given UTC epoch second in `timezone`. */
function wallParts(epochSec, timezone) {
  const parts = getFormatter(timezone).formatToParts(new Date(epochSec * 1000));
  const valueOf = (type) => {
    const p = parts.find((x) => x.type === type);
    return p ? p.value : undefined;
  };
  let hour = Number(valueOf("hour"));
  if (hour === 24) hour = 0; // defensive h24 -> h23 normalization
  return {
    year: Number(valueOf("year")),
    month: Number(valueOf("month")),
    day: Number(valueOf("day")),
    hour,
    minute: Number(valueOf("minute")),
    second: Number(valueOf("second")),
  };
}

function wallAsUtcSeconds(p) {
  return Math.floor(Date.UTC(p.year, p.month - 1, p.day, p.hour, p.minute, p.second) / 1000);
}

/**
 * Map a desired local wall-clock time to its UTC epoch second(s).
 *
 * Uses fixed-point offset probing through Intl (which carries the full IANA
 * tz database, including historical transitions). Every UTC instant whose
 * formatted wall clock equals the target is collected; the smallest one is the
 * first occurrence (used for fall-back repeated hours). Returns `null` when the
 * wall time does not exist at all (spring-forward gap) so the caller skips it.
 */
function wallToEpoch(year, month, day, hour, minute, second, timezone) {
  const target = { year, month, day, hour, minute, second };
  const wallEpoch = Math.floor(Date.UTC(year, month - 1, day, hour, minute, second) / 1000);

  const offsetAt = (t) => wallAsUtcSeconds(wallParts(t, timezone)) - t;
  const sameWall = (p) =>
    p.year === target.year && p.month === target.month && p.day === target.day &&
    p.hour === target.hour && p.minute === target.minute && p.second === target.second;

  let t = wallEpoch;
  let firstOccurrence = null;
  for (let i = 0; i < 8; i += 1) {
    const p = wallParts(t, timezone);
    if (sameWall(p) && (firstOccurrence === null || t < firstOccurrence)) {
      firstOccurrence = t;
    }
    const next = wallEpoch - offsetAt(t);
    if (next === t) break; // offset fixed point reached
    t = next;
  }
  return firstOccurrence;
}

function formatLocal(epochSec, timezone, p) {
  const offsetSec = wallAsUtcSeconds(p) - epochSec;
  const sign = offsetSec < 0 ? "-" : "+";
  const abs = Math.abs(offsetSec);
  const oh = Math.floor(abs / 3600);
  const om = Math.floor((abs % 3600) / 60);
  return `${p.year}-${p2(p.month)}-${p2(p.day)}T${p2(p.hour)}:${p2(p.minute)}:${p2(p.second)}${sign}${p2(oh)}:${p2(om)}`;
}

function makeRun(epochSec, timezone) {
  const d = new Date(epochSec * 1000);
  const utc =
    `${d.getUTCFullYear()}-${p2(d.getUTCMonth() + 1)}-${p2(d.getUTCDate())}` +
    `T${p2(d.getUTCHours())}:${p2(d.getUTCMinutes())}:${p2(d.getUTCSeconds())}Z`;
  const localParts = wallParts(epochSec, timezone);
  return { utc, local: formatLocal(epochSec, timezone, localParts), epoch_sec: epochSec };
}

function* timeSlots(cron) {
  for (const hour of cron.hours) {
    for (const minute of cron.minutes) {
      for (const second of cron.seconds) {
        yield [hour, minute, second];
      }
    }
  }
}

/* ------------------------------ next runs ------------------------------- */

export function nextRuns(expression, afterIso, count = 5, timezone = "UTC") {
  if (typeof timezone !== "string" || timezone.trim() === "") {
    throw new CronError(`Invalid timezone: ${String(timezone)}`);
  }
  // Eagerly validate the IANA name so invalid zones surface as CronError.
  getFormatter(timezone);

  let afterSec;
  if (typeof afterIso === "string" && afterIso.trim() !== "") {
    const ms = Date.parse(afterIso);
    if (!Number.isFinite(ms)) throw new CronError(`Invalid timestamp: ${afterIso}`);
    afterSec = Math.floor(ms / 1000);
  } else if (typeof afterIso === "number" && Number.isFinite(afterIso)) {
    afterSec = Math.floor(afterIso);
  } else {
    throw new CronError(`Invalid timestamp: ${String(afterIso)}`);
  }

  const wanted = Number(count);
  if (!Number.isInteger(wanted) || wanted < 1) {
    throw new CronError(`Invalid count: ${String(count)} (must be a positive integer)`);
  }

  const cron = parseCron(expression);
  // Strictly after `after`, with the timestamp truncated to whole seconds and
  // the search starting at after + 1 second (a trigger exactly at `after`
  // is excluded).
  const lowerBound = afterSec + 1;

  const startWall = wallParts(afterSec, timezone);
  const startYear = startWall.year;
  const endYear = cron.years ? cron.years[cron.years.length - 1] : MAX_YEAR;
  const yearSet = cron.years ? new Set(cron.years) : null;

  const runs = [];
  let lastEpoch = null;

  search:
  for (let year = startYear; year <= endYear; year += 1) {
    if (yearSet && !yearSet.has(year)) continue;
    for (const month of cron.months) {
      const days = cron.daySource === "dom"
        ? resolveDomDays(cron.domSpec, year, month)
        : resolveDowDays(cron.dowSpec, year, month);

      for (const day of days) {
        for (const [hour, minute, second] of timeSlots(cron)) {
          const epoch = wallToEpoch(year, month, day, hour, minute, second, timezone);
          if (epoch === null) {
            // Nonexistent wall time (spring-forward gap): Quartz-style skip.
            continue;
          }
          if (epoch < lowerBound) continue; // before the strict lower bound
          if (lastEpoch !== null && epoch <= lastEpoch) continue; // fall-back dedup guard
          runs.push(makeRun(epoch, timezone));
          lastEpoch = epoch;
          if (runs.length >= wanted) break search;
        }
      }
    }
  }

  return runs;
}

export function evaluateCase(c) {
  const name = String(c?.name ?? "case");
  const timezone =
    c?.timezone === undefined || c?.timezone === null || c?.timezone === ""
      ? "UTC"
      : c.timezone;
  try {
    if (c?.count !== undefined && c?.count !== null) {
      const cnt = Number(c.count);
      if (!Number.isInteger(cnt) || cnt < 1) throw new CronError(`Invalid count: ${String(c.count)}`);
    }
    const runs = nextRuns(c?.expression, c?.after, c?.count ?? 5, timezone);
    return { name, valid: true, error: null, timezone, runs };
  } catch (err) {
    return {
      name,
      valid: false,
      error: err?.message ?? String(err),
      timezone: typeof timezone === "string" ? timezone : "UTC",
      runs: [],
    };
  }
}
