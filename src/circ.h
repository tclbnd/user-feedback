#pragma once
#include <stddef.h>
#include <stdint.h>
typedef struct {
    uint64_t n, positive;
    int has_mean;
    double R_bar, mean_angle, V, s_circ, R2_bar, skewness, kurtosis;
} circ_result;
int circ_audit_buffer(const double *, size_t, double, size_t, circ_result *);
int circ_audit_file(const char *, double, size_t, circ_result *);
