#define _POSIX_C_SOURCE 200809L
#include "tail.h"

#include <assert.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

int main(void) {
    tail_result_t result;
    const double sample[] = {0, 1, 10, 1, 42, 0};
    assert(tail_audit_buffer(sample, 3, 0.25, 1, &result) == 0);
    assert(result.n == 3 && result.positive == 2);
    assert(result.median == 5 && result.winsor_std == 5);
    assert(result.lower_cvar == 0 && result.upper_cvar == 10);

    const double constant[] = {9, 0, -4, 3, -4, 2};
    assert(tail_audit_buffer(constant, 3, 0.1, 3, &result) == 0);
    assert(result.winsor_std == 0 && !result.has_shape && result.trimmed_mean == -4);
    assert(tail_audit_buffer(NULL, 2, 0.1, 3, &result) != 0);
    assert(tail_audit_buffer(sample, SIZE_MAX, 0.1, 3, &result) != 0);
    assert(tail_audit_buffer(sample, 3, 0.5, 3, &result) != 0);

    /* Four equal-weight tiers at alpha 0.25 exercises tier merging, step
     * integrals and the winsorized moment formulas. */
    const double tiers[] = {0, 1, 10, 1, 20, 1, 30, 1};
    assert(tail_audit_buffer(tiers, 4, 0.25, 7, &result) == 0);
    assert(result.positive == 4);
    assert(result.q_low == 5 && result.median == 15 && result.q_high == 25);
    assert(result.lower_cvar == 0 && result.upper_cvar == 30);
    assert(result.trimmed_mean == 15);
    assert(result.has_shape && result.winsor_skew == 0.0);
    assert(fabs(result.winsor_excess - (-1.64)) < 1e-12);

    /* Duplicated values merge into one tier; zero-weight outliers never bias. */
    const double tied[] = {1, 1, 2, 1, 2, 1, 3, 1, 99, 0, -99, 0};
    const double clean[] = {1, 1, 2, 1, 2, 1, 3, 1};
    assert(tail_audit_buffer(tied, 6, 0.2, 4096, &result) == 0);
    tail_result_t baseline;
    assert(tail_audit_buffer(clean, 4, 0.2, 4096, &baseline) == 0);
    assert(result.positive == baseline.positive);
    assert(result.median == baseline.median);
    assert(result.winsor_std == baseline.winsor_std);
    assert(result.trimmed_mean == baseline.trimmed_mean);

    /* A single positive-weight row has location but no shape ratio. */
    const double one[] = {42, 0, -8, 2.5, 7, 0};
    assert(tail_audit_buffer(one, 3, 0.4, 1, &result) == 0);
    assert(result.positive == 1 && result.median == -8);
    assert(result.winsor_std == 0 && !result.has_shape);

    /* All-zero weights and non-finite inputs are rejected. */
    const double lifeless[] = {1, 0, 2, 0};
    assert(tail_audit_buffer(lifeless, 2, 0.1, 1, &result) != 0);
    const double bad_weight[] = {1, -0.25, 2, 1};
    assert(tail_audit_buffer(bad_weight, 2, 0.1, 1, &result) != 0);
    const double nan_value[] = {NAN, 1, 2, 1};
    assert(tail_audit_buffer(nan_value, 2, 0.1, 1, &result) != 0);

    char filename[] = ".tail-asan-XXXXXX";
    const int fd = mkstemp(filename);
    assert(fd >= 0);
    FILE *file = fdopen(fd, "wb");
    assert(file);
    const unsigned char bytes[40] = {
        'T', 'A', 'I', 'L', '0', '1', 0, 0, 1,
        [30] = 0x10, [31] = 0x40, [38] = 0xf0, [39] = 0x3f
    };
    assert(fwrite(bytes, 1, sizeof bytes, file) == sizeof bytes);
    assert(fclose(file) == 0);
    assert(tail_audit_file(filename, 0.1, 1, &result) == 0);
    assert(result.median == 4 && result.positive == 1);
    file = fopen(filename, "ab");
    assert(file);
    assert(fputc(0, file) != EOF);
    assert(fclose(file) == 0);
    assert(tail_audit_file(filename, 0.1, 1, &result) != 0);
    assert(unlink(filename) == 0);
    puts("native diagnostics passed");
    return 0;
}
