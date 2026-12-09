#ifndef EVT_H
#define EVT_H
#include <stddef.h>
#include <stdint.h>
typedef struct {
    uint64_t n, positive;
    double threshold, mean_excess, excess_ratio, hill, moment, pickands, return_level;
} evt_result;
int evt_audit_buffer(const double *, size_t, double, double, size_t, evt_result *);
#endif
