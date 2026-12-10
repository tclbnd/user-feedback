#include "../src/ktau.h"
#include <assert.h>
#include <math.h>
#include <stdio.h>
#include <string.h>

int main(void)
{
    double rows[] = {
        3.0, 5.0, 2.0,
        1.0, 2.0, 1.0,
        2.0, 1.0, 2.0,
        2.0, 3.0, 2.0,
        1e200, -1e200, 0.0
    };
    KtauResult rep;
    assert(ktau_flat(rows, 5, 2, &rep) == KTAU_OK);
    assert(rep.n == 5 && rep.positive == 4);
    assert(rep.unique_pairs >= 1 && (rep.flags & KTAU_TAU_B) && (rep.flags & KTAU_SOMERS_D));
    assert(isfinite(rep.tau_b) && isfinite(rep.somers_d));
    assert(isfinite(rep.concordant_share) && isfinite(rep.discordant_share));
    assert(ktau_flat(NULL, 1, 1, &rep) == KTAU_INVALID);

    /* invalid values must be rejected, not skipped */
    double bad1[] = {1.0, 2.0, -1.0};
    double bad2[] = {1.0, 2.0, 0.0 / 1.0, 0.0, 0.0, 1.0};
    double bad3[] = {NAN, 2.0, 0.0, 1.0, 2.0, 1.0};
    double bad4[] = {1.0, 2.0, 0.0}; /* all zero weight */
    assert(ktau_flat(bad1, 1, 1, &rep) == KTAU_INVALID);
    bad2[2] = -1.0;
    assert(ktau_flat(bad2, 2, 1, &rep) == KTAU_INVALID);
    assert(ktau_flat(bad3, 2, 1, &rep) == KTAU_INVALID);
    assert(ktau_flat(bad4, 1, 1, &rep) == KTAU_INVALID);

    /* degenerate: constant x -> both null; constant y -> somers 0 */
    double cx[] = {1.0, 1.0, 1.0, 1.0, 2.0, 1.0};
    double cy[] = {1.0, 5.0, 1.0, 2.0, 5.0, 1.0};
    assert(ktau_flat(cx, 2, 1, &rep) == KTAU_OK && rep.flags == 0u);
    assert(ktau_flat(cy, 2, 1, &rep) == KTAU_OK && rep.flags == KTAU_SOMERS_D);
    assert(rep.somers_d == 0.0);

    /* extreme weights: huge, tiny, split/merge equivalence */
    double huge[] = {1.0, 2.0, 1e308, 2.0, 1.0, 1e308, 3.0, 3.0, 1e306};
    double tiny[] = {1.0, 2.0, 1e-300, 2.0, 1.0, 1e-300, 3.0, 3.0, 1e-302};
    double subt[] = {1.0, 2.0, 1e-318, 2.0, 1.0, 1e-318, 3.0, 3.0, 1e-320};
    KtauResult rh, rt, ru;
    assert(ktau_flat(huge, 3, 1, &rh) == KTAU_OK);
    assert(ktau_flat(tiny, 3, 1, &rt) == KTAU_OK);
    assert(ktau_flat(subt, 3, 1, &ru) == KTAU_OK);
    assert(isfinite(rh.tau_b) && isfinite(rt.tau_b) && isfinite(ru.tau_b));
    assert(fabs(rh.tau_b - rt.tau_b) < 1e-12);
    /* subnormal weights carry only ~11-17 bits of input precision */
    assert(fabs(rh.tau_b - ru.tau_b) < 1e-2);
    double split[] = {1.0, 2.0, 0.5, 1.0, 2.0, 0.5, 2.0, 1.0, 1.0, 3.0, 3.0, 1.0};
    KtauResult rs;
    assert(ktau_flat(split, 4, 1, &rs) == KTAU_OK);
    assert(rs.unique_pairs == 3);

    /* file path: layout 0 and 1 agree with flat; bad files rejected */
    const char *tmp = "native_asan_tmp.bin";
    FILE *f = fopen(tmp, "wb");
    assert(f);
    unsigned char hdr[24] = {0};
    uint64_t n4 = 4, lay1 = 1;
    memcpy(hdr, "KTAU01\0\0", 8);
    memcpy(hdr + 8, &n4, 8);
    memcpy(hdr + 16, &lay1, 8);
    assert(fwrite(hdr, 1, 24, f) == 24);
    double xy[4][2] = {{3.0, 5.0}, {1.0, 2.0}, {2.0, 1.0}, {2.0, 3.0}};
    uint64_t cnt[4] = {2, 1, 2, 2};
    for (int i = 0; i < 4; i++) {
        assert(fwrite(xy[i], 8, 2, f) == 2);
        assert(fwrite(&cnt[i], 8, 1, f) == 1);
    }
    assert(fclose(f) == 0);
    KtauResult rf;
    assert(ktau_file(tmp, 2, &rf) == KTAU_OK);
    assert(rf.n == 4 && rf.positive == 4 && rf.unique_pairs == 4);
    assert(rf.flags == (KTAU_TAU_B | KTAU_SOMERS_D));
    assert(ktau_flat(rows, 5, 2, &rep) == KTAU_OK);
    assert(fabs(rf.tau_b - rep.tau_b) < 1e-15);
    assert(fabs(rf.somers_d - rep.somers_d) < 1e-15);
    assert(ktau_file(tmp, (size_t)1 << 62, &rf) == KTAU_OK); /* huge shard */
    /* trailing garbage */
    f = fopen(tmp, "ab");
    assert(f);
    assert(fputc(0, f) == 0);
    assert(fclose(f) == 0);
    assert(ktau_file(tmp, 4, &rf) == KTAU_INVALID);
    /* truncated */
    f = fopen(tmp, "wb");
    assert(f);
    assert(fwrite(hdr, 1, 24, f) == 24);
    assert(fwrite(xy[0], 8, 2, f) == 2);
    assert(fclose(f) == 0);
    assert(ktau_file(tmp, 4, &rf) == KTAU_INVALID);
    /* bad magic */
    f = fopen(tmp, "wb");
    assert(f);
    hdr[0] = 'X';
    assert(fwrite(hdr, 1, 24, f) == 24);
    assert(fclose(f) == 0);
    assert(ktau_file(tmp, 4, &rf) == KTAU_INVALID);
    assert(remove(tmp) == 0);
    assert(ktau_file("native_asan_no_such_file.bin", 4, &rf) == KTAU_IO);
    return 0;
}
