#include "calcore.h"

#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CAL_RECORD_BYTES 20u

typedef struct {
    double score;
    double weight;
    int32_t label;
} CalSample;

int cal_bins(size_t bins)
{
    return bins > 0 && bins <= CAL_MAX_BINS ? CAL_OK : CAL_BIN_CAP;
}

static uint64_t decode_le_u64(const unsigned char bytes[8])
{
    uint64_t value = 0;
    for (unsigned int i = 0; i < 8; ++i) {
        value |= (uint64_t)bytes[i] << (8u * i);
    }
    return value;
}

static double decode_le_f64(const unsigned char bytes[8])
{
    uint64_t bits = decode_le_u64(bytes);
    double value;
    memcpy(&value, &bits, sizeof(value));
    return value;
}

static int32_t decode_le_i32(const unsigned char bytes[4])
{
    uint32_t bits = 0;
    for (unsigned int i = 0; i < 4; ++i) {
        bits |= (uint32_t)bytes[i] << (8u * i);
    }
    int32_t value;
    memcpy(&value, &bits, sizeof(value));
    return value;
}

/* Numerically stable logistic quantities.  One exp() is enough for both
   the positive-class probability and the two possible true-class losses. */
static void score_quantities(double logit, double eps,
                             double *probability,
                             double *loss_for_label_one,
                             double *loss_for_label_zero)
{
    double magnitude = fabs(logit);
    double small = exp(-magnitude);
    double log_one_plus_small = log1p(small);
    double p;
    double loss_positive;
    double loss_negative;

    if (logit >= 0.0) {
        p = 1.0 / (1.0 + small);
        /* Label 1 is the correct class for a large positive logit. */
        loss_positive = log_one_plus_small;
        /* Label 0 has true-class logit -logit. */
        loss_negative = magnitude + log_one_plus_small;
    } else {
        p = small / (1.0 + small);
        /* Label 0 is the correct class for a large negative logit. */
        loss_negative = log_one_plus_small;
        /* Label 1 has true-class logit logit (negative and wrong). */
        loss_positive = magnitude + log_one_plus_small;
    }

    if (eps > 0.0) {
        double floor_loss = -log(eps);
        if (loss_positive > floor_loss) {
            loss_positive = floor_loss;
        }
        if (loss_negative > floor_loss) {
            loss_negative = floor_loss;
        }
    }

    *probability = p;
    *loss_for_label_one = loss_positive;
    *loss_for_label_zero = loss_negative;
}

void cal_point(double logit, int32_t label, double eps, struct CalPoint *out)
{
    if (!out) {
        return;
    }

    double p;
    double loss_one;
    double loss_zero;
    score_quantities(logit, eps, &p, &loss_one, &loss_zero);

    double residual = p - (double)label;
    out->probability = p;
    out->squared_error = residual * residual;
    out->loss = (label == 0) ? loss_zero : loss_one;
}

static int compare_scores(const void *left, const void *right)
{
    const CalSample *a = (const CalSample *)left;
    const CalSample *b = (const CalSample *)right;

    if (a->score < b->score) {
        return -1;
    }
    if (a->score > b->score) {
        return 1;
    }
    return 0;
}

int cal_evaluate_file(const char *path, size_t bins, size_t shards,
                      double eps, struct CalResult *out)
{
    int status = CAL_OK;
    FILE *stream = NULL;
    CalSample *samples = NULL;
    long double *width_forecast = NULL;
    long double *width_observed = NULL;
    long double *frequency_forecast = NULL;
    long double *frequency_observed = NULL;
    size_t count = 0;
    size_t capacity = 0;
    uint64_t rows = 0;
    unsigned char record[CAL_RECORD_BYTES];

    (void)shards;  /* Sharding is an execution detail; reduction is canonical. */

    if (!path || !out) {
        return CAL_FORMAT;
    }
    status = cal_bins(bins);
    if (status != CAL_OK) {
        return status;
    }

    stream = fopen(path, "rb");
    if (!stream) {
        return CAL_IO;
    }

    for (;;) {
        size_t got = fread(record, 1, sizeof(record), stream);
        if (got == 0) {
            break;
        }
        if (got != sizeof(record)) {
            status = CAL_FORMAT;
            goto cleanup;
        }
        ++rows;

        double score = decode_le_f64(record);
        int32_t label = decode_le_i32(record + 8);
        double weight = decode_le_f64(record + 12);

        if (!isfinite(score) || (label != 0 && label != 1) ||
            !isfinite(weight) || weight < 0.0) {
            status = CAL_FORMAT;
            goto cleanup;
        }

        /* Zero-weight rows remain in rows, but do not affect statistics. */
        if (weight == 0.0) {
            continue;
        }

        if (count == capacity) {
            size_t next_capacity = (capacity == 0) ? 4096 : capacity * 2;
            if (next_capacity < capacity ||
                next_capacity > SIZE_MAX / sizeof(CalSample)) {
                status = CAL_MEMORY;
                goto cleanup;
            }
            CalSample *grown = realloc(samples,
                                       next_capacity * sizeof(CalSample));
            if (!grown) {
                status = CAL_MEMORY;
                goto cleanup;
            }
            samples = grown;
            capacity = next_capacity;
        }

        samples[count].score = score;
        samples[count].weight = weight;
        samples[count].label = label;
        ++count;
    }

    if (ferror(stream)) {
        status = CAL_IO;
        goto cleanup;
    }
    if (count == 0) {
        status = CAL_WEIGHT;
        goto cleanup;
    }

    qsort(samples, count, sizeof(CalSample), compare_scores);

    width_forecast = calloc(bins, sizeof(*width_forecast));
    width_observed = calloc(bins, sizeof(*width_observed));
    frequency_forecast = calloc(bins, sizeof(*frequency_forecast));
    frequency_observed = calloc(bins, sizeof(*frequency_observed));
    if (!width_forecast || !width_observed ||
        !frequency_forecast || !frequency_observed) {
        status = CAL_MEMORY;
        goto cleanup;
    }

    long double total_weight = 0.0L;
    long double positive_weight = 0.0L;
    long double negative_weight = 0.0L;
    for (size_t i = 0; i < count; ++i) {
        long double weight = (long double)samples[i].weight;
        total_weight += weight;
        if (samples[i].label == 1) {
            positive_weight += weight;
        } else {
            negative_weight += weight;
        }
    }

    long double brier_sum = 0.0L;
    long double log_loss_sum = 0.0L;
    long double cumulative_frequency = 0.0L;

    /* Ascending score groups: weighted Brier/log loss and both calibration
       binning schemes.  Equal scores are one atomic group. */
    size_t begin = 0;
    while (begin < count) {
        size_t end = begin + 1;
        double score = samples[begin].score;
        while (end < count && samples[end].score == score) {
            ++end;
        }

        double probability;
        double loss_one;
        double loss_zero;
        score_quantities(score, eps, &probability, &loss_one, &loss_zero);

        long double group_weight = 0.0L;
        long double group_positive = 0.0L;
        long double group_negative = 0.0L;
        for (size_t i = begin; i < end; ++i) {
            long double weight = (long double)samples[i].weight;
            group_weight += weight;
            if (samples[i].label == 1) {
                group_positive += weight;
            } else {
                group_negative += weight;
            }
        }

        long double p = (long double)probability;
        long double one_minus_p = 1.0L - p;
        brier_sum += group_positive * one_minus_p * one_minus_p;
        brier_sum += group_negative * p * p;
        log_loss_sum += group_positive * (long double)loss_one;
        log_loss_sum += group_negative * (long double)loss_zero;

        size_t width_bucket = (size_t)floor(probability * (double)bins);
        if (width_bucket >= bins) {
            width_bucket = bins - 1;
        }
        width_forecast[width_bucket] += group_weight * p;
        width_observed[width_bucket] += group_positive;

        size_t frequency_bucket = (size_t)floorl(
            cumulative_frequency * (long double)bins / total_weight);
        if (frequency_bucket >= bins) {
            frequency_bucket = bins - 1;
        }
        frequency_forecast[frequency_bucket] += group_weight * p;
        frequency_observed[frequency_bucket] += group_positive;

        cumulative_frequency += group_weight;
        begin = end;
    }

    long double width_error_sum = 0.0L;
    long double frequency_error_sum = 0.0L;
    for (size_t b = 0; b < bins; ++b) {
        width_error_sum += fabsl(width_forecast[b] - width_observed[b]);
        frequency_error_sum +=
            fabsl(frequency_forecast[b] - frequency_observed[b]);
    }

    /* Descending score groups build the ROC and PR polylines.  Tied scores
       enter each curve as one point; trapezoidal integration gives tied
       positive/negative pairs their standard half credit. */
    long double roc_numerator = 0.0L;
    long double pr_numerator = 0.0L;
    long double tp = 0.0L;
    long double fp = 0.0L;
    long double previous_precision = 1.0L;

    size_t end = count;
    while (end > 0) {
        size_t group_end = end;
        double score = samples[end - 1].score;
        size_t group_begin = group_end;
        while (group_begin > 0 && samples[group_begin - 1].score == score) {
            --group_begin;
        }

        long double group_positive = 0.0L;
        long double group_negative = 0.0L;
        for (size_t i = group_begin; i < group_end; ++i) {
            long double weight = (long double)samples[i].weight;
            if (samples[i].label == 1) {
                group_positive += weight;
            } else {
                group_negative += weight;
            }
        }

        roc_numerator += group_negative * (2.0L * tp + group_positive);

        long double tp_after = tp + group_positive;
        long double fp_after = fp + group_negative;
        long double precision_after =
            tp_after / (tp_after + fp_after);
        pr_numerator += group_positive *
            (previous_precision + precision_after) / 2.0L;
        previous_precision = precision_after;

        tp = tp_after;
        fp = fp_after;
        end = group_begin;
    }

    out->rows = rows;
    out->brier = (double)(brier_sum / total_weight);
    out->log_loss = (double)(log_loss_sum / total_weight);
    out->ece_width = (double)(width_error_sum / total_weight);
    out->ece_frequency = (double)(frequency_error_sum / total_weight);

    if (positive_weight > 0.0L && negative_weight > 0.0L) {
        double roc_auc = (double)(roc_numerator /
                                  (2.0L * positive_weight * negative_weight));
        if (roc_auc < 0.0) {
            roc_auc = 0.0;
        } else if (roc_auc > 1.0) {
            roc_auc = 1.0;
        }
        out->roc_auc = roc_auc;
    } else {
        out->roc_auc = NAN;
    }

    if (positive_weight > 0.0L) {
        double pr_auc = (double)(pr_numerator / positive_weight);
        if (pr_auc < 0.0) {
            pr_auc = 0.0;
        } else if (pr_auc > 1.0) {
            pr_auc = 1.0;
        }
        out->pr_auc = pr_auc;
    } else {
        out->pr_auc = NAN;
    }

    status = CAL_OK;

cleanup:
    if (stream) {
        fclose(stream);
    }
    free(samples);
    free(width_forecast);
    free(width_observed);
    free(frequency_forecast);
    free(frequency_observed);
    return status;
}
