#include <math.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

int hkernel_analyze(const int32_t *a, const int32_t *b, const double *w, size_t n,
                    int n_bins, double *out_metrics, size_t *out_npos);

#define CHECK(condition, message)                                                              \
    do {                                                                                       \
        if (!(condition)) {                                                                    \
            fprintf(stderr, "CHECK failed at %s:%d: %s\n", __FILE__, __LINE__, (message));     \
            return 1;                                                                          \
        }                                                                                      \
    } while (0)

static int close_enough(double actual, double expected, double tolerance) {
    return fabs(actual - expected) <= tolerance + 1e-12 * fabs(expected);
}

static int metrics_close(const double *x, const double *y, double tolerance) {
    for (int i = 0; i < 8; ++i) {
        if (!close_enough(x[i], y[i], tolerance)) {
            fprintf(stderr, "metric %d mismatch: %.17g vs %.17g\n", i, x[i], y[i]);
            return 0;
        }
    }
    return 1;
}

int main(void) {
    /* Exact balanced identical pair from the Python unit test. */
    int32_t a[4] = {0, 1, 0, 1};
    int32_t b[4] = {0, 1, 0, 1};
    double w[4] = {1.0, 1.0, 1.0, 1.0};
    double m[8] = {0};
    size_t npos = 0;

    CHECK(hkernel_analyze(a, b, w, 4, 2, m, &npos) == 0, "basic analyze failed");
    CHECK(npos == 4U, "basic n_pos");
    CHECK(close_enough(m[0], log(2.0), 1e-12), "basic h_a");
    CHECK(close_enough(m[1], log(2.0), 1e-12), "basic h_b");
    CHECK(close_enough(m[2], log(2.0), 1e-12), "basic h_ab");
    CHECK(close_enough(m[3], log(2.0), 1e-12), "basic mi");
    CHECK(close_enough(m[4], 1.0, 1e-12), "basic nmi");
    CHECK(close_enough(m[5], 0.0, 1e-12), "basic jsd");
    CHECK(close_enough(m[6], 0.5, 1e-12), "basic gini");
    CHECK(close_enough(m[7], 4.0, 1e-12), "basic n_eff");
    CHECK(isfinite(m[0]) && isfinite(m[1]) && isfinite(m[2]) && isfinite(m[3]) &&
              isfinite(m[4]) && isfinite(m[5]) && isfinite(m[6]) && isfinite(m[7]),
          "basic metrics must be finite");

    /* Richer fixture containing a genuine zero-weight row. */
    enum { N = 12, BINS = 4 };
    const int32_t base_a[N] = {0, 1, 2, 3, 0, 1, 2, 3, 0, 1, 2, 3};
    const int32_t base_b[N] = {0, 1, 0, 1, 2, 3, 2, 3, 0, 2, 1, 3};
    const double base_w[N] = {1.0, 0.5, 2.0, 0.25, 1.5, 0.0, 3.0, 0.75,
                              2.25, 1.25, 0.5, 1.75};
    double base_m[8] = {0};
    size_t base_npos = 0;
    CHECK(hkernel_analyze(base_a, base_b, base_w, N, BINS, base_m, &base_npos) == 0,
          "fixture analyze failed");
    CHECK(base_npos == N - 1U, "zero-weight row must be excluded from n_pos");
    for (int i = 0; i < 8; ++i) {
        CHECK(isfinite(base_m[i]), "fixture metric is non-finite");
    }
    CHECK(base_m[3] >= 0.0 && base_m[4] >= 0.0 && base_m[4] <= 1.0 + 1e-12,
          "MI/NMI range");
    CHECK(base_m[5] >= 0.0 && base_m[5] <= log(2.0) + 1e-12, "JSD range");
    CHECK(base_m[6] >= 0.0 && base_m[6] <= 1.0, "Gini range");
    CHECK(base_m[7] <= (double)(N - 1U) + 1e-9, "Kish n_eff upper bound");

    /* Common positive scale factors, including ranges that overflow naive sums. */
    const double scales[4] = {1e-300, 1e-100, 1e100, 1e300};
    for (unsigned s = 0; s < sizeof(scales) / sizeof(scales[0]); ++s) {
        double scaled_w[N];
        double scaled_m[8] = {0};
        size_t scaled_npos = 0;
        for (int i = 0; i < N; ++i) {
            scaled_w[i] = base_w[i] * scales[s];
        }
        CHECK(hkernel_analyze(base_a, base_b, scaled_w, N, BINS, scaled_m,
                              &scaled_npos) == 0,
              "scaled analyze failed");
        CHECK(scaled_npos == base_npos, "scale changed positive count");
        CHECK(metrics_close(scaled_m, base_m, 1e-11), "scale invariance");
        for (int i = 0; i < 8; ++i) {
            CHECK(isfinite(scaled_m[i]), "scaled metric is non-finite");
        }
    }

    /* Row permutation invariance. */
    const int row_order[N] = {11, 0, 7, 3, 9, 5, 2, 10, 1, 8, 6, 4};
    int32_t shuffled_a[N], shuffled_b[N];
    double shuffled_w[N];
    double shuffled_m[8] = {0};
    size_t shuffled_npos = 0;
    for (int i = 0; i < N; ++i) {
        int j = row_order[i];
        shuffled_a[i] = base_a[j];
        shuffled_b[i] = base_b[j];
        shuffled_w[i] = base_w[j];
    }
    CHECK(hkernel_analyze(shuffled_a, shuffled_b, shuffled_w, N, BINS, shuffled_m,
                          &shuffled_npos) == 0,
          "shuffled analyze failed");
    CHECK(shuffled_npos == base_npos, "shuffle n_pos");
    CHECK(metrics_close(shuffled_m, base_m, 1e-12), "row shuffle invariance");

    /* Consistent category renumbering invariance. */
    const int label_permutation[BINS] = {3, 0, 2, 1};
    int32_t relabeled_a[N], relabeled_b[N];
    double relabeled_m[8] = {0};
    size_t relabeled_npos = 0;
    for (int i = 0; i < N; ++i) {
        relabeled_a[i] = label_permutation[base_a[i]];
        relabeled_b[i] = label_permutation[base_b[i]];
    }
    CHECK(hkernel_analyze(relabeled_a, relabeled_b, base_w, N, BINS, relabeled_m,
                          &relabeled_npos) == 0,
          "relabeled analyze failed");
    CHECK(relabeled_npos == base_npos, "relabel n_pos");
    CHECK(metrics_close(relabeled_m, base_m, 1e-12), "category relabel invariance");

    /* Swapping the two distributions swaps marginals but preserves symmetric metrics. */
    double swapped_m[8] = {0};
    size_t swapped_npos = 0;
    CHECK(hkernel_analyze(base_b, base_a, base_w, N, BINS, swapped_m,
                          &swapped_npos) == 0,
          "swapped analyze failed");
    CHECK(swapped_npos == base_npos, "swap n_pos");
    CHECK(close_enough(swapped_m[0], base_m[1], 1e-12), "swap h_a/h_b");
    CHECK(close_enough(swapped_m[1], base_m[0], 1e-12), "swap h_b/h_a");
    CHECK(close_enough(swapped_m[2], base_m[2], 1e-12), "swap joint entropy");
    CHECK(close_enough(swapped_m[3], base_m[3], 1e-12), "swap MI");
    CHECK(close_enough(swapped_m[4], base_m[4], 1e-12), "swap NMI");
    CHECK(close_enough(swapped_m[5], base_m[5], 1e-12), "swap JSD");
    CHECK(close_enough(swapped_m[7], base_m[7], 1e-12), "swap n_eff");

    /* Explicit zero rows are equivalent to removing them. */
    int32_t filtered_a[N - 1];
    int32_t filtered_b[N - 1];
    double filtered_w[N - 1];
    int filtered_count = 0;
    for (int i = 0; i < N; ++i) {
        if (base_w[i] != 0.0) {
            filtered_a[filtered_count] = base_a[i];
            filtered_b[filtered_count] = base_b[i];
            filtered_w[filtered_count] = base_w[i];
            ++filtered_count;
        }
    }
    double filtered_m[8] = {0};
    size_t filtered_npos = 0;
    CHECK(filtered_count == N - 1, "filtered fixture count");
    CHECK(hkernel_analyze(filtered_a, filtered_b, filtered_w, (size_t)filtered_count,
                         BINS, filtered_m, &filtered_npos) == 0,
          "filtered analyze failed");
    CHECK(filtered_npos == (size_t)filtered_count, "filtered n_pos");
    CHECK(metrics_close(filtered_m, base_m, 1e-15), "zero weights must be inert");

    /* One constant feature against a varied feature, with empty bins in the table. */
    int32_t constant_a[3] = {0, 0, 0};
    int32_t varied_b[3] = {0, 1, 0};
    double simple_w[3] = {1.0, 1.0, 1.0};
    double edge_m[8] = {0};
    size_t edge_npos = 0;
    CHECK(hkernel_analyze(constant_a, varied_b, simple_w, 3, 2, edge_m,
                          &edge_npos) == 0,
          "constant/varied analyze failed");
    CHECK(edge_npos == 3U, "edge n_pos");
    CHECK(edge_m[0] == 0.0, "constant entropy must be zero");
    CHECK(edge_m[3] == 0.0 && edge_m[4] == 0.0, "constant side makes MI/NMI zero");
    CHECK(edge_m[5] > 0.0 && edge_m[5] <= log(2.0) + 1e-12, "edge JSD range");
    CHECK(edge_m[6] == 0.0, "constant Gini must be zero");
    CHECK(close_enough(edge_m[7], 3.0, 1e-12), "edge n_eff");

    double edge_m4[8] = {0};
    size_t edge_npos4 = 0;
    CHECK(hkernel_analyze(constant_a, varied_b, simple_w, 3, 4, edge_m4,
                          &edge_npos4) == 0,
          "empty-bin analyze failed");
    CHECK(metrics_close(edge_m4, edge_m, 1e-15), "extra empty bins must not change metrics");

    /* Two different singleton supports produce maximal JSD and zero NMI. */
    int32_t singleton_a[2] = {0, 0};
    int32_t singleton_b[2] = {1, 1};
    double singleton_w[2] = {1.0, 1.0};
    double singleton_m[8] = {0};
    size_t singleton_npos = 0;
    CHECK(hkernel_analyze(singleton_a, singleton_b, singleton_w, 2, 2, singleton_m,
                          &singleton_npos) == 0,
          "singleton analyze failed");
    CHECK(singleton_m[0] == 0.0 && singleton_m[1] == 0.0 && singleton_m[2] == 0.0,
          "singleton entropies");
    CHECK(singleton_m[3] == 0.0 && singleton_m[4] == 0.0, "singleton MI/NMI");
    CHECK(close_enough(singleton_m[5], log(2.0), 1e-12), "maximal singleton JSD");
    CHECK(singleton_m[6] == 0.0, "singleton Gini");

    /* Every required class of invalid input must be rejected. */
    double negative_w[2] = {1.0, -1.0};
    double nan_w[2] = {1.0, NAN};
    double inf_w[2] = {1.0, INFINITY};
    double neg_inf_w[2] = {1.0, -INFINITY};
    double all_zero_w[2] = {0.0, 0.0};
    int32_t out_of_range_a[2] = {2, 0};
    int32_t negative_category_a[2] = {-1, 0};
    int32_t zero_weight_bad_category[2] = {0, 5};
    double zero_weight_for_bad_category[2] = {0.0, 0.0};
    double invalid_m[8] = {0};
    size_t invalid_npos = 999;

    CHECK(hkernel_analyze(a, b, negative_w, 2, 2, invalid_m, &invalid_npos) != 0,
          "negative weight accepted");
    CHECK(hkernel_analyze(a, b, nan_w, 2, 2, invalid_m, &invalid_npos) != 0,
          "NaN weight accepted");
    CHECK(hkernel_analyze(a, b, inf_w, 2, 2, invalid_m, &invalid_npos) != 0,
          "+Inf weight accepted");
    CHECK(hkernel_analyze(a, b, neg_inf_w, 2, 2, invalid_m, &invalid_npos) != 0,
          "-Inf weight accepted");
    CHECK(hkernel_analyze(a, b, all_zero_w, 2, 2, invalid_m, &invalid_npos) != 0,
          "all-zero weights accepted");
    CHECK(hkernel_analyze(out_of_range_a, b, w, 2, 2, invalid_m, &invalid_npos) != 0,
          "out-of-range category accepted");
    CHECK(hkernel_analyze(negative_category_a, b, w, 2, 2, invalid_m, &invalid_npos) != 0,
          "negative category accepted");
    CHECK(hkernel_analyze(zero_weight_bad_category, zero_weight_bad_category,
                          zero_weight_for_bad_category, 2, 2, invalid_m,
                          &invalid_npos) != 0,
          "invalid category on zero-weight row accepted");
    CHECK(hkernel_analyze(a, b, w, 0, 2, invalid_m, &invalid_npos) != 0,
          "empty sample accepted");
    CHECK(hkernel_analyze(a, b, w, 4, 0, invalid_m, &invalid_npos) != 0,
          "n_bins=0 accepted");
    CHECK(hkernel_analyze(a, b, w, 4, 257, invalid_m, &invalid_npos) != 0,
          "n_bins=257 accepted");
    CHECK(hkernel_analyze(NULL, b, w, 4, 2, invalid_m, &invalid_npos) != 0,
          "null a accepted");
    CHECK(invalid_npos == 999U, "failed call must not mutate n_pos output");

    /* Full-scale deterministic workload under the sanitizers. */
    enum { BENCH_N = 500000, BENCH_BINS = 32 };
    int32_t *bench_a = (int32_t *)malloc((size_t)BENCH_N * sizeof(*bench_a));
    int32_t *bench_b = (int32_t *)malloc((size_t)BENCH_N * sizeof(*bench_b));
    double *bench_w = (double *)malloc((size_t)BENCH_N * sizeof(*bench_w));
    CHECK(bench_a != NULL && bench_b != NULL && bench_w != NULL, "bench allocation");
    for (int i = 0; i < BENCH_N; ++i) {
        bench_a[i] = (int32_t)((i * 13 + 7) % BENCH_BINS);
        bench_b[i] = (int32_t)((i * 17 + (i % 5)) % BENCH_BINS);
        bench_w[i] = 1.0 + (double)(i % 9) * 0.25;
    }
    double bench_m[8] = {0};
    size_t bench_npos = 0;
    CHECK(hkernel_analyze(bench_a, bench_b, bench_w, BENCH_N, BENCH_BINS,
                          bench_m, &bench_npos) == 0,
          "500k sanitizer workload failed");
    CHECK(bench_npos == (size_t)BENCH_N, "500k n_pos");
    for (int i = 0; i < 8; ++i) {
        CHECK(isfinite(bench_m[i]), "500k metric non-finite");
    }
    free(bench_a);
    free(bench_b);
    free(bench_w);

    printf("asan ok\n");
    return 0;
}
