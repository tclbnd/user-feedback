"""Dynamic sparse inverted index with WAND and Block-Max WAND retrieval.

The index keeps, for every term, a doc-id sorted posting list.  Posting lists
are chunked into fixed-size blocks (the fixture level ``block_size``) and each
block stores its maximum term weight.  Writes and deletes update the posting
lists immediately, so the term and block upper bounds are always derived from
the current index state.

Queries evaluate the exact Decimal dot product for every document that is
actually fully scored; WAND pivot bounds and Block-Max bounds only decide which
candidates/blocks may be skipped.  The returned top-k ordering is therefore
identical to an exhaustive dot-product ranking over the filtered posting union.
"""

import heapq
import math
from bisect import bisect_left
from decimal import Decimal, ROUND_HALF_EVEN, getcontext

# Scores are combined exactly from the input decimals; raise the arithmetic
# precision so products of high-digit inputs are not rounded by the context.
getcontext().prec = 256

ZERO = Decimal("0")
SIX_PLACES = Decimal("0.000001")

INVALID_FIXTURE = "INVALID_FIXTURE"
INVALID_BLOCK_SIZE = "INVALID_BLOCK_SIZE"
INVALID_OPERATION = "INVALID_OPERATION"
INVALID_DOC_ID = "INVALID_DOC_ID"
INVALID_TOP_K = "INVALID_TOP_K"
INVALID_WEIGHTS = "INVALID_WEIGHTS"
INVALID_WEIGHT = "INVALID_WEIGHT"
INVALID_METADATA = "INVALID_METADATA"
INVALID_FILTER = "INVALID_FILTER"
INVALID_TERM = "INVALID_TERM"


class InputError(ValueError):
    """An operation or fixture could not be processed; ``args[0]`` is a code."""


def doc_id(raw):
    if type(raw) is not int or raw < 0:
        raise InputError(INVALID_DOC_ID)
    return raw


def positive(raw, code):
    if type(raw) is not int or raw < 1:
        raise InputError(code)
    return raw


def parse_weight(raw):
    """Validate one term weight and return its exact Decimal value."""
    if isinstance(raw, bool):
        raise InputError(INVALID_WEIGHT)
    if isinstance(raw, int):
        value = Decimal(raw)
    elif isinstance(raw, Decimal):
        value = raw
    elif isinstance(raw, float):
        if not math.isfinite(raw):
            raise InputError(INVALID_WEIGHT)
        value = Decimal(str(raw))
    else:
        raise InputError(INVALID_WEIGHT)
    if not value.is_finite() or value < 0:
        raise InputError(INVALID_WEIGHT)
    return value


def parse_weights(raw):
    if not isinstance(raw, dict):
        raise InputError(INVALID_WEIGHTS)
    weights = {}
    for term, weight in raw.items():
        if not isinstance(term, str):
            raise InputError(INVALID_WEIGHTS)
        weights[term] = parse_weight(weight)
    return weights


def parse_scalar_map(raw, code):
    """Validate a metadata/filter mapping of scalar values.

    JSON object keys are always strings; nested mappings and sequences are not
    scalar and are rejected.  Booleans are kept as booleans so filter equality
    can distinguish ``True`` from ``1``.
    """
    if not isinstance(raw, dict):
        raise InputError(code)
    result = {}
    for key, value in raw.items():
        if not isinstance(key, str):
            raise InputError(code)
        if isinstance(value, (dict, list, tuple, set)):
            raise InputError(code)
        if not isinstance(value, (str, int, float, Decimal, bool, type(None))):
            raise InputError(code)
        result[key] = value
    return result


def scalar_equal(left, right):
    """Equality for metadata/filter scalars with bool/number strictness."""
    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and left == right
    if isinstance(left, (int, float, Decimal)) and isinstance(right, (int, float, Decimal)):
        try:
            return Decimal(str(left)) == Decimal(str(right))
        except Exception:
            return left == right
    if left is None or right is None:
        return left is None and right is None
    return left == right


def matches_filter(metadata, required):
    for key, expected in required.items():
        # The field must exist; a present null is a valid scalar value.
        if key not in metadata or not scalar_equal(metadata[key], expected):
            return False
    return True


def format_score(value):
    """Half-even rounding to exactly six decimal places as a string."""
    return format(value.quantize(SIX_PLACES, rounding=ROUND_HALF_EVEN), "f")


# Backwards-compatible helper name for callers of the original skeleton.
def score_text(value):
    if isinstance(value, Decimal):
        return format_score(value)
    return format_score(Decimal(str(value)))


def format_bound(value):
    """Render an upper bound preserving precision with at least six decimals."""
    exponent = value.as_tuple().exponent
    places = 6 if exponent >= 0 else max(6, -exponent)
    return format(value, ".%df" % places)


class PostingList:
    """Sorted ``(doc_id, weight)`` postings for one term."""

    __slots__ = ("term", "docs", "weights")

    def __init__(self, term):
        self.term = term
        self.docs = []
        self.weights = []

    def set(self, doc, weight):
        index = bisect_left(self.docs, doc)
        if index < len(self.docs) and self.docs[index] == doc:
            self.weights[index] = weight
            return
        self.docs.insert(index, doc)
        self.weights.insert(index, weight)

    def discard(self, doc):
        index = bisect_left(self.docs, doc)
        if index < len(self.docs) and self.docs[index] == doc:
            del self.docs[index]
            del self.weights[index]
            return True
        return False

    def term_max(self):
        return max(self.weights) if self.weights else ZERO


class Cursor:
    """Per-query cursor over one term posting list with block maxima."""

    __slots__ = ("term", "query_weight", "postings", "block_size",
                 "pos", "term_max", "block_maxes")

    def __init__(self, term, query_weight, postings, block_size):
        self.term = term
        self.query_weight = query_weight
        self.postings = postings
        self.block_size = block_size
        self.pos = 0
        self.term_max = postings.term_max()
        n = len(postings.docs)
        self.block_maxes = [
            max(postings.weights[start:min(n, start + block_size)])
            for start in range(0, n, block_size)
        ]

    def doc(self):
        return self.postings.docs[self.pos]

    def current_block_max(self):
        return self.block_maxes[self.pos // self.block_size]

    def block_end(self):
        n = len(self.postings.docs)
        return min(n, (self.pos // self.block_size + 1) * self.block_size)


class Index:
    def __init__(self, block_size):
        self.block_size = block_size
        # doc_id -> (weights: {term: Decimal}, metadata: {field: scalar})
        self.documents = {}
        # term -> PostingList (only non-empty lists are retained)
        self.postings = {}

    def _remove_document_postings(self, doc, weights):
        for term in weights:
            postings = self.postings.get(term)
            if postings is None:
                continue
            if postings.discard(doc) and not postings.docs:
                del self.postings[term]

    def upsert(self, doc, weights, metadata):
        previous = self.documents.get(doc)
        if previous is not None:
            # A same-id write replaces the whole document: drop every old
            # posting first so stale term bounds cannot survive.
            self._remove_document_postings(doc, previous[0])
        for term, weight in weights.items():
            self.postings.setdefault(term, PostingList(term)).set(doc, weight)
        self.documents[doc] = (weights, metadata)

    def delete(self, doc):
        previous = self.documents.pop(doc, None)
        if previous is None:
            return False
        self._remove_document_postings(doc, previous[0])
        return True

    def bounds(self, term):
        postings = self.postings.get(term)
        blocks = []
        term_max = ZERO
        if postings is not None:
            docs = postings.docs
            weights = postings.weights
            n = len(docs)
            size = self.block_size
            for start in range(0, n, size):
                end = min(n, start + size)
                block_max = max(weights[start:end])
                if block_max > term_max:
                    term_max = block_max
                blocks.append({
                    "first_doc": docs[start],
                    "last_doc": docs[end - 1],
                    "block_max_score": format_bound(block_max),
                })
        return {
            "term_max_score": format_bound(term_max),
            "blocks": blocks,
        }

    def search(self, query_weights, top_k, required):
        size = self.block_size
        cursors = []
        for term, query_weight in query_weights.items():
            postings = self.postings.get(term)
            if postings is None or not postings.docs:
                # A term absent from the current index contributes nothing and
                # has no candidate postings.
                continue
            cursor = Cursor(term, query_weight, postings, size)
            cursors.append(cursor)

        # Min-heap of the best top_k candidates.  Key is (score, -doc_id) so the
        # root is the worst kept document: lowest score, then largest id among
        # equal scores (ranking is score desc, id asc).
        heap = []
        scored_docs = 0
        blocks_skipped = 0

        while cursors:
            # The pruning threshold is only active once top_k candidates are
            # retained; before that every reachable candidate must be scored so
            # the heap can fill (and zero-score ties are handled correctly).
            threshold = heap[0][0] if len(heap) >= top_k else ZERO

            active = [cursor for cursor in cursors
                      if cursor.pos < len(cursor.postings.docs)]
            if not active:
                break
            active.sort(key=lambda cursor: cursor.postings.docs[cursor.pos])

            # WAND pivot selection using per-term upper bounds.  The first
            # prefix whose summed weighted bound reaches the threshold gives
            # the pivot document; every document below it is provably hopeless.
            accumulated = ZERO
            pivot = None
            for cursor in active:
                accumulated += cursor.query_weight * cursor.term_max
                if accumulated >= threshold:
                    pivot = cursor
                    break
            if pivot is None:
                break

            pivot_doc = pivot.doc()

            # WAND jump: align every cursor behind the pivot document to the
            # first posting at or beyond it.  The skipped doc range lies below
            # the pivot and was proved below threshold by the prefix test.
            for cursor in active:
                if cursor.doc() < pivot_doc:
                    cursor.pos = bisect_left(
                        cursor.postings.docs, pivot_doc, cursor.pos)

            at_pivot = [
                cursor for cursor in active
                if cursor.pos < len(cursor.postings.docs)
                and cursor.doc() == pivot_doc
            ]
            at_pivot_ids = {id(cursor) for cursor in at_pivot}

            # Block-Max WAND skip.  For a cursor sitting at the pivot, bound
            # every still-unresolved posting in its current block suffix by
            # that block's maximum; bound every other term by its term maximum.
            # If the whole block range cannot reach the threshold, jump the
            # cursor just past the block tail and count one crossed block.
            skipped_block = False
            skip_order = [pivot] + [c for c in at_pivot if c is not pivot]
            for target in skip_order:
                if id(target) not in at_pivot_ids:
                    continue
                bound = target.query_weight * target.current_block_max()
                for other in active:
                    if other is target:
                        continue
                    bound += other.query_weight * other.term_max
                if bound < threshold:
                    end = target.block_end()
                    target.pos = end if end > target.pos else target.pos + 1
                    blocks_skipped += 1
                    skipped_block = True
                    break
            if skipped_block:
                continue

            # Tighter Block-Max bound for the pivot document itself, using only
            # the current block maxima of the terms that actually post at it.
            pivot_block_bound = ZERO
            for cursor in at_pivot:
                pivot_block_bound += (
                    cursor.query_weight * cursor.current_block_max())

            metadata = self.documents[pivot_doc][1]

            if pivot_block_bound < threshold:
                # The pivot cannot make the top-k; consume this one document in
                # every aligned cursor without a full dot-product evaluation.
                for cursor in at_pivot:
                    cursor.pos += 1
                continue

            if not matches_filter(metadata, required):
                # Filters are a request-side precondition; filtered candidates
                # are not fully scored and do not count as scored documents.
                for cursor in at_pivot:
                    cursor.pos += 1
                continue

            score = ZERO
            for cursor in at_pivot:
                score += cursor.query_weight * cursor.postings.weights[cursor.pos]
            scored_docs += 1

            entry = (score, -pivot_doc, pivot_doc)
            if len(heap) < top_k:
                heapq.heappush(heap, entry)
            else:
                worst_score, _, worst_doc = heap[0]
                if score > worst_score or (
                        score == worst_score and pivot_doc < worst_doc):
                    heapq.heapreplace(heap, entry)

            # Consume the pivot document in every term that contains it.
            for cursor in at_pivot:
                cursor.pos += 1

        ordered = sorted(heap, key=lambda item: (-item[0], item[2]))
        hits = [
            {"doc_id": doc, "score": format_score(score)}
            for score, _neg_doc, doc in ordered
        ]
        return {
            "hits": hits,
            "scored_docs": scored_docs,
            "blocks_skipped": blocks_skipped,
        }


def operate(index, raw):
    if not isinstance(raw, dict):
        raise InputError(INVALID_OPERATION)
    op = raw.get("op")
    if op == "upsert":
        doc = doc_id(raw.get("doc_id"))
        weights = parse_weights(raw.get("weights"))
        metadata = parse_scalar_map(raw.get("metadata", {}), INVALID_METADATA)
        index.upsert(doc, weights, metadata)
        return {}
    if op == "delete":
        doc = doc_id(raw.get("doc_id"))
        return {"deleted": index.delete(doc)}
    if op == "query":
        top_k = positive(raw.get("top_k"), INVALID_TOP_K)
        weights = parse_weights(raw.get("weights"))
        required = parse_scalar_map(raw.get("filter", {}), INVALID_FILTER)
        return index.search(weights, top_k, required)
    if op == "bounds":
        term = raw.get("term")
        if not isinstance(term, str):
            raise InputError(INVALID_TERM)
        return index.bounds(term)
    raise InputError(INVALID_OPERATION)


# Backwards-compatible aliases for the original scan-based skeleton's names.
operation = operate


def vector(raw):
    """Parse a weights mapping into exact Decimal values (zeros retained)."""
    return parse_weights(raw)


def run(fixture):
    if not isinstance(fixture, dict) or not isinstance(fixture.get("operations"), list):
        raise InputError(INVALID_FIXTURE)

    index = Index(positive(fixture.get("block_size"), INVALID_BLOCK_SIZE))
    results = []
    for raw in fixture["operations"]:
        op_name = raw.get("op") if isinstance(raw, dict) else None
        try:
            payload = operate(index, raw)
        except InputError as exc:
            payload = {"error": str(exc)}
        except (ValueError, TypeError, OverflowError, ArithmeticError):
            # Defensive mapping for malformed numeric payloads that bypass the
            # explicit validators.
            payload = {"error": INVALID_WEIGHT}
        else:
            payload["error"] = None
        item = {"op": op_name if isinstance(op_name, str) else None}
        item.update(payload)
        results.append(item)

    return {"results": results, "error": None}

