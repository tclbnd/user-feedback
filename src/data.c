#define _POSIX_C_SOURCE 200809L
#define _DARWIN_C_SOURCE 1
#include "cos.h"
#include <fcntl.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

_Static_assert(sizeof(Header) == 24 && sizeof(Row) == 32 &&
               sizeof(Query) == 40 && sizeof(Entry) == 16, "binary layout");

int cos_open(const char *path, const char *magic, Mapping *map, Cursor *cursor, Header *h) {
    int fd = open(path, O_RDONLY);
    if (fd < 0) return COS_IO;
    struct stat st;
    if (fstat(fd, &st) || !S_ISREG(st.st_mode) || st.st_size < (off_t)sizeof *h ||
        (uintmax_t)st.st_size > SIZE_MAX) {
        close(fd);
        return COS_FORMAT;
    }
    void *data = mmap(NULL, (size_t)st.st_size, PROT_READ, MAP_PRIVATE, fd, 0);
    close(fd);
    if (data == MAP_FAILED) return COS_IO;
    memcpy(h, data, sizeof *h);
    *map = (Mapping){data, (size_t)st.st_size};
    if (memcmp(h->magic, magic, 8) || !h->vocab || h->vocab > COS_MAX_VOCAB ||
        h->count > COS_MAX_ROWS) {
        cos_close(map);
        return COS_FORMAT;
    }
    *cursor = (Cursor){(const char *)data + sizeof *h, (const char *)data + st.st_size};
    return COS_OK;
}

void cos_close(Mapping *map) {
    if (map->data) munmap((void *)map->data, map->bytes);
    *map = (Mapping){0};
}

static int entries(Cursor *c, size_t nnz, size_t vocab) {
    if (nnz > COS_MAX_TERMS || (size_t)(c->end - c->at) < nnz * sizeof(Entry)) return 0;
    const Entry *values = (const Entry *)c->at;
    for (size_t i = 0; i < nnz; ++i) {
        if (values[i].term >= vocab || (i && values[i - 1].term >= values[i].term) ||
            values[i].reserved || !isfinite(values[i].value)) return 0;
    }
    c->at += nnz * sizeof(Entry);
    return 1;
}

const Row *cos_row(Cursor *c, size_t vocab, int log) {
    if ((size_t)(c->end - c->at) < sizeof(Row)) return NULL;
    const Row *row = (const Row *)c->at;
    c->at += sizeof *row;
    if (!row->id || row->tenant >= COS_TENANTS || row->op > (unsigned)log ||
        (row->op && (row->nnz || row->tenant || row->stamp || row->tags)) ||
        !entries(c, row->nnz, vocab)) return NULL;
    return row;
}

const Query *cos_query(Cursor *c, size_t vocab) {
    if ((size_t)(c->end - c->at) < sizeof(Query)) return NULL;
    const Query *q = (const Query *)c->at;
    c->at += sizeof *q;
    if (q->k > COS_MAX_K || (q->tenant >= COS_TENANTS && q->tenant != UINT32_MAX) ||
        q->lo > q->hi || q->reserved || !entries(c, q->nnz, vocab)) return NULL;
    return q;
}

int cos_shape(const char *path, uint64_t *count, uint64_t *slots) {
    Mapping map = {0};
    Cursor c;
    Header h;
    int status = cos_open(path, QUERY_MAGIC, &map, &c, &h);
    if (status) return status;
    *count = h.count;
    *slots = 0;
    if (h.count > COS_MAX_QUERIES) status = COS_FORMAT;
    for (size_t i = 0; !status && i < h.count; ++i) {
        const Query *q = cos_query(&c, h.vocab);
        if (!q) status = COS_FORMAT;
        else *slots += q->k;
    }
    if (*slots > COS_MAX_SLOTS || c.at != c.end) status = COS_FORMAT;
    cos_close(&map);
    return status;
}

static uint32_t next(uint32_t *state) {
    *state += UINT32_C(0x9e3779b9);
    uint32_t x = *state;
    x = (x ^ (x >> 16)) * UINT32_C(0x21f0aaad);
    x = (x ^ (x >> 15)) * UINT32_C(0x735a2d97);
    return x ^ (x >> 15);
}

static unsigned vector(Entry *entries, unsigned n, unsigned vocab, uint32_t *rng,
                       double head) {
    unsigned size = 1;
    entries[0] = (Entry){0, 0, head};
    for (unsigned i = 1; i < n; ++i) {
        uint32_t term = 1 + next(rng) % (vocab - 1);
        unsigned j = 1;
        while (j < size && entries[j].term < term) ++j;
        if (j < size && entries[j].term == term) continue;
        memmove(entries + j + 1, entries + j, (size - j) * sizeof *entries);
        double value = ((int)(next(rng) % 1201) - 600) / 1024.0;
        entries[j] = (Entry){term, 0, value};
        ++size;
    }
    return size;
}

static int write_rows(const char *path, unsigned docs, unsigned n, unsigned vocab,
                      uint32_t *rng, int log) {
    FILE *file = fopen(path, "wb");
    if (!file) return COS_IO;
    Header h = {"", n, vocab};
    memcpy(h.magic, log ? UPDATE_MAGIC : CORPUS_MAGIC, 8);
    int ok = fwrite(&h, sizeof h, 1, file) == 1;
    for (unsigned i = 0; ok && i < n; ++i) {
        uint32_t id = log ? 1 + next(rng) % docs : i + 1;
        if (log && i % 10 == 2) id = docs + i + 1;
        Row row = {.id = id};
        Entry entries[7];
        if (log && i % 3 == 0) row.op = 1;
        else {
            row.tenant = next(rng) % 8;
            row.stamp = (int64_t)((uint64_t)(id - 1) * 50000 / docs);
            row.tags = UINT64_C(1) << (next(rng) % 8);
            row.tags |= UINT64_C(1) << (next(rng) % 8);
            double head = id <= docs / 32 || !(i % 1024) ? 3.0 :
                          ((int)(next(rng) % 17) - 4) / 64.0;
            row.nnz = vector(entries, 7, vocab, rng, head);
        }
        ok = fwrite(&row, sizeof row, 1, file) == 1 &&
             fwrite(entries, sizeof *entries, row.nnz, file) == row.nnz;
    }
    if (fclose(file)) ok = 0;
    return ok ? COS_OK : COS_IO;
}

int cos_gen(const char *corpus, const char *log, const char *query, unsigned docs, unsigned vocab,
            unsigned updates, unsigned queries, unsigned k, unsigned seed) {
    if (!docs || docs > COS_MAX_ROWS / 2 || vocab < 2 || vocab > COS_MAX_VOCAB ||
        updates > COS_MAX_ROWS / 2 || queries > COS_MAX_QUERIES || k > COS_MAX_K ||
        (uint64_t)k * queries > COS_MAX_SLOTS) return COS_FORMAT;
    uint32_t rng = seed;
    int status = write_rows(corpus, docs, docs, vocab, &rng, 0);
    if (status) return status;
    status = write_rows(log, docs, updates, vocab, &rng, 1);
    if (status) return status;
    FILE *file = fopen(query, "wb");
    if (!file) return COS_IO;
    Header h = {QUERY_MAGIC, queries, vocab};
    int ok = fwrite(&h, sizeof h, 1, file) == 1;
    for (unsigned i = 0; ok && i < queries; ++i) {
        Query q = {.k = k, .tenant = i % 7 ? next(&rng) % 8 : UINT32_MAX,
                   .lo = i % 5 ? 0 : 5000, .hi = i % 3 ? 50000 : 37000};
        q.tags = i % 4 ? UINT64_C(1) << (next(&rng) % 8) : 0;
        if (i % 19 == 0) q.tags |= UINT64_C(1) << (next(&rng) % 8);
        Entry entries[5];
        q.nnz = vector(entries, 5, vocab, &rng, i % 13 ? 2.5 : -1.5);
        ok = fwrite(&q, sizeof q, 1, file) == 1 &&
             fwrite(entries, sizeof *entries, q.nnz, file) == q.nnz;
    }
    if (fclose(file)) ok = 0;
    return ok ? COS_OK : COS_IO;
}

/* ------------------------------------------------------------------ */
/* Exact cosine search: ordered updates, joint attribute filtering.   */
/* ------------------------------------------------------------------ */

typedef struct {
    uint32_t id;
    uint32_t tenant_nnz; /* low 4 bits tenant, upper 28 bits component count */
    int64_t stamp;
    uint64_t tags;
    double norm;
    const Entry *vec;
} Doc;

#define DOC_TENANT_MASK 0xFu

static uint32_t doc_tenant(const Doc *d) {
    return d->tenant_nnz & DOC_TENANT_MASK;
}

static uint32_t doc_nnz(const Doc *d) {
    return d->tenant_nnz >> 4;
}

static void doc_set(Doc *d, uint32_t tenant, uint32_t nnz) {
    d->tenant_nnz = (nnz << 4) | (tenant & DOC_TENANT_MASK);
}

/* Open-addressing table mapping a uint64 key to a uint32 value. */
typedef struct {
    uint64_t *keys;
    uint32_t *slots;
    size_t cap, mask;
} KeyTable;

/*
 * Packed posting: key holds the term id in its upper bits and the 4-bit tenant
 * in its low nibble, so sorting by key yields (term, tenant, doc) order while
 * keeping the struct at 16 bytes for a cache-dense inverted index.
 */
#define POSTING_TENANT_BITS 4u
#define POSTING_TENANT_MASK ((uint32_t)0xF)

typedef struct {
    uint32_t key;  /* term in the upper 28 bits, 4-bit tenant in the low nibble */
    uint32_t doc;
    double weight;
} Posting;

static uint32_t posting_key(uint32_t term, uint32_t tenant) {
    return (term << POSTING_TENANT_BITS) | (tenant & POSTING_TENANT_MASK);
}

static int cmp_posting(const void *a, const void *b) {
    const Posting *x = a, *y = b;
    if (x->key != y->key) return (x->key > y->key) - (x->key < y->key);
    return (x->doc > y->doc) - (x->doc < y->doc);
}

/*
 * Stable LSD radix sort over the packed (key, doc) ordering. Eight 8-bit
 * passes run in linear time, moving whole Posting records so every weight
 * stays attached; falls back to qsort if the scratch buffer is unavailable.
 * The scratch buffer is freed before return, so the peak transient cost is a
 * single extra postings-sized allocation.
 */
static void radix_postings(Posting *a, size_t n) {
    /*
     * Back the scratch with an anonymous mapping rather than malloc so it is
     * returned to the kernel (and dropped from the resident set) immediately
     * after sorting instead of lingering in the allocator's free pool.
     */
    size_t bytes = n * sizeof(Posting);
    void *raw = mmap(NULL, bytes, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    if (raw == MAP_FAILED) {
        qsort(a, n, sizeof *a, cmp_posting);
        return;
    }
    Posting *tmp = raw;
    Posting *src = a, *dst = tmp;
    static size_t count[256], offset[256];
    for (unsigned shift = 0; shift < 64; shift += 8) {
        memset(count, 0, sizeof count);
        for (size_t i = 0; i < n; ++i) {
            uint64_t packed = ((uint64_t)src[i].key << 32) | src[i].doc;
            ++count[(packed >> shift) & 0xFF];
        }
        size_t sum = 0;
        for (int b = 0; b < 256; ++b) {
            offset[b] = sum;
            sum += count[b];
        }
        for (size_t i = 0; i < n; ++i) {
            uint64_t packed = ((uint64_t)src[i].key << 32) | src[i].doc;
            unsigned bucket = (packed >> shift) & 0xFF;
            dst[offset[bucket]++] = src[i];
        }
        Posting *swap = src;
        src = dst;
        dst = swap;
    }
    if (src != a) memcpy(a, src, bytes);
    munmap(raw, bytes);
}

static uint32_t mix64(uint64_t z) {
    z = (z ^ (z >> 30)) * UINT64_C(0xbf58476d1ce4e5b9);
    z = (z ^ (z >> 27)) * UINT64_C(0x94d049bb133111eb);
    z ^= z >> 31;
    return (uint32_t)(z ^ (z >> 32));
}

static size_t table_cap(size_t need) {
    /* Keep the open-addressing load factor at or below 0.75. */
    size_t cap = 16;
    size_t target = need + (need + 2) / 3;
    while (cap < target) {
        if (cap > ((size_t)1 << 62)) return 0;
        cap <<= 1;
    }
    return cap;
}

static int key_init(KeyTable *t, size_t need) {
    t->cap = table_cap(need);
    if (!t->cap) return COS_MEMORY;
    t->mask = t->cap - 1;
    t->keys = calloc(t->cap, sizeof *t->keys);
    t->slots = malloc(t->cap * sizeof *t->slots);
    if (!t->keys || !t->slots) return COS_MEMORY;
    for (size_t i = 0; i < t->cap; ++i) t->slots[i] = UINT32_MAX;
    return COS_OK;
}

/* Returns 1 when a new key was inserted; 0 when an existing slot was returned. */
static int key_upsert(KeyTable *t, uint64_t key, uint32_t **where) {
    size_t i = mix64(key) & t->mask;
    while (t->slots[i] != UINT32_MAX) {
        if (t->keys[i] == key) {
            *where = &t->slots[i];
            return 0;
        }
        i = (i + 1) & t->mask;
    }
    t->keys[i] = key;
    *where = &t->slots[i];
    return 1;
}

static void key_free(KeyTable *t) {
    free(t->keys);
    free(t->slots);
    t->keys = NULL;
    t->slots = NULL;
}

/*
 * Scale-aware L2 norm. Scaling every component by a common unit factor must
 * never turn the vector into NaN or an artificial zero: divide by the largest
 * magnitude before squaring so the sum stays bounded, then restore the scale.
 */
static double robust_norm(const Entry *vec, uint32_t nnz) {
    if (!nnz) return 0.0;
    double peak = 0.0;
    for (uint32_t i = 0; i < nnz; ++i) {
        double a = fabs(vec[i].value);
        if (a > peak) peak = a;
    }
    if (!peak) return 0.0;
    double sum = 0.0;
    for (uint32_t i = 0; i < nnz; ++i) {
        double s = vec[i].value / peak;
        sum += s * s;
    }
    return sqrt(sum) * peak;
}

static int cmp_doc_id(const void *a, const void *b) {
    const Doc *x = a, *y = b;
    return (x->id > y->id) - (x->id < y->id);
}

/*
 * Bounded top-k min-heap over compact document indices.
 *
 * Ranking key: higher score is better; for two bit-identical scores the
 * smaller real document id is better. The heap root therefore holds the
 * WORST of the currently retained hits. rank_better() returns true when a is
 * strictly better than b; all heap motion goes through this single predicate.
 */
static int rank_better(const Doc *docs, const double *score, uint32_t a, uint32_t b) {
    if (score[a] != score[b]) return score[a] > score[b];
    return docs[a].id < docs[b].id;
}

static void topk_sift_down(const Doc *docs, const double *score, uint32_t *heap,
                           size_t n, size_t root) {
    uint32_t value = heap[root];
    size_t i = root;
    for (;;) {
        size_t child = i * 2 + 1;
        if (child >= n) break;
        /* Among the children, keep the WORSE one (it must float toward root). */
        if (child + 1 < n &&
            rank_better(docs, score, heap[child], heap[child + 1])) {
            ++child;
        }
        /* Stop once the carried value is no better than the worse child. */
        if (!rank_better(docs, score, value, heap[child])) break;
        heap[i] = heap[child];
        i = child;
    }
    heap[i] = value;
}

static void topk_sift_up(const Doc *docs, const double *score, uint32_t *heap,
                         size_t i) {
    uint32_t value = heap[i];
    while (i) {
        size_t parent = (i - 1) / 2;
        /* The heap root is the worst entry. If the parent is better than the
         * carried value, the value is worse and must rise toward the root. */
        if (!rank_better(docs, score, heap[parent], value)) break;
        heap[i] = heap[parent];
        i = parent;
    }
    heap[i] = value;
}

/* Deterministic final ordering of the at-most-k retained hits: score
 * descending, real document id ascending on an exact tie. */
static void topk_finalize(const Doc *docs, const double *score, uint32_t *heap,
                          size_t n) {
    for (size_t i = 1; i < n; ++i) {
        uint32_t value = heap[i];
        size_t j = i;
        while (j && rank_better(docs, score, value, heap[j - 1])) {
            heap[j] = heap[j - 1];
            --j;
        }
        heap[j] = value;
    }
}

void cos_result_free(CosResult *result) {
    if (!result) return;
    free(result->doc_ids);
    free(result->scores);
    free(result->offsets);
    free(result);
}

/* Grow the Doc array geometrically; the id table stores indices, not pointers. */
static int docs_grow(Doc **docs, size_t *cap) {
    if (*cap > ((size_t)1 << 62)) return COS_MEMORY;
    size_t grown = *cap * 2;
    Doc *moved = realloc(*docs, grown * sizeof **docs);
    if (!moved) return COS_MEMORY;
    *docs = moved;
    *cap = grown;
    return COS_OK;
}

int cos_search(const char *corpus_path, const char *updates_path, const char *queries_path,
               CosResult **out) {
    int status;
    Mapping base_map = {0}, log_map = {0}, qry_map = {0};
    Cursor base_cur, log_cur, qry_cur;
    Header base_h, log_h, qry_h;
    KeyTable id_table = {0};
    Doc *docs = NULL;
    /* Packed filter column for the scoring hot loop: a single 16-byte record
     * holds every attribute an inner-loop touch must test, so stamp and tags
     * arrive in one or two adjacent cache lines instead of separate arrays. */
    typedef struct { int64_t stamp; uint64_t tags; } Filter;
    Filter *filter = NULL;
    size_t doc_cap = 0, active = 0, postings_total = 0, slot_total = 0;
    uint32_t *touched = NULL, *heap = NULL, *mark = NULL;
    double *accum = NULL;
    uint32_t *tenant_head[COS_TENANTS], *tenant_count[COS_TENANTS];
    Posting *postings = NULL;
    /* Direct-indexed term table: term ids span [0, vocab), so a flat array
     * replaces hash probing with a single indexed load during scoring. */
    uint32_t *term_slot = NULL;      /* posting start for each (term, tenant) */
    uint16_t *term_count = NULL;     /* posting length for each (term, tenant) */
    CosResult *result = NULL;
    for (int i = 0; i < COS_TENANTS; ++i) {
        tenant_head[i] = NULL;
        tenant_count[i] = NULL;
    }

    status = cos_open(corpus_path, CORPUS_MAGIC, &base_map, &base_cur, &base_h);
    if (status) goto fail;
    status = cos_open(queries_path, QUERY_MAGIC, &qry_map, &qry_cur, &qry_h);
    if (status) goto fail;
    if (qry_h.vocab != base_h.vocab || qry_h.count > COS_MAX_QUERIES) {
        status = COS_FORMAT;
        goto fail;
    }

    /* Validate the query batch once and total the requested return slots. */
    {
        Cursor probe = qry_cur;
        for (size_t i = 0; i < qry_h.count; ++i) {
            const Query *q = cos_query(&probe, qry_h.vocab);
            if (!q) {
                status = COS_FORMAT;
                goto fail;
            }
            slot_total += q->k;
            if (slot_total > COS_MAX_SLOTS) {
                status = COS_FORMAT;
                goto fail;
            }
        }
        if (probe.at != probe.end) {
            status = COS_FORMAT;
            goto fail;
        }
    }

    status = key_init(&id_table, base_h.count + 16);
    if (status) {
        goto fail;
    }
    /*
     * The log may introduce ids absent from the snapshot. Start at the snapshot
     * size and grow on demand so a larger live set can never overflow the heap.
     */
    doc_cap = base_h.count + 16;
    docs = malloc(doc_cap * sizeof *docs);
    if (!docs) {
        status = COS_MEMORY;
        goto fail;
    }

    /* Snapshot rows must use strictly ascending, non-zero document ids. */
    uint32_t previous = 0;
    for (size_t i = 0; i < base_h.count; ++i) {
        const char *record = base_cur.at;
        const Row *row = cos_row(&base_cur, base_h.vocab, 0);
        if (!row || row->id <= previous) {
            status = COS_FORMAT;
            goto fail;
        }
        previous = row->id;
        uint32_t *where;
        key_upsert(&id_table, row->id, &where);
        if (active == doc_cap) {
            status = docs_grow(&docs, &doc_cap);
            if (status) goto fail;
        }
        *where = (uint32_t)active;
        docs[active].id = row->id;
        docs[active].stamp = row->stamp;
        docs[active].tags = row->tags;
        doc_set(&docs[active], row->tenant, row->nnz);
        docs[active].vec = (const Entry *)(record + sizeof *row);
        docs[active].norm = robust_norm(docs[active].vec, row->nnz);
        ++active;
    }
    if (base_cur.at != base_cur.end) {
        status = COS_FORMAT;
        goto fail;
    }

    /* Apply the ordered update log; the last record for an id wins. */
    if (updates_path) {
        status = cos_open(updates_path, UPDATE_MAGIC, &log_map, &log_cur, &log_h);
        if (status) {
            goto fail;
        }
        if (log_h.vocab != base_h.vocab) {
            status = COS_FORMAT;
            goto fail;
        }
        for (size_t i = 0; i < log_h.count; ++i) {
            const char *record = log_cur.at;
            const Row *row = cos_row(&log_cur, log_h.vocab, 1);
            if (!row) {
                status = COS_FORMAT;
                goto fail;
            }
            uint32_t *where;
            int fresh = key_upsert(&id_table, row->id, &where);
            if (row->op) {
                if (fresh) {
                    if (active == doc_cap) {
                        status = docs_grow(&docs, &doc_cap);
                        if (status) goto fail;
                    }
                    *where = (uint32_t)active;
                    docs[active].id = row->id;
                    docs[active].tenant_nnz = 0;
                    docs[active].vec = NULL;
                    docs[active].norm = 0.0;
                    docs[active].stamp = 0;
                    docs[active].tags = 0;
                    ++active;
                } else {
                    Doc *d = &docs[*where];
                    d->tenant_nnz = 0;
                    d->vec = NULL;
                    d->norm = 0.0;
                    d->stamp = 0;
                    d->tags = 0;
                }
            } else {
                Doc *d;
                if (fresh) {
                    if (active == doc_cap) {
                        status = docs_grow(&docs, &doc_cap);
                        if (status) goto fail;
                    }
                    *where = (uint32_t)active;
                    d = &docs[active++];
                    d->id = row->id;
                } else {
                    d = &docs[*where];
                }
                d->stamp = row->stamp;
                d->tags = row->tags;
                doc_set(d, row->tenant, row->nnz);
                d->vec = (const Entry *)(record + sizeof *row);
                /* Recompute on every overwrite: stale norms must never survive. */
                d->norm = robust_norm(d->vec, row->nnz);
            }
        }
        if (log_cur.at != log_cur.end) {
            status = COS_FORMAT;
            goto fail;
        }
    }

    /* Compact to the live set and order by document id for stable iteration. */
    size_t live = 0;
    for (size_t i = 0; i < active; ++i) {
        if (doc_nnz(&docs[i]) || docs[i].vec) docs[live++] = docs[i];
    }
    active = live;
    if (active) qsort(docs, active, sizeof *docs, cmp_doc_id);
    key_free(&id_table);
    size_t col_n = active ? active : 1;
    filter = malloc(col_n * sizeof *filter);
    if (!filter) {
        status = COS_MEMORY;
        goto fail;
    }
    for (size_t i = 0; i < active; ++i) {
        filter[i].stamp = docs[i].stamp;
        filter[i].tags = docs[i].tags;
    }

    /* Per-tenant lists, already in ascending document id order. */
    for (int t = 0; t < COS_TENANTS; ++t) {
        tenant_count[t] = calloc(1, sizeof *tenant_count[t]);
        if (!tenant_count[t]) {
            status = COS_MEMORY;
            goto fail;
        }
    }
    for (size_t i = 0; i < active; ++i) {
        if (docs[i].norm > 0.0) ++(*tenant_count[doc_tenant(&docs[i])]);
    }
    for (int t = 0; t < COS_TENANTS; ++t) {
        if (*tenant_count[t]) {
            tenant_head[t] = malloc(*tenant_count[t] * sizeof *tenant_head[t]);
            if (!tenant_head[t]) {
                status = COS_MEMORY;
                goto fail;
            }
        }
    }
    uint32_t tenant_fill[COS_TENANTS] = {0};
    for (size_t i = 0; i < active; ++i) {
        if (docs[i].norm > 0.0) {
            uint32_t t = doc_tenant(&docs[i]);
            tenant_head[t][tenant_fill[t]++] = (uint32_t)i;
        }
    }

    /* Build the inverted index over non-zero components of live non-zero docs. */
    for (size_t i = 0; i < active; ++i) {
        const Doc *d = &docs[i];
        if (d->norm <= 0.0) continue;
        for (uint32_t j = 0; j < doc_nnz(d); ++j) {
            if (d->vec[j].value != 0.0) ++postings_total;
        }
    }
    postings = malloc((postings_total ? postings_total : 1) * sizeof *postings);
    if (!postings) {
        status = COS_MEMORY;
        goto fail;
    }
    size_t p = 0;
    for (size_t i = 0; i < active; ++i) {
        const Doc *d = &docs[i];
        if (d->norm <= 0.0) continue;
        uint32_t tenant = doc_tenant(d);
        double inv_norm = 1.0 / d->norm;
        for (uint32_t j = 0; j < doc_nnz(d); ++j) {
            if (d->vec[j].value == 0.0) continue;
            postings[p].key = posting_key(d->vec[j].term, tenant);
            postings[p].doc = (uint32_t)i;
            /* Pre-normalize once at index time so scoring needs no division. */
            postings[p].weight = d->vec[j].value * inv_norm;
            ++p;
        }
    }
    /*
     * Every component now lives in the postings array and every attribute in
     * the Doc metadata, so the mapped inputs can be returned to the kernel
     * before the radix scratch is touched. Ordering the munmap first keeps the
     * two large regions from ever overlapping in the resident set.
     */
    for (size_t i = 0; i < active; ++i) docs[i].vec = NULL;
    cos_close(&base_map);
    cos_close(&log_map);
    if (p) radix_postings(postings, p);
    Doc *shrunk = realloc(docs, (active ? active : 1) * sizeof *docs);
    if (shrunk) docs = shrunk;
    doc_cap = active;

    /*
     * Build the direct-indexed term table: one row of 16 tenant slots per
     * possible term id. Term ids are bounded by vocab (<= 1,000,000), so the
     * whole table is at most ~12 MiB while scoring needs no hash probing.
     */
    size_t vocab = base_h.vocab;
    term_slot = calloc(vocab, COS_TENANTS * sizeof *term_slot);
    term_count = calloc(vocab, COS_TENANTS * sizeof *term_count);
    if (!term_slot || !term_count) {
        status = COS_MEMORY;
        goto fail;
    }
    size_t run = 0;
    while (run < p) {
        size_t next_run = run + 1;
        uint32_t tenant = postings[run].key & POSTING_TENANT_MASK;
        uint32_t term = postings[run].key >> POSTING_TENANT_BITS;
        while (next_run < p && postings[next_run].key == postings[run].key) {
            ++next_run;
        }
        size_t span = next_run - run;
        if (span > UINT16_MAX) {
            status = COS_FORMAT;
            goto fail;
        }
        term_slot[(size_t)term * COS_TENANTS + tenant] = (uint32_t)run;
        term_count[(size_t)term * COS_TENANTS + tenant] = (uint16_t)span;
        run = next_run;
    }

    /* Per-query working memory, indexed by compact document position. The
     * touched list doubles as the candidate list; the ranking heap never grows
     * past the largest requested k. A generation-stamped mark array tracks
     * membership independently of the accumulator so a sum that rounds back to
     * zero can never make a document look untouched a second time. */
    size_t work = active ? active : 1;
    size_t heap_cap = COS_MAX_K;
    accum = calloc(work, sizeof *accum);
    mark = calloc(work, sizeof *mark);
    touched = malloc(work * sizeof *touched);
    heap = malloc(heap_cap * sizeof *heap);
    if (!accum || !mark || !touched || !heap) {
        status = COS_MEMORY;
        goto fail;
    }

    result = calloc(1, sizeof *result);
    result->offsets = malloc((qry_h.count + 1) * sizeof *result->offsets);
    result->doc_ids = malloc((slot_total ? slot_total : 1) * sizeof *result->doc_ids);
    result->scores = malloc((slot_total ? slot_total : 1) * sizeof *result->scores);
    if (!result || !result->offsets || !result->doc_ids || !result->scores) {
        status = COS_MEMORY;
        goto fail;
    }
    result->query_count = qry_h.count;
    result->slot_count = slot_total;
    result->stats.docs = base_h.count;
    result->stats.active = active;
    result->stats.postings = postings_total;
    result->stats.pruned = 0;

    size_t out_pos = 0, scored_total = 0;
    qry_cur = (Cursor){(const char *)qry_map.data + sizeof qry_h,
                       (const char *)qry_map.data + qry_map.bytes};
    for (size_t qi = 0; qi < qry_h.count; ++qi) {
        const char *record = qry_cur.at;
        const Query *q = cos_query(&qry_cur, qry_h.vocab);
        if (!q) {
            status = COS_FORMAT;
            goto fail;
        }
        result->offsets[qi] = out_pos;
        const Entry *qvec = (const Entry *)(record + sizeof *q);
        double qnorm = robust_norm(qvec, q->nnz);
        if (!qnorm || !q->k) {
            continue; /* zero-vector query or zero limit: consistent empty row */
        }
        size_t n_cand = 0;
        int any_tenant = q->tenant == UINT32_MAX;
        uint32_t generation = (uint32_t)(qi + 1);
        /* Sum in ascending query term order; float64 accumulation throughout. */
        for (uint32_t j = 0; j < q->nnz; ++j) {
            double qw = qvec[j].value;
            if (qw == 0.0) continue;
            double unit_q = qw / qnorm;
            uint32_t row = qvec[j].term;
            for (uint32_t t = 0; t < COS_TENANTS; ++t) {
                if (!any_tenant && t != q->tenant) continue;
                size_t cell = (size_t)row * COS_TENANTS + t;
                size_t len = term_count[cell];
                if (!len) continue;
                size_t base = term_slot[cell];
                for (size_t h = 0; h < len; ++h) {
                    const Posting *po = &postings[base + h];
                    uint32_t di = po->doc;
                    const Filter *f = &filter[di];
                    if (f->stamp < q->lo || f->stamp > q->hi ||
                        (f->tags & q->tags) != q->tags) {
                        continue;
                    }
                    if (mark[di] != generation) {
                        mark[di] = generation;
                        touched[n_cand++] = di;
                    }
                    accum[di] += unit_q * po->weight;
                }
            }
        }
        scored_total += n_cand;

        /* Backfill zero-score candidates when fewer than k positives survive.
         * Eligible docs are walked in ascending id order directly; the touched
         * list remains the single authoritative candidate collection. */
        size_t positives = 0;
        for (size_t i = 0; i < n_cand; ++i) {
            if (accum[touched[i]] > 0.0) ++positives;
        }
        if (positives < q->k) {
            uint32_t zeros = 0;
            if (any_tenant) {
                for (size_t di = 0; di < active && zeros < q->k; ++di) {
                    if (docs[di].norm <= 0.0 || filter[di].stamp < q->lo ||
                        filter[di].stamp > q->hi ||
                        (filter[di].tags & q->tags) != q->tags ||
                        mark[di] == generation) {
                        continue;
                    }
                    mark[di] = generation;
                    touched[n_cand++] = (uint32_t)di;
                    ++zeros;
                }
            } else {
                size_t n_elig = *tenant_count[q->tenant];
                for (size_t e = 0; e < n_elig && zeros < q->k; ++e) {
                    uint32_t di = tenant_head[q->tenant][e];
                    if (filter[di].stamp < q->lo || filter[di].stamp > q->hi ||
                        (filter[di].tags & q->tags) != q->tags ||
                        mark[di] == generation) {
                        continue;
                    }
                    mark[di] = generation;
                    touched[n_cand++] = di;
                    ++zeros;
                }
            }
        }

        /*
         * Bounded top-k min-heap. Fill the first k slots, then replace the root
         * (worst retained hit) whenever a candidate ranks strictly better. The
         * heap invariant is maintained through one centralized rank predicate,
         * and a final insertion sort puts the retained hits in exact output
         * order (score descending, then ascending real id on an exact tie).
         */
        size_t heap_n = 0;
        for (size_t i = 0; i < n_cand; ++i) {
            uint32_t di = touched[i];
            if (heap_n < q->k) {
                heap[heap_n] = di;
                topk_sift_up(docs, accum, heap, heap_n);
                ++heap_n;
            } else if (rank_better(docs, accum, di, heap[0])) {
                heap[0] = di;
                topk_sift_down(docs, accum, heap, heap_n, 0);
            }
        }
        topk_finalize(docs, accum, heap, heap_n);
        for (size_t i = 0; i < heap_n; ++i) {
            uint32_t di = heap[i];
            double score = accum[di];
            if (score < -1.0) score = -1.0;
            if (score > 1.0) score = 1.0;
            result->doc_ids[out_pos] = docs[di].id;
            result->scores[out_pos] = score;
            ++out_pos;
        }
        for (size_t i = 0; i < n_cand; ++i) accum[touched[i]] = 0.0;
    }
    result->offsets[qry_h.count] = out_pos;
    result->stats.returned = out_pos;
    result->stats.scored = scored_total;

    for (int t = 0; t < COS_TENANTS; ++t) {
        free(tenant_head[t]);
        free(tenant_count[t]);
    }
    free(docs);
    free(filter);
    free(postings);
    free(term_slot);
    free(term_count);
    free(mark);
    free(touched);
    free(heap);
    free(accum);
    cos_close(&qry_map);
    *out = result;
    return COS_OK;

fail:
    key_free(&id_table);
    for (int t = 0; t < COS_TENANTS; ++t) {
        free(tenant_head[t]);
        free(tenant_count[t]);
    }
    free(docs);
    free(filter);
    free(postings);
    free(term_slot);
    free(term_count);
    free(mark);
    free(touched);
    free(heap);
    free(accum);
    if (result) cos_result_free(result);
    cos_close(&base_map);
    cos_close(&log_map);
    cos_close(&qry_map);
    *out = NULL;
    return status;
}
