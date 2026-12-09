#define _POSIX_C_SOURCE 200809L
#include "cos.h"
#include <fcntl.h>
#include <math.h>
#include <stdio.h>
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

int cos_validate_entries(Cursor *c, size_t nnz, size_t vocab) {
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
        !cos_validate_entries(c, row->nnz, vocab)) return NULL;
    return row;
}

const Query *cos_query(Cursor *c, size_t vocab) {
    if ((size_t)(c->end - c->at) < sizeof(Query)) return NULL;
    const Query *q = (const Query *)c->at;
    c->at += sizeof *q;
    if (q->k > COS_MAX_K || (q->tenant >= COS_TENANTS && q->tenant != UINT32_MAX) ||
        q->lo > q->hi || q->reserved || !cos_validate_entries(c, q->nnz, vocab)) return NULL;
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
