#include "../src/lmoments.h"
#include <assert.h>
#include <math.h>
#include <stdio.h>
#include <string.h>

static void put64le(unsigned char *p, uint64_t v) {
    for (int i = 0; i < 8; i++) p[i] = (unsigned char)(v >> (8 * i));
}

int main(void) {
    LmomentResult r;
    const double pts[] = {0.0, 1.0, 2.0, 1.0, 4.0, 1.0};
    assert(lmom_flat(pts, 3, 2, &r) == LMOM_OK);
    assert(r.n == 3 && r.positive == 3 && r.flags == LMOM_SCALE);
    assert(fabs(r.l1 - 2.0) < 1e-12);
    assert(fabs(r.l2 - 8.0 / 9.0) < 1e-12);

    /* shuffled order, split atoms, zero-weight outlier: identical result */
    const double pts2[] = {4.0, 0.5, 2.0, 1.0, 0.0, 1.0, 4.0, 0.5, 1e308, 0.0};
    assert(lmom_flat(pts2, 5, 1, &r) == LMOM_OK);
    assert(r.n == 5 && r.positive == 4);
    assert(fabs(r.l1 - 2.0) < 1e-12 && fabs(r.l2 - 8.0 / 9.0) < 1e-12);

    /* invalid inputs */
    const double bad_neg[] = {0.0, -1.0};
    assert(lmom_flat(bad_neg, 1, 1, &r) == LMOM_INVALID);
    const double bad_nan[] = {NAN, 1.0};
    assert(lmom_flat(bad_nan, 1, 1, &r) == LMOM_INVALID);
    const double bad_inf_zero[] = {INFINITY, 0.0}; /* zero-weight rows are still validated */
    assert(lmom_flat(bad_inf_zero, 1, 1, &r) == LMOM_INVALID);
    const double bad_all_zero[] = {1.0, 0.0, 2.0, 0.0};
    assert(lmom_flat(bad_all_zero, 2, 1, &r) == LMOM_INVALID);
    assert(lmom_flat(pts, 3, 0, &r) == LMOM_INVALID);

    /* single distinct reading: l2 == 0, ratios undefined */
    const double flat1[] = {3.0, 2.0, 3.0, 5.0};
    assert(lmom_flat(flat1, 2, 1, &r) == LMOM_OK);
    assert(r.flags == 0 && r.l1 == 3.0 && r.l2 == 0.0);

    /* wide span across +/-1e308 must not overflow */
    const double wide[] = {-1e308, 1.0, 1e308, 1.0};
    assert(lmom_flat(wide, 2, 1, &r) == LMOM_OK);
    assert(isfinite(r.l1) && isfinite(r.l2) && r.l2 > 0.0);

    /* huge uniform weights must not overflow */
    const double bigw[] = {0.0, 1e308, 1.0, 1e308, 2.0, 1e308};
    assert(lmom_flat(bigw, 3, 1, &r) == LMOM_OK);
    assert(fabs(r.l1 - 1.0) < 1e-12);

    /* file API: layouts 0 and 1 agree */
    const double vals[3] = {0.0, 2.0, 4.0};
    for (int lay = 0; lay <= 1; lay++) {
        unsigned char buf[24 + 3 * 16];
        memcpy(buf, "LMOM01\0\0", 8);
        put64le(buf + 8, 3);
        put64le(buf + 16, (uint64_t)lay);
        for (int i = 0; i < 3; i++) {
            unsigned char *rec = buf + 24 + 16 * i;
            uint64_t xb, wb;
            double x = vals[i], w = 1.0;
            memcpy(&xb, &x, 8);
            if (lay) wb = 8;
            else memcpy(&wb, &w, 8);
            put64le(rec, xb);
            put64le(rec + 8, wb);
        }
        const char *name = lay ? "asan_tmp1.bin" : "asan_tmp0.bin";
        FILE *fp = fopen(name, "wb");
        assert(fp && fwrite(buf, 1, sizeof buf, fp) == sizeof buf);
        assert(fclose(fp) == 0);
        assert(lmom_file(name, 2, &r) == LMOM_OK);
        assert(fabs(r.l1 - 2.0) < 1e-12 && fabs(r.l2 - 8.0 / 9.0) < 1e-12);
        assert(remove(name) == 0);
    }
    assert(lmom_file("asan_no_such_file.bin", 1, &r) == LMOM_IO);
    return 0;
}
