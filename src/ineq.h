#ifndef INEQ_H
#define INEQ_H

#include <stddef.h>
#include <stdint.h>

#define INEQ_MAX_GROUPS 4096

typedef struct {
    uint64_t n;
    uint64_t positive;
    uint64_t active_groups;
    double mean;
    double gini;
    double theil_t;
    double theil_t_between;
    double theil_t_within;
    int has_theil_l;
    double theil_l;
    double theil_l_between;
    double theil_l_within;
    double atkinson;
    double lorenz[10];
} ineq_result_t;

int ineq_audit_buffer(const double *rows, size_t n, double epsilon, ineq_result_t *out);
int ineq_audit_file(const char *path, double epsilon, ineq_result_t *out);

#endif
