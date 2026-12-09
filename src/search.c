#define _POSIX_C_SOURCE 200809L
#include "cos.h"

#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    uint32_t id, tenant;
    int64_t stamp;
    uint64_t tags;
    const Entry *entries;
    uint32_t nnz;
    Entry *owned;
    double inv_norm;
} Doc;

typedef struct {
    uint32_t id, tenant;
    int64_t stamp;
    uint64_t tags;
    uint32_t entries_offset, nnz;
    double inv_norm;
} CompactDoc;

typedef struct {
    uint32_t term, tenant;
    uint32_t start, count;
} PostingList;

typedef struct {
    uint32_t term, tenant;
    uint32_t doc;
    double value;
} Posting;

typedef struct {
    Mapping map;
    Cursor cursor;
    Header header;
} Input;

static void *xrealloc(void *p, size_t bytes) {
    void *q = realloc(p, bytes);
    if (!q && bytes) {
        free(p);
        return NULL;
    }
    return q;
}

static int grow(void *array, size_t *cap, size_t need, size_t size) {
    if (*cap >= need) return COS_OK;
    size_t old_cap = *cap;
    size_t next = old_cap ? old_cap : 1024;
    while (next < need) {
        if (next > SIZE_MAX / 2) return COS_MEMORY;
        next *= 2;
    }
    if (next > SIZE_MAX / size) return COS_MEMORY;
    void **ptr = (void **)array;
    void *p = xrealloc(*ptr, next * size);
    if (!p) return COS_MEMORY;
    memset((char *)p + old_cap * size, 0, (next - old_cap) * size);
    if (size == sizeof(uint32_t)) {
        uint32_t *words = (uint32_t *)p;
        for (size_t i = old_cap; i < next; ++i) words[i] = UINT32_MAX;
    }
    *ptr = p;
    *cap = next;
    return COS_OK;
}

static int input_open(Input *in, const char *path, const char *magic) {
    memset(in, 0, sizeof *in);
    return cos_open(path, magic, &in->map, &in->cursor, &in->header);
}

static void input_close(Input *in) {
    cos_close(&in->map);
    memset(in, 0, sizeof *in);
}


/* Scaled L2 norm avoids both overflow and destructive underflow at extremes. */
static double robust_inv_norm(const Entry *e, uint32_t nnz) {
    double largest = 0.0;
    for (uint32_t i = 0; i < nnz; ++i) {
        double a = fabs(e[i].value);
        if (a > largest) largest = a;
    }
    if (largest == 0.0) return 0.0;
    double scaled_square_sum = 0.0;
    for (uint32_t i = 0; i < nnz; ++i) {
        double x = e[i].value / largest;
        scaled_square_sum += x * x;
    }
    double scale = sqrt(scaled_square_sum);
    if (!isfinite(scale) || scale == 0.0) return 0.0;
    double product = largest * scale;
    if (isfinite(product) && product > 0.0) {
        double direct = 1.0 / product;
        if (direct > 0.0) return direct;
    }
    /* Split the reciprocal for overflow or destructive underflow at extremes. */
    return (1.0 / largest) * (1.0 / scale);
}

static int cmp_doc(const void *a, const void *b) {
    const Doc *x = (const Doc *)a, *y = (const Doc *)b;
    return x->id < y->id ? -1 : x->id > y->id;
}

static int cmp_posting(const void *a, const void *b) {
    const Posting *x = (const Posting *)a, *y = (const Posting *)b;
    if (x->term != y->term) return x->term < y->term ? -1 : 1;
    if (x->tenant != y->tenant) return x->tenant < y->tenant ? -1 : 1;
    return x->doc < y->doc ? -1 : x->doc > y->doc;
}

static int cmp_posting_list(const void *a, const void *b) {
    const PostingList *x = (const PostingList *)a, *y = (const PostingList *)b;
    if (x->term != y->term) return x->term < y->term ? -1 : 1;
    return x->tenant < y->tenant ? -1 : x->tenant > y->tenant;
}

/* A heap item stores id, document index and score as four uint32 words. */
static int better(uint32_t id, double score, const uint32_t *other) {
    double old_score;
    memcpy(&old_score, other + 2, sizeof old_score);
    if (score != old_score) return score > old_score;
    return id < other[0];
}

static void sift_down(uint32_t *heap, size_t n, size_t root) {
    for (;;) {
        size_t child = root * 2 + 1;
        if (child >= n) break;
        if (child + 1 < n &&
            !better(heap[child * 4], *(const double *)(heap + child * 4 + 2),
                    heap + (child + 1) * 4)) {
            ++child;
        }
        if (better(heap[child * 4], *(const double *)(heap + child * 4 + 2),
                   heap + root * 4)) {
            break;
        }
        uint32_t tmp[4];
        memcpy(tmp, heap + root * 4, sizeof tmp);
        memcpy(heap + root * 4, heap + child * 4, sizeof tmp);
        memcpy(heap + child * 4, tmp, sizeof tmp);
        root = child;
    }
}

static void heap_replace(uint32_t *heap, size_t n, uint32_t id, uint32_t doc, double score) {
    heap[0] = id;
    heap[1] = doc;
    memcpy(heap + 2, &score, sizeof score);
    sift_down(heap, n, 0);
}

static int cmp_result(const void *a, const void *b) {
    const uint32_t *x = (const uint32_t *)a, *y = (const uint32_t *)b;
    double sx, sy;
    memcpy(&sx, x + 2, sizeof sx);
    memcpy(&sy, y + 2, sizeof sy);
    if (sx < sy) return 1;
    if (sx > sy) return -1;
    return x[0] < y[0] ? -1 : x[0] > y[0];
}

static void free_docs(Doc *docs, size_t n) {
    for (size_t i = 0; i < n; ++i) free(docs[i].owned);
    free(docs);
}

static int add_doc(Doc **pdocs, uint32_t **pdoc_index, size_t *pby_id_cap, size_t *len,
                   size_t *cap, const Row *row, const Entry *entries) {
    int status = grow(pdocs, cap, *len + 1, sizeof **pdocs);
    if (status) return status;
    size_t old_index_cap = *pby_id_cap;
    status = grow(pdoc_index, pby_id_cap, (size_t)row->id + 1, sizeof **pdoc_index);
    if (status) return status;
    for (size_t z = old_index_cap; z < *pby_id_cap; ++z) (*pdoc_index)[z] = UINT32_MAX;
    Doc *doc = &(*pdocs)[*len];
    doc->id = row->id;
    doc->tenant = row->tenant;
    doc->stamp = row->stamp;
    doc->tags = row->tags;
    doc->nnz = row->nnz;
    doc->owned = xrealloc(NULL, row->nnz * sizeof(Entry));
    if (!doc->owned) return COS_MEMORY;
    memcpy(doc->owned, entries, row->nnz * sizeof(Entry));
    doc->entries = doc->owned;
    doc->inv_norm = robust_inv_norm(doc->entries, doc->nnz);
    (*pdoc_index)[row->id] = (uint32_t)*len;
    ++*len;
    return COS_OK;
}

int cos_search(const char *corpus_path, const char *updates_path, const char *queries_path,
               cos_result_cb cb, void *context, Stats *stats_out) {
    Input base = {0}, log = {0}, qinput = {0};
    int status = 0;
    Doc *working = NULL;
    CompactDoc *docs = NULL;
    uint32_t *doc_index = NULL;
    size_t docs_len = 0, docs_cap = 0, by_id_cap = 0;
    Posting *postings = NULL;
    PostingList *posting_lists = NULL;
    size_t lists_len = 0;
    size_t postings_len = 0;
    uint8_t *seen = NULL;
    double *scores = NULL;
    uint32_t *candidates = NULL, *top = NULL;
    size_t scores_cap = 0, seen_cap = 0, candidates_cap = 0, top_cap = 0;
    Stats stats = {0};

    status = input_open(&base, corpus_path, CORPUS_MAGIC);
    if (status) goto done;
    if (updates_path) {
        status = input_open(&log, updates_path, UPDATE_MAGIC);
        if (status) goto done;
        if (log.header.vocab != base.header.vocab) { status = COS_FORMAT; goto done; }
    }
    uint64_t max_possible = base.header.count + (updates_path ? log.header.count : 0);
    if (max_possible > COS_MAX_ROWS) { status = COS_FORMAT; goto done; }
    working = xrealloc(NULL, (max_possible ? max_possible : 1) * sizeof *working);
    if (!working) { status = COS_MEMORY; goto done; }
    docs_cap = (size_t)max_possible;
    if (grow(&doc_index, &by_id_cap, 1, sizeof *doc_index)) { status = COS_MEMORY; goto done; }
    doc_index[0] = UINT32_MAX;
    size_t vocab = base.header.vocab;
    uint32_t previous = 0;
    for (uint64_t i = 0; i < base.header.count; ++i) {
        const Row *row = cos_row(&base.cursor, vocab, 0);
        if (!row || row->id <= previous) { status = COS_FORMAT; goto done; }
        previous = row->id;
        const Entry *entries = (const Entry *)(row + 1);
        status = add_doc(&working, &doc_index, &by_id_cap, &docs_len, &docs_cap, row, entries);
        if (status) goto done;
    }
    if (base.cursor.at != base.cursor.end) { status = COS_FORMAT; goto done; }
    stats.docs = base.header.count;

    if (updates_path) {
        for (uint64_t i = 0; i < log.header.count; ++i) {
            const Row *row = cos_row(&log.cursor, vocab, 1);
            if (!row) { status = COS_FORMAT; goto done; }
            const Entry *entries = (const Entry *)(row + 1);
            int has_existing = row->id < by_id_cap && doc_index[row->id] != UINT32_MAX;
            size_t existing_index = has_existing ? doc_index[row->id] : 0;
            Doc *existing = has_existing ? &working[existing_index] : NULL;
            if (row->op == 1) {
                if (existing) {
                    free(existing->owned);
                    working[existing_index] = working[--docs_len];
                    doc_index[row->id] = UINT32_MAX;
                    if (docs_len && existing_index != docs_len)
                        doc_index[working[existing_index].id] = (uint32_t)existing_index;
                }
            } else if (!existing) {
                status = add_doc(&working, &doc_index, &by_id_cap, &docs_len, &docs_cap,
                                 row, entries);
                if (status) goto done;
            } else {
                Entry *replacement = xrealloc(NULL, row->nnz * sizeof(Entry));
                if (!replacement) { status = COS_MEMORY; goto done; }
                memcpy(replacement, entries, row->nnz * sizeof(Entry));
                free(existing->owned);
                existing->owned = replacement;
                existing->entries = replacement;
                existing->id = row->id;
                existing->tenant = row->tenant;
                existing->stamp = row->stamp;
                existing->tags = row->tags;
                existing->nnz = row->nnz;
                existing->inv_norm = robust_inv_norm(replacement, row->nnz);
            }
        }
        if (log.cursor.at != log.cursor.end) { status = COS_FORMAT; goto done; }
    }
    stats.active = docs_len;
    qsort(working, docs_len, sizeof *working, cmp_doc);
    free(doc_index);
    doc_index = NULL;
    by_id_cap = 0;

    for (size_t d = 0; d < docs_len; ++d) {
        Doc *doc = &working[d];
        if (!doc->inv_norm) continue;
        for (uint32_t i = 0; i < doc->nnz; ++i)
            if (doc->entries[i].value != 0.0) ++stats.postings;
    }
    postings = xrealloc(NULL, (stats.postings ? stats.postings : 1) * sizeof *postings);
    if (!postings) { status = COS_MEMORY; goto done; }

    for (size_t d = 0; d < docs_len; ++d) {
        Doc *doc = &working[d];
        if (!doc->inv_norm) continue;
        for (uint32_t i = 0; i < doc->nnz; ++i) {
            if (doc->entries[i].value == 0.0) continue;
            postings[postings_len++] = (Posting){
                doc->entries[i].term, doc->tenant, (uint32_t)d, doc->entries[i].value
            };
        }
    }

    CompactDoc *compact = xrealloc(NULL, docs_len ? (docs_len + 1) * sizeof *compact : 1);
    if (!compact && docs_len) { status = COS_MEMORY; goto done; }
    for (size_t i = 0; i < docs_len; ++i) {
        compact[i] = (CompactDoc){
            working[i].id, working[i].tenant, working[i].stamp, working[i].tags,
            0, working[i].nnz, working[i].inv_norm
        };
    }
    compact[docs_len] = (CompactDoc){UINT32_MAX, UINT32_MAX, 0, 0, 0, 0, 0.0};
    free_docs(working, docs_len);
    working = NULL;
    docs = compact;
    qsort(postings, postings_len, sizeof *postings, cmp_posting);
    size_t distinct_groups = 0;
    for (size_t i = 0; i < postings_len; ++i) {
        if (!i || postings[i].term != postings[i - 1].term ||
            postings[i].tenant != postings[i - 1].tenant) ++distinct_groups;
    }
    posting_lists = xrealloc(NULL, (distinct_groups ? distinct_groups : 1) * sizeof *posting_lists);
    if (!posting_lists) { status = COS_MEMORY; goto done; }
    for (size_t i = 0; i < postings_len;) {
        size_t j = i + 1;
        while (j < postings_len && postings[j].term == postings[i].term &&
               postings[j].tenant == postings[i].tenant) ++j;
        posting_lists[lists_len++] = (PostingList){
            postings[i].term, postings[i].tenant, (uint32_t)i, (uint32_t)(j - i)
        };
        i = j;
    }

    status = input_open(&qinput, queries_path, QUERY_MAGIC);
    if (status) goto done;
    if (qinput.header.vocab != vocab || qinput.header.count > COS_MAX_QUERIES) {
        status = COS_FORMAT;
        goto done;
    }

    for (uint64_t qi = 0; qi < qinput.header.count; ++qi) {
        const Query *q = cos_query(&qinput.cursor, vocab);
        if (!q) { status = COS_FORMAT; goto done; }
        const Entry *qentries = (const Entry *)(q + 1);
        uint32_t k = q->k;
        if (k == 0) continue;
        double qinv_norm = robust_inv_norm(qentries, q->nnz);
        if (qinv_norm == 0.0) continue;

        status = grow(&seen, &seen_cap, docs_len, sizeof *seen);
        if (status) goto done;
        memset(seen, 0, docs_len * sizeof *seen);
        status = grow(&scores, &scores_cap, docs_len, sizeof *scores);
        if (status) goto done;
        status = grow(&candidates, &candidates_cap, docs_len, sizeof *candidates);
        if (status) goto done;
        status = grow(&seen, &seen_cap, docs_len, sizeof *seen);
        if (status) goto done;
        memset(seen, 0, docs_len * sizeof *seen);
        size_t candidate_count = 0;
        size_t top_count = 0;
        int any_tenant = q->tenant == UINT32_MAX;

        for (uint32_t i = 0; i < q->nnz; ++i) {
            double qweight = qentries[i].value;
            if (qweight == 0.0) continue;
            double unit_q = qweight * qinv_norm;
            uint32_t tenant_count = any_tenant ? COS_TENANTS : 1;
            for (uint32_t ti = 0; ti < tenant_count; ++ti) {
                uint32_t tenant = any_tenant ? ti : q->tenant;
                PostingList key = {qentries[i].term, tenant, 0, 0};
                PostingList *list = bsearch(&key, posting_lists, lists_len,
                                            sizeof *posting_lists,
                                            (int (*)(const void *, const void *))cmp_posting_list);
                if (!list) continue;
                for (size_t at = list->start, end = at + list->count; at < end; ++at) {
                    uint32_t di = postings[at].doc;
                    const CompactDoc *doc = &docs[di];
                    if (doc->stamp < q->lo || doc->stamp > q->hi ||
                        (doc->tags & q->tags) != q->tags) {
                        ++stats.pruned;
                        continue;
                    }
                    if (seen[di] == 0) {
                        seen[di] = 1;
                        candidates[candidate_count++] = di;
                        scores[di] = 0.0;
                    }
                    scores[di] += doc->inv_norm * postings[at].value * unit_q;
                }
            }
        }
        stats.scored += candidate_count;

        for (size_t i = 0; i < candidate_count; ++i) {
            uint32_t di = candidates[i];
            double score = scores[di];
            if (top_count < k) {
                status = grow(&top, &top_cap, k, sizeof(uint32_t) * 4);
                if (status) goto done;
                top[top_count * 4] = docs[di].id;
                top[top_count * 4 + 1] = di;
                memcpy(top + top_count * 4 + 2, &score, sizeof score);
                ++top_count;
                for (size_t j = top_count; j > 1; --j) {
                    size_t child = j - 1, parent = (child - 1) / 2;
                    if (better(top[child * 4], *(const double *)(top + child * 4 + 2),
                               top + parent * 4)) {
                        uint32_t tmp[4];
                        memcpy(tmp, top + parent * 4, sizeof tmp);
                        memcpy(top + parent * 4, top + child * 4, sizeof tmp);
                        memcpy(top + child * 4, tmp, sizeof tmp);
                    }
                }
            } else if (better(docs[di].id, score, top)) {
                heap_replace(top, top_count, docs[di].id, di, score);
            }
        }

        if (top_count < k) {
            for (size_t di = 0; di < docs_len && top_count < k; ++di) {
                const CompactDoc *doc = &docs[di];
                if ((!any_tenant && doc->tenant != q->tenant) ||
                    doc->stamp < q->lo || doc->stamp > q->hi ||
                    (doc->tags & q->tags) != q->tags || seen[di] != 0) continue;
                double score = 0.0;
                status = grow(&top, &top_cap, k, sizeof(uint32_t) * 4);
                if (status) goto done;
                top[top_count * 4] = doc->id;
                top[top_count * 4 + 1] = di;
                memcpy(top + top_count * 4 + 2, &score, sizeof score);
                ++top_count;
                for (size_t j = top_count; j > 1; --j) {
                    size_t child = j - 1, parent = (child - 1) / 2;
                    if (better(top[child * 4], *(const double *)(top + child * 4 + 2),
                               top + parent * 4)) {
                        uint32_t tmp[4];
                        memcpy(tmp, top + parent * 4, sizeof tmp);
                        memcpy(top + parent * 4, top + child * 4, sizeof tmp);
                        memcpy(top + child * 4, tmp, sizeof tmp);
                    }
                }
            }
        }

        qsort(top, top_count, sizeof(uint32_t) * 4, cmp_result);
        for (size_t i = 0; i < top_count; ++i) {
            double score;
            memcpy(&score, top + i * 4 + 2, sizeof score);
            if (score < -1.0) score = -1.0;
            if (score > 1.0) score = 1.0;
            cb(context, qi, top[i * 4], top[i * 4 + 1], score);
            ++stats.returned;
        }
    }
    if (qinput.cursor.at != qinput.cursor.end) status = COS_FORMAT;

done:
    if (!status && stats_out) *stats_out = stats;
    free(posting_lists);
    free(postings);
    free(seen);
    free(scores);
    free(candidates);
    free(top);
    free(docs);
    free(working);
    free(doc_index);
    if (qinput.map.data) input_close(&qinput);
    if (log.map.data) input_close(&log);
    if (base.map.data) input_close(&base);
    return status;
}
