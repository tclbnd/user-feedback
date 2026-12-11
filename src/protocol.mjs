// trafficmesh — scenario configuration protocol validation & normalization.
// Zero external dependencies; strict validation per README "场景配置协议".

export class InvalidInput extends Error {
  constructor(message = 'INVALID_SCENARIO') {
    super(message);
    this.name = 'InvalidInput';
  }
}

const isPlainObject = (v) => v !== null && typeof v === 'object' && !Array.isArray(v);
const isFiniteNumber = (v) => typeof v === 'number' && Number.isFinite(v);
const isNonNegativeFinite = (v) => isFiniteNumber(v) && v >= 0;
const isPositiveInteger = (v, max = Number.MAX_SAFE_INTEGER) =>
  Number.isInteger(v) && v >= 1 && v <= max;

function validateWeights(weights, versionNames) {
  if (!isPlainObject(weights)) throw new InvalidInput();
  const entries = Object.entries(weights);
  if (entries.length === 0) throw new InvalidInput();
  const map = new Map();
  let sum = 0;
  for (const [version, weight] of entries) {
    if (typeof version !== 'string' || version.length === 0) throw new InvalidInput();
    if (!isNonNegativeFinite(weight)) throw new InvalidInput();
    map.set(version, weight);
    sum += weight;
  }
  if (!(sum > 0)) throw new InvalidInput();
  // Every positively weighted version must have at least one upstream instance.
  for (const [version, weight] of map) {
    if (weight > 0 && !versionNames.has(version)) throw new InvalidInput();
  }
  return map;
}

function validatePhase(phase, upstreamIds, versionNames) {
  if (!isPlainObject(phase)) throw new InvalidInput();
  const atRequest = phase.atRequest;
  if (!isPositiveInteger(atRequest)) throw new InvalidInput();

  if (phase.action === 'set_weights') {
    const weights = validateWeights(phase.weights, versionNames);
    return { atRequest, action: 'set_weights', weights };
  }

  if (phase.action === 'drain') {
    if (typeof phase.upstreamId !== 'string' || phase.upstreamId.length === 0) {
      throw new InvalidInput();
    }
    if (!upstreamIds.has(phase.upstreamId)) throw new InvalidInput();
    return { atRequest, action: 'drain', upstreamId: phase.upstreamId };
  }

  if (phase.action === 'inject_fault') {
    if (typeof phase.upstreamId !== 'string' || phase.upstreamId.length === 0) {
      throw new InvalidInput();
    }
    if (!upstreamIds.has(phase.upstreamId)) throw new InvalidInput();
    if (!isNonNegativeFinite(phase.failRate) || phase.failRate > 1) throw new InvalidInput();
    return { atRequest, action: 'inject_fault', upstreamId: phase.upstreamId, failRate: phase.failRate };
  }

  throw new InvalidInput();
}

/**
 * Validate and normalize a raw scenario object.
 * Returns a normalized config consumed by the engine.
 * Throws InvalidInput on any protocol violation.
 */
export function validateScenario(raw) {
  if (!isPlainObject(raw)) throw new InvalidInput();

  const { upstreams, weights, rollback, requests, concurrency, method, phases } = raw;

  // ---- upstreams ----
  if (!Array.isArray(upstreams) || upstreams.length === 0) throw new InvalidInput();
  const upstreamIds = new Set();
  const versionNames = new Set();
  const normalizedUpstreams = upstreams.map((u) => {
    if (!isPlainObject(u)) throw new InvalidInput();

    const id = u.id;
    const version = u.version;
    if (typeof id !== 'string' || id.length === 0) throw new InvalidInput();
    if (upstreamIds.has(id)) throw new InvalidInput();
    upstreamIds.add(id);

    if (typeof version !== 'string' || version.length === 0) throw new InvalidInput();
    versionNames.add(version);

    if (!Number.isInteger(u.delayMs) || u.delayMs < 0 || u.delayMs > 2000) {
      throw new InvalidInput();
    }
    if (!isFiniteNumber(u.failRate) || u.failRate < 0 || u.failRate > 1) {
      throw new InvalidInput();
    }

    let failOnFirst = false;
    if (u.failOnFirst !== undefined) {
      if (typeof u.failOnFirst !== 'boolean') throw new InvalidInput();
      failOnFirst = u.failOnFirst;
    }

    // Optional extension described in the protocol prose (default failCount === 1).
    let failCount = 1;
    if (u.failCount !== undefined) {
      if (!Number.isInteger(u.failCount) || u.failCount < 0) throw new InvalidInput();
      failCount = u.failCount;
    }

    return {
      id,
      version,
      delayMs: u.delayMs,
      failRate: u.failRate,
      failOnFirst,
      failCount,
    };
  });

  // ---- weights ----
  const normalizedWeights = validateWeights(weights, versionNames);

  // ---- rollback (optional) ----
  let normalizedRollback = null;
  if (rollback !== undefined) {
    if (!isPlainObject(rollback)) throw new InvalidInput();
    const { canaryVersion, minSamples, errorRateThreshold } = rollback;
    if (typeof canaryVersion !== 'string' || canaryVersion.length === 0) throw new InvalidInput();
    if (!versionNames.has(canaryVersion)) throw new InvalidInput();
    if (!Number.isInteger(minSamples) || minSamples < 1) throw new InvalidInput();
    if (
      !isFiniteNumber(errorRateThreshold) ||
      errorRateThreshold <= 0 ||
      errorRateThreshold > 1
    ) {
      throw new InvalidInput();
    }
    normalizedRollback = { canaryVersion, minSamples, errorRateThreshold };
  }

  // ---- workload ----
  if (!isPositiveInteger(requests, 2000)) throw new InvalidInput();
  if (!isPositiveInteger(concurrency, 64)) throw new InvalidInput();

  let normalizedMethod = 'GET';
  if (method !== undefined) {
    if (method !== 'GET' && method !== 'POST') throw new InvalidInput();
    normalizedMethod = method;
  }

  // ---- phases (optional) ----
  let normalizedPhases = [];
  if (phases !== undefined) {
    if (!Array.isArray(phases)) throw new InvalidInput();
    normalizedPhases = phases.map((p) => validatePhase(p, upstreamIds, versionNames));
    // Stable ordering by trigger threshold; equal thresholds keep document order.
    normalizedPhases.sort((a, b) => a.atRequest - b.atRequest);
  }

  return {
    upstreams: normalizedUpstreams,
    weights: normalizedWeights,
    rollback: normalizedRollback,
    requests,
    concurrency,
    method: normalizedMethod,
    phases: normalizedPhases,
  };
}

/** Parse + validate scenario JSON text. Throws InvalidInput / SyntaxError. */
export function parseScenarioText(text) {
  const cleaned = typeof text === 'string' ? text.replace(/^﻿/, '') : text;
  const raw = JSON.parse(cleaned);
  return validateScenario(raw);
}
