#define _POSIX_C_SOURCE 200809L

#include "../src/geom.h"

#include <assert.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

/* Two count-layout records: (1, 1) and (4, 1). */
static const unsigned char count_file[] = {
    'G', 'E', 'O', 'M', '0', '1', 0, 0,
    2, 0, 0, 0, 0, 0, 0, 0,
    1, 0, 0, 0, 0, 0, 0, 0,
    0, 0, 0, 0, 0, 0, 0xf0, 0x3f, 1, 0, 0, 0, 0, 0, 0, 0,
    0, 0, 0, 0, 0, 0, 0x10, 0x40, 1, 0, 0, 0, 0, 0, 0, 0
};

static void put_le64(unsigned char *p, uint64_t value)
{
    for (unsigned i = 0; i < 8; ++i)
        p[i] = (unsigned char)(value >> (8 * i));
}

static void put_le_double(unsigned char *p, double value)
{
    uint64_t bits;
    memcpy(&bits, &value, sizeof bits);
    put_le64(p, bits);
}

static void write_all(int fd, const unsigned char *data, size_t length)
{
    size_t offset = 0;
    while (offset < length) {
        const ssize_t written = write(fd, data + offset, length - offset);
        assert(written > 0);
        offset += (size_t)written;
    }
}

static int create_temp_file(char *path, const unsigned char *data, size_t length)
{
    int fd = mkstemp(path);
    assert(fd >= 0);
    write_all(fd, data, length);
    return fd;
}

int main(void)
{
    GeomResult result;
    const double flat[] = {1.0, 1.0, 4.0, 1.0, 1e300, 0.0};
    assert(acc_flat(flat, 3, 2, &result) == ACC_OK);
    assert(result.n == 3 && result.positive == 2);
    assert(fabs(result.harm_mean - 1.6) < 1e-12);
    assert(acc_flat(NULL, 1, 1, &result) == ACC_INVALID);

    const double extreme_weights[] = {1.5e300, 1e308, 2.5e300, 1e308};
    assert(acc_flat(extreme_weights, 2, 1, &result) == ACC_OK);
    assert(fabs(result.arith_mean - 2.0e300) / 2.0e300 < 1e-12);
    assert(fabs(result.harm_mean - 1.875e300) / 1.875e300 < 1e-12);

    const double high_baseline[] = {
        100000000.0 * 0.99, 1.0,
        100000000.0 * 1.01, 1.0
    };
    assert(acc_flat(high_baseline, 2, 1, &result) == ACC_OK);
    assert(result.log_sd > 0.009);
    assert(fabs(result.log_sd - 0.5 * log(1.01 / 0.99)) < 1e-10);

    const double reciprocal_high[] = {
        1.0 / (100000000.0 * 0.99), 1.0,
        1.0 / (100000000.0 * 1.01), 1.0
    };
    GeomResult reciprocal_result;
    assert(acc_flat(reciprocal_high, 2, 1, &reciprocal_result) == ACC_OK);
    assert(fabs(reciprocal_result.log_sd - result.log_sd) < 1e-12);

    assert(acc_file("examples/sample.bin", 1, &result) == ACC_OK);
    assert(result.n == 4 && result.positive == 3);

    char path[] = ".geom-asan.XXXXXX";
    int fd = mkstemp(path);
    assert(fd >= 0);
    write_all(fd, count_file, sizeof count_file);
    assert(acc_file(path, 1, &result) == ACC_OK);
    assert(fabs(result.geom_mean - 2.0) < 1e-12);
    assert(ftruncate(fd, sizeof count_file - 1) == 0);
    assert(acc_file(path, 1, &result) == ACC_INVALID);
    assert(close(fd) == 0);
    assert(unlink(path) == 0);

    unsigned char extra_file[sizeof count_file + 1];
    memcpy(extra_file, count_file, sizeof count_file);
    extra_file[sizeof count_file] = 0;
    char extra_path[] = ".geom-asan-extra-XXXXXX";
    int extra_fd = create_temp_file(extra_path, extra_file, sizeof extra_file);
    assert(acc_file(extra_path, 1, &result) == ACC_INVALID);
    assert(close(extra_fd) == 0);
    assert(unlink(extra_path) == 0);

    unsigned char max_count_file[24 + 16];
    memcpy(max_count_file, "GEOM01\0\0", 8);
    put_le64(max_count_file + 8, 1);
    put_le64(max_count_file + 16, 1);
    put_le_double(max_count_file + 24, 100000000.0);
    put_le64(max_count_file + 32, UINT64_C(1) << 53);
    char max_count_path[] = ".geom-asan-max-count-XXXXXX";
    int max_fd = create_temp_file(max_count_path, max_count_file, sizeof max_count_file);
    assert(acc_file(max_count_path, 1, &result) == ACC_OK);
    assert(result.n == 1 && result.positive == 1);
    assert(fabs(result.geom_mean - 100000000.0) < 1e-8);
    assert(result.log_sd == 0.0 && result.gcv == 0.0);
    assert(close(max_fd) == 0);
    assert(unlink(max_count_path) == 0);

    put_le64(max_count_file + 32, (UINT64_C(1) << 53) + 1);
    char over_count_path[] = ".geom-asan-over-count-XXXXXX";
    int over_fd = create_temp_file(over_count_path, max_count_file, sizeof max_count_file);
    assert(acc_file(over_count_path, 1, &result) == ACC_INVALID);
    assert(close(over_fd) == 0);
    assert(unlink(over_count_path) == 0);

    unsigned char zero_bad_file[24 + 2 * 16];
    memcpy(zero_bad_file, "GEOM01\0\0", 8);
    put_le64(zero_bad_file + 8, 2);
    put_le64(zero_bad_file + 16, 0);
    put_le_double(zero_bad_file + 24, NAN);
    put_le_double(zero_bad_file + 32, 0.0);
    put_le_double(zero_bad_file + 40, 1.0);
    put_le_double(zero_bad_file + 48, 1.0);
    char zero_bad_path[] = ".geom-asan-zero-bad-XXXXXX";
    int zero_fd = create_temp_file(zero_bad_path, zero_bad_file, sizeof zero_bad_file);
    assert(acc_file(zero_bad_path, 1, &result) == ACC_INVALID);
    assert(close(zero_fd) == 0);
    assert(unlink(zero_bad_path) == 0);

    puts("native sanitizer tests passed");
    return 0;
}
