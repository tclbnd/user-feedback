#ifndef CALCORE_H
#define CALCORE_H

#include <stddef.h>
#include <stdint.h>

enum CalStatus {
    CAL_OK,
    CAL_BIN_CAP,
    CAL_IO,
    CAL_FORMAT,
    CAL_WEIGHT,
    CAL_MEMORY
};

struct CalResult {
    uint64_t rows;
    double brier;
    double log_loss;
    double ece_width;
    double ece_frequency;
    double roc_auc;
    double pr_auc;
};

struct CalPoint {
    double probability;
    double squared_error;
    double loss;
};

int cal_bins(size_t bins);
void cal_point(double logit, int32_t label, double eps, struct CalPoint *out);

#endif
