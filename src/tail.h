#pragma once
#include <stddef.h>
#include <stdint.h>
typedef struct {
    uint64_t n, positive;
    double q_low, median, q_high, trimmed_mean, winsor_std, lower_cvar, upper_cvar, winsor_skew, winsor_excess;
    int has_shape;
} tail_result_t;
int tail_audit_buffer(const double *, size_t, double, size_t, tail_result_t *);
int tail_audit_file(const char *, double, size_t, tail_result_t *);
