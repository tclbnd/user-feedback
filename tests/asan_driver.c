#include "../src/rankcorr.h"

#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

static int failures = 0;

static void check(int cond, const char *msg)
{
    if (!cond) {
        printf("FAIL: %s\n", msg);
        failures++;
    }
}

static void expect_invalid(const double *rows, size_t n, const char *msg)
{
    RankCorrResult r;
    int rc = rankcorr_flat(rows, n, 3, &r);
    check(rc == RANKCORR_INVALID, msg);
}

int main(void)
{
    RankCorrResult r;

    /* 1. basic weighted case with a zero-weight outlier */
    double basic[] = {
        1.0, 2.0, 1.0,
        2.0, 4.0, 1.5,
        3.0, 5.0, 2.0,
        4.0, 9.0, 1.0,
        1e308, -1e308, 0.0,
    };
    check(rankcorr_flat(basic, 5, 2, &r) == RANKCORR_OK, "basic ok");
    check(r.n == 5 && r.positive == 4, "basic counts");
    check(isfinite(r.effective_weight) && r.effective_weight > 0.0, "finite W");
    check(r.has_rho && r.has_somers_d, "basic has stats");
    check(isfinite(r.rho) && isfinite(r.somers_d), "finite stats");
    check(isfinite(r.tie_correction_x) && isfinite(r.tie_correction_y), "finite tc");
    check(r.rho >= -1.0 && r.rho <= 1.0, "rho in range");
    check(r.somers_d >= -1.0 && r.somers_d <= 1.0, "somers in range");

    /* 2. signed zeros merge into one unique pair */
    double sz[] = {
        -0.0, 0.0, 1.0, 0.0, -0.0, 2.0, 0.0, 0.0, 3.0,
        1.0, 1.0, 1.0,
    };
    check(rankcorr_flat(sz, 4, 1, &r) == RANKCORR_OK, "signed zero ok");
    check(r.unique_pairs == 2 && r.positive == 4, "signed zero merge");

    /* 3. atom split + shuffled order must match the merged result */
    double merged[] = {0.0, 0.0, 4.0, 1.0, 1.0, 2.0, 2.0, 0.0, 1.0};
    double split[] = {
        2.0, 0.0, 0.25, 1.0, 1.0, 0.5, 0.0, 0.0, 3.0,
        0.0, 0.0, 1.0, 1.0, 1.0, 1.5, 2.0, 0.0, 0.75,
    };
    RankCorrResult rm, rs;
    check(rankcorr_flat(merged, 3, 7, &rm) == RANKCORR_OK, "merged ok");
    check(rankcorr_flat(split, 6, 1, &rs) == RANKCORR_OK, "split ok");
    check(rm.unique_pairs == rs.unique_pairs, "split unique invariant");
    check(rm.effective_weight == rs.effective_weight, "split W invariant");
    check(fabs(rm.rho - rs.rho) < 1e-14, "split rho invariant");
    check(fabs(rm.somers_d - rs.somers_d) < 1e-14, "split somers invariant");

    /* 4. extreme weight dynamic range, all-huge, all-subnormal */
    double span[] = {
        0.0, 0.0, 1e-150, 1.0, 1.0, 1e150,
        2.0, 0.0, 5e-120, 3.0, 3.0, 2e100,
    };
    check(rankcorr_flat(span, 4, 4096, &r) == RANKCORR_OK, "span ok");
    check(isfinite(r.rho) && isfinite(r.somers_d), "span finite");

    double huge[] = {0.0, 0.0, 1e200, 1.0, 2.0, 3e200, 2.0, 1.0, 2e200};
    check(rankcorr_flat(huge, 3, 1, &r) == RANKCORR_OK, "huge ok");
    check(isfinite(r.effective_weight), "huge finite W");

    double tiny[] = {0.0, 0.0, 1e-320, 1.0, 2.0, 3e-320, 2.0, 1.0, 2e-320};
    check(rankcorr_flat(tiny, 3, 1, &r) == RANKCORR_OK, "tiny ok");
    check(r.effective_weight > 0.0 && isfinite(r.effective_weight), "tiny W");

    /* 5. dominant tie group */
    double dom[24];
    dom[0] = 0.0; dom[1] = 0.0; dom[2] = 1e140;
    for (int i = 1; i < 8; i++) {
        dom[3 * i] = (double)i;
        dom[3 * i + 1] = (double)(i + 3);
        dom[3 * i + 2] = 1e-100;
    }
    check(rankcorr_flat(dom, 8, 5, &r) == RANKCORR_OK, "dominant ok");
    check(isfinite(r.rho) && isfinite(r.somers_d), "dominant finite");

    /* 6. degeneracy: single positive; x-constant; y-constant */
    double one[] = {9.0, 9.0, 2.5, 9.0, 9.0, 0.0};
    check(rankcorr_flat(one, 2, 1, &r) == RANKCORR_OK, "single ok");
    check(r.unique_pairs == 1 && !r.has_rho && !r.has_somers_d, "single null");

    double xc[] = {5.0, 1.0, 1.0, 5.0, 2.0, 1.0, 5.0, 3.0, 2.0};
    check(rankcorr_flat(xc, 3, 1, &r) == RANKCORR_OK, "x-const ok");
    check(!r.has_rho && !r.has_somers_d && r.tie_correction_x == 0.0, "x-const null");

    double yc[] = {1.0, 7.0, 1.0, 2.0, 7.0, 1.0, 3.0, 7.0, 2.0};
    check(rankcorr_flat(yc, 3, 1, &r) == RANKCORR_OK, "y-const ok");
    check(!r.has_rho && r.has_somers_d && r.somers_d == 0.0, "y-const zero sd");

    /* 7. validation rejections */
    double nan_row[] = {1.0, NAN, 1.0};
    double inf_row[] = {1.0, 2.0, INFINITY};
    double neg_w[] = {1.0, 2.0, -1.0};
    double all_zero[] = {1.0, 2.0, 0.0, 3.0, 4.0, -0.0};
    expect_invalid(nan_row, 1, "nan rejected");
    expect_invalid(inf_row, 1, "inf rejected");
    expect_invalid(neg_w, 1, "negative weight rejected");
    expect_invalid(all_zero, 2, "all-zero weight rejected");
    check(rankcorr_flat(NULL, 1, 1, &r) == RANKCORR_INVALID, "null rejected");

    double overflow_w[] = {1.0, 1.0, 1e308, 2.0, 2.0, 1e308};
    expect_invalid(overflow_w, 2, "weight overflow rejected");

    /* 8. file path validation (missing file -> IO) */
    check(rankcorr_file("/no/such/path/n188.bin", 4096, &r) == RANKCORR_IO,
          "missing file IO error");
    check(rankcorr_file(NULL, 4096, &r) == RANKCORR_INVALID, "null path invalid");

    if (failures == 0)
        printf("all native checks passed\n");
    return failures ? 1 : 0;
}

