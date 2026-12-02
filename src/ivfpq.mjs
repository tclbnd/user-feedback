/**
 * Zero-dependency Meta Faiss-style IVF-PQ ADC searcher (ESM).
 *
 * Implemented surface (see README.md for the input/output contract):
 *  - Multi-list coarse ranking with nprobe truncation
 *    (L2 ascending / IP descending; ties broken by list_id ascending).
 *  - PQ code decoding for nbits=8 (one byte per subspace) and nbits=4
 *    (LSB-first little-endian nibble packing, identical to Faiss
 *    PQDecoderGeneric / BitstringReader semantics).
 *  - Asymmetric ADC lookup tables for L2 (squared error) and IP (dot product).
 *  - by_residual=true: the per-list ADC table is built from the query residual
 *    q - centroid (Faiss IndexIVFPQ residual path). For IP the coarse cluster
 *    inner product q . centroid is accumulated on top of the residual ADC
 *    result as the "coarse cluster bias".
 *  - Strict validation of d/M/nbits/metric, codebook shapes (array and
 *    float32 base64 forms), invlist coverage and inverted-code byte lengths.
 */

export class IvfpqError extends Error {
  constructor(message) {
    super(message);
    this.name = "IvfpqError";
  }
}

function normZero(x) {
  return Object.is(x, -0) ? 0 : x;
}

function isPositiveInteger(x) {
  return typeof x === "number" && Number.isInteger(x) && x > 0;
}

function isFiniteNumber(x) {
  return typeof x === "number" && Number.isFinite(x);
}

function compareCodePoints(a, b) {
  if (a === b) return 0;
  const ca = Array.from(a);
  const cb = Array.from(b);
  const n = Math.min(ca.length, cb.length);
  for (let i = 0; i < n; i++) {
    if (ca[i] !== cb[i]) return ca[i] < cb[i] ? -1 : 1;
  }
  return ca.length - cb.length;
}

const B64_VALUE = (() => {
  const table = new Int8Array(128).fill(-1);
  const alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
  for (let i = 0; i < alphabet.length; i++) {
    table[alphabet.charCodeAt(i)] = i;
  }
  return table;
})();

/**
 * Strict RFC 4648 Base64 decoder returning a fresh Uint8Array.
 *
 * Accepts the canonical padded and unpadded encodings used by the fixtures
 * (Node's Buffer is lenient and would silently accept garbage, which the
 * production index guard rails must reject). Throws IvfpqError on unknown
 * alphabet characters, padding outside the trailing position, more than two
 * '=' signs, or non-canonical trailing bits.
 */
export function decodeBase64Strict(text, fieldName) {
  if (typeof text !== "string") {
    throw new IvfpqError(`${fieldName} must be a Base64 string`);
  }
  const s = text;
  if (s.length === 0) return new Uint8Array(0);

  const bytes = [];
  let accumulator = 0;
  let bufferedBits = 0;
  let paddingStarted = false;
  let paddingCount = 0;

  for (let i = 0; i < s.length; i++) {
    const ch = s[i];
    if (ch === "=") {
      paddingStarted = true;
      paddingCount += 1;
      continue;
    }
    if (paddingStarted) {
      throw new IvfpqError(`${fieldName}: Base64 padding '=' must only appear at the end`);
    }
    const code = ch.charCodeAt(0);
    const value = code < 128 ? B64_VALUE[code] : -1;
    if (value < 0) {
      throw new IvfpqError(`${fieldName}: invalid Base64 character ${JSON.stringify(ch)} at index ${i}`);
    }
    accumulator = (accumulator << 6) | value;
    bufferedBits += 6;
    while (bufferedBits >= 8) {
      bufferedBits -= 8;
      bytes.push((accumulator >>> bufferedBits) & 0xff);
      accumulator = bufferedBits === 0 ? 0 : accumulator & ((1 << bufferedBits) - 1);
    }
  }

  if (paddingCount > 2) {
    throw new IvfpqError(`${fieldName}: invalid Base64 padding count`);
  }
  if (paddingCount > 0 && s.length % 4 !== 0) {
    throw new IvfpqError(`${fieldName}: padded Base64 length must be a multiple of 4`);
  }
  // Canonical Base64 leaves the unused low bits of the final sextet(s) zero.
  if (bufferedBits !== 0 && accumulator !== 0) {
    throw new IvfpqError(`${fieldName}: non-canonical Base64 trailing bits`);
  }
  return Uint8Array.from(bytes);
}

function validateFiniteVector(vector, d, fieldName) {
  if (!Array.isArray(vector) || vector.length !== d) {
    throw new IvfpqError(`${fieldName} must be an array of exactly ${d} finite numbers`);
  }
  for (let i = 0; i < d; i++) {
    if (!isFiniteNumber(vector[i])) {
      throw new IvfpqError(`${fieldName}[${i}] must be a finite number`);
    }
  }
}

/**
 * Read the PQ codebook into a flat Float64Array laid out as
 *   ((m * ksub + k) * dsub + j)
 * matching [M][2^nbits][d/M] for the JSON-array form and the little-endian
 * float32 flat buffer for codebooks_f32_b64.
 */
function readCodebooks(input, M, ksub, dsub) {
  const total = M * ksub * dsub;
  const hasArray = Object.prototype.hasOwnProperty.call(input, "codebooks") && input.codebooks != null;
  const hasF32 = typeof input.codebooks_f32_b64 === "string" && input.codebooks_f32_b64.length > 0;
  if (hasArray === hasF32) {
    throw new IvfpqError(
      'Provide exactly one codebook source: "codebooks" ([M][2^nbits][d/M]) or "codebooks_f32_b64"'
    );
  }

  const out = new Float64Array(total);

  if (hasArray) {
    const codebooks = input.codebooks;
    if (!Array.isArray(codebooks) || codebooks.length !== M) {
      throw new IvfpqError(`codebooks must have shape [${M}][${ksub}][${dsub}]; got ${Array.isArray(codebooks) ? `length ${codebooks.length}` : typeof codebooks}`);
    }
    let ptr = 0;
    for (let m = 0; m < M; m++) {
      const rows = codebooks[m];
      if (!Array.isArray(rows) || rows.length !== ksub) {
        throw new IvfpqError(`codebooks[${m}] must contain exactly ${ksub} entries (2^nbits)`);
      }
      for (let k = 0; k < ksub; k++) {
        const row = rows[k];
        if (!Array.isArray(row) || row.length !== dsub) {
          throw new IvfpqError(`codebooks[${m}][${k}] must contain exactly ${dsub} coordinates (d/M)`);
        }
        for (let j = 0; j < dsub; j++) {
          const value = row[j];
          if (!isFiniteNumber(value)) {
            throw new IvfpqError(`codebooks[${m}][${k}][${j}] must be a finite number`);
          }
          out[ptr++] = value;
        }
      }
    }
    return out;
  }

  const bytes = decodeBase64Strict(input.codebooks_f32_b64, "codebooks_f32_b64");
  const expectedBytes = total * 4;
  if (bytes.length !== expectedBytes) {
    throw new IvfpqError(
      `codebooks_f32_b64 decodes to ${bytes.length} bytes but expected ${expectedBytes} ` +
        `(M * 2^nbits * (d/M) float32 values)`
    );
  }
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  for (let i = 0; i < total; i++) {
    const value = view.getFloat32(i * 4, true); // little-endian
    if (!Number.isFinite(value)) {
      throw new IvfpqError(`codebooks_f32_b64[${i}] is not a finite little-endian float32`);
    }
    out[i] = value;
  }
  return out;
}

function coarseMetric(query, centroid, metric) {
  let score = 0;
  if (metric === "L2") {
    for (let i = 0; i < query.length; i++) {
      const diff = query[i] - centroid[i];
      score += diff * diff;
    }
  } else {
    for (let i = 0; i < query.length; i++) {
      score += query[i] * centroid[i];
    }
  }
  return normZero(score);
}

/**
 * Decode one document's PQ codes. The bit stream is packed LSB-first:
 * code m occupies nbits bits starting at bit position m * nbits, which for
 * nbits=4 is the low nibble of each byte followed by the high nibble
 * ("little-endian nibble" order). This mirrors Faiss PQDecoderGeneric.
 */
function decodePqCodes(codeBytes, byteOffset, M, nbits, codeSize) {
  const codes = new Array(M);
  for (let m = 0; m < M; m++) {
    let code = 0;
    for (let b = 0; b < nbits; b++) {
      const bitPos = m * nbits + b;
      const byte = codeBytes[byteOffset + (bitPos >> 3)];
      code |= ((byte >> (bitPos & 7)) & 1) << b;
    }
    codes[m] = code;
  }
  // codeSize is only used by callers for the length guard; keep the parameter
  // in the signature to document the packed record boundary.
  void codeSize;
  return codes;
}

export function searchIvfpq(input, defaultName = "case") {
  if (!input || typeof input !== "object" || Array.isArray(input)) {
    throw new IvfpqError("Input must be a JSON object");
  }

  const rawName = input.name;
  const name = typeof rawName === "string" && rawName.trim() ? rawName.trim() : defaultName;
  const { d, M, nbits, metric, by_residual: byResidual, nprobe, top_k: topK } = input;

  if (!isPositiveInteger(d)) {
    throw new IvfpqError('"d" must be a positive integer');
  }
  if (!isPositiveInteger(M)) {
    throw new IvfpqError('"M" must be a positive integer');
  }
  if (d % M !== 0) {
    throw new IvfpqError(`"d" (${d}) must be divisible by "M" (${M}) so that d/M is an integer subspace width`);
  }
  if (nbits !== 4 && nbits !== 8) {
    throw new IvfpqError(`"nbits" must be 4 or 8 (got ${String(nbits)})`);
  }
  if (metric !== "L2" && metric !== "IP") {
    throw new IvfpqError(`"metric" must be "L2" or "IP" (got ${String(metric)})`);
  }
  if (typeof byResidual !== "boolean") {
    throw new IvfpqError('"by_residual" must be a boolean');
  }
  if (!isPositiveInteger(nprobe)) {
    throw new IvfpqError('"nprobe" must be a positive integer');
  }
  if (!isPositiveInteger(topK)) {
    throw new IvfpqError('"top_k" must be a positive integer');
  }

  const dsub = d / M;
  const ksub = 1 << nbits;
  const codeSize = Math.ceil((M * nbits) / 8); // bytes per encoded document

  const centroids = input.coarse_centroids;
  if (!Array.isArray(centroids) || centroids.length === 0) {
    throw new IvfpqError('"coarse_centroids" must be a non-empty array of [d] number vectors');
  }
  const nlist = centroids.length;
  for (let lid = 0; lid < nlist; lid++) {
    validateFiniteVector(centroids[lid], d, `coarse_centroids[${lid}]`);
  }

  const codebooks = readCodebooks(input, M, ksub, dsub);

  const invlists = input.invlists;
  if (!Array.isArray(invlists) || invlists.length !== nlist) {
    throw new IvfpqError(`"invlists" must be an array of exactly ${nlist} entries, one per coarse centroid`);
  }
  const listById = new Map();
  for (let i = 0; i < invlists.length; i++) {
    const list = invlists[i];
    if (!list || typeof list !== "object" || Array.isArray(list)) {
      throw new IvfpqError(`invlists[${i}] must be an object`);
    }
    const lid = list.list_id;
    if (!Number.isInteger(lid) || lid < 0 || lid >= nlist) {
      throw new IvfpqError(`invlists[${i}].list_id (${String(lid)}) must be an integer in [0, ${nlist - 1}]`);
    }
    if (listById.has(lid)) {
      throw new IvfpqError(`invlists duplicate list_id ${lid}; list ids must be unique`);
    }
    if (!Array.isArray(list.doc_ids)) {
      throw new IvfpqError(`invlists[list_id=${lid}].doc_ids must be an array of strings`);
    }
    for (let j = 0; j < list.doc_ids.length; j++) {
      if (typeof list.doc_ids[j] !== "string") {
        throw new IvfpqError(`invlists[list_id=${lid}].doc_ids[${j}] must be a string`);
      }
    }
    if (typeof list.codes_b64 !== "string") {
      throw new IvfpqError(`invlists[list_id=${lid}].codes_b64 must be a strict Base64 string`);
    }
    const codeBytes = decodeBase64Strict(list.codes_b64, `invlists[list_id=${lid}].codes_b64`);
    const expectedCodeBytes = list.doc_ids.length * codeSize;
    if (codeBytes.length !== expectedCodeBytes) {
      throw new IvfpqError(
        `invlists[list_id=${lid}] inverted-code byte length ${codeBytes.length} does not match ` +
          `doc_ids.length ${list.doc_ids.length} * ceil(M*nbits/8)=${codeSize} = ${expectedCodeBytes}`
      );
    }
    listById.set(lid, { docIds: list.doc_ids, codeBytes });
  }
  // nlist entries with unique integer ids inside [0, nlist-1] cover every id.

  const queries = input.queries;
  if (!Array.isArray(queries) || queries.length === 0) {
    throw new IvfpqError('"queries" must be a non-empty array of {"query_id", "vector"} objects');
  }
  const preparedQueries = queries.map((queryObject, qi) => {
    if (!queryObject || typeof queryObject !== "object" || Array.isArray(queryObject)) {
      throw new IvfpqError(`queries[${qi}] must be an object`);
    }
    validateFiniteVector(queryObject.vector, d, `queries[${qi}].vector`);
    return { query_id: queryObject.query_id, vector: queryObject.vector };
  });

  const probeCount = Math.min(nprobe, nlist);
  const results = [];

  for (const query of preparedQueries) {
    const q = query.vector;

    // ---- Coarse ranking over all centroids, then nprobe truncation ----
    const rankedLists = new Array(nlist);
    for (let lid = 0; lid < nlist; lid++) {
      rankedLists[lid] = { list_id: lid, coarse_score: coarseMetric(q, centroids[lid], metric) };
    }
    rankedLists.sort((a, b) => {
      if (metric === "L2") {
        return a.coarse_score - b.coarse_score || a.list_id - b.list_id;
      }
      return b.coarse_score - a.coarse_score || a.list_id - b.list_id;
    });
    const probedLists = rankedLists.slice(0, probeCount);

    const probedListOutput = [];
    const candidates = [];
    let totalScanned = 0;

    for (const probe of probedLists) {
      const lid = probe.list_id;
      const coarseScore = normZero(probe.coarse_score);
      const invList = listById.get(lid);
      const centroid = centroids[lid];
      const docIds = invList.docIds;
      const codeBytes = invList.codeBytes;

      totalScanned += docIds.length;
      probedListOutput.push({
        list_id: lid,
        coarse_score: coarseScore,
        scanned: docIds.length,
      });

      // Residual asymmetric lookup: with by_residual the PQ codes encode
      // x - centroid, so the table query is the query residual q - centroid.
      const tableVector = byResidual ? q.map((value, i) => value - centroid[i]) : q;

      // ---- Build the M x ksub ADC table for this probed list ----
      const table = new Float64Array(M * ksub);
      for (let m = 0; m < M; m++) {
        const queryOffset = m * dsub;
        const codebookSubspaceOffset = m * ksub * dsub;
        for (let k = 0; k < ksub; k++) {
          let accumulated = 0;
          const codebookOffset = codebookSubspaceOffset + k * dsub;
          if (metric === "L2") {
            for (let j = 0; j < dsub; j++) {
              const diff = tableVector[queryOffset + j] - codebooks[codebookOffset + j];
              accumulated += diff * diff;
            }
          } else {
            for (let j = 0; j < dsub; j++) {
              accumulated += tableVector[queryOffset + j] * codebooks[codebookOffset + j];
            }
          }
          table[m * ksub + k] = accumulated;
        }
      }

      // ---- Decode every code in the inverted list and look up ADC ----
      for (let i = 0; i < docIds.length; i++) {
        const codes = decodePqCodes(codeBytes, i * codeSize, M, nbits, codeSize);
        let adcScore = 0;
        for (let m = 0; m < M; m++) {
          adcScore += table[m * ksub + codes[m]];
        }
        let score = adcScore;
        if (metric === "IP") {
          // Coarse-cluster bias: accumulate the coarse inner product q . c
          // of the probed list's centroid (the IVF routing score).
          score += coarseScore;
        }
        candidates.push({ doc_id: docIds[i], list_id: lid, score: normZero(score) });
      }
    }

    candidates.sort((a, b) => {
      if (metric === "L2") {
        if (a.score !== b.score) return a.score - b.score;
      } else if (a.score !== b.score) {
        return b.score - a.score;
      }
      const docOrder = compareCodePoints(a.doc_id, b.doc_id);
      if (docOrder !== 0) return docOrder;
      return a.list_id - b.list_id;
    });

    results.push({
      query_id: query.query_id,
      total_scanned: totalScanned,
      probed_lists: probedListOutput,
      hits: candidates.slice(0, topK),
    });
  }

  return {
    name,
    valid: true,
    error: null,
    metric,
    by_residual: byResidual,
    d,
    M,
    nbits,
    nlist,
    nprobe: probeCount,
    results,
  };
}
