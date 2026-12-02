/**
 * Baseline single-list 8-bit flat L2 PQ searcher prototype.
 */

export class IvfpqError extends Error {
  constructor(message) {
    super(message);
    this.name = "IvfpqError";
  }
}

function normZero(x) {
  return Object.is(x, -0) || x === 0 ? 0 : x;
}

function readCodebooks(input, M, ksub, dsub) {
  if (Array.isArray(input.codebooks)) {
    const out = new Float64Array(M * ksub * dsub);
    let ptr = 0;
    for (let m = 0; m < M; m++) {
      for (let k = 0; k < ksub; k++) {
        for (let j = 0; j < dsub; j++) {
          out[ptr++] = input.codebooks[m][k][j];
        }
      }
    }
    return out;
  }
  const buf = Buffer.from(input.codebooks_f32_b64 || "", "base64");
  const view = new DataView(buf.buffer, buf.byteOffset, buf.byteLength);
  const out = new Float64Array(M * ksub * dsub);
  for (let i = 0; i < out.length; i++) {
    out[i] = view.getFloat32(i * 4, true);
  }
  return out;
}

export function searchIvfpq(input, defaultName = "case") {
  if (!input || typeof input !== "object") {
    throw new IvfpqError("Input must be an object");
  }
  const name = input.name || defaultName;
  const { d, M, nbits, metric, by_residual: byResidual, nprobe, top_k: topK } = input;
  if (nbits !== 8 || metric !== "L2" || byResidual) {
    throw new IvfpqError("Only nbits=8 flat L2 without residual is implemented");
  }
  const dsub = d / M;
  const ksub = 1 << nbits;
  const codebooks = readCodebooks(input, M, ksub, dsub);
  const centroids = input.coarse_centroids || [];
  const invlists = input.invlists || [];
  const results = [];

  for (const qObj of input.queries || []) {
    const q = qObj.vector;
    const probedLists = [];
    const candidates = [];
    let totalScanned = 0;

    for (const list of invlists) {
      const cent = centroids[list.list_id] || new Array(d).fill(0);
      let coarseScore = 0;
      for (let i = 0; i < d; i++) {
        const diff = q[i] - cent[i];
        coarseScore += diff * diff;
      }
      const codes = Buffer.from(list.codes_b64 || "", "base64");
      probedLists.push({ list_id: list.list_id, coarse_score: normZero(coarseScore), scanned: list.doc_ids.length });
      totalScanned += list.doc_ids.length;

      for (let i = 0; i < list.doc_ids.length; i++) {
        let dist = 0;
        for (let m = 0; m < M; m++) {
          const codeIdx = codes[i * M + m];
          const cbOff = (m * ksub + codeIdx) * dsub;
          for (let j = 0; j < dsub; j++) {
            const diff = q[m * dsub + j] - codebooks[cbOff + j];
            dist += diff * diff;
          }
        }
        candidates.push({ doc_id: list.doc_ids[i], list_id: list.list_id, score: normZero(dist) });
      }
    }

    candidates.sort((a, b) => a.score - b.score || (a.doc_id < b.doc_id ? -1 : a.doc_id > b.doc_id ? 1 : 0));
    results.push({
      query_id: qObj.query_id,
      total_scanned: totalScanned,
      probed_lists: probedLists,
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
    nlist: centroids.length,
    nprobe: Math.min(nprobe, centroids.length),
    results,
  };
}
