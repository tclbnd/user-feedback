#ifndef ANOVA_H
#define ANOVA_H

#include <stddef.h>
#include <stdint.h>

#define ANOVA_MAX_GROUPS 4096

typedef struct {
    uint64_t n;
    uint64_t positive;
    uint64_t active_groups;
    double n_eff;
    double grand_mean;
    double var_total;
    double var_between;
    double var_within;
    double eta_sq;
    int has_f_classic;
    double f_classic;
    int has_omega_sq;
    double omega_sq;
    int has_welch;
    double welch_f;
    double welch_df2;
    int has_max_g;
    double max_pairwise_g;
} anova_result_t;

int anova_audit_buffer(const double *rows, size_t n, anova_result_t *out);
int anova_audit_file(const char *path, anova_result_t *out);

#endif
