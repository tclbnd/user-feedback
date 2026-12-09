#include "../src/deming.h"
#include <assert.h>
#include <math.h>
#include <stdio.h>
#include <string.h>

static void write_file(const char *path, uint64_t layout, uint64_t n,
                       const double *rows, const uint64_t *counts) {
    FILE *f = fopen(path, "wb");
    unsigned char hdr[24] = {0};
    uint64_t i;
    memcpy(hdr, "DEMG01\0\0", 8);
    memcpy(hdr + 8, &n, 8);
    memcpy(hdr + 16, &layout, 8);
    fwrite(hdr, 1, 24, f);
    for (i = 0; i < n; i++) {
        unsigned char row[24];
        memcpy(row, rows + 3 * i, 8);
        memcpy(row + 8, rows + 3 * i + 1, 8);
        if (layout == 0)
            memcpy(row + 16, rows + 3 * i + 2, 8);
        else
            memcpy(row + 16, counts + i, 8);
        fwrite(row, 1, 24, f);
    }
    fclose(f);
}

int main(void) {
    DemingResult r;
    const double line[] = {0, 1, 1, 2, 5, 1};
    assert(deming_flat(line, 2, 1.0, 1, &r) == DEMING_OK);
    assert(r.n == 2 && r.positive == 2 && r.slope == 2.0 && r.intercept == 1.0);
    assert(r.orth_rmse == 0.0 && r.pearson_r == 1.0 && r.var_explained == 1.0);

    /* invalid arguments and invalid data are rejected, never crash */
    assert(deming_flat(NULL, 2, 1.0, 1, &r) == DEMING_INVALID);
    assert(deming_flat(line, 0, 1.0, 1, &r) == DEMING_INVALID);
    assert(deming_flat(line, 2, 0.0, 1, &r) == DEMING_INVALID);
    assert(deming_flat(line, 2, -1.0, 1, &r) == DEMING_INVALID);
    assert(deming_flat(line, 2, NAN, 1, &r) == DEMING_INVALID);
    assert(deming_flat(line, 2, INFINITY, 1, &r) == DEMING_INVALID);
    assert(deming_flat(line, 2, 1.0, 0, &r) == DEMING_INVALID);
    {
        const double neg[] = {0, 1, -1, 2, 5, 1};
        const double nanx[] = {NAN, 1, 0, 2, 5, 1};
        const double infw[] = {0, 1, INFINITY, 2, 5, 1};
        const double allzero[] = {0, 1, 0, 2, 5, 0};
        assert(deming_flat(neg, 2, 1.0, 1, &r) == DEMING_INVALID);
        assert(deming_flat(nanx, 2, 1.0, 1, &r) == DEMING_INVALID);
        assert(deming_flat(infw, 2, 1.0, 1, &r) == DEMING_INVALID);
        assert(deming_flat(allzero, 2, 1.0, 1, &r) == DEMING_INVALID);
    }

    /* coincident positive-weight rows: everything undefined */
    {
        const double dot[] = {3, 4, 1, 3, 4, 2};
        assert(deming_flat(dot, 2, 1.0, 1, &r) == DEMING_OK && r.flags == 0);
    }
    /* zero-weight rows are skipped but still validated */
    {
        const double mixed[] = {0, 1, 1, 2, 5, 1, 99, 99, 0};
        const double badzero[] = {0, 1, 1, 2, 5, 1, NAN, 99, 0};
        assert(deming_flat(mixed, 3, 1.0, 7, &r) == DEMING_OK);
        assert(r.positive == 2 && r.slope == 2.0 && r.intercept == 1.0);
        assert(deming_flat(badzero, 3, 1.0, 7, &r) == DEMING_INVALID);
    }
    /* extreme scales stay finite and scale invariant */
    {
        const double big[] = {1e160, 1e160, 1e308, 1.5e160, 2.5e160, 1e307};
        const double tiny[] = {1e-180, 1e-180, 1e-300, 1.5e-180, 2.5e-180, 1e-301};
        DemingResult r2;
        assert(deming_flat(big, 2, 1.0, 4096, &r) == DEMING_OK);
        assert(deming_flat(tiny, 2, 1.0, 4096, &r2) == DEMING_OK);
        /* literals are not exactly proportional in binary: compare loosely */
        assert(fabs(r.slope - r2.slope) <= 1e-12 * fabs(r.slope));
        assert(fabs(r.slope - 3.0) <= 1e-12 && fabs(r.intercept + 2e160) <= 1e148);
        assert(fabs(r2.intercept + 2e-180) <= 1e-192);
    }
    /* vertical spread only: fit undefined, pearson undefined */
    {
        const double vert[] = {2, 1, 1, 2, 5, 1, 2, 9, 1};
        assert(deming_flat(vert, 3, 1.0, 1, &r) == DEMING_OK && r.flags == 0);
    }
    /* horizontal line: slope 0, pearson undefined */
    {
        const double horiz[] = {1, 7, 1, 5, 7, 1, 9, 7, 1};
        assert(deming_flat(horiz, 3, 1.0, 1, &r) == DEMING_OK);
        assert(r.slope == 0.0 && r.intercept == 7.0 && r.orth_rmse == 0.0);
        assert((r.flags & DEMING_FIT) != 0 && (r.flags & DEMING_LINEAR) == 0);
    }

    /* file entry point: layouts, shard sizes, malformed files */
    {
        const char *path = "native_asan_data.bin";
        const double rows[] = {1, 2, 2, 3, 6, 1, 5, 10, 1};
        const uint64_t counts[] = {2, 1, 1};
        FILE *f;
        write_file(path, 0, 3, rows, counts);
        assert(deming_file(path, 1.0, 1, &r) == DEMING_OK);
        assert(r.slope == 2.0 && r.intercept == 0.0 && r.orth_rmse == 0.0);
        assert(deming_file(path, 1.0, 100000, &r) == DEMING_OK && r.slope == 2.0);
        write_file(path, 1, 3, rows, counts);
        assert(deming_file(path, 1.0, 2, &r) == DEMING_OK);
        assert(r.slope == 2.0 && r.positive == 3);
        /* truncated file */
        f = fopen(path, "wb");
        fwrite("DEMG01", 1, 6, f);
        fclose(f);
        assert(deming_file(path, 1.0, 1, &r) == DEMING_INVALID);
        /* header claims more rows than present */
        f = fopen(path, "wb");
        write_file(path, 0, 1, rows, counts);
        fclose(f);
        f = fopen(path, "r+b");
        {
            uint64_t five = 5;
            fseek(f, 8, SEEK_SET);
            fwrite(&five, 8, 1, f);
        }
        fclose(f);
        assert(deming_file(path, 1.0, 1, &r) == DEMING_INVALID);
        assert(deming_file("native_asan_missing.bin", 1.0, 1, &r) == DEMING_IO);
        assert(deming_file(path, 0.0, 1, &r) == DEMING_INVALID);
        assert(deming_file(path, 1.0, 0, &r) == DEMING_INVALID);
        remove(path);
    }
    return 0;
}

