#include "../src/survcore.h"

#include <assert.h>
#include <float.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef struct {
    double time;
    int32_t event;
    int32_t group;
    double weight;
} DiagnosticRecord;

_Static_assert(sizeof(DiagnosticRecord) == 24, "diagnostic record layout");

static void assert_no_json_nan(const char *json) {
    assert(json != NULL);
    assert(strstr(json, "NaN") == NULL);
    assert(strstr(json, "Infinity") == NULL);
    assert(strstr(json, "-Infinity") == NULL);
}

int main(void) {
    Curve single = {1, 0, 0, 0};
    assert(surv_limits(4, 16) == SURV_OK);
    assert(surv_limits(5, 16) == SURV_OK);
    assert(surv_limits(4, 17) == SURV_OK);
    assert(surv_limits(SIZE_MAX, SIZE_MAX) == SURV_OK);
    assert(surv_tick(DBL_MAX) == DBL_MAX);
    double exact_time = 0.1234567890123456789;
    assert(surv_tick(exact_time) == exact_time);
    assert(isfinite(surv_advance(&single, 1, 3, 1)));
    assert(isfinite(surv_advance(&single, 2, 2, 0)));
    assert(surv_advance(&single, 3, 1, 1) == 0);
    assert(single.survival == 0);
    assert(surv_joint(2, 0.5, 0.5, 1) == 0.5);

    const double queries[] = {0.0, 1.0, 2.0, 3.0};
    DiagnosticRecord ordered[] = {
        {1.0, 1, 0, 1.0},
        {1.0, 0, 0, 1.0},
        {1.0, 1, 1, 1.0},
        {2.0, 0, 1, 1.0},
        {2.0, 1, 0, 1.0},
        {3.0, 0, 0, 1.0},
    };
    DiagnosticRecord permuted_scaled[] = {
        {3.0, 0, 0, 2.0},
        {1.0, 1, 1, 2.0},
        {2.0, 0, 1, 2.0},
        {1.0, 0, 0, 2.0},
        {2.0, 1, 0, 2.0},
        {1.0, 1, 0, 2.0},
    };

    char *json_a = NULL;
    char *json_b = NULL;
    size_t length_a = 0;
    size_t length_b = 0;
    int rc_a = surv_analyze_buffer((const unsigned char *)ordered,
                                    sizeof(ordered), queries, 4,
                                    0.0, 3.0, 2, &json_a, &length_a);
    int rc_b = surv_analyze_buffer((const unsigned char *)permuted_scaled,
                                    sizeof(permuted_scaled), queries, 4,
                                    0.0, 3.0, 64, &json_b, &length_b);
    assert(rc_a == SURV_OK);
    assert(rc_b == SURV_OK);
    assert_no_json_nan(json_a);
    assert_no_json_nan(json_b);
    assert(length_a == length_b);
    assert(strcmp(json_a, json_b) == 0);
    surv_free_json(json_a);
    surv_free_json(json_b);

    DiagnosticRecord many_groups[] = {
        {1.0, 1, 0, 1.0},
        {1.0, 1, 1, 1.0},
        {1.0, 1, 2, 1.0},
        {1.0, 1, 3, 1.0},
        {1.0, 1, 4, 1.0},
    };
    double many_queries[17];
    for (size_t i = 0; i < 17; ++i) many_queries[i] = (double)i;

    char *json_c = NULL;
    size_t length_c = 0;
    int rc_c = surv_analyze_buffer((const unsigned char *)many_groups,
                                  sizeof(many_groups), many_queries, 17,
                                  0.0, 17.0, 1, &json_c, &length_c);
    assert(rc_c == SURV_OK);
    assert_no_json_nan(json_c);
    assert(strstr(json_c, "\"group\":4") != NULL);
    assert(strstr(json_c, "\"df\":0") != NULL);
    surv_free_json(json_c);

    puts("native diagnostics passed");
    return 0;
}
