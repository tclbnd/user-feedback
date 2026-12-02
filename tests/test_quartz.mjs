import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { execFileSync } from "node:child_process";
import { nextRuns, evaluateCase, parseCron, CronError } from "../src/quartz.mjs";

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(here, "..");
const cliPath = path.join(root, "bin", "quartz-next.mjs");
const fixturePath = (name) => path.join(root, "fixtures", name);
const utcs = (runs) => runs.map((r) => r.utc);

/* ----------------------------- legacy smoke tests ----------------------------- */

test("basic 6-field UTC step schedule", () => {
  const runs = nextRuns("0 */15 9-10 * * ?", "2026-01-15T09:00:00Z", 3, "UTC");
  assert.deepEqual(utcs(runs), [
    "2026-01-15T09:15:00Z",
    "2026-01-15T09:30:00Z",
    "2026-01-15T09:45:00Z",
  ]);
});

test("single daily UTC trigger rolls over to next day", () => {
  const runs = nextRuns("0 30 8 * * ?", "2026-01-15T08:30:00Z", 2, "UTC");
  assert.deepEqual(utcs(runs), [
    "2026-01-16T08:30:00Z",
    "2026-01-17T08:30:00Z",
  ]);
});

test("strictly after `after`: a trigger exactly at the timestamp is excluded", () => {
  assert.deepEqual(utcs(nextRuns("0 0 12 * * ?", "2026-01-01T12:00:00Z", 2, "UTC")), [
    "2026-01-02T12:00:00Z",
    "2026-01-03T12:00:00Z",
  ]);
  // Search starts at after + 1 whole second.
  assert.deepEqual(utcs(nextRuns("1 0 0 * * ?", "2026-01-01T00:00:00Z", 2, "UTC")), [
    "2026-01-01T00:00:01Z",
    "2026-01-02T00:00:01Z",
  ]);
});

test("count defaults to 5 and returns full run objects", () => {
  const runs = nextRuns("0 0 12 * * ?", "2026-01-01T00:00:00Z");
  assert.equal(runs.length, 5);
  assert.deepEqual(utcs(runs), [
    "2026-01-01T12:00:00Z",
    "2026-01-02T12:00:00Z",
    "2026-01-03T12:00:00Z",
    "2026-01-04T12:00:00Z",
    "2026-01-05T12:00:00Z",
  ]);
  assert.equal(runs[0].local, "2026-01-01T12:00:00+00:00");
  assert.equal(runs[0].epoch_sec, Date.parse("2026-01-01T12:00:00Z") / 1000);
});

/* --------------------------------- parsing --------------------------------- */

test("parses 6- and 7-field expressions with expanded field arrays", () => {
  const six = parseCron("0 */15 9-10 * * ?");
  assert.equal(six.fieldCount, 6);
  assert.deepEqual(six.seconds, [0]);
  assert.deepEqual(six.minutes, [0, 15, 30, 45]);
  assert.deepEqual(six.hours, [9, 10]);
  assert.deepEqual(six.months, [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12]);
  assert.equal(six.years, null);
  assert.equal(six.daySource, "dom");
  assert.equal(six.domSpec.terms[0].kind, "all");
  assert.equal(six.dowSpec, null);

  const seven = parseCron("0 30 2 1W,LW * ? 2026-2028");
  assert.equal(seven.fieldCount, 7);
  assert.deepEqual(seven.years, [2026, 2027, 2028]);
  assert.equal(seven.domSpec.terms.length, 2);
  assert.deepEqual(seven.domSpec.terms.map((t) => t.kind), ["nearestWeekday", "lastWeekday"]);
  assert.equal(seven.domSpec.terms[0].n, 1);
});

test("accepts case-insensitive month and Sunday=1 weekday names", () => {
  const c = parseCron("0 0 12 * jan,DEC ?");
  assert.deepEqual(c.months, [1, 12]);
  const d = parseCron("0 0 12 ? * sun,FRI");
  assert.equal(d.daySource, "dow");
  // Comma segments become separate terms; Quartz numbering SUN=1, FRI=6.
  assert.deepEqual(d.dowSpec.terms.map((t) => t.values), [[1], [6]]);
  assert.deepEqual(parseCron("0 0 12 ? * FRI").dowSpec.terms[0].values, [6]);
});

test("supports wrap-around ranges for month and day-of-week", () => {
  assert.deepEqual(parseCron("0 0 12 * DEC-JAN ?").months, [1, 12]);
  const dow = parseCron("0 0 12 ? * FRI-MON").dowSpec.terms[0].values;
  assert.deepEqual(dow, [1, 2, 6, 7]); // MON=2, FRI=6, SAT=7, SUN=1
  assert.deepEqual(parseCron("0 0 12 ? * 7-1").dowSpec.terms[0].values, [1, 7]); // SAT-SUN wrap
});

test("supports steps including a/step and range/step", () => {
  assert.deepEqual(parseCron("0/20 0 12 * * ?").seconds, [0, 20, 40]);
  assert.deepEqual(parseCron("0 5-25/5 12 * * ?").minutes, [5, 10, 15, 20, 25]);
  assert.deepEqual(parseCron("0 0 12 1-31/10 * ?").domSpec.terms[0].values, [1, 11, 21, 31]);
  assert.deepEqual(parseCron("0 0 12 1 1 ? 2026-2032/2").years, [2026, 2028, 2030, 2032]);
  // `2026/2` means every 2 years from 2026 up to the Quartz year ceiling (2299).
  const steppedYears = parseCron("0 0 12 1 1 ? 2026/2").years;
  assert.equal(steppedYears[0], 2026);
  assert.equal(steppedYears[1], 2028);
  assert.equal(steppedYears[steppedYears.length - 1], 2298);
});

test("rejects malformed expressions with CronError", () => {
  const bad = [
    "",
    "   ",
    "0 0 12 * *", // 5 fields
    "0 0 12 * * ? 2026 extra", // 8 fields
    "0 0 12 ? * ?", // both ?
    "0 0 12 * * MON", // neither ? (contract: exactly one)
    "? 0 12 * * ?", // ? outside DOM/DOW
    "0 0 12 * XYZ ?", // unknown month
    "0 0 12 ? * FUND", // unknown weekday
    "0 0 12 * * ? 2025-2300", // year outside 1970..2299
    "0 0 12 * * ? 2300", // year out of range
    "0 0 12 ? * 6#6", // occurrence k out of 1..5
    "0 0 12 32W * ?", // W day out of range
    "0 0 12 L-32 * ?", // L offset out of range
    "0 0 12 ? * 9", // dow number out of 1..7
    "0 61 12 * * ?", // minute out of range
  ];
  for (const expr of bad) {
    assert.throws(() => parseCron(expr), CronError, `expected CronError for ${JSON.stringify(expr)}`);
  }
});

test("evaluateCase reports invalid cases as valid:false with empty runs", () => {
  const bothQ = evaluateCase({ expression: "0 0 12 ? * ?", after: "2026-01-01T00:00:00Z" });
  assert.equal(bothQ.valid, false);
  assert.equal(bothQ.runs.length, 0);
  assert.equal(typeof bothQ.error, "string");
  assert.ok(bothQ.error.length > 0);

  const badTz = evaluateCase({
    expression: "0 0 12 * * ?", after: "2026-01-01T00:00:00Z", timezone: "Not/AZone",
  });
  assert.equal(badTz.valid, false);
  assert.equal(badTz.timezone, "Not/AZone");

  assert.equal(evaluateCase({ expression: "0 0 12 * * ?", after: "not-a-date" }).valid, false);
  assert.equal(evaluateCase({ expression: "0 0 12 * * ?", after: "2026-01-01T00:00:00Z", count: 0 }).valid, false);
  assert.equal(evaluateCase({ expression: "0 0 12 * * ?", after: "2026-01-01T00:00:00Z", count: 2.5 }).valid, false);
});

/* --------------------------- day-of-month specials --------------------------- */

test("L = last day of month, with correct short-month and leap handling", () => {
  assert.deepEqual(utcs(nextRuns("0 0 12 L * ?", "2026-01-01T00:00:00Z", 3, "UTC")), [
    "2026-01-31T12:00:00Z",
    "2026-02-28T12:00:00Z",
    "2026-03-31T12:00:00Z",
  ]);
  assert.deepEqual(utcs(nextRuns("0 0 12 L 2 ?", "2028-01-01T00:00:00Z", 1, "UTC")), [
    "2028-02-29T12:00:00Z", // leap year
  ]);
});

test("L-n and nL both mean n days before the last day", () => {
  const expected = ["2026-01-28T12:00:00Z", "2026-02-25T12:00:00Z"];
  assert.deepEqual(utcs(nextRuns("0 0 12 L-3 * ?", "2026-01-01T00:00:00Z", 2, "UTC")), expected);
  assert.deepEqual(utcs(nextRuns("0 0 12 3L * ?", "2026-01-01T00:00:00Z", 2, "UTC")), expected);
});

test("LW resolves to the last weekday (no month crossing)", () => {
  assert.deepEqual(utcs(nextRuns("0 0 12 LW * ?", "2026-01-01T00:00:00Z", 3, "UTC")), [
    "2026-01-30T12:00:00Z", // Jan 31 Sat -> Fri 30
    "2026-02-27T12:00:00Z", // Feb 28 Sat -> Fri 27
    "2026-03-31T12:00:00Z", // Mar 31 Tue
  ]);
});

test("nW moves to nearest weekday with Quartz month-boundary rule", () => {
  assert.deepEqual(utcs(nextRuns("0 0 12 15W * ?", "2026-01-01T00:00:00Z", 3, "UTC")), [
    "2026-01-15T12:00:00Z", // Thu
    "2026-02-16T12:00:00Z", // Feb 15 Sun -> Mon 16
    "2026-03-16T12:00:00Z", // Mar 15 Sun -> Mon 16
  ]);
  // 1W when the 1st is Sunday -> Monday the 2nd; Jan 1 2026 is Thursday.
  assert.deepEqual(utcs(nextRuns("0 0 12 1W * ?", "2026-01-01T00:00:00Z", 3, "UTC")), [
    "2026-01-01T12:00:00Z",
    "2026-02-02T12:00:00Z",
    "2026-03-02T12:00:00Z",
  ]);
});

test("L-nW adjusts the nth-from-last day to the nearest weekday", () => {
  assert.deepEqual(utcs(nextRuns("0 0 12 L-3W * ?", "2026-01-01T00:00:00Z", 3, "UTC")), [
    "2026-01-28T12:00:00Z", // target Jan 28 Wed
    "2026-02-25T12:00:00Z", // target Feb 25 Wed
    "2026-03-27T12:00:00Z", // target Mar 28 Sat -> Fri 27
  ]);
});

test("DOM lists may mix special and plain terms (1W,LW and 15,L)", () => {
  assert.deepEqual(utcs(nextRuns("0 0 12 1W,LW * ?", "2026-06-01T00:00:00Z", 4, "UTC")), [
    "2026-06-01T12:00:00Z", // Jun 1 Mon -> 1W
    "2026-06-30T12:00:00Z", // Jun 30 Tue -> LW
    "2026-07-01T12:00:00Z", // Jul 1 Wed -> 1W
    "2026-07-31T12:00:00Z", // Jul 31 Fri -> LW
  ]);
  assert.deepEqual(utcs(nextRuns("0 0 12 15,L * ?", "2026-01-01T00:00:00Z", 4, "UTC")), [
    "2026-01-15T12:00:00Z",
    "2026-01-31T12:00:00Z",
    "2026-02-15T12:00:00Z",
    "2026-02-28T12:00:00Z",
  ]);
});

/* ------------------------------- day-of-week ------------------------------- */

test("n#k resolves the k-th weekday of the month (Quartz Sunday=1)", () => {
  assert.deepEqual(utcs(nextRuns("0 0 12 ? * 6#3", "2026-01-01T00:00:00Z", 3, "UTC")), [
    "2026-01-16T12:00:00Z", // 3rd Friday
    "2026-02-20T12:00:00Z",
    "2026-03-20T12:00:00Z",
  ]);
  // 5th Friday exists only in Jan (30) and May (29) among early 2026 months.
  assert.deepEqual(utcs(nextRuns("0 0 12 ? * FRI#5", "2026-01-01T00:00:00Z", 2, "UTC")), [
    "2026-01-30T12:00:00Z",
    "2026-05-29T12:00:00Z",
  ]);
});

test("weekday name ranges and wrap-around produce the right days", () => {
  assert.deepEqual(utcs(nextRuns("0 0 12 ? * FRI-MON", "2026-01-01T00:00:00Z", 4, "UTC")), [
    "2026-01-02T12:00:00Z", // Fri
    "2026-01-03T12:00:00Z", // Sat
    "2026-01-04T12:00:00Z", // Sun
    "2026-01-05T12:00:00Z", // Mon
  ]);
  assert.deepEqual(utcs(nextRuns("0 0 12 ? * SUN-SAT", "2026-01-01T00:00:00Z", 2, "UTC")), [
    "2026-01-01T12:00:00Z", // Sunday (Quartz 1)
    "2026-01-02T12:00:00Z", // Monday
  ]);
});

/* --------------------------------- years ----------------------------------- */

test("optional year field supports ranges, steps and exhaustion", () => {
  assert.deepEqual(utcs(nextRuns("0 0 12 1 1 ? 2026-2028", "2025-01-01T00:00:00Z", 3, "UTC")), [
    "2026-01-01T12:00:00Z",
    "2027-01-01T12:00:00Z",
    "2028-01-01T12:00:00Z",
  ]);
  assert.deepEqual(utcs(nextRuns("0 0 12 1 1 ? 2026/2", "2025-01-01T00:00:00Z", 3, "UTC")), [
    "2026-01-01T12:00:00Z",
    "2028-01-01T12:00:00Z",
    "2030-01-01T12:00:00Z",
  ]);
  assert.deepEqual(nextRuns("0 0 12 1 1 ? 2026", "2026-06-01T00:00:00Z", 5, "UTC"), []);
});

test("leap-day schedules only fire on Gregorian leap years", () => {
  assert.deepEqual(utcs(nextRuns("0 0 12 29 2 ?", "2025-01-01T00:00:00Z", 2, "UTC")), [
    "2028-02-29T12:00:00Z",
    "2032-02-29T12:00:00Z",
  ]);
});

/* ----------------------------- IANA DST handling ----------------------------- */

test("spring-forward gap: nonexistent 02:30 is skipped and a later same-day slot fires", () => {
  // America/New_York springs forward on 2026-03-08 at 02:00 -> 03:00.
  const runs = nextRuns("0 30 2-3 8 3 ?", "2026-01-01T00:00:00Z", 1, "America/New_York");
  assert.equal(runs.length, 1);
  assert.equal(runs[0].utc, "2026-03-08T07:30:00Z"); // 03:30 EDT (UTC-4)
  assert.equal(runs[0].local, "2026-03-08T03:30:00-04:00");
});

test("spring-forward gap: a sole gap slot moves to the next matching year", () => {
  const runs = nextRuns("0 30 2 8 3 ?", "2026-03-08T06:00:00Z", 1, "America/New_York");
  assert.deepEqual(utcs(runs), ["2027-03-08T07:30:00Z"]); // Mar 8 2027 is still EST
  assert.equal(runs[0].local, "2027-03-08T02:30:00-05:00");
});

test("fall-back overlap: repeated 01:30 fires once on the first (DST) pass", () => {
  // America/New_York falls back on 2026-11-01 at 02:00 -> 01:00.
  const runs = nextRuns("0 30 1 1 11 ?", "2026-10-01T00:00:00Z", 1, "America/New_York");
  assert.equal(runs[0].utc, "2026-11-01T05:30:00Z"); // 01:30 EDT (UTC-4), first occurrence
  assert.equal(runs[0].local, "2026-11-01T01:30:00-04:00");
  assert.equal(runs[0].epoch_sec, Math.floor(Date.parse("2026-11-01T05:30:00Z") / 1000));
});

test("fall-back overlap: every repeated minute fires exactly once, never the second pass", () => {
  const runs = nextRuns("0 0-59 1 1 11 ?", "2026-10-01T00:00:00Z", 60, "America/New_York");
  assert.equal(runs.length, 60);
  assert.equal(runs[0].utc, "2026-11-01T05:00:00Z");
  assert.equal(runs[59].utc, "2026-11-01T05:59:00Z");
  assert.ok(runs.every((r) => r.utc.startsWith("2026-11-01T05:")));
  assert.ok(!runs.some((r) => r.utc.startsWith("2026-11-01T06:")));
});

test("wall time after the fall-back transition uses the standard offset", () => {
  const runs = nextRuns("0 30 2 1 11 ?", "2026-10-01T00:00:00Z", 1, "America/New_York");
  assert.equal(runs[0].utc, "2026-11-01T07:30:00Z"); // 02:30 EST (UTC-5)
  assert.equal(runs[0].local, "2026-11-01T02:30:00-05:00");
});

test("works in southern-hemisphere and half-hour-offset zones", () => {
  // Sydney DST starts 2026-10-04 (first Sunday): 02:30 is in the gap -> 2027 slot.
  const syd = nextRuns("0 30 2 4 10 ?", "2026-01-01T00:00:00Z", 1, "Australia/Sydney");
  assert.equal(syd[0].utc, "2027-10-03T15:30:00Z");
  assert.equal(syd[0].local, "2027-10-04T02:30:00+11:00");

  // Kolkata is UTC+05:30 with no DST; after 2026-01-01T00:00Z it is already
  // 05:30 local, so the next Jan-1 02:30 slot is 2027.
  const kol = nextRuns("0 30 2 1 1 ?", "2026-01-01T00:00:00Z", 1, "Asia/Kolkata");
  assert.equal(kol[0].utc, "2026-12-31T21:00:00Z");
  assert.equal(kol[0].local, "2027-01-01T02:30:00+05:30");
});

test("invalid IANA timezone throws CronError from nextRuns", () => {
  assert.throws(
    () => nextRuns("0 0 12 * * ?", "2026-01-01T00:00:00Z", 1, "Mars/Olympus"),
    CronError,
  );
});

/* ------------------------------ shipped fixtures ----------------------------- */

test("fixtures/dst_calendar.json reproduces the six expected DST-aware triggers", () => {
  const c = JSON.parse(fs.readFileSync(fixturePath("dst_calendar.json"), "utf8"));
  const rep = evaluateCase({ name: "dst_calendar", ...c });
  assert.equal(rep.valid, true);
  assert.equal(rep.error, null);
  assert.equal(rep.timezone, "America/New_York");
  assert.deepEqual(utcs(rep.runs), [
    "2026-02-27T07:30:00Z", // Feb LW (Fri 27) 02:30 EST
    "2026-03-02T07:30:00Z", // Mar 1W (Sun 1 -> Mon 2) 02:30 EST
    "2026-03-31T06:30:00Z", // Mar LW (Tue 31) 02:30 EDT
    "2026-04-01T06:30:00Z", // Apr 1W (Wed 1) 02:30 EDT
    "2026-04-30T06:30:00Z", // Apr LW (Thu 30) 02:30 EDT
    "2026-05-01T06:30:00Z", // May 1W (Fri 1) 02:30 EDT
  ]);
  assert.deepEqual(rep.runs.map((r) => r.local), [
    "2026-02-27T02:30:00-05:00",
    "2026-03-02T02:30:00-05:00",
    "2026-03-31T02:30:00-04:00",
    "2026-04-01T02:30:00-04:00",
    "2026-04-30T02:30:00-04:00",
    "2026-05-01T02:30:00-04:00",
  ]);
  assert.deepEqual(rep.runs.map((r) => r.epoch_sec), [
    1772177400, 1772436600, 1774938600, 1775025000, 1777530600, 1777617000,
  ]);
});

test("fixtures/basic_utc.json yields the four quarter-hour runs", () => {
  const c = JSON.parse(fs.readFileSync(fixturePath("basic_utc.json"), "utf8"));
  const rep = evaluateCase({ name: "basic_utc", ...c });
  assert.equal(rep.valid, true);
  assert.deepEqual(utcs(rep.runs), [
    "2026-01-15T09:15:00Z",
    "2026-01-15T09:30:00Z",
    "2026-01-15T09:45:00Z",
    "2026-01-15T10:00:00Z",
  ]);
});

/* ----------------------------------- CLI ----------------------------------- */

test("CLI prints the dst_calendar report and exits 0", () => {
  const out = execFileSync(process.execPath, [cliPath, fixturePath("dst_calendar.json")], {
    encoding: "utf8",
  });
  const reports = JSON.parse(out);
  assert.equal(reports.length, 1);
  assert.equal(reports[0].name, "dst_calendar");
  assert.equal(reports[0].valid, true);
  assert.equal(reports[0].runs.length, 6);
  assert.equal(reports[0].runs[0].utc, "2026-02-27T07:30:00Z");
});

test("CLI handles multiple fixture files and exits 0 when all valid", () => {
  const out = execFileSync(
    process.execPath,
    [cliPath, fixturePath("basic_utc.json"), fixturePath("dst_calendar.json")],
    { encoding: "utf8" },
  );
  const reports = JSON.parse(out);
  assert.equal(reports.length, 2);
  assert.deepEqual(reports.map((r) => r.name), ["basic_utc", "dst_calendar"]);
  assert.ok(reports.every((r) => r.valid));
});

test("CLI reports an invalid case and exits 1", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "quartz-cli-"));
  const badFile = path.join(dir, "invalid.json");
  fs.writeFileSync(
    badFile,
    JSON.stringify({ name: "invalid", expression: "0 0 12 ? * ?", after: "2026-01-01T00:00:00Z" }),
  );
  let status = 0;
  let stdout = "";
  try {
    stdout = execFileSync(process.execPath, [cliPath, badFile], { encoding: "utf8" });
  } catch (err) {
    status = err.status ?? 1;
    stdout = typeof err.stdout === "string" ? err.stdout : "";
  }
  assert.equal(status, 1);
  const reports = JSON.parse(stdout);
  assert.equal(reports.length, 1);
  assert.equal(reports[0].valid, false);
  assert.equal(reports[0].runs.length, 0);
  assert.match(reports[0].error, /Exactly one/);
});

test("CLI exits 2 when invoked without case files", () => {
  let status = 0;
  try {
    execFileSync(process.execPath, [cliPath], { encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] });
  } catch (err) {
    status = err.status ?? 1;
  }
  assert.equal(status, 2);
});

