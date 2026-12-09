#include "../src/beta.h"
#include <assert.h>
#include <math.h>
#include <string.h>

static void check_flat(void)
{
    double rows[] = {0, 1, 1, 1, 4, 2, 3, 5, 1, 8, -2, 0};
    BetaResult r;
    assert(beta_flat(rows, 4, 2, &r) == BETA_OK);
    assert(r.n == 4 && r.positive == 3);
    assert((r.flags & BETA_DEFINED) && isfinite(r.beta));
    assert(r.tracking_error > 0.0);
    assert(beta_flat(NULL, 1, 1, &r) == BETA_INVALID);
    assert(beta_flat(rows, 0, 1, &r) == BETA_INVALID);
    assert(beta_flat(rows, 4, 0, &r) == BETA_INVALID);
    double zero[] = {1, 1, 0, 2, 2, 0};
    assert(beta_flat(zero, 2, 4, &r) == BETA_INVALID);
    double nan[] = {1, 1, NAN};
    assert(beta_flat(nan, 1, 4, &r) == BETA_INVALID);
    double inf[] = {INFINITY, 1, 1};
    assert(beta_flat(inf, 1, 4, &r) == BETA_INVALID);
    double neg[] = {1, 1, -1};
    assert(beta_flat(neg, 1, 4, &r) == BETA_INVALID);
    double unit[] = {1, 1, 1, 2, 2, 2, 4, 4, 1};
    assert(beta_flat(unit, 3, 1, &r) == BETA_OK);
    assert(r.beta == 1.0 && r.alpha == 0.0 && r.tracking_error == 0.0);
    assert((r.flags & BETA_INFO_DEFINED) == 0);
    assert(fabs(r.downside_beta - 1.0) < 1e-12);
}

static void check_files(void)
{
    BetaResult r;
    assert(beta_file("examples/sample.bin", 2, &r) == BETA_OK);
    assert(r.n == 3 && r.positive == 3);
    assert(fabs(r.alpha - 1.0) < 1e-12);
    assert(beta_file(NULL, 2, &r) == BETA_INVALID);
    assert(beta_file("examples/sample.bin", 0, &r) == BETA_INVALID);
    assert(beta_file("examples/missing.bin", 2, &r) == BETA_IO);
}

int main(void)
{
    check_flat();
    check_files();
    return 0;
}
