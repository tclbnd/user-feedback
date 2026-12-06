"""ColBERTv2-style residual compression index with PLAID-style candidate pruning.

Pipeline (stdlib only, Python 3.9+):

1. Validate the fixture and normalise the index configuration.
2. Normalise every document token, assign it to the nearest pretrained centroid
   by maximum dot product, and form the residual ``x - centroid``.
3. Quantise each residual coordinate into ``2**nbits`` global buckets using the
   ordered ``bucket_cutoffs`` boundaries and reconstruct levels
   ``bucket_weights``.  Missing tables are derived from the pooled residual
   coordinates with Hyndman-Fan Type 7 empirical quantiles.
4. Pack bucket ids with ``nbits`` bits per coordinate, high bit first, tail
   low bits zero padded, and emit lowercase hex.
5. Query side: L2-normalise query tokens, probe the top ``nprobe`` centroids
   per query token, union their postings and apply the metadata filter.
   ``candidate_docs`` counts the survivors before the ``ndocs`` quota.
6. PLAID-style first-stage pruning: rank filtered candidates by cheap
   centroid-only weighted MaxSim and keep the top ``ndocs``.
7. Final rerank: decode residuals, reconstruct ``centroid + bucket_weight``,
   L2-normalise and score weighted MaxSim; sort by raw score desc, doc id asc.
"""

import argparse
import json
import math
from bisect import bisect_right
from pathlib import Path


ERROR_CODES = (
    "BAD_FIXTURE",
    "BAD_DIM",
    "BAD_NBITS",
    "ZERO_VECTOR",
    "BAD_BUCKETS",
    "BAD_DOC",
    "BAD_QUERY",
)


class FixtureError(Exception):
    """A fixture problem carrying one of the documented diagnostic codes."""

    def __init__(self, code):
        if code not in ERROR_CODES:
            code = "BAD_FIXTURE"
        super().__init__(code)
        self.code = code


# ---------------------------------------------------------------------------
# numeric helpers
# ---------------------------------------------------------------------------


def dot(left, right):
    return sum(a * b for a, b in zip(left, right))


def vector_norm(values):
    return math.sqrt(dot(values, values))


def unit(values):
    """Return the L2-normalised vector; zero vectors are a ZERO_VECTOR fault."""
    length = vector_norm(values)
    if length == 0.0:
        raise FixtureError("ZERO_VECTOR")
    return [v / length for v in values]


def is_finite_number(value):
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def quantile_type7(sorted_values, probability):
    """Hyndman & Fan quantile type 7 (numpy's default linear interpolation).

    ``sorted_values`` must already be sorted ascending and non-empty.
    """
    count = len(sorted_values)
    if count == 1:
        return float(sorted_values[0])
    position = probability * (count - 1)
    low = math.floor(position)
    high = low + 1
    if high >= count:
        return float(sorted_values[-1])
    fraction = position - low
    a = sorted_values[low]
    b = sorted_values[high]
    return a + (b - a) * fraction


def bucket_ids(residual, cutoffs):
    """Map each residual coordinate to a bucket id.

    Cutoffs are ascending boundaries.  A coordinate sitting exactly on a
    boundary belongs to the upper bucket (``r >= cutoff``), which generalises
    the preview's ``a >= b`` high-bit rule.  ``bisect_right`` returns the
    number of cutoffs not greater than ``r``, i.e. an id in ``0..B-1``.
    """
    return [bisect_right(cutoffs, value) for value in residual]


def encode_residual(codes, nbits):
    """Pack ``codes`` (one per coordinate) into lowercase hex.

    Coordinates are emitted in order, each code occupying ``nbits`` bits with
    its most significant bit first; the final byte's unused low bits are 0.
    """
    total_bits = len(codes) * nbits
    packed = bytearray((total_bits + 7) // 8)
    for coordinate, code in enumerate(codes):
        for bit_index in range(nbits):
            bit = (code >> (nbits - 1 - bit_index)) & 1
            if bit:
                position = coordinate * nbits + bit_index
                packed[position // 8] |= 1 << (7 - position % 8)
    return packed.hex()


def decode_residual(hex_string, nbits, dimension):
    """Inverse of :func:`encode_residual` for the first ``dimension`` codes."""
    raw = bytes.fromhex(hex_string)
    codes = []
    for coordinate in range(dimension):
        code = 0
        for bit_index in range(nbits):
            position = coordinate * nbits + bit_index
            bit = (raw[position // 8] >> (7 - position % 8)) & 1
            code = (code << 1) | bit
        codes.append(code)
    return codes


# Uniform scalar-quantiser fallbacks used only when a table cannot be derived
# from residual data (no document tokens at all).  The 1-bit pair matches the
# preview's historical defaults (cutoff 0, levels +/-0.25 over [-0.5, 0.5]).
DEFAULT_CUTOFFS = {
    1: [0.0],
    2: [-0.25, 0.0, 0.25],
}
DEFAULT_WEIGHTS = {
    1: [-0.25, 0.25],
    2: [-0.375, -0.125, 0.125, 0.375],
}


# ---------------------------------------------------------------------------
# fixture loading and validation
# ---------------------------------------------------------------------------


def read_fixture(path):
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        raise FixtureError("BAD_FIXTURE") from exc
    except UnicodeDecodeError as exc:
        raise FixtureError("BAD_FIXTURE") from exc
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise FixtureError("BAD_FIXTURE") from exc
    if not isinstance(payload, dict):
        raise FixtureError("BAD_FIXTURE")
    return payload


def parse_payload(payload):
    """Validate the raw JSON payload and return a normalised configuration."""
    nbits = payload.get("nbits")
    if isinstance(nbits, bool) or not isinstance(nbits, int) or nbits not in (1, 2):
        raise FixtureError("BAD_NBITS")
    bucket_count = 1 << nbits

    centroids = payload.get("centroids")
    if not isinstance(centroids, list) or not centroids:
        raise FixtureError("BAD_DIM")
    dimension = None
    normalised_centroids = []
    for row in centroids:
        if not isinstance(row, list) or not row:
            raise FixtureError("BAD_DIM")
        if dimension is None:
            dimension = len(row)
        if len(row) != dimension:
            raise FixtureError("BAD_DIM")
        for component in row:
            if not is_finite_number(component):
                raise FixtureError("BAD_DIM")
        normalised_centroids.append(list(row))

    # Bucket tables.
    raw_cutoffs = payload.get("bucket_cutoffs")
    if raw_cutoffs is None:
        cutoffs = None
    else:
        if not isinstance(raw_cutoffs, list) or len(raw_cutoffs) != bucket_count - 1:
            raise FixtureError("BAD_BUCKETS")
        if not all(is_finite_number(v) for v in raw_cutoffs):
            raise FixtureError("BAD_BUCKETS")
        if any(raw_cutoffs[i] > raw_cutoffs[i + 1] for i in range(len(raw_cutoffs) - 1)):
            raise FixtureError("BAD_BUCKETS")
        cutoffs = list(raw_cutoffs)

    raw_weights = payload.get("bucket_weights")
    if raw_weights is None:
        weights = None
    else:
        if not isinstance(raw_weights, list) or len(raw_weights) != bucket_count:
            raise FixtureError("BAD_BUCKETS")
        if not all(is_finite_number(v) for v in raw_weights):
            raise FixtureError("BAD_BUCKETS")
        weights = list(raw_weights)

    # Documents.
    raw_documents = payload.get("documents")
    if not isinstance(raw_documents, list):
        raise FixtureError("BAD_DOC")
    documents = []
    seen_ids = set()
    for row in raw_documents:
        if not isinstance(row, dict):
            raise FixtureError("BAD_DOC")
        doc_id = row.get("doc_id")
        if not isinstance(doc_id, str) or doc_id == "":
            raise FixtureError("BAD_DOC")
        if doc_id in seen_ids:
            raise FixtureError("BAD_DOC")
        seen_ids.add(doc_id)

        raw_tokens = row.get("doc_tokens")
        if not isinstance(raw_tokens, list):
            raise FixtureError("BAD_DOC")
        tokens = []
        for token in raw_tokens:
            if (
                not isinstance(token, list)
                or len(token) != dimension
                or not all(is_finite_number(component) for component in token)
            ):
                raise FixtureError("BAD_DIM")
            tokens.append(list(token))

        meta = row.get("meta", {})
        if meta is None:
            meta = {}
        if not isinstance(meta, dict):
            raise FixtureError("BAD_DOC")

        documents.append(
            {"doc_id": doc_id, "doc_tokens": tokens, "meta": dict(meta)}
        )

    # Query.
    query = payload.get("query")
    if not isinstance(query, dict):
        raise FixtureError("BAD_QUERY")
    raw_q_tokens = query.get("q_tokens")
    if not isinstance(raw_q_tokens, list) or not raw_q_tokens:
        raise FixtureError("BAD_QUERY")
    q_tokens = []
    for token in raw_q_tokens:
        if (
            not isinstance(token, list)
            or len(token) != dimension
            or not all(is_finite_number(component) for component in token)
        ):
            raise FixtureError("BAD_DIM")
        q_tokens.append(list(token))

    q_weights = query.get("q_weights", [1] * len(q_tokens))
    if not isinstance(q_weights, list) or len(q_weights) != len(q_tokens):
        raise FixtureError("BAD_QUERY")
    for weight in q_weights:
        if not is_finite_number(weight) or weight < 0:
            raise FixtureError("BAD_QUERY")

    nprobe = query.get("nprobe", 1)
    if isinstance(nprobe, bool) or not isinstance(nprobe, int) or nprobe <= 0:
        raise FixtureError("BAD_QUERY")

    k = query.get("k", 10)
    if isinstance(k, bool) or not isinstance(k, int) or k < 0:
        raise FixtureError("BAD_QUERY")

    ndocs = query.get("ndocs")
    if ndocs is not None and (
        isinstance(ndocs, bool) or not isinstance(ndocs, int) or ndocs < 0
    ):
        raise FixtureError("BAD_QUERY")

    filt = query.get("filter")
    if filt is not None and not isinstance(filt, dict):
        raise FixtureError("BAD_QUERY")

    normalised_query = dict(query)
    normalised_query["q_tokens"] = q_tokens
    normalised_query["q_weights"] = list(q_weights)

    return {
        "nbits": nbits,
        "bucket_count": bucket_count,
        "dimension": dimension,
        "centroids": normalised_centroids,
        "cutoffs": cutoffs,
        "weights": weights,
        "documents": documents,
        "query": normalised_query,
    }


# ---------------------------------------------------------------------------
# index construction
# ---------------------------------------------------------------------------


def resolve_bucket_tables(config, pooled_residuals):
    """Return (cutoffs, weights), deriving missing tables via Type 7 quantiles."""
    nbits = config["nbits"]
    bucket_count = config["bucket_count"]
    cutoffs = config["cutoffs"]
    weights = config["weights"]

    if pooled_residuals:
        ordered = sorted(pooled_residuals)
        if cutoffs is None:
            cutoffs = [
                quantile_type7(ordered, boundary / bucket_count)
                for boundary in range(1, bucket_count)
            ]
        if weights is None:
            weights = [
                quantile_type7(ordered, (bucket_index + 0.5) / bucket_count)
                for bucket_index in range(bucket_count)
            ]
    else:
        if cutoffs is None:
            cutoffs = list(DEFAULT_CUTOFFS[nbits])
        if weights is None:
            weights = list(DEFAULT_WEIGHTS[nbits])
    return cutoffs, weights


def build_index(config):
    centroids = config["centroids"]
    dimension = config["dimension"]
    nbits = config["nbits"]
    documents = sorted(config["documents"], key=lambda doc: doc["doc_id"])

    # Pass 1: normalise tokens, assign centroids, collect residuals.
    prepared = []
    pooled_residuals = []
    for doc in documents:
        doc_tokens = []
        for original in doc["doc_tokens"]:
            value = unit(original)
            cell = max(
                range(len(centroids)),
                key=lambda index: dot(value, centroids[index]),
            )
            residual = [
                value[coordinate] - centroids[cell][coordinate]
                for coordinate in range(dimension)
            ]
            doc_tokens.append((cell, value, residual))
            pooled_residuals.extend(residual)
        prepared.append((doc, doc_tokens))

    cutoffs, weights = resolve_bucket_tables(config, pooled_residuals)

    # Pass 2: encode residuals, reconstruct for RMSE and build postings.
    postings = [set() for _ in centroids]
    documents_out = []
    for doc, doc_tokens in prepared:
        doc_id = doc["doc_id"]
        tokens_out = []
        squared_error_sum = 0.0
        coordinate_count = 0
        for cell, value, residual in doc_tokens:
            codes = bucket_ids(residual, cutoffs)
            residual_hex = encode_residual(codes, nbits)

            quantised_residual = [weights[code] for code in codes]
            reconstructed = [
                centroids[cell][coordinate] + quantised_residual[coordinate]
                for coordinate in range(dimension)
            ]
            # The retrieval vectors are L2-normalised after reconstruction.
            reconstructed_unit = unit(reconstructed)

            for coordinate in range(dimension):
                error = value[coordinate] - reconstructed_unit[coordinate]
                squared_error_sum += error * error
            coordinate_count += dimension

            tokens_out.append({"centroid": cell, "residual": residual_hex})
            postings[cell].add(doc_id)

        if coordinate_count:
            reconstruction_rmse = math.sqrt(
                squared_error_sum / coordinate_count
            )
        else:
            reconstruction_rmse = 0.0

        documents_out.append(
            {
                "doc_id": doc_id,
                "tokens": tokens_out,
                "reconstruction_rmse": round(reconstruction_rmse, 6),
            }
        )

    index = {
        "bucket_cutoffs": cutoffs,
        "bucket_weights": weights,
        "postings": [sorted(posting) for posting in postings],
        "documents": documents_out,
    }
    return index


# ---------------------------------------------------------------------------
# retrieval
# ---------------------------------------------------------------------------


def _metadata_matches(meta, filter_):
    return all(key in meta and meta[key] == value for key, value in filter_.items())


def search(index, centroids, query, documents=None):
    """Probe centroids, prune with the centroid stage, rerank with MaxSim."""
    dimension = len(centroids[0])
    nbits = {2: 1, 4: 2}[len(index["bucket_weights"])]
    bucket_weights = index["bucket_weights"]

    query_tokens = [unit(token) for token in query["q_tokens"]]
    query_weights = [float(w) for w in query.get("q_weights", [1] * len(query_tokens))]
    nprobe = query.get("nprobe", 1)
    k = query.get("k", 10)
    ndocs = query.get("ndocs")
    filter_ = query.get("filter")

    metadata_by_id = {
        doc["doc_id"]: doc.get("meta", {}) for doc in (documents or [])
    }
    document_by_id = {doc["doc_id"]: doc for doc in index["documents"]}

    # PLAID-style centroid probing: per query token, top nprobe centroids.
    probed_centroids = []
    matched = set()
    for query_vector in query_tokens:
        order = sorted(
            range(len(centroids)),
            key=lambda cell: (-dot(query_vector, centroids[cell]), cell),
        )
        cells = order[:nprobe]
        probed_centroids.append(cells)
        for cell in cells:
            matched.update(index["postings"][cell])

    # Metadata filtering happens before the ndocs quota; candidate_docs is
    # the post-filter, pre-quota count required by the contract.
    if filter_:
        matched = {
            doc_id
            for doc_id in matched
            if _metadata_matches(metadata_by_id.get(doc_id, {}), filter_)
        }
    candidate_docs = len(matched)

    # Stage 1 (cheap PLAID pruning): centroid-only weighted MaxSim.
    def centroid_score(doc_id):
        cells = [token["centroid"] for token in document_by_id[doc_id]["tokens"]]
        total = 0.0
        for query_vector, weight in zip(query_tokens, query_weights):
            best = max(
                (dot(query_vector, centroids[cell]) for cell in cells),
                default=0.0,
            )
            total += weight * best
        return total

    stage_one = sorted(
        matched, key=lambda doc_id: (-centroid_score(doc_id), doc_id)
    )
    if ndocs is not None:
        rerank_pool = stage_one[:ndocs]
    else:
        rerank_pool = stage_one

    # Stage 2 (fine ranking): decode residuals and score reconstructed vectors
    # with weighted MaxSim.
    def reconstructed_vectors(doc_id):
        vectors = []
        for token in document_by_id[doc_id]["tokens"]:
            codes = decode_residual(token["residual"], nbits, dimension)
            quantised_residual = [bucket_weights[code] for code in codes]
            reconstructed = [
                centroids[token["centroid"]][coordinate]
                + quantised_residual[coordinate]
                for coordinate in range(dimension)
            ]
            vectors.append(unit(reconstructed))
        return vectors

    def final_score(doc_id):
        vectors = reconstructed_vectors(doc_id)
        total = 0.0
        for query_vector, weight in zip(query_tokens, query_weights):
            best = max(
                (dot(query_vector, vector) for vector in vectors),
                default=0.0,
            )
            total += weight * best
        return total

    ranked = sorted(
        rerank_pool, key=lambda doc_id: (-final_score(doc_id), doc_id)
    )
    results = [
        {"doc_id": doc_id, "score": round(final_score(doc_id), 6)}
        for doc_id in ranked[:k]
    ]

    return {
        "candidate_docs": candidate_docs,
        "probed_centroids": probed_centroids,
        "results": results,
    }


def evaluate(payload):
    config = parse_payload(payload)
    index = build_index(config)
    retrieval = search(index, config["centroids"], config["query"], config["documents"])
    return {"index": index, **retrieval}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="colbertv2_check.py",
        description="ColBERTv2 residual-compressed index with PLAID candidate pruning.",
    )
    parser.add_argument("fixture", type=Path, help="path to a JSON fixture")
    parser.add_argument("--json", action="store_true", help="emit a JSON report")
    args = parser.parse_args(argv)

    try:
        payload = read_fixture(args.fixture)
        report = evaluate(payload)
    except FixtureError as exc:
        print(json.dumps({"error": exc.code}))
        return 1
    except Exception:  # noqa: BLE001 - always answer with a JSON diagnostic
        print(json.dumps({"error": "BAD_FIXTURE"}))
        return 1

    print(json.dumps(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

