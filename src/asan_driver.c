#include "anova.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

static int g_failures = 0;

static void check(int condition, const char *message) {
    if (!condition) {
        fprintf(stderr, "native diagnostic failed: %s\n", message);
        ++g_failures;
    }
}

static int close_double(double actual, double expected, double tolerance) {
    double scale = 1.0 + fabs(actual) + fabs(expected);
    return fabs(actual - expected) <= tolerance * scale;
}

static void check_invariant(const anova_result_t *base,
                            const anova_result_t *other,
                            const char *label) {
    check(other->active_groups == base->active_groups, label);
    check(other->positive == base->positive, label);
    check(other->has_f_classic == base->has_f_classic, label);
    check(other->has_omega_sq == base->has_omega_sq, label);
    check(other->has_welch == base->has_welch, label);
    check(other->has_max_g == base->has_max_g, label);

    check(close_double(other->eta_sq, base->eta_sq, 1e-12), label);
    if (base->has_f_classic) {
        check(close_double(other->f_classic, base->f_classic, 1e-10), label);
    }
    if (base->has_omega_sq) {
        check(close_double(other->omega_sq, base->omega_sq, 1e-10), label);
    }
    if (base->has_welch) {
        check(close_double(other->welch_f, base->welch_f, 1e-10), label);
        check(close_double(other->welch_df2, base->welch_df2, 1e-10), label);
    }
    if (base->has_max_g) {
        check(close_double(other->max_pairwise_g, base->max_pairwise_g, 1e-10),
              label);
    }

    double decomposition_error =
        other->var_total - other->var_between - other->var_within;
    double decomposition_scale =
        1.0 + fabs(other->var_total) + fabs(other->var_between) +
        fabs(other->var_within);
    check(fabs(decomposition_error) <= 1e-12 * decomposition_scale,
          "variance decomposition identity");
}

static void run_invariant_case(const double *rows, size_t record_count,
                               const anova_result_t *base,
                               const char *label) {
    anova_result_t result;
    int rc = anova_audit_buffer(rows, record_count, &result);
    check(rc == 0, label);
    if (rc == 0) {
        check_invariant(base, &result, label);
    }
}

int main(void) {
    double base[24] = {
        0.0, 10.0, 1.0,
        0.0, 12.0, 2.0,
        0.0, 14.0, 1.0,
        1.0, 20.0, 1.0,
        1.0, 25.0, 2.0,
        1.0, 30.0, 1.0,
        2.0, 40.0, 2.0,
        2.0, 44.0, 2.0,
    };

    anova_result_t r0;
    int rc = anova_audit_buffer(base, 8, &r0);
    check(rc == 0, "basic weighted audit");
    check(r0.active_groups == 3, "basic group count");
    check(r0.positive == 8, "basic positive count");
    check(r0.n == 8, "basic record count");
    check(r0.has_f_classic && r0.has_omega_sq, "basic classic statistics");
    check(r0.has_welch, "basic Welch statistics");
    check(r0.has_max_g, "basic pairwise effect");
    check(close_double(r0.n_eff, 7.2, 1e-12), "basic Kish effective n");
    check(isfinite(r0.eta_sq) && isfinite(r0.welch_f), "basic finite output");

    double shifted[24];
    double scaled[24];
    double sign_flipped[24];
    double huge_weights[24];
    double tiny_weights[24];
    double sparse_groups[24];
    double shuffled[24];
    int sparse_map[3] = {20, 1000, 4095};
    int order[8] = {7, 0, 5, 2, 6, 1, 4, 3};

    for (int i = 0; i < 8; ++i) {
        double g = base[3 * i];
        double y = base[3 * i + 1];
        double w = base[3 * i + 2];

        shifted[3 * i] = g;
        shifted[3 * i + 1] = y + 1.0e9;
        shifted[3 * i + 2] = w;

        scaled[3 * i] = g;
        scaled[3 * i + 1] = y * 10.0;
        scaled[3 * i + 2] = w;

        sign_flipped[3 * i] = g;
        sign_flipped[3 * i + 1] = -3.0 * y;
        sign_flipped[3 * i + 2] = w;

        huge_weights[3 * i] = g;
        huge_weights[3 * i + 1] = y;
        huge_weights[3 * i + 2] = w * 1.0e300;

        tiny_weights[3 * i] = g;
        tiny_weights[3 * i + 1] = y;
        tiny_weights[3 * i + 2] = w * 1.0e-300;

        sparse_groups[3 * i] = (double)sparse_map[(int)g];
        sparse_groups[3 * i + 1] = y;
        sparse_groups[3 * i + 2] = w;

        int source = order[i];
        shuffled[3 * i] = base[3 * source];
        shuffled[3 * i + 1] = base[3 * source + 1];
        shuffled[3 * i + 2] = base[3 * source + 2];
    }

    run_invariant_case(shifted, 8, &r0, "billion offset invariance");
    run_invariant_case(scaled, 8, &r0, "unit scaling invariance");
    run_invariant_case(sign_flipped, 8, &r0, "sign flip invariance");
    run_invariant_case(huge_weights, 8, &r0, "huge common weight scale");
    run_invariant_case(tiny_weights, 8, &r0, "tiny common weight scale");
    run_invariant_case(sparse_groups, 8, &r0, "sparse group remap");
    run_invariant_case(shuffled, 8, &r0, "row permutation");

    /* Sparse IDs above the old 16-entry native arrays, plus large offset. */
    double wide[18] = {
        20.0, 1.0e9 + 1.0, 1.0,
        20.0, 1.0e9 + 3.0, 2.0,
        20.0, 1.0e9 + 5.0, 1.0,
        4095.0, 1.0e9 + 11.0, 1.0,
        4095.0, 1.0e9 + 15.0, 2.0,
        4095.0, 1.0e9 + 19.0, 1.0,
    };
    anova_result_t wide_result;
    rc = anova_audit_buffer(wide, 6, &wide_result);
    check(rc == 0, "wide sparse id audit");
    check(wide_result.active_groups == 2, "wide group count");
    check(wide_result.var_within > 0.0, "wide positive within variance");
    check(isfinite(wide_result.eta_sq), "wide finite effect");

    /* Zero-weight-only sparse group must not become an active group. */
    double zero_weights[18] = {
        0.0, 10.0, 1.0,
        0.0, 12.0, 1.0,
        1.0, 20.0, 1.0,
        1.0, 22.0, 1.0,
        100.0, 1000.0, 0.0,
        100.0, 1001.0, 0.0,
    };
    anova_result_t zero_result;
    rc = anova_audit_buffer(zero_weights, 6, &zero_result);
    check(rc == 0, "zero weight audit");
    check(zero_result.n == 6, "zero weight n");
    check(zero_result.positive == 4, "zero weight positive count");
    check(zero_result.active_groups == 2, "zero-only group excluded");
    check(close_double(zero_result.grand_mean, 16.0, 1e-12),
          "zero weights do not shift mean");
    check(close_double(zero_result.var_within, 1.0, 1e-10),
          "zero weights do not distort within variance");

    /* Singleton and constant groups must suppress Welch outputs. */
    double degenerate[15] = {
        0.0, 10.0, 1.0,
        0.0, 10.0, 2.0,
        1.0, 20.0, 1.0,
        2.0, 30.0, 1.0,
        2.0, 32.0, 1.0,
    };
    anova_result_t degenerate_result;
    rc = anova_audit_buffer(degenerate, 5, &degenerate_result);
    check(rc == 0, "degenerate mixed audit");
    check(!degenerate_result.has_welch, "Welch null for singleton/constant group");
    check(degenerate_result.has_max_g, "max g remains available");
    check(degenerate_result.has_f_classic, "classic F remains available");

    double all_constant[18] = {
        0.0, 10.0, 1.0, 0.0, 10.0, 1.0,
        1.0, 20.0, 1.0, 1.0, 20.0, 1.0,
        2.0, 30.0, 1.0, 2.0, 30.0, 1.0,
    };
    anova_result_t constant_result;
    rc = anova_audit_buffer(all_constant, 6, &constant_result);
    check(rc == 0, "all-constant groups audit");
    check(constant_result.var_within == 0.0, "constant within variance is zero");
    check(!constant_result.has_f_classic, "classic F null with zero within");
    check(constant_result.has_omega_sq, "omega present with zero within");
    check(close_double(constant_result.omega_sq, 1.0, 1e-12),
          "omega is one for separated constants");
    check(!constant_result.has_welch, "Welch null for constant groups");
    check(!constant_result.has_max_g, "max g null without within variance");

    double all_same[12] = {
        0.0, 10.0, 1.0, 0.0, 10.0, 1.0,
        1.0, 10.0, 1.0, 1.0, 10.0, 1.0,
    };
    anova_result_t same_result;
    rc = anova_audit_buffer(all_same, 4, &same_result);
    check(rc == 0, "fully constant audit");
    check(same_result.var_total == 0.0, "fully constant total variance");
    check(same_result.f_classic == 0.0 && same_result.omega_sq == 0.0,
          "zero-total classic effects");
    check(!same_result.has_welch && !same_result.has_max_g,
          "degenerate Welch/max null");

    /* Illegal input rejection and boundary checks. */
    double bad_group[9] = {4096.0, 1.0, 0.0, 0.0, 1.0, 1.0, 1.0, 2.0, 1.0};
    check(anova_audit_buffer(bad_group, 3, &r0) != 0, "group 4096 rejected");

    double non_finite[3] = {0.0, NAN, 1.0};
    check(anova_audit_buffer(non_finite, 1, &r0) != 0, "NaN rejected");

    double negative_weight[3] = {0.0, 1.0, -1.0};
    check(anova_audit_buffer(negative_weight, 1, &r0) != 0,
          "negative weight rejected");

    double one_active_group[6] = {0.0, 1.0, 1.0, 0.0, 2.0, 1.0};
    check(anova_audit_buffer(one_active_group, 2, &r0) != 0,
          "single active group rejected");

    check(anova_audit_file("/nonexistent_anova_file.bin", &r0) == -3,
          "missing file returns open error");

    /* Exercise the streaming file path and exact binary header validation. */
    const char *diagnostic_path = "native_diagnostics.bin";
    FILE *file = fopen(diagnostic_path, "wb");
    check(file != NULL, "create native diagnostic file");
    if (file != NULL) {
        unsigned char header[24] = {0};
        memcpy(header, "ANVST01\0", 8);
        uint64_t file_records = 8;
        uint64_t reserved = 0;
        memcpy(header + 8, &file_records, sizeof(file_records));
        memcpy(header + 16, &reserved, sizeof(reserved));
        check(fwrite(header, 1, sizeof(header), file) == sizeof(header),
              "write diagnostic header");
        check(fwrite(base, sizeof(double), 24, file) == 24,
              "write diagnostic records");
        check(fclose(file) == 0, "close diagnostic file");

        anova_result_t file_result;
        rc = anova_audit_file(diagnostic_path, &file_result);
        check(rc == 0, "native file audit");
        check(file_result.active_groups == 3, "native file group count");
        remove(diagnostic_path);
    }

    if (g_failures != 0) {
        fprintf(stderr, "native diagnostics failed: %d check(s)\n", g_failures);
        return 1;
    }
    printf("native diagnostics passed\n");
    return 0;
}
