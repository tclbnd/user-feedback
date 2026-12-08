#include "../src/survcore.h"

#include <assert.h>
#include <float.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    double time;
    int32_t event;
    int32_t group;
    double weight;
} Row;

_Static_assert(sizeof(Row) == 24, "test record layout");

static void write_rows(const char *path, const Row *rows, size_t count) {
    FILE *file = fopen(path, "wb");
    assert(file != NULL);
    assert(fwrite(rows, sizeof(Row), count, file) == count);
    assert(fclose(file) == 0);
}

static void check_result(const SurvResult *result, size_t groups, size_t queries) {
    assert(result->rows > 0);
    assert(result->group_count == groups);
    assert(result->query_count == queries);
    assert(result->groups != NULL);
    assert(result->survival != NULL);
    assert(result->stderr_values != NULL);
    assert(result->rmst != NULL);
    assert(isfinite(result->chi2) && result->chi2 >= 0.0);
    assert(result->df >= 0);

    for (size_t g = 0; g < groups; ++g) {
        assert(result->groups[g] == (int32_t)(-3 + (int)g * 2));
        assert(isfinite(result->rmst[g]) && result->rmst[g] >= 0.0);
        for (size_t q = 0; q < queries; ++q) {
            double s = result->survival[g * queries + q];
            double e = result->stderr_values[g * queries + q];
            assert(isfinite(s) && s >= 0.0 && s <= 1.0);
            assert(isfinite(e) && e >= 0.0);
        }
    }
}

int main(void) {
    assert(surv_limits(5, 17) == SURV_OK);
    assert(surv_limits(1000000, 1000000) == SURV_OK);
    assert(surv_tick(DBL_MAX) == DBL_MAX);
    assert(surv_tick(123456.789012345) == 123456.789012345);

    Curve single = {1.0, 0.0, 0.0, 0.0};
    assert(isfinite(surv_advance(&single, 1.0, 3.0, 1.0)));
    assert(fabs(single.survival - 2.0 / 3.0) < 1e-15);
    assert(isfinite(surv_advance(&single, 2.0, 2.0, 0.0)));
    assert(surv_advance(&single, 3.0, 1.0, 1.0) == 0.0);
    assert(single.survival == 0.0);
    assert(surv_joint(2.0, 0.5, 0.5, 1) == 0.5);

    const char *data_path = "survcore_asan_data.bin";
    const char *bad_path = "survcore_asan_bad.bin";
    Row rows[] = {
        {10.0, 1, -3, 1.0}, {10.0, 1, -3, 2.0}, {10.0, 0, -3, 3.0},
        {10.0, 1, -1, 1.5}, {10.0, 0, -1, 0.5}, {10.0, 1, -1, 2.5},
        {10.0, 1, 1, 1.0}, {10.0, 0, 1, 2.0},
        {10.0, 1, 3, 0.75}, {10.0, 0, 3, 1.25},
        {10.0, 1, 5, 1.0}, {10.0, 1, 5, 1.0}, {10.0, 0, 5, 1.0},
        {10.0, 1, 7, 2.0}, {10.0, 0, 7, 1.0},
        {10.0, 1, 9, 1.0}, {10.0, 0, 9, 1.0},
        {20.0, 1, -3, 1.0}, {20.0, 0, -1, 1.0}, {20.0, 1, 1, 1.0},
        {20.0, 0, 3, 1.0}, {20.0, 1, 5, 2.0}, {20.0, 0, 7, 1.0},
        {20.0, 1, 9, 1.0},
        {30.0, 1, -1, 2.0}, {30.0, 0, -3, 1.0}, {30.0, 1, 1, 2.0},
        {30.0, 1, 3, 1.0}, {30.0, 0, 5, 1.0}, {30.0, 1, 7, 2.0},
        {30.0, 0, 9, 2.0},
    };
    double times[18] = {0.0, 1.0, 10.0, 10.0, 11.0, 19.0, 20.0, 20.0,
                       21.0, 29.0, 30.0, 30.0, 31.0, 39.0, 40.0, 41.0,
                       50.0, -5.0};

    write_rows(data_path, rows, sizeof(rows) / sizeof(rows[0]));

    SurvResult first;
    memset(&first, 0, sizeof(first));
    assert(surv_analyze(data_path, times, 18, 0.0, 40.0, 1, &first) == SURV_OK);
    check_result(&first, 7, 18);

    SurvResult split;
    memset(&split, 0, sizeof(split));
    assert(surv_analyze(data_path, times, 18, 0.0, 40.0, 64, &split) == SURV_OK);
    check_result(&split, 7, 18);
    assert(first.chi2 == split.chi2);
    assert(first.df == split.df);
    for (size_t g = 0; g < 7; ++g) {
        assert(first.rmst[g] == split.rmst[g]);
        for (size_t q = 0; q < 18; ++q) {
            size_t k = g * 18 + q;
            assert(first.survival[k] == split.survival[k]);
            assert(first.stderr_values[k] == split.stderr_values[k]);
        }
    }
    surv_result_free(&first);
    surv_result_free(&split);

    FILE *bad = fopen(bad_path, "wb");
    assert(bad != NULL);
    assert(fwrite("123", 1, 3, bad) == 3);
    assert(fclose(bad) == 0);
    SurvResult bad_result;
    memset(&bad_result, 0, sizeof(bad_result));
    assert(surv_analyze(bad_path, times, 18, 0.0, 40.0, 1, &bad_result) == SURV_DATA);
    surv_result_free(&bad_result);
    remove(bad_path);

    SurvResult missing;
    memset(&missing, 0, sizeof(missing));
    assert(surv_analyze("survcore_asan_missing.bin", times, 18, 0.0, 40.0, 1,
                        &missing) == SURV_DATA);

    SurvResult bad_spec;
    memset(&bad_spec, 0, sizeof(bad_spec));
    assert(surv_analyze(data_path, times, 18, 41.0, 40.0, 1, &bad_spec) ==
           SURV_SPEC);

    remove(data_path);
    puts("native diagnostics passed");
    return 0;
}
