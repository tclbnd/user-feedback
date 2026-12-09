#define _POSIX_C_SOURCE 200809L
#include "beta.h"

#include <fcntl.h>
#include <math.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

enum { HEADER_BYTES = 24, ROW_BYTES = 24 };
static const unsigned char MAGIC[8] = {'B', 'E', 'T', 'A', '0', '1', 0, 0};

typedef struct {
    const unsigned char *bytes;
    const double *flat;
    size_t n;
    unsigned layout;
} Source;

typedef struct {
    double b, p, w;
} Row;

static inline uint64_t read_u64(const unsigned char *p)
{
    uint64_t v = 0;
    for (unsigned i = 0; i < 8; ++i)
        v |= (uint64_t)p[i] << (8 * i);
    return v;
}

static inline double as_double(uint64_t bits)
{
    double value;
    memcpy(&value, &bits, sizeof(value));
    return value;
}

static inline Row read_row(const Source *source, size_t index)
{
    if (source->flat) {
        const double *p = source->flat + 3 * index;
        return (Row){p[0], p[1], p[2]};
    }
    const unsigned char *p = source->bytes + ROW_BYTES * index;
    uint64_t weight = read_u64(p + 16);
    return (Row){as_double(read_u64(p)), as_double(read_u64(p + 8)),
                 source->layout ? (double)weight : as_double(weight)};
}

typedef struct {
    double w, b, p, bb, bp, pp;
} Totals;

static void add(Totals *t, Row r)
{
    t->w += r.w;
    t->b += r.w * r.b;
    t->p += r.w * r.p;
    t->bb += r.w * r.b * r.b;
    t->bp += r.w * r.b * r.p;
    t->pp += r.w * r.p * r.p;
}

static int compute(const Source *source, size_t shard_rows, BetaResult *out)
{
    if (!out || !source->n || !shard_rows)
        return BETA_INVALID;
    *out = (BetaResult){.n = source->n};
    Totals all = {0}, down = {0};
    for (size_t i = 0; i < source->n; ++i) {
        Row r = read_row(source, i);
        if (r.w == 0.0)
            continue;
        if (r.w < 0.0 || !isfinite(r.w) || !isfinite(r.b) || !isfinite(r.p))
            return BETA_INVALID;
        ++out->positive;
        add(&all, r);
    }
    if (!out->positive)
        return BETA_INVALID;

    double b = all.b / all.w, p = all.p / all.w;
    double bb = all.bb / all.w - b * b;
    double bp = all.bp / all.w - b * p;
    double pp = all.pp / all.w - p * p;
    if (bb > 0.0) {
        out->flags |= BETA_DEFINED;
        out->beta = bp / bb;
        out->alpha = p - out->beta * b;
    }
    out->tracking_error = sqrt(fmax(0.0, bb + pp - 2 * bp));
    if (out->tracking_error > 0.0) {
        out->flags |= BETA_INFO_DEFINED;
        out->info_ratio = (p - b) / out->tracking_error;
    }

    for (size_t i = 0; i < source->n; ++i) {
        Row r = read_row(source, i);
        if (r.w > 0.0 && r.b < b)
            add(&down, r);
    }
    if (down.w > 0.0) {
        double db = down.b / down.w, dp = down.p / down.w;
        double dbb = down.bb / down.w - db * db;
        if (dbb > 0.0) {
            out->flags |= BETA_DOWNSIDE_DEFINED;
            out->downside_beta = (down.bp / down.w - db * dp) / dbb;
        }
    }
    return BETA_OK;
}

int beta_flat(const double *flat, size_t n, size_t shard_rows, BetaResult *out)
{
    if (!flat || n > SIZE_MAX / ROW_BYTES)
        return BETA_INVALID;
    Source source = {.flat = flat, .n = n};
    return compute(&source, shard_rows, out);
}

int beta_file(const char *path, size_t shard_rows, BetaResult *out)
{
    if (!path || !out || !shard_rows)
        return BETA_INVALID;
    int fd = open(path, O_RDONLY | O_NONBLOCK);
    if (fd < 0)
        return BETA_IO;
    struct stat st;
    if (fstat(fd, &st) != 0 || !S_ISREG(st.st_mode)) {
        close(fd);
        return BETA_IO;
    }
    if (st.st_size < HEADER_BYTES || (uintmax_t)st.st_size > SIZE_MAX) {
        close(fd);
        return BETA_INVALID;
    }
    size_t length = (size_t)st.st_size;
    const unsigned char *raw = mmap(NULL, length, PROT_READ, MAP_PRIVATE, fd, 0);
    close(fd);
    if (raw == MAP_FAILED)
        return BETA_IO;

    uint64_t n = read_u64(raw + 8), layout = read_u64(raw + 16);
    int status = BETA_INVALID;
    if (memcmp(raw, MAGIC, sizeof(MAGIC)) == 0 && layout <= 1 &&
        (length - HEADER_BYTES) % ROW_BYTES == 0 &&
        n == (length - HEADER_BYTES) / ROW_BYTES) {
        Source source = {.bytes = raw + HEADER_BYTES, .n = (size_t)n, .layout = (unsigned)layout};
        status = compute(&source, shard_rows, out);
    }
    munmap((void *)raw, length);
    return status;
}
