#define _DARWIN_C_SOURCE
#define _POSIX_C_SOURCE 200809L

#include "tsfile.h"

#include <errno.h>
#include <fcntl.h>
#include <float.h>
#include <math.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

_Static_assert(sizeof(TSRow) == TS_RECORD, "binary record layout");
_Static_assert(sizeof(double) == 8 && DBL_MANT_DIG == 53, "binary64 required");
_Static_assert(sizeof(off_t) >= 8, "64-bit file offsets required");

static uint64_t get64(const unsigned char *data)
{
    uint64_t value = 0;
    for (int i = 0; i < 8; ++i)
        value |= (uint64_t)data[i] << (8 * i);
    return value;
}

static void put64(unsigned char *data, uint64_t value)
{
    for (int i = 0; i < 8; ++i)
        data[i] = (unsigned char)(value >> (8 * i));
}

static int read_at(int fd, void *dest, size_t size, off_t offset)
{
    unsigned char *next = dest;
    while (size != 0) {
        ssize_t got = pread(fd, next, size, offset);
        if (got < 0 && errno == EINTR)
            continue;
        if (got <= 0)
            return got == 0 ? TS_FORMAT : TS_IO;
        next += got;
        offset += got;
        size -= (size_t)got;
    }
    return TS_OK;
}

int ts_open(TSFile *file, const char *path)
{
    int fd = open(path, O_RDONLY | O_NONBLOCK);
    if (fd < 0)
        return TS_IO;
    struct stat info;
    unsigned char header[TS_HEADER];
    int status = TS_FORMAT;
    if (fstat(fd, &info) != 0) {
        status = TS_IO;
    } else if (S_ISREG(info.st_mode) && info.st_size >= TS_HEADER) {
        status = read_at(fd, header, sizeof header, 0);
        if (status == TS_OK) {
            uint64_t rows = get64(header + 8);
            uint64_t period = get64(header + 16);
            if (memcmp(header, "TSER0001", 8) != 0 || rows == 0 ||
                rows > (uint64_t)((INT64_MAX - TS_HEADER) / TS_RECORD) ||
                period == 0 || period > INT64_MAX ||
                TS_HEADER + rows * TS_RECORD != (uint64_t)info.st_size) {
                status = TS_FORMAT;
            } else {
                *file = (TSFile){fd, (int64_t)rows};
                return TS_OK;
            }
        }
    }
    close(fd);
    return status;
}

int ts_read(const TSFile *file, int64_t start, size_t count, TSRow *rows)
{
    if (start < 0 || start > file->rows || count > (uint64_t)(file->rows - start) ||
        count > SIZE_MAX / TS_RECORD)
        return TS_ARGUMENT;
    int status = read_at(file->fd, rows, count * TS_RECORD, TS_HEADER + start * TS_RECORD);
#if __BYTE_ORDER__ != __ORDER_LITTLE_ENDIAN__
    if (status == TS_OK) {
        for (size_t i = 0; i < count; ++i) {
            unsigned char *bytes = (unsigned char *)&rows[i];
            uint64_t weight = get64(bytes);
            uint64_t value = get64(bytes + 8);
            memcpy(&rows[i].w, &weight, 8);
            memcpy(&rows[i].x, &value, 8);
        }
    }
#endif
    return status;
}

int ts_row_check(double weight, double value)
{
    return weight > 0.0 && isfinite(weight) && isfinite(value) ? TS_OK : TS_FORMAT;
}

static uint64_t random_bits(uint64_t *state)
{
    uint64_t z = (*state += UINT64_C(0x9e3779b97f4a7c15));
    z = (z ^ (z >> 30)) * UINT64_C(0xbf58476d1ce4e5b9);
    z = (z ^ (z >> 27)) * UINT64_C(0x94d049bb133111eb);
    return z ^ (z >> 31);
}

int ts_generate(const char *path, int64_t rows, int64_t period, uint64_t seed,
                double offset, double scale, double weight_scale, double trend)
{
    if (rows <= 0 || rows > (INT64_MAX - TS_HEADER) / TS_RECORD || period <= 0 ||
        !isfinite(offset) || !isfinite(scale) || !isfinite(trend) ||
        !isfinite(weight_scale) || weight_scale <= 0)
        return TS_ARGUMENT;

    FILE *stream = fopen(path, "wb");
    if (!stream)
        return TS_IO;

    unsigned char header[TS_HEADER] = "TSER0001";
    put64(header + 8, (uint64_t)rows);
    put64(header + 16, (uint64_t)period);
    int status = fwrite(header, sizeof header, 1, stream) == 1 ? TS_OK : TS_IO;
    unsigned char block[TS_TILE * TS_RECORD];
    int64_t phase = 0;
    for (int64_t start = 0; status == TS_OK && start < rows; start += TS_TILE) {
        size_t count = rows - start < TS_TILE ? (size_t)(rows - start) : TS_TILE;
        for (size_t i = 0; i < count; ++i) {
            uint64_t bits = random_bits(&seed);
            double position = (double)phase / (double)period;
            double wave = 1.0 - 4.0 * fabs(position - 0.5);
            double noise = ((int)((bits >> 16) & 255) - 128) / 512.0;
            double signal = round(wave * 512.0) / 512.0 + noise;
            double progress = rows > 1 ? (double)(start + (int64_t)i) / (double)(rows - 1) : 0;
            double value = offset + scale * (signal + trend * progress);
            double weight = (double)(1 + (bits & 31)) / 16.0 * weight_scale;
            if (ts_row_check(weight, value) != TS_OK) {
                status = TS_RANGE;
                break;
            }
            uint64_t w, x;
            memcpy(&w, &weight, 8);
            memcpy(&x, &value, 8);
            put64(block + i * TS_RECORD, w);
            put64(block + i * TS_RECORD + 8, x);
            if (++phase == period)
                phase = 0;
        }
        if (status == TS_OK && fwrite(block, TS_RECORD, count, stream) != count)
            status = TS_IO;
    }
    if (fclose(stream) != 0 && status == TS_OK)
        status = TS_IO;
    return status;
}
