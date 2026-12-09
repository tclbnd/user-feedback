#define _POSIX_C_SOURCE 200809L

#include "rank.h"

#include <assert.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

int main(void) {
    RankResult result;
    const double examples[] = {1, 3, 1, 1, 3, 1, 2, 2, 1, 3, 1, 1, 1e300, -1e300, 0};
    assert(rank_audit_buffer(examples, 5, 2, &result) == RANK_OK);
    assert(result.positive == 4 && result.has_rho && fabs(result.rho_s + 1) < 1e-12);

    const double constant[] = {5, -0.0, 1, 5, 0.0, 1};
    assert(rank_audit_buffer(constant, 2, 1, &result) == RANK_OK);
    assert(!result.has_rho && !result.has_ratio);

    const double invalid[] = {4, 0, -1};
    assert(rank_audit_buffer(invalid, 1, 4096, &result) == RANK_INVALID);
    assert(rank_audit_buffer(examples, 0, 4096, &result) == RANK_INVALID);
    assert(rank_audit_buffer(examples, 5, 0, &result) == RANK_INVALID);

    double *many = malloc(257 * 3 * sizeof *many);
    assert(many);
    for (size_t i = 0; i < 257; i++) {
        many[3*i] = (double)(i % 23) - 10.5;
        many[3*i+1] = (double)(i % 19);
        many[3*i+2] = i % 11 ? 1.0 : 0.0;
    }
    assert(rank_audit_buffer(many, 257, 256, &result) == RANK_OK);
    free(many);

    char path[] = ".rank-asan.XXXXXX";
    int fd = mkstemp(path);
    assert(fd >= 0);
    unsigned char header[24] = {'R','A','N','K','0','1',0,0,5};
    assert(write(fd, header, sizeof header) == sizeof header);
    assert(write(fd, examples, sizeof examples) == sizeof examples);
    assert(rank_audit_file(path, 2, &result) == RANK_OK);
    assert(ftruncate(fd, 25) == 0);
    assert(rank_audit_file(path, 2, &result) == RANK_INVALID);
    close(fd);
    unlink(path);
    puts("native rank diagnostics passed");
    return 0;
}
