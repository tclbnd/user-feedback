#define _POSIX_C_SOURCE 200809L

#include "../src/geom.h"

#include <assert.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

/* Two count-layout records: (1, 1) and (4, 1). */
static const unsigned char count_file[] = {
    'G', 'E', 'O', 'M', '0', '1', 0, 0,
    2, 0, 0, 0, 0, 0, 0, 0,
    1, 0, 0, 0, 0, 0, 0, 0,
    0, 0, 0, 0, 0, 0, 0xf0, 0x3f, 1, 0, 0, 0, 0, 0, 0, 0,
    0, 0, 0, 0, 0, 0, 0x10, 0x40, 1, 0, 0, 0, 0, 0, 0, 0
};

int main(void)
{
    GeomResult result;
    const double flat[] = {1.0, 1.0, 4.0, 1.0, 1e300, 0.0};
    assert(acc_flat(flat, 3, 2, &result) == ACC_OK);
    assert(result.n == 3 && result.positive == 2);
    assert(fabs(result.harm_mean - 1.6) < 1e-12);
    assert(acc_flat(NULL, 1, 1, &result) == ACC_INVALID);

    assert(acc_file("examples/sample.bin", 1, &result) == ACC_OK);
    assert(result.n == 4 && result.positive == 3);

    char path[] = ".geom-asan.XXXXXX";
    int fd = mkstemp(path);
    assert(fd >= 0);
    assert(write(fd, count_file, sizeof count_file) == (ssize_t)sizeof count_file);
    assert(acc_file(path, 1, &result) == ACC_OK);
    assert(fabs(result.geom_mean - 2.0) < 1e-12);
    assert(ftruncate(fd, sizeof count_file - 1) == 0);
    assert(acc_file(path, 1, &result) == ACC_INVALID);
    assert(close(fd) == 0);
    assert(unlink(path) == 0);
    puts("native sanitizer tests passed");
    return 0;
}
