#ifndef COS_H
#define COS_H
#include <stddef.h>
#include <stdint.h>

#define CORPUS_MAGIC "COSDOC1"
#define UPDATE_MAGIC "COSUPD1"
#define QUERY_MAGIC "COSQRY1"
#define COS_MAX_TERMS 256
#define COS_MAX_VOCAB 1000000
#define COS_MAX_ROWS 1000000
#define COS_MAX_QUERIES 65536
#define COS_MAX_K 4096
#define COS_MAX_SLOTS 4000000
#define COS_TENANTS 16

enum { COS_OK, COS_IO, COS_FORMAT, COS_MEMORY };
typedef struct { char magic[8]; uint64_t count, vocab; } Header;
typedef struct { uint32_t term, reserved; double value; } Entry;
typedef struct {
    uint32_t id, tenant;
    int64_t stamp;
    uint64_t tags;
    uint32_t nnz, op;
} Row;
typedef struct {
    uint32_t k, tenant;
    int64_t lo, hi;
    uint64_t tags;
    uint32_t nnz, reserved;
} Query;
typedef struct { const void *data; size_t bytes; } Mapping;
typedef struct { const char *at, *end; } Cursor;
typedef struct {
    uint64_t docs, active, postings, returned, scored, pruned;
} Stats;

typedef struct {
    uint32_t *doc_ids;
    double *scores;
    size_t *offsets;
    size_t query_count, slot_count;
    Stats stats;
} CosResult;

int cos_open(const char *, const char *, Mapping *, Cursor *, Header *);
void cos_close(Mapping *);
const Row *cos_row(Cursor *, size_t, int);
const Query *cos_query(Cursor *, size_t);
int cos_shape(const char *, uint64_t *, uint64_t *);
int cos_gen(const char *, const char *, const char *, unsigned, unsigned, unsigned, unsigned,
            unsigned, unsigned);
int cos_search(const char *corpus, const char *updates, const char *queries, CosResult **out);
void cos_result_free(CosResult *result);
#endif
