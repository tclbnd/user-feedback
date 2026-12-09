#include "../src/iso.h"
#include <assert.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static void check_basic(void)
{
    double rows[] = {
        3.0, 5.0, 2.0,
        1.0, 2.0, 1.0,
        2.0, 1.0, 2.0,
        2.0, 3.0, 2.0,
        1e200, -1e200, 0.0
    };
    IsoResult rep;
    assert(iso_flat(rows, 5, 2, &rep) == ISO_OK);
    assert(rep.n == 5 && rep.positive == 4);
    assert(rep.blocks >= 1 && (rep.flags & ISO_R2));
    assert(isfinite(rep.rmse) && rep.fit_min <= rep.fit_max);
    assert(iso_flat(NULL, 1, 1, &rep) == ISO_INVALID);
    assert(iso_flat(rows, 5, 0, &rep) == ISO_INVALID);
}

static void check_ties_and_permutation(void)
{
    double a[] = {1, 0, 1, 1, 10, 1, 2, 1, 1};
    double b[] = {2, 1, 1, 1, 10, 1, 1, 0, 1};
    IsoResult ra, rb;
    assert(iso_flat(a, 3, 4096, &ra) == ISO_OK);
    assert(iso_flat(b, 3, 1, &rb) == ISO_OK);
    assert(ra.blocks == rb.blocks && ra.positive == rb.positive);
    assert(ra.rmse == rb.rmse && ra.r2 == rb.r2);
    assert(ra.fit_min == rb.fit_min && ra.fit_max == rb.fit_max);
}

static void check_extremes(void)
{
    double rows[] = {
        -3, -1e308, 1, -2, 1e308, 1, -1, -5e307, 2,
        0, 5e307, 1, 1, 1e308, 3, 2, -1e308, 1,
        9, 1e160, 1e308, 10, -1e-180, 2.3e-308
    };
    IsoResult rep;
    assert(iso_flat(rows, 8, 7, &rep) == ISO_OK);
    assert(isfinite(rep.rmse) && isfinite(rep.fit_min) && isfinite(rep.fit_max));
    assert(rep.fit_min <= rep.fit_max);

    double tiny[] = {1, 1e-180, 1, 2, 2e-180, 1, 3, 1.5e-180, 1};
    assert(iso_flat(tiny, 3, 3, &rep) == ISO_OK);
    assert(isfinite(rep.rmse) && rep.blocks >= 1);
}

static void check_constant_and_zero(void)
{
    double rows[] = {1, 7, 1, 2, 7, 2, 3, 7, 0, 4, -99, 0};
    IsoResult rep;
    assert(iso_flat(rows, 4, 4, &rep) == ISO_OK);
    assert(rep.blocks == 1 && rep.positive == 2);
    assert((rep.flags & ISO_R2) == 0 && rep.rmse == 0.0);
    assert(rep.fit_min == 7.0 && rep.fit_max == 7.0);

    double allzero[] = {1, 1, 0, 2, 2, 0};
    assert(iso_flat(allzero, 2, 1, &rep) == ISO_INVALID);
    double bad[] = {1, 1, -1};
    assert(iso_flat(bad, 1, 1, &rep) == ISO_INVALID);
    double nan_row[] = {1, NAN, 1};
    assert(iso_flat(nan_row, 1, 1, &rep) == ISO_INVALID);
}

static void check_file_paths(void)
{
    IsoResult rep;
    assert(iso_file("/no/such/path/here.bin", 4096, &rep) == ISO_IO);
    assert(iso_file("tests/asan_driver.c", 4096, &rep) == ISO_INVALID);
    assert(iso_file("examples/sample.bin", 1, &rep) == ISO_OK);
    assert(rep.n == 8 && rep.positive == 8 && rep.blocks >= 1);
    assert(isfinite(rep.rmse) && isfinite(rep.fit_min) && isfinite(rep.fit_max));
}

int main(void)
{
    check_basic();
    check_ties_and_permutation();
    check_extremes();
    check_constant_and_zero();
    check_file_paths();
    puts("asan driver ok");
    return 0;
}

