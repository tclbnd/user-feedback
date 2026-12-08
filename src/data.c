#define _POSIX_C_SOURCE 200809L
#include "lreg.h"
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <fcntl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

typedef struct {
    char magic[8];
    uint64_t rows, features;
} Header;

typedef struct {
    int fd;
    size_t rows, stride, page;
} FileRows;

static int scan_file(void *source, size_t step, LregVisit visit, void *context) {
    const FileRows *file = source;
    for (size_t start = 0; start < file->rows;) {
        size_t n = file->rows - start;
        if (n > step) n = step;
        size_t at = sizeof(Header) + start * file->stride;
        size_t offset = at - at % file->page;
        size_t prefix = at - offset;
        size_t bytes = prefix + n * file->stride;
        void *view = mmap(NULL, bytes, PROT_READ, MAP_PRIVATE, file->fd, (off_t)offset);
        if (view == MAP_FAILED) return LREG_IO;
        const double *rows = (const double *)((const char *)view + prefix);
        int status = visit(context, start, n, rows);
        munmap(view, bytes);
        if (status) return status;
        start += n;
    }
    return LREG_OK;
}

int lreg_file(const char *path, double alpha, size_t step, int isotropic, LregResult *result,
              size_t *n, size_t *p, size_t capacity, double *errors, double *leverage) {
    int fd = open(path, O_RDONLY);
    if (fd < 0) return LREG_IO;
    int status = LREG_INPUT;
    Header h;
    struct stat file;
    long page = sysconf(_SC_PAGESIZE);
    if (page > 0 && fstat(fd, &file) == 0 && S_ISREG(file.st_mode) &&
        read(fd, &h, sizeof h) == (ssize_t)sizeof h &&
        !memcmp(h.magic, LREG_MAGIC, sizeof h.magic) && h.rows && h.rows <= SIZE_MAX &&
        h.features && h.features <= LREG_MAX) {
        size_t stride = (h.features + 2) * sizeof(double);
        if (((!errors && !leverage) || h.rows <= capacity) &&
            h.rows <= (SIZE_MAX - sizeof h) / stride &&
            (uintmax_t)file.st_size == sizeof h + h.rows * stride) {
            FileRows rows = {fd, h.rows, stride, (size_t)page};
            *n = h.rows;
            *p = h.features;
            status = lreg_scan_audit(scan_file, &rows, *n, *p, alpha, step, isotropic,
                                     result, errors, leverage);
        }
    }
    close(fd);
    return status;
}

static uint32_t next(uint32_t *state) {
    *state += UINT32_C(0x9e3779b9);
    uint32_t x = *state;
    x = (x ^ (x >> 16)) * UINT32_C(0x21f0aaad);
    x = (x ^ (x >> 15)) * UINT32_C(0x735a2d97);
    return x ^ (x >> 15);
}

int lreg_generate(const char *path, size_t n, size_t p, unsigned seed, double offset) {
    if (!n || !p || p > LREG_MAX) return LREG_INPUT;
    FILE *out = fopen(path, "wb");
    if (!out) return LREG_IO;
    Header h = {LREG_MAGIC, n, p};
    int ok = fwrite(&h, sizeof h, 1, out) == 1;
    double block[512 * (LREG_MAX + 2)];
    uint32_t rng = seed;
    for (size_t at = 0; ok && at < n;) {
        size_t count = n - at < 512 ? n - at : 512;
        for (size_t i = 0; i < count; ++i) {
            double *row = block + i * (p + 2);
            double y = 20;
            for (size_t j = 0; j < p; ++j) {
                double x = ((int)(next(&rng) % 4096) - 2048) / 128.0;
                row[j] = offset + (double)j * 4 + x;
                y += x * (j % 2 ? -0.5 : 0.25) / (j + 1);
            }
            row[p] = y + (int)(next(&rng) % 17) / 16.0;
            row[p + 1] = (next(&rng) % 17) * 0.125;
        }
        ok = fwrite(block, (p + 2) * sizeof(double), count, out) == count;
        at += count;
    }
    if (fclose(out)) ok = 0;
    return ok ? LREG_OK : LREG_IO;
}
