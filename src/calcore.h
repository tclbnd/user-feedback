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

/* The CLI requirement is at least 256 bins.  Keep a generous but bounded
   allocation ceiling so an enormous requested bin count cannot exhaust the
   process before validation. */
#define CAL_MAX_BINS 65536u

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

/* Evaluate a packed <double logit, int32 label, double weight> file.
   shards is accepted for CLI compatibility; reduction is always performed
   over the complete canonical dataset so shard count cannot change results. */
int cal_evaluate_file(const char *path, size_t bins, size_t shards,
                      double eps, struct CalResult *out);

#endif
