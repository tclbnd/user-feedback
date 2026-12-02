import test from "node:test";
import assert from "node:assert/strict";
import { nextRuns } from "../src/quartz.mjs";

test("basic 6-field UTC step schedule", () => {
  const runs = nextRuns("0 */15 9-10 * * ?", "2026-01-15T09:00:00Z", 3, "UTC");
  assert.deepEqual(runs.map((r) => r.utc), [
    "2026-01-15T09:15:00Z",
    "2026-01-15T09:30:00Z",
    "2026-01-15T09:45:00Z",
  ]);
});

test("single daily UTC trigger rolls over to next day", () => {
  const runs = nextRuns("0 30 8 * * ?", "2026-01-15T08:30:00Z", 2, "UTC");
  assert.deepEqual(runs.map((r) => r.utc), [
    "2026-01-16T08:30:00Z",
    "2026-01-17T08:30:00Z",
  ]);
});
