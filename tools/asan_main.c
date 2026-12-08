#include "../src/calcore.h"

#include <assert.h>
#include <float.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

static void write_le_u32(FILE *stream, uint32_t value)
{
    unsigned char bytes[4];
    for (unsigned int i = 0; i < 4; ++i) {
        bytes[i] = (unsigned char)((value >> (8u * i)) & 0xffu);
    }
    assert(fwrite(bytes, 1, sizeof(bytes), stream) == sizeof(bytes));
}

static void write_le_u64(FILE *stream, uint64_t value)
{
    unsigned char bytes[8];
    for (unsigned int i = 0; i < 8; ++i) {
        bytes[i] = (unsigned char)((value >> (8u * i)) & 0xffu);
    }
    assert(fwrite(bytes, 1, sizeof(bytes), stream) == sizeof(bytes));
}

static void write_double(FILE *stream, double value)
{
    uint64_t bits;
    memcpy(&bits, &value, sizeof(bits));
    write_le_u64(stream, bits);
}

static void write_record(FILE *stream, double score, int32_t label,
                         double weight)
{
    write_double(stream, score);
    write_le_u32(stream, (uint32_t)label);
    write_double(stream, weight);
}

int main(void)
{
    assert(cal_bins(1) == CAL_OK);
    assert(cal_bins(32) == CAL_OK);
    assert(cal_bins(256) == CAL_OK);
    assert(cal_bins(CAL_MAX_BINS) == CAL_OK);
    assert(cal_bins(CAL_MAX_BINS + 1) == CAL_BIN_CAP);
    assert(cal_bins(SIZE_MAX) == CAL_BIN_CAP);
    assert(cal_bins(0) == CAL_BIN_CAP);

    struct CalPoint point;
    const double scores[] = {-DBL_MAX, -500, -1, 0, 1, 500, DBL_MAX};
    for (size_t i = 0; i < sizeof(scores) / sizeof(scores[0]); i++) {
        for (int32_t label = 0; label <= 1; label++) {
            cal_point(scores[i], label, 0.001, &point);
            assert(point.probability >= 0 && point.probability <= 1);
            assert(point.squared_error >= 0 && point.squared_error <= 1);
            assert(isfinite(point.loss));

            cal_point(scores[i], label, 0, &point);
            assert(isfinite(point.loss));
            assert(point.loss >= 0.0);
        }
    }
    cal_point(1.0, 1, 0, NULL);

    const char *path = ".tmp/asan_calcore_samples.bin";
    FILE *stream = fopen(path, "wb");
    assert(stream != NULL);
    write_record(stream, -3.0, 0, 2.0);
    write_record(stream, 3.0, 1, 2.0);
    write_record(stream, 500.0, 0, 1.0);
    write_record(stream, -500.0, 1, 1.0);
    write_record(stream, 0.0, 1, 0.0);
    assert(fclose(stream) == 0);

    struct CalResult result;
    memset(&result, 0, sizeof(result));
    int status = cal_evaluate_file(path, 256, 64, 0.0, &result);
    assert(status == CAL_OK);
    assert(result.rows == 5);
    assert(isfinite(result.brier));
    assert(isfinite(result.log_loss));
    assert(isfinite(result.ece_width));
    assert(isfinite(result.ece_frequency));
    assert(isfinite(result.roc_auc));
    assert(isfinite(result.pr_auc));
    assert(result.log_loss > 0.0);
    assert(result.roc_auc >= 0.0 && result.roc_auc <= 1.0);
    assert(result.pr_auc >= 0.0 && result.pr_auc <= 1.0);
    remove(path);

    puts("ASan/UBSan OK");
    return 0;
}
