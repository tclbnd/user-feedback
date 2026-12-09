#include "anova.h"

#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>

#define ANV_MAGIC_BYTES "ANVST01\0"
#define ANV_HEADER_SIZE 24u
#define ANV_EPS 1e-12

enum anova_rc {
    ANV_OK = 0,
    ANV_EINVAL = -1,
    ANV_ENOMEM = -2,
    ANV_EOPEN = -3,
    ANV_ERANGE = -5
};

typedef struct {
    int used;
    uint64_t records;
    double weight_sum;
    double weight_sq_sum;
    double mean_z;
    double m2_z;
} group_acc_t;

typedef struct {
    group_acc_t groups[ANOVA_MAX_GROUPS];
    uint64_t total_records;
    uint64_t positive_records;
    double weight_scale;
    double center;
    double unit;
} audit_acc_t;

typedef struct {
    double sum;
    double correction;
} kahan_sum_t;

static void kahan_add(kahan_sum_t *k, double value) {
    double y = value - k->correction;
    double next = k->sum + y;
    k->correction = (next - k->sum) - y;
    k->sum = next;
}

static int check_record(double group_value, double y, double weight, int *group_id) {
    if (!isfinite(group_value) || !isfinite(y) || !isfinite(weight)) {
        return ANV_EINVAL;
    }
    if (group_value < 0.0 || group_value >= (double)ANOVA_MAX_GROUPS) {
        return ANV_EINVAL;
    }
    if (floor(group_value) != group_value) {
        return ANV_EINVAL;
    }
    if (weight < 0.0) {
        return ANV_EINVAL;
    }
    *group_id = (int)group_value;
    return ANV_OK;
}

static int scan_record(double group_value, double y, double weight,
                       double *y_min, double *y_max, double *weight_max,
                       int *has_positive_weight) {
    int group_id;
    int rc = check_record(group_value, y, weight, &group_id);
    if (rc != ANV_OK) {
        return rc;
    }
    if (weight > 0.0) {
        *has_positive_weight = 1;
        if (y < *y_min) *y_min = y;
        if (y > *y_max) *y_max = y;
        if (weight > *weight_max) *weight_max = weight;
    }
    return ANV_OK;
}

static void initialize_scales(audit_acc_t *acc, double y_min, double y_max,
                            double weight_max) {
    acc->weight_scale = (weight_max > 0.0 && isfinite(weight_max))
                            ? weight_max
                            : 1.0;

    /*
     * Work in an affine-normalized coordinate.  Using the observed positive
     * y range makes a common offset and a common non-zero scale (including a
     * sign flip) algebraically cancel from every dimensionless statistic.
     * The bounded coordinates also prevent moment accumulation from overflow.
     */
    double range = y_max - y_min;
    if (range > 0.0 && isfinite(range)) {
        acc->center = y_min;
        acc->unit = range;
    } else if (range == 0.0) {
        acc->center = y_min;
        acc->unit = 1.0;
    } else {
        double amplitude = fmax(fabs(y_min), fabs(y_max));
        acc->center = 0.0;
        acc->unit = (amplitude > 1.0 && isfinite(amplitude)) ? amplitude : 1.0;
    }
}

static int add_record(audit_acc_t *acc, int group_id, double y, double weight) {
    acc->total_records++;
    if (weight == 0.0) {
        return ANV_OK;
    }
    acc->positive_records++;

    group_acc_t *group = &acc->groups[group_id];
    if (!group->used) {
        group->used = 1;
        group->records = 0;
        group->weight_sum = 0.0;
        group->weight_sq_sum = 0.0;
        group->mean_z = 0.0;
        group->m2_z = 0.0;
    }
    group->records++;

    /*
     * A common positive rescaling of all sampling weights cancels from
     * weighted means, variances and Kish effective sample sizes.  Dividing by
     * the largest observed weight keeps every normalized weight in [0, 1].
     */
    double normalized_weight = weight / acc->weight_scale;
    if (!isfinite(normalized_weight) || normalized_weight < 0.0) {
        normalized_weight = 0.0;
    }
    if (normalized_weight > 1.0) {
        normalized_weight = 1.0;
    }

    double z = (y - acc->center) / acc->unit;
    if (!isfinite(z)) {
        return ANV_EINVAL;
    }
    if (normalized_weight == 0.0) {
        return ANV_OK;
    }

    /* Weighted Welford accumulation: no subtract-two-large-moments step. */
    double old_weight_sum = group->weight_sum;
    double new_weight_sum = old_weight_sum + normalized_weight;
    if (!isfinite(new_weight_sum) || new_weight_sum <= 0.0) {
        return ANV_EINVAL;
    }

    double delta = z - group->mean_z;
    double new_mean = group->mean_z +
                      (normalized_weight / new_weight_sum) * delta;
    double centered_increment =
        normalized_weight * delta * (z - new_mean);

    group->m2_z += centered_increment;
    if (group->m2_z < 0.0) {
        group->m2_z = 0.0;
    }
    group->mean_z = new_mean;
    group->weight_sum = new_weight_sum;
    group->weight_sq_sum += normalized_weight * normalized_weight;
    return ANV_OK;
}

static double rescale_variance(double unit, double normalized_variance) {
    /* Multiply in this order to avoid an unnecessary unit*unit overflow. */
    return (unit * normalized_variance) * unit;
}

static int finish_audit(audit_acc_t *acc, anova_result_t *out) {
    memset(out, 0, sizeof(*out));

    uint64_t active_groups = 0;
    kahan_sum_t total_weight = {0.0, 0.0};
    kahan_sum_t total_weight_sq = {0.0, 0.0};
    kahan_sum_t mean_numerator = {0.0, 0.0};

    for (int g = 0; g < ANOVA_MAX_GROUPS; ++g) {
        group_acc_t *group = &acc->groups[g];
        if (!group->used) {
            continue;
        }
        active_groups++;
        kahan_add(&total_weight, group->weight_sum);
        kahan_add(&total_weight_sq, group->weight_sq_sum);
        kahan_add(&mean_numerator, group->weight_sum * group->mean_z);
    }

    double weight_total = total_weight.sum;
    double weight_sq_total = total_weight_sq.sum;
    if (active_groups < 2 || !(weight_total > 0.0) ||
        !(weight_sq_total > 0.0) || !isfinite(weight_total) ||
        !isfinite(weight_sq_total)) {
        return ANV_EINVAL;
    }

    double grand_mean_z = mean_numerator.sum / weight_total;
    if (!isfinite(grand_mean_z)) {
        return ANV_EINVAL;
    }

    kahan_sum_t between_z = {0.0, 0.0};
    kahan_sum_t within_z = {0.0, 0.0};
    double group_mean_z[ANOVA_MAX_GROUPS];
    double group_variance_z[ANOVA_MAX_GROUPS];
    double group_n_eff[ANOVA_MAX_GROUPS];
    double welch_a[ANOVA_MAX_GROUPS];

    memset(group_mean_z, 0, sizeof(group_mean_z));
    memset(group_variance_z, 0, sizeof(group_variance_z));
    memset(group_n_eff, 0, sizeof(group_n_eff));
    memset(welch_a, 0, sizeof(welch_a));

    double min_group_mean = INFINITY;
    double max_group_mean = -INFINITY;
    int welch_eligible = 1;

    for (int g = 0; g < ANOVA_MAX_GROUPS; ++g) {
        group_acc_t *group = &acc->groups[g];
        if (!group->used) {
            continue;
        }

        double wg = group->weight_sum;
        double vg_z = (wg > 0.0) ? (group->m2_z / wg) : 0.0;
        if (!isfinite(vg_z) || vg_z < 0.0) {
            vg_z = 0.0;
        }

        double n_eff_g = (group->weight_sq_sum > 0.0 && wg > 0.0)
                              ? (wg * wg / group->weight_sq_sum)
                              : 0.0;

        group_mean_z[g] = group->mean_z;
        group_variance_z[g] = vg_z;
        group_n_eff[g] = n_eff_g;

        double mean_difference = group->mean_z - grand_mean_z;
        double group_share = wg / weight_total;
        kahan_add(&between_z,
                  group_share * mean_difference * mean_difference);
        kahan_add(&within_z, group_share * vg_z);

        if (group->mean_z < min_group_mean) min_group_mean = group->mean_z;
        if (group->mean_z > max_group_mean) max_group_mean = group->mean_z;

        if (!(n_eff_g > 1.0 + ANV_EPS) || !(vg_z > 0.0) ||
            !isfinite(n_eff_g) || !isfinite(vg_z)) {
            welch_eligible = 0;
            continue;
        }

        double reliability_denominator = 1.0 - 1.0 / n_eff_g;
        double s_g_sq_z = vg_z / reliability_denominator;
        if (!(s_g_sq_z > 0.0) || !isfinite(s_g_sq_z)) {
            welch_eligible = 0;
            continue;
        }
        welch_a[g] = n_eff_g / s_g_sq_z;
        if (!isfinite(welch_a[g])) {
            welch_eligible = 0;
        }
    }

    double vb_z = between_z.sum;
    double vw_z = within_z.sum;
    if (!isfinite(vb_z) || !isfinite(vw_z) || vb_z < 0.0 || vw_z < 0.0) {
        return ANV_EINVAL;
    }

    double vt_z = vb_z + vw_z;
    double n_eff = weight_total * weight_total / weight_sq_total;
    if (!isfinite(n_eff) || n_eff <= 0.0) {
        return ANV_EINVAL;
    }

    double grand_mean = acc->center + acc->unit * grand_mean_z;
    double var_between = rescale_variance(acc->unit, vb_z);
    double var_within = rescale_variance(acc->unit, vw_z);
    double var_total = var_between + var_within;

    if (!isfinite(grand_mean) || !isfinite(var_between) ||
        !isfinite(var_within) || !isfinite(var_total)) {
        return ANV_ERANGE;
    }

    out->n = acc->total_records;
    out->positive = acc->positive_records;
    out->active_groups = active_groups;
    out->n_eff = n_eff;
    out->grand_mean = grand_mean;
    out->var_total = var_total;
    out->var_between = var_between;
    out->var_within = var_within;
    out->eta_sq = (vt_z > 0.0) ? (vb_z / vt_z) : 0.0;
    if (out->eta_sq < 0.0) out->eta_sq = 0.0;
    if (out->eta_sq > 1.0) out->eta_sq = 1.0;

    if (n_eff > (double)active_groups + ANV_EPS) {
        if (vt_z == 0.0) {
            out->has_f_classic = 1;
            out->f_classic = 0.0;
            out->has_omega_sq = 1;
            out->omega_sq = 0.0;
        } else if (vw_z == 0.0 && vb_z > 0.0) {
            out->has_f_classic = 0;
            out->f_classic = 0.0;
            out->has_omega_sq = 1;
            out->omega_sq = 1.0;
        } else {
            double df_between = (double)(active_groups - 1);
            double df_within = n_eff - (double)active_groups;
            double ms_between_z = n_eff * vb_z / df_between;
            double ms_within_z = n_eff * vw_z / df_within;

            if (ms_within_z > 0.0 && isfinite(ms_within_z)) {
                double f_classic = ms_between_z / ms_within_z;
                double omega_sq =
                    (n_eff * vb_z - df_between * ms_within_z) /
                    (n_eff * vt_z + ms_within_z);

                if (isfinite(f_classic) && isfinite(omega_sq)) {
                    out->has_f_classic = 1;
                    out->f_classic = f_classic;
                    out->has_omega_sq = 1;
                    out->omega_sq = omega_sq;
                } else {
                    return ANV_ERANGE;
                }
            }
        }
    }

    if (welch_eligible) {
        kahan_sum_t a_sum = {0.0, 0.0};
        kahan_sum_t a_mu_sum = {0.0, 0.0};
        kahan_sum_t numerator_sum = {0.0, 0.0};
        kahan_sum_t lambda_terms = {0.0, 0.0};

        for (int g = 0; g < ANOVA_MAX_GROUPS; ++g) {
            if (!acc->groups[g].used) continue;
            kahan_add(&a_sum, welch_a[g]);
            kahan_add(&a_mu_sum, welch_a[g] * group_mean_z[g]);
        }

        double a_total = a_sum.sum;
        if (a_total > 0.0 && isfinite(a_total)) {
            double welch_mean = a_mu_sum.sum / a_total;

            for (int g = 0; g < ANOVA_MAX_GROUPS; ++g) {
                if (!acc->groups[g].used) continue;

                double difference = group_mean_z[g] - welch_mean;
                kahan_add(&numerator_sum,
                          welch_a[g] * difference * difference);

                double a_share = welch_a[g] / a_total;
                double balance = 1.0 - a_share;
                double denominator_df = group_n_eff[g] - 1.0;
                if (!(denominator_df > 0.0) || !isfinite(denominator_df)) {
                    welch_eligible = 0;
                    break;
                }
                kahan_add(&lambda_terms,
                          balance * balance / denominator_df);
            }

            if (welch_eligible) {
                double lambda =
                    (3.0 / ((double)active_groups * (double)active_groups - 1.0)) *
                    lambda_terms.sum;
                double denominator_factor =
                    1.0 + (2.0 * (double)(active_groups - 2) / 3.0) * lambda;
                double welch_f =
                    (numerator_sum.sum / (double)(active_groups - 1)) /
                    denominator_factor;
                double welch_df2 = 1.0 / lambda;

                if (lambda > 0.0 && isfinite(lambda) &&
                    isfinite(welch_f) && isfinite(welch_df2)) {
                    out->has_welch = 1;
                    out->welch_f = welch_f;
                    out->welch_df2 = welch_df2;
                }
            }
        }
    }

    if (vw_z > 0.0 && isfinite(min_group_mean) && isfinite(max_group_mean)) {
        double max_pairwise_g =
            (max_group_mean - min_group_mean) / sqrt(vw_z);
        if (isfinite(max_pairwise_g)) {
            out->has_max_g = 1;
            out->max_pairwise_g = max_pairwise_g;
        }
    }

    return ANV_OK;
}

static uint64_t load_le64(const unsigned char *bytes) {
    uint64_t value = 0;
    for (int i = 0; i < 8; ++i) {
        value |= (uint64_t)bytes[i] << (8 * i);
    }
    return value;
}

static double load_le_double(const unsigned char *bytes) {
    uint64_t bits = load_le64(bytes);
    double value;
    memcpy(&value, &bits, sizeof(value));
    return value;
}

int anova_audit_buffer(const double *rows, size_t n, anova_result_t *out) {
    if (rows == NULL || out == NULL || n == 0) {
        return ANV_EINVAL;
    }
    if (n > (size_t)UINT64_MAX / 3U) {
        return ANV_EINVAL;
    }

    memset(out, 0, sizeof(*out));

    double y_min = INFINITY;
    double y_max = -INFINITY;
    double weight_max = 0.0;
    int has_positive_weight = 0;

    for (size_t i = 0; i < n; ++i) {
        int rc = scan_record(rows[3 * i], rows[3 * i + 1], rows[3 * i + 2],
                            &y_min, &y_max, &weight_max,
                            &has_positive_weight);
        if (rc != ANV_OK) {
            return rc;
        }
    }

    if (!has_positive_weight) {
        return ANV_EINVAL;
    }

    audit_acc_t acc;
    memset(&acc, 0, sizeof(acc));
    initialize_scales(&acc, y_min, y_max, weight_max);

    for (size_t i = 0; i < n; ++i) {
        int group_id;
        int rc = check_record(rows[3 * i], rows[3 * i + 1],
                             rows[3 * i + 2], &group_id);
        if (rc != ANV_OK) {
            return rc;
        }
        rc = add_record(&acc, group_id, rows[3 * i + 1],
                        rows[3 * i + 2]);
        if (rc != ANV_OK) {
            return rc;
        }
    }

    return finish_audit(&acc, out);
}

int anova_audit_file(const char *path, anova_result_t *out) {
    if (path == NULL || out == NULL) {
        return ANV_EINVAL;
    }

    FILE *fp = fopen(path, "rb");
    if (fp == NULL) {
        return ANV_EOPEN;
    }

    unsigned char header[ANV_HEADER_SIZE];
    if (fread(header, 1, sizeof(header), fp) != sizeof(header)) {
        fclose(fp);
        return ANV_EINVAL;
    }
    if (memcmp(header, ANV_MAGIC_BYTES, 8) != 0) {
        fclose(fp);
        return ANV_EINVAL;
    }

    uint64_t record_count = load_le64(header + 8);
    uint64_t reserved = load_le64(header + 16);
    if (record_count == 0 || reserved != 0) {
        fclose(fp);
        return ANV_EINVAL;
    }
    if (record_count > (UINT64_MAX - ANV_HEADER_SIZE) / 24U) {
        fclose(fp);
        return ANV_EINVAL;
    }

    struct stat file_status;
    if (fstat(fileno(fp), &file_status) != 0) {
        fclose(fp);
        return ANV_EOPEN;
    }
    uint64_t expected_size = ANV_HEADER_SIZE + record_count * 24U;
    if ((uint64_t)file_status.st_size != expected_size) {
        fclose(fp);
        return ANV_EINVAL;
    }

    double y_min = INFINITY;
    double y_max = -INFINITY;
    double weight_max = 0.0;
    int has_positive_weight = 0;
    unsigned char record_bytes[24];

    for (uint64_t i = 0; i < record_count; ++i) {
        if (fread(record_bytes, 1, sizeof(record_bytes), fp) !=
            sizeof(record_bytes)) {
            fclose(fp);
            return ANV_EINVAL;
        }
        double group_value = load_le_double(record_bytes);
        double y = load_le_double(record_bytes + 8);
        double weight = load_le_double(record_bytes + 16);
        int rc = scan_record(group_value, y, weight, &y_min, &y_max,
                             &weight_max, &has_positive_weight);
        if (rc != ANV_OK) {
            fclose(fp);
            return rc;
        }
    }

    if (!has_positive_weight) {
        fclose(fp);
        return ANV_EINVAL;
    }
    if (fseek(fp, (long)ANV_HEADER_SIZE, SEEK_SET) != 0) {
        fclose(fp);
        return ANV_EINVAL;
    }

    audit_acc_t acc;
    memset(&acc, 0, sizeof(acc));
    initialize_scales(&acc, y_min, y_max, weight_max);

    for (uint64_t i = 0; i < record_count; ++i) {
        if (fread(record_bytes, 1, sizeof(record_bytes), fp) !=
            sizeof(record_bytes)) {
            fclose(fp);
            return ANV_EINVAL;
        }
        double group_value = load_le_double(record_bytes);
        double y = load_le_double(record_bytes + 8);
        double weight = load_le_double(record_bytes + 16);
        int group_id;
        int rc = check_record(group_value, y, weight, &group_id);
        if (rc != ANV_OK) {
            fclose(fp);
            return rc;
        }
        rc = add_record(&acc, group_id, y, weight);
        if (rc != ANV_OK) {
            fclose(fp);
            return rc;
        }
    }

    if (fclose(fp) != 0) {
        return ANV_EINVAL;
    }
    return finish_audit(&acc, out);
}
