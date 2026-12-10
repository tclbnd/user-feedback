#include "survcore.h"

#include <float.h>
#include <math.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    double time;
    int32_t event;
    int32_t group;
    double weight;
} RawRecord;

_Static_assert(sizeof(RawRecord) == 24, "binary record must be 24 bytes");
_Static_assert(offsetof(RawRecord, time) == 0, "time offset");
_Static_assert(offsetof(RawRecord, event) == 8, "event offset");
_Static_assert(offsetof(RawRecord, group) == 12, "group offset");
_Static_assert(offsetof(RawRecord, weight) == 16, "weight offset");

typedef struct {
    double time;
    double log_survival;
    double greenwood;
} Milestone;

typedef struct {
    int32_t group;
    double risk;
    double log_survival;
    double greenwood;
    double greenwood_comp;
    Milestone *events;
    size_t event_count;
    size_t event_capacity;
} GroupState;

typedef struct {
    char *data;
    size_t length;
    size_t capacity;
    int out_of_memory;
} JsonBuffer;

int surv_limits(size_t groups, size_t queries) {
    /* The report no longer has the artificial four-group / sixteen-query cap. */
    (void)groups;
    (void)queries;
    return SURV_OK;
}

double surv_tick(double time) {
    /* Preserve the exact double timeline; rounding here changed ordering. */
    return time;
}

double surv_advance(Curve *curve, double time, double risk, double observed) {
    if (time > curve->time) {
        curve->area += (time - curve->time) * curve->survival;
        curve->time = time;
    }
    if (observed > 0.0 && risk > 0.0) {
        double factor = 1.0 - observed / risk;
        if (!isfinite(factor) || factor < 0.0) {
            factor = 0.0;
        } else if (factor > 1.0) {
            factor = 1.0;
        }
        curve->survival *= factor;
        if (!isfinite(curve->survival) || curve->survival < 0.0) {
            curve->survival = 0.0;
        }
        if (risk > observed) {
            double denominator = risk * (risk - observed);
            if (denominator > 0.0 && isfinite(denominator)) {
                curve->greenwood += observed / denominator;
            }
        }
    }
    double stderr_value = curve->survival * sqrt(curve->greenwood);
    if (!isfinite(stderr_value) || stderr_value < 0.0) {
        return 0.0;
    }
    return stderr_value;
}

double surv_joint(double adjustment, double probability, double other, int same) {
    return adjustment * probability * ((double)same - other);
}

static int compare_int32(const void *left, const void *right) {
    int32_t x = *(const int32_t *)left;
    int32_t y = *(const int32_t *)right;
    return (x > y) - (x < y);
}

static int compare_records(const void *left, const void *right) {
    const RawRecord *x = (const RawRecord *)left;
    const RawRecord *y = (const RawRecord *)right;

    if (x->time < y->time) return -1;
    if (x->time > y->time) return 1;
    if (x->group < y->group) return -1;
    if (x->group > y->group) return 1;
    /* At one timestamp the event batch is evaluated before censoring.  The
       aggregate calculation does not depend on this order, but a total order
       makes sorting and floating-point summation reproducible. */
    if (x->event > y->event) return -1;
    if (x->event < y->event) return 1;
    if (x->weight < y->weight) return -1;
    if (x->weight > y->weight) return 1;

    int raw = memcmp(x, y, sizeof(RawRecord));
    return (raw > 0) - (raw < 0);
}

#if defined(__BYTE_ORDER__) && __BYTE_ORDER__ == __ORDER_BIG_ENDIAN__
static double byteswap_double(double value) {
    uint64_t bits;
    memcpy(&bits, &value, sizeof(bits));
    bits = __builtin_bswap64(bits);
    memcpy(&value, &bits, sizeof(value));
    return value;
}

static int32_t byteswap_int32(int32_t value) {
    uint32_t bits;
    memcpy(&bits, &value, sizeof(bits));
    bits = __builtin_bswap32(bits);
    memcpy(&value, &bits, sizeof(value));
    return value;
}

static void swap_record_endian(RawRecord *record) {
    record->time = byteswap_double(record->time);
    record->weight = byteswap_double(record->weight);
    record->event = byteswap_int32(record->event);
    record->group = byteswap_int32(record->group);
}
#endif

static int json_reserve(JsonBuffer *buffer, size_t additional) {
    if (buffer->out_of_memory) return -1;
    if (additional > SIZE_MAX - buffer->length) {
        buffer->out_of_memory = 1;
        return -1;
    }
    size_t required = buffer->length + additional;
    if (required <= buffer->capacity) return 0;

    size_t capacity = buffer->capacity ? buffer->capacity : 4096;
    while (capacity < required) {
        if (capacity > SIZE_MAX / 2) {
            capacity = required;
            break;
        }
        capacity *= 2;
    }
    char *memory = realloc(buffer->data, capacity);
    if (memory == NULL) {
        buffer->out_of_memory = 1;
        return -1;
    }
    buffer->data = memory;
    buffer->capacity = capacity;
    return 0;
}

static int json_puts(JsonBuffer *buffer, const char *text) {
    size_t length = strlen(text);
    if (json_reserve(buffer, length) != 0) return -1;
    memcpy(buffer->data + buffer->length, text, length);
    buffer->length += length;
    return 0;
}

static int json_printf(JsonBuffer *buffer, const char *format, ...) {
    va_list arguments;
    va_start(arguments, format);
    int needed = vsnprintf(NULL, 0, format, arguments);
    va_end(arguments);
    if (needed < 0) return -1;

    size_t length = (size_t)needed;
    if (json_reserve(buffer, length) != 0) return -1;

    va_start(arguments, format);
    int written = vsnprintf(buffer->data + buffer->length,
                            buffer->capacity - buffer->length, format, arguments);
    va_end(arguments);
    if (written < 0 || (size_t)written != length) return -1;
    buffer->length += length;
    return 0;
}

static int json_append_double(JsonBuffer *buffer, double value) {
    if (!isfinite(value)) return json_puts(buffer, "0.0");
    return json_printf(buffer, "%.17g", value);
}

static size_t upper_bound_time(const Milestone *events, size_t count, double time) {
    size_t low = 0;
    size_t high = count;
    while (low < high) {
        size_t middle = low + (high - low) / 2;
        if (events[middle].time <= time) {
            low = middle + 1;
        } else {
            high = middle;
        }
    }
    return low;
}

static void kahan_add(double *sum, double *compensation, double value) {
    double corrected = value - *compensation;
    double next = *sum + corrected;
    *compensation = (next - *sum) - corrected;
    *sum = next;
}

static double clamp_unit(double value) {
    if (!isfinite(value) || value < 0.0) return 0.0;
    if (value > 1.0) return 1.0;
    return value;
}

static double group_rmst(const GroupState *group, double origin, double tau) {
    if (!(tau > origin)) return 0.0;

    size_t index = upper_bound_time(group->events, group->event_count, origin);
    double current_time = origin;
    double current_survival = 1.0;
    if (index > 0) {
        double log_survival = group->events[index - 1].log_survival;
        current_survival = isfinite(log_survival) ? exp(log_survival) : 0.0;
        current_survival = clamp_unit(current_survival);
    }

    double area = 0.0;
    double compensation = 0.0;
    for (; index < group->event_count; ++index) {
        double event_time = group->events[index].time;
        if (event_time >= tau) break;
        if (event_time <= current_time) continue;

        double width = event_time - current_time;
        kahan_add(&area, &compensation, width * current_survival);
        current_time = event_time;
        current_survival = clamp_unit(exp(group->events[index].log_survival));
    }

    double final_width = tau - current_time;
    if (final_width > 0.0) {
        kahan_add(&area, &compensation, final_width * current_survival);
    }
    if (!isfinite(area) || area < 0.0) return DBL_MAX;
    return area;
}

static int milestone_push(GroupState *group, double time,
                          double log_survival, double greenwood) {
    if (group->event_count == group->event_capacity) {
        size_t capacity = group->event_capacity ? group->event_capacity * 2 : 16;
        if (capacity < group->event_capacity) return -1;
        Milestone *events = realloc(group->events, capacity * sizeof(Milestone));
        if (events == NULL) return -1;
        group->events = events;
        group->event_capacity = capacity;
    }
    group->events[group->event_count++] = (Milestone){time, log_survival, greenwood};
    return 0;
}

/*
 * Equivalent to the deterministic upper-triangular elimination used by the
 * report's rank statistic.  Covariance is singular because score contributions
 * sum to zero; each successful pivot contributes one effective degree.
 */
static void rank_statistic(size_t group_count, double *scores,
                           double *covariance, double *chi2, int *degrees) {
    for (size_t i = 0; i < group_count * group_count; ++i) {
        covariance[i] = -covariance[i];
    }

    double statistic = 0.0;
    int effective_degrees = 0;

    for (size_t i = 0; i < group_count; ++i) {
        double degree = 0.0;
        for (size_t j = i + 1; j < group_count; ++j) {
            degree += covariance[i * group_count + j];
        }
        if (!(degree > 0.0) || !isfinite(degree)) continue;

        ++effective_degrees;
        double score_i = scores[i];
        statistic += score_i * score_i / degree;

        for (size_t j = i + 1; j < group_count; ++j) {
            double share = covariance[i * group_count + j] / degree;
            scores[j] += share * score_i;
            for (size_t k = j + 1; k < group_count; ++k) {
                covariance[j * group_count + k] +=
                    share * covariance[i * group_count + k];
            }
        }
    }

    if (!isfinite(statistic) || statistic < 0.0) statistic = 0.0;
    *chi2 = statistic;
    *degrees = effective_degrees;
}

static int run_analysis(RawRecord *records, size_t record_count,
                        const double *query_times, size_t query_count,
                        double origin, double tau, size_t shards,
                        char **out_json, size_t *out_length) {
    (void)shards;

    int result = SURV_OK;
    int32_t *group_ids = NULL;
    int *group_index = NULL;
    GroupState *groups = NULL;
    double *scores = NULL;
    double *event_weights = NULL;
    double *batch_weights = NULL;
    int *seen = NULL;
    size_t *touched = NULL;
    double *covariance = NULL;
    double *query_survival = NULL;
    double *query_log = NULL;
    double *query_stderr = NULL;
    unsigned char *query_null_log = NULL;
    JsonBuffer json = {0};

    if (out_json == NULL || out_length == NULL) return SURV_SPEC;
    *out_json = NULL;
    *out_length = 0;
    if (record_count == 0 || (query_count > 0 && query_times == NULL)) {
        result = SURV_DATA;
        goto cleanup;
    }
    if (!isfinite(origin) || !isfinite(tau) || origin > tau) {
        result = SURV_SPEC;
        goto cleanup;
    }
    for (size_t i = 0; i < query_count; ++i) {
        if (!isfinite(query_times[i])) {
            result = SURV_SPEC;
            goto cleanup;
        }
    }

#if defined(__BYTE_ORDER__) && __BYTE_ORDER__ == __ORDER_BIG_ENDIAN__
    for (size_t i = 0; i < record_count; ++i) swap_record_endian(&records[i]);
#endif

    group_ids = malloc(record_count * sizeof(int32_t));
    if (group_ids == NULL) {
        result = SURV_RESOURCE;
        goto cleanup;
    }

    double raw_weight_sum = 0.0;
    double weight_compensation = 0.0;
    for (size_t i = 0; i < record_count; ++i) {
        RawRecord *record = &records[i];
        if (!isfinite(record->time) ||
            (record->event != 0 && record->event != 1) ||
            !isfinite(record->weight) || record->weight <= 0.0) {
            result = SURV_DATA;
            goto cleanup;
        }
        group_ids[i] = record->group;

        double corrected = record->weight - weight_compensation;
        double next_sum = raw_weight_sum + corrected;
        weight_compensation = (next_sum - raw_weight_sum) - corrected;
        raw_weight_sum = next_sum;
    }

    qsort(group_ids, record_count, sizeof(int32_t), compare_int32);
    size_t group_count = 0;
    for (size_t i = 0; i < record_count; ++i) {
        if (group_count == 0 || group_ids[group_count - 1] != group_ids[i]) {
            group_ids[group_count++] = group_ids[i];
        }
    }

    qsort(records, record_count, sizeof(RawRecord), compare_records);

    /*
     * Put every input on the same weight scale: normalized weights sum to the
     * original number of records.  Multiplying every source weight by one
     * constant therefore leaves all reported quantities unchanged.
     */
    double weight_scale = (double)record_count / raw_weight_sum;
    if (!isfinite(weight_scale) || weight_scale <= 0.0) {
        result = SURV_RESOURCE;
        goto cleanup;
    }
    for (size_t i = 0; i < record_count; ++i) {
        records[i].weight *= weight_scale;
    }

    groups = calloc(group_count, sizeof(GroupState));
    group_index = malloc(record_count * sizeof(int));
    scores = calloc(group_count, sizeof(double));
    event_weights = calloc(group_count, sizeof(double));
    batch_weights = calloc(group_count, sizeof(double));
    seen = calloc(group_count, sizeof(int));
    touched = malloc(group_count * sizeof(size_t));
    if (groups == NULL || group_index == NULL || scores == NULL ||
        event_weights == NULL || batch_weights == NULL || seen == NULL ||
        touched == NULL) {
        result = SURV_RESOURCE;
        goto cleanup;
    }
    if (group_count > SIZE_MAX / sizeof(double)) {
        result = SURV_RESOURCE;
        goto cleanup;
    }
    covariance = calloc(group_count, group_count * sizeof(double));
    if (covariance == NULL) {
        result = SURV_RESOURCE;
        goto cleanup;
    }

    for (size_t g = 0; g < group_count; ++g) {
        groups[g].group = group_ids[g];
        groups[g].log_survival = 0.0;
    }
    for (size_t i = 0; i < record_count; ++i) {
        int32_t key = records[i].group;
        int32_t *found = bsearch(&key, group_ids, group_count,
                                 sizeof(int32_t), compare_int32);
        if (found == NULL) {
            result = SURV_DATA;
            goto cleanup;
        }
        group_index[i] = (int)(found - group_ids);
    }

    double total_risk = 0.0;
    for (size_t i = 0; i < record_count; ++i) {
        int g = group_index[i];
        groups[g].risk += records[i].weight;
    }
    for (size_t g = 0; g < group_count; ++g) {
        total_risk += groups[g].risk;
    }

    size_t i = 0;
    while (i < record_count) {
        double time = records[i].time;
        size_t j = i;
        size_t touched_count = 0;
        double batch_weight_total = 0.0;
        double event_weight_total = 0.0;

        while (j < record_count && records[j].time == time) {
            int g = group_index[j];
            double weight = records[j].weight;
            if (!seen[g]) {
                seen[g] = 1;
                touched[touched_count++] = (size_t)g;
            }
            batch_weights[g] += weight;
            if (records[j].event == 1) {
                event_weights[g] += weight;
            }
            ++j;
        }

        for (size_t k = 0; k < touched_count; ++k) {
            size_t g = touched[k];
            batch_weight_total += batch_weights[g];
            event_weight_total += event_weights[g];
        }

        double risk_total = total_risk;
        if (event_weight_total > 0.0 && risk_total > 0.0) {
            double event_total = event_weight_total;
            if (event_total > risk_total) event_total = risk_total;
            double remaining_total = risk_total - event_total;
            double adjustment = 0.0;
            if (risk_total > 1.0 && remaining_total > 0.0 &&
                isfinite(remaining_total)) {
                adjustment = event_total * remaining_total / (risk_total - 1.0);
            }
            if (!isfinite(adjustment) || adjustment < 0.0) adjustment = 0.0;

            for (size_t g = 0; g < group_count; ++g) {
                double probability_g = groups[g].risk / risk_total;
                scores[g] += event_weights[g] - event_total * probability_g;

                if (adjustment != 0.0) {
                    double *row = covariance + g * group_count;
                    for (size_t h = 0; h < group_count; ++h) {
                        double probability_h = groups[h].risk / risk_total;
                        double indicator = (g == h) ? 1.0 : 0.0;
                        row[h] += adjustment * probability_g *
                                  (indicator - probability_h);
                    }
                }
            }
        }

        for (size_t k = 0; k < touched_count; ++k) {
            size_t g = touched[k];
            GroupState *group = &groups[g];
            double risk = group->risk;
            double event_weight = event_weights[g];

            if (event_weight > 0.0 && risk > 0.0) {
                double risk_after_events = risk - event_weight;
                double new_log_survival;
                if (!(risk_after_events > 0.0)) {
                    new_log_survival = -INFINITY;
                } else {
                    /*
                     * log(Y-D)-log(Y) is stable when D is close to Y; using
                     * 1-D/Y first could round the factor to zero too early.
                     */
                    double log_factor = log(risk_after_events) - log(risk);
                    new_log_survival = group->log_survival + log_factor;
                    if (!isfinite(new_log_survival)) {
                        new_log_survival = -INFINITY;
                    }
                }

                if (risk_after_events > 0.0) {
                    double denominator = risk * risk_after_events;
                    if (denominator > 0.0 && isfinite(denominator)) {
                        double term = event_weight / denominator;
                        kahan_add(&group->greenwood,
                                  &group->greenwood_comp, term);
                    }
                }

                if (milestone_push(group, time, new_log_survival,
                                   group->greenwood) != 0) {
                    result = SURV_RESOURCE;
                    goto cleanup;
                }
                group->log_survival = new_log_survival;
            }

            group->risk -= batch_weights[g];
            event_weights[g] = 0.0;
            batch_weights[g] = 0.0;
            seen[g] = 0;
        }

        total_risk -= batch_weight_total;
        i = j;
    }

    double chi2 = 0.0;
    int logrank_df = 0;
    rank_statistic(group_count, scores, covariance, &chi2, &logrank_df);

    query_survival = malloc(query_count ? query_count * sizeof(double) : 1);
    query_log = malloc(query_count ? query_count * sizeof(double) : 1);
    query_stderr = malloc(query_count ? query_count * sizeof(double) : 1);
    query_null_log = malloc(query_count ? query_count : 1);
    if (query_survival == NULL || query_log == NULL ||
        query_stderr == NULL || query_null_log == NULL) {
        result = SURV_RESOURCE;
        goto cleanup;
    }

    if (json_puts(&json, "{\"rows\":") != 0 ||
        json_printf(&json, "%zu", record_count) != 0 ||
        json_puts(&json, ",\"groups\":[") != 0) {
        result = SURV_RESOURCE;
        goto cleanup;
    }

    for (size_t g = 0; g < group_count; ++g) {
        GroupState *group = &groups[g];
        if (g != 0 && json_puts(&json, ",") != 0) {
            result = SURV_RESOURCE;
            goto cleanup;
        }
        if (json_printf(&json, "{\"group\":%d,\"survival\":[",
                        group->group) != 0) {
            result = SURV_RESOURCE;
            goto cleanup;
        }

        for (size_t q = 0; q < query_count; ++q) {
            size_t index = upper_bound_time(group->events,
                                            group->event_count,
                                            query_times[q]);
            double survival = 1.0;
            double log_survival = 0.0;
            double stderr_value = 0.0;
            unsigned char null_log = 0;

            if (index > 0) {
                Milestone milestone = group->events[index - 1];
                if (isfinite(milestone.log_survival)) {
                    log_survival = milestone.log_survival;
                    survival = exp(log_survival);
                    survival = clamp_unit(survival);
                } else {
                    log_survival = -INFINITY;
                    survival = 0.0;
                    null_log = 1;
                }
                if (survival == 0.0) null_log = 1;
                double greenwood = milestone.greenwood;
                if (survival > 0.0 && isfinite(log_survival) &&
                    greenwood > 0.0 && isfinite(greenwood)) {
                    /* S * sqrt(G), evaluated in log space to avoid overflow. */
                    double log_stderr =
                        log_survival + 0.5 * log(greenwood);
                    if (log_stderr > log(DBL_MAX)) {
                        stderr_value = DBL_MAX;
                    } else if (log_stderr < -745.0) {
                        stderr_value = 0.0;
                    } else {
                        stderr_value = exp(log_stderr);
                    }
                } else {
                    stderr_value = survival * sqrt(greenwood);
                }
                if (!isfinite(stderr_value) || stderr_value < 0.0) {
                    stderr_value = 0.0;
                } else if (stderr_value > DBL_MAX) {
                    stderr_value = DBL_MAX;
                }
            }

            query_survival[q] = survival;
            query_log[q] = log_survival;
            query_stderr[q] = stderr_value;
            query_null_log[q] = null_log;

            if (q != 0 && json_puts(&json, ",") != 0) {
                result = SURV_RESOURCE;
                goto cleanup;
            }
            if (json_append_double(&json, survival) != 0) {
                result = SURV_RESOURCE;
                goto cleanup;
            }
        }

        if (json_puts(&json, "],\"log_survival\":[") != 0) {
            result = SURV_RESOURCE;
            goto cleanup;
        }
        for (size_t q = 0; q < query_count; ++q) {
            if (q != 0 && json_puts(&json, ",") != 0) {
                result = SURV_RESOURCE;
                goto cleanup;
            }
            if (query_null_log[q]) {
                if (json_puts(&json, "null") != 0) {
                    result = SURV_RESOURCE;
                    goto cleanup;
                }
            } else if (json_append_double(&json, query_log[q]) != 0) {
                result = SURV_RESOURCE;
                goto cleanup;
            }
        }

        if (json_puts(&json, "],\"stderr\":[") != 0) {
            result = SURV_RESOURCE;
            goto cleanup;
        }
        for (size_t q = 0; q < query_count; ++q) {
            if (q != 0 && json_puts(&json, ",") != 0) {
                result = SURV_RESOURCE;
                goto cleanup;
            }
            if (json_append_double(&json, query_stderr[q]) != 0) {
                result = SURV_RESOURCE;
                goto cleanup;
            }
        }

        double rmst = group_rmst(group, origin, tau);
        if (json_printf(&json, "],\"rmst\":%.17g}", rmst) != 0) {
            result = SURV_RESOURCE;
            goto cleanup;
        }
    }

    if (json_printf(&json, "],\"logrank\":{\"chi2\":%.17g,\"df\":%d}}",
                    chi2, logrank_df) != 0) {
        result = SURV_RESOURCE;
        goto cleanup;
    }

    if (json_reserve(&json, 1) != 0) {
        result = SURV_RESOURCE;
        goto cleanup;
    }
    json.data[json.length] = '\0';
    *out_json = json.data;
    *out_length = json.length;
    json.data = NULL;

cleanup:
    free(records);
    free(group_ids);
    free(group_index);
    if (groups != NULL) {
        for (size_t g = 0; g < group_count; ++g) {
            free(groups[g].events);
        }
        free(groups);
    }
    free(scores);
    free(event_weights);
    free(batch_weights);
    free(seen);
    free(touched);
    free(covariance);
    free(query_survival);
    free(query_log);
    free(query_stderr);
    free(query_null_log);
    if (result != SURV_OK) free(json.data);
    return result;
}

int surv_analyze_buffer(const unsigned char *data, size_t data_size,
                        const double *times, size_t query_count,
                        double origin, double tau, size_t shards,
                        char **out_json, size_t *out_length) {
    if (data == NULL || data_size == 0 || data_size % sizeof(RawRecord) != 0) {
        return SURV_DATA;
    }
    size_t record_count = data_size / sizeof(RawRecord);
    RawRecord *records = malloc(record_count * sizeof(RawRecord));
    if (records == NULL) return SURV_RESOURCE;
    memcpy(records, data, data_size);
    return run_analysis(records, record_count, times, query_count,
                        origin, tau, shards, out_json, out_length);
}

int surv_analyze_file(const char *path,
                      const double *times, size_t query_count,
                      double origin, double tau, size_t shards,
                      char **out_json, size_t *out_length) {
    if (path == NULL || out_json == NULL || out_length == NULL) {
        return SURV_SPEC;
    }

    FILE *stream = fopen(path, "rb");
    if (stream == NULL) return SURV_DATA;

    if (fseek(stream, 0, SEEK_END) != 0) {
        fclose(stream);
        return SURV_DATA;
    }
    long file_size_long = ftell(stream);
    if (file_size_long < 0) {
        fclose(stream);
        return SURV_DATA;
    }
    if (fseek(stream, 0, SEEK_SET) != 0) {
        fclose(stream);
        return SURV_DATA;
    }

    size_t file_size = (size_t)file_size_long;
    if (file_size == 0 || file_size % sizeof(RawRecord) != 0) {
        fclose(stream);
        return SURV_DATA;
    }

    size_t record_count = file_size / sizeof(RawRecord);
    RawRecord *records = malloc(record_count * sizeof(RawRecord));
    if (records == NULL) {
        fclose(stream);
        return SURV_RESOURCE;
    }

    size_t read_count = fread(records, sizeof(RawRecord), record_count, stream);
    if (fclose(stream) != 0 || read_count != record_count) {
        free(records);
        return SURV_DATA;
    }

    return run_analysis(records, record_count, times, query_count,
                        origin, tau, shards, out_json, out_length);
}

void surv_free_json(char *json) {
    free(json);
}
