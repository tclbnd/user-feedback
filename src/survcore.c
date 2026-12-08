#include "survcore.h"

#include <float.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    double time;
    int32_t event;
    int32_t group;
    double weight;
} Record;

_Static_assert(sizeof(Record) == 24, "binary record layout must be 24 bytes");

typedef struct {
    double time;
    size_t index;
} QueryOrder;

static int compare_i32(const void *left, const void *right) {
    int32_t a = *(const int32_t *)left;
    int32_t b = *(const int32_t *)right;
    return (a > b) - (a < b);
}

static int compare_records(const void *left, const void *right) {
    const Record *a = (const Record *)left;
    const Record *b = (const Record *)right;

    if (a->time < b->time) return -1;
    if (a->time > b->time) return 1;
    if (a->group < b->group) return -1;
    if (a->group > b->group) return 1;
    if (a->event != b->event) return b->event - a->event;
    if (a->weight < b->weight) return -1;
    if (a->weight > b->weight) return 1;
    return 0;
}

static int compare_queries(const void *left, const void *right) {
    const QueryOrder *a = (const QueryOrder *)left;
    const QueryOrder *b = (const QueryOrder *)right;
    if (a->time < b->time) return -1;
    if (a->time > b->time) return 1;
    if (a->index < b->index) return -1;
    if (a->index > b->index) return 1;
    return 0;
}

static void swap_records(Record *a, Record *b) {
    Record temporary = *a;
    *a = *b;
    *b = temporary;
}

static void insertion_sort_records(Record *base, size_t count) {
    for (size_t i = 1; i < count; ++i) {
        Record key = base[i];
        size_t j = i;
        while (j > 0 && compare_records(&key, &base[j - 1]) < 0) {
            base[j] = base[j - 1];
            --j;
        }
        base[j] = key;
    }
}

static void sift_record_down(Record *base, size_t root, size_t count) {
    while (root < count) {
        size_t child = root * 2 + 1;
        if (child >= count) break;
        if (child + 1 < count &&
            compare_records(&base[child], &base[child + 1]) < 0) {
            ++child;
        }
        if (compare_records(&base[root], &base[child]) >= 0) break;
        swap_records(&base[root], &base[child]);
        root = child;
    }
}

static void heap_sort_records(Record *base, size_t count) {
    if (count < 2) return;
    for (size_t i = count / 2; i > 0; --i) {
        sift_record_down(base, i - 1, count);
    }
    for (size_t end = count; end > 1; --end) {
        swap_records(base, &base[end - 1]);
        sift_record_down(base, 0, end - 1);
    }
}

static void introsort_records(Record *base, size_t count, int depth_limit) {
    if (count <= 16) {
        insertion_sort_records(base, count);
        return;
    }
    if (depth_limit == 0) {
        heap_sort_records(base, count);
        return;
    }

    Record *first = &base[0];
    Record *middle = &base[count / 2];
    Record *last = &base[count - 1];
    if (compare_records(first, middle) > 0) swap_records(first, middle);
    if (compare_records(first, last) > 0) swap_records(first, last);
    if (compare_records(middle, last) > 0) swap_records(middle, last);

    Record pivot = *middle;
    size_t left = 0;
    size_t right = count - 1;
    for (;;) {
        while (compare_records(&base[left], &pivot) < 0) ++left;
        while (compare_records(&base[right], &pivot) > 0) --right;
        if (left >= right) break;
        swap_records(&base[left], &base[right]);
        ++left;
        --right;
    }

    introsort_records(base, left, depth_limit - 1);
    introsort_records(base + left, count - left, depth_limit - 1);
}

static void sort_records(Record *base, size_t count) {
    if (count < 2) return;
    int depth_limit = 0;
    for (size_t value = count; value > 0; value >>= 1) ++depth_limit;
    depth_limit *= 2;
    introsort_records(base, count, depth_limit);
}

static void fill_query(size_t column, size_t group_count, size_t query_count,
                      const long double *survival_state,
                      const long double *greenwood_state,
                      double *survival_out, double *stderr_out) {
    for (size_t g = 0; g < group_count; ++g) {
        long double s = survival_state[g];
        if (!isfinite(s) || s < 0.0L) s = 0.0L;
        if (s > 1.0L) s = 1.0L;

        long double variance = greenwood_state[g] * s * s;
        if (!isfinite(variance) || variance < 0.0L) variance = 0.0L;
        double error = (double)sqrtl(variance);
        if (!isfinite(error) || error < 0.0) error = 0.0;

        survival_out[g * query_count + column] = (double)s;
        stderr_out[g * query_count + column] = error;
    }
}

int surv_analyze(const char *path, const double *times, size_t query_count,
                 double origin, double tau, size_t shards,
                 SurvResult *result) {
    Record *records = NULL;
    int32_t *labels = NULL;
    QueryOrder *query_order = NULL;
    long double *survival_state = NULL;
    long double *greenwood_state = NULL;
    long double *risk_state = NULL;
    long double *score_state = NULL;
    long double *covariance = NULL;
    long double *event_sum = NULL;
    long double *censor_sum = NULL;
    long double *area = NULL;
    long double *edge = NULL;
    size_t *last_record = NULL;
    double *survival_out = NULL;
    double *stderr_out = NULL;
    double *rmst_out = NULL;

    int status = SURV_OK;
    size_t row_count = 0;
    size_t group_count = 0;

    if (result == NULL || shards == 0 || !isfinite(origin) || !isfinite(tau) ||
        origin > tau || (query_count != 0 && times == NULL)) {
        return SURV_SPEC;
    }
    memset(result, 0, sizeof(*result));

    FILE *stream = fopen(path, "rb");
    if (stream == NULL) {
        return SURV_DATA;
    }
    if (fseek(stream, 0, SEEK_END) != 0) {
        fclose(stream);
        return SURV_DATA;
    }
    long file_size = ftell(stream);
    if (file_size <= 0 || (file_size % 24) != 0) {
        fclose(stream);
        return SURV_DATA;
    }
    if (fseek(stream, 0, SEEK_SET) != 0) {
        fclose(stream);
        return SURV_DATA;
    }

    size_t byte_count = (size_t)file_size;
    row_count = byte_count / 24;
    records = (Record *)malloc(byte_count);
    if (records == NULL) {
        fclose(stream);
        return SURV_RESOURCE;
    }
    if (fread(records, 24, row_count, stream) != row_count || ferror(stream)) {
        fclose(stream);
        free(records);
        return SURV_DATA;
    }
    fclose(stream);

    for (size_t i = 0; i < row_count; ++i) {
        const Record *row = &records[i];
        if (!isfinite(row->time) || !isfinite(row->weight) ||
            row->weight <= 0.0 || (row->event != 0 && row->event != 1)) {
            free(records);
            return SURV_DATA;
        }
    }

    labels = (int32_t *)malloc(row_count * sizeof(int32_t));
    if (labels == NULL) {
        status = SURV_RESOURCE;
        goto cleanup;
    }
    for (size_t i = 0; i < row_count; ++i) {
        labels[i] = records[i].group;
    }
    qsort(labels, row_count, sizeof(int32_t), compare_i32);
    for (size_t i = 0; i < row_count; ++i) {
        if (group_count == 0 || labels[group_count - 1] != labels[i]) {
            labels[group_count++] = labels[i];
        }
    }

    /*
     * Canonicalize the record order before any order-sensitive summation.
     * The comparator is total for distinguishable records, so a permuted
     * input file reaches the same aggregation sequence.
     */
    sort_records(records, row_count);

    for (size_t i = 0; i < row_count; ++i) {
        int32_t key = records[i].group;
        void *found = bsearch(&key, labels, group_count, sizeof(int32_t),
                             compare_i32);
        if (found == NULL) {
            status = SURV_DATA;
            goto cleanup;
        }
        records[i].group = (int32_t)((const int32_t *)found - labels);
    }

    /*
     * Put every weight on the original record-count scale.  A common scale
     * factor therefore cannot change any reported quantity.  Kahan summation
     * keeps the normalization stable for long or heavy-tailed inputs.
     */
    long double raw_total = 0.0L;
    long double compensation = 0.0L;
    for (size_t i = 0; i < row_count; ++i) {
        long double value = (long double)records[i].weight;
        long double adjusted = value - compensation;
        long double next = raw_total + adjusted;
        compensation = (next - raw_total) - adjusted;
        raw_total = next;
    }
    if (!(raw_total > 0.0L) || !isfinite(raw_total)) {
        status = SURV_DATA;
        goto cleanup;
    }
    long double weight_scale = (long double)row_count / raw_total;
    for (size_t i = 0; i < row_count; ++i) {
        records[i].weight =
            (double)((long double)records[i].weight * weight_scale);
    }

    if (group_count > 0 && query_count > SIZE_MAX / group_count) {
        status = SURV_RESOURCE;
        goto cleanup;
    }
    if (group_count > SIZE_MAX / group_count) {
        status = SURV_RESOURCE;
        goto cleanup;
    }
    size_t output_count = group_count * query_count;

    survival_state = (long double *)malloc(group_count * sizeof(long double));
    greenwood_state = (long double *)calloc(group_count, sizeof(long double));
    risk_state = (long double *)calloc(group_count, sizeof(long double));
    score_state = (long double *)calloc(group_count, sizeof(long double));
    event_sum = (long double *)calloc(group_count, sizeof(long double));
    censor_sum = (long double *)calloc(group_count, sizeof(long double));
    area = (long double *)calloc(group_count, sizeof(long double));
    covariance = (long double *)calloc(group_count * group_count,
                                        sizeof(long double));
    edge = (long double *)malloc(group_count * group_count * sizeof(long double));
    survival_out = (double *)malloc((output_count == 0 ? 1 : output_count) *
                                     sizeof(double));
    stderr_out = (double *)malloc((output_count == 0 ? 1 : output_count) *
                                   sizeof(double));
    rmst_out = (double *)malloc(group_count * sizeof(double));
    last_record = (size_t *)malloc(group_count * sizeof(size_t));

    if (survival_state == NULL || greenwood_state == NULL || risk_state == NULL ||
        score_state == NULL || event_sum == NULL || censor_sum == NULL ||
        area == NULL || covariance == NULL || edge == NULL ||
        survival_out == NULL || stderr_out == NULL || rmst_out == NULL ||
        last_record == NULL) {
        status = SURV_RESOURCE;
        goto cleanup;
    }

    for (size_t g = 0; g < group_count; ++g) {
        survival_state[g] = 1.0L;
    }
    for (size_t i = 0; i < row_count; ++i) {
        risk_state[records[i].group] += (long double)records[i].weight;
        last_record[records[i].group] = i;
    }

    if (query_count != 0) {
        query_order = (QueryOrder *)malloc(query_count * sizeof(QueryOrder));
        if (query_order == NULL) {
            status = SURV_RESOURCE;
            goto cleanup;
        }
        for (size_t q = 0; q < query_count; ++q) {
            if (!isfinite(times[q])) {
                status = SURV_SPEC;
                goto cleanup;
            }
            query_order[q].time = times[q];
            query_order[q].index = q;
        }
        qsort(query_order, query_count, sizeof(QueryOrder), compare_queries);
    }

    size_t query_position = 0;
    long double area_cursor = (long double)origin;
    int area_finished = 0;

    for (size_t block_start = 0; block_start < row_count;) {
        double block_time = records[block_start].time;
        size_t block_end = block_start + 1;
        while (block_end < row_count && records[block_end].time == block_time) {
            ++block_end;
        }

        while (query_position < query_count &&
               query_order[query_position].time < block_time) {
            size_t column = query_order[query_position].index;
            fill_query(column, group_count, query_count, survival_state,
                       greenwood_state, survival_out, stderr_out);
            ++query_position;
        }

        if (!area_finished && (long double)block_time > area_cursor) {
            long double interval_end = (long double)block_time;
            long double tau_long = (long double)tau;
            if (interval_end > tau_long) {
                interval_end = tau_long;
            }
            if (interval_end > area_cursor) {
                long double interval_length = interval_end - area_cursor;
                for (size_t g = 0; g < group_count; ++g) {
                    area[g] += interval_length * survival_state[g];
                }
            }
            if ((long double)block_time >= tau_long) {
                area_finished = 1;
                area_cursor = tau_long;
            } else {
                area_cursor = (long double)block_time;
            }
        }

        for (size_t i = block_start; i < block_end; ++i) {
            size_t g = (size_t)records[i].group;
            if (records[i].event == 1) {
                event_sum[g] += (long double)records[i].weight;
            } else {
                censor_sum[g] += (long double)records[i].weight;
            }
        }

        long double risk_total = 0.0L;
        long double event_total = 0.0L;
        for (size_t g = 0; g < group_count; ++g) {
            risk_total += risk_state[g];
            event_total += event_sum[g];
        }

        if (event_total > 0.0L && risk_total > 1.0L &&
            isfinite(risk_total) && isfinite(event_total)) {
            long double adjustment =
                event_total * (risk_total - event_total) /
                (risk_total - 1.0L);
            if (adjustment > 0.0L && isfinite(adjustment)) {
                for (size_t i = 0; i < group_count; ++i) {
                    long double probability_i =
                        risk_total > 0.0L ? risk_state[i] / risk_total : 0.0L;
                    score_state[i] +=
                        event_sum[i] - event_total * probability_i;
                    for (size_t j = 0; j < group_count; ++j) {
                        long double probability_j =
                            risk_total > 0.0L ? risk_state[j] / risk_total : 0.0L;
                        if (i == j) {
                            covariance[i * group_count + j] +=
                                adjustment * probability_i * (1.0L - probability_i);
                        } else {
                            covariance[i * group_count + j] -=
                                adjustment * probability_i * probability_j;
                        }
                    }
                }
            }
        }

        for (size_t g = 0; g < group_count; ++g) {
            long double risk = risk_state[g];
            long double events = event_sum[g];
            long double censored = censor_sum[g];
            int final_group_block = last_record[g] < block_end;

            /*
             * At a group's final observation block the block itself is the
             * complete remaining risk set.  Use its summed weights so that
             * an all-event terminal block reaches exactly zero instead of a
             * rounding-scale positive value.
             */
            if (final_group_block && (events > 0.0L || censored > 0.0L)) {
                risk = events + censored;
            }

            if (events > 0.0L && risk > 0.0L) {
                long double remaining = risk - events;
                if (remaining < 0.0L) {
                    remaining = 0.0L;
                }
                long double factor = remaining / risk;
                if (factor < 0.0L) factor = 0.0L;
                if (factor > 1.0L) factor = 1.0L;
                survival_state[g] *= factor;

                if (remaining > 0.0L) {
                    greenwood_state[g] += events / (risk * remaining);
                }
            }

            if (final_group_block) {
                risk_state[g] = 0.0L;
            } else {
                risk_state[g] = risk_state[g] - events - censored;
                if (risk_state[g] < 0.0L) {
                    risk_state[g] = 0.0L;
                }
            }
            event_sum[g] = 0.0L;
            censor_sum[g] = 0.0L;
        }

        while (query_position < query_count &&
               query_order[query_position].time <= block_time) {
            size_t column = query_order[query_position].index;
            fill_query(column, group_count, query_count, survival_state,
                       greenwood_state, survival_out, stderr_out);
            ++query_position;
        }

        block_start = block_end;
    }

    while (query_position < query_count) {
        size_t column = query_order[query_position].index;
        fill_query(column, group_count, query_count, survival_state,
                   greenwood_state, survival_out, stderr_out);
        ++query_position;
    }

    if (!area_finished) {
        long double remaining_time = (long double)tau - area_cursor;
        if (remaining_time > 0.0L) {
            for (size_t g = 0; g < group_count; ++g) {
                area[g] += remaining_time * survival_state[g];
            }
        }
    }
    for (size_t g = 0; g < group_count; ++g) {
        long double value = area[g];
        double rmst_value;
        if (!isfinite(value) || value < 0.0L) {
            rmst_value = 0.0;
        } else if (value >= (long double)DBL_MAX) {
            rmst_value = DBL_MAX;
        } else {
            rmst_value = (double)value;
        }
        if (!isfinite(rmst_value) || rmst_value < 0.0) rmst_value = 0.0;
        rmst_out[g] = rmst_value;
    }

    /*
     * The covariance matrix is singular because score contributions sum to
     * zero.  The upper-triangular elimination below is the stable equivalent
     * of forming the contrast quadratic form and counts the active
     * independent contrasts as df.
     */
    for (size_t i = 0; i < group_count; ++i) {
        for (size_t j = 0; j < group_count; ++j) {
            edge[i * group_count + j] = -covariance[i * group_count + j];
        }
    }

    long double chi_square = 0.0L;
    int degrees_of_freedom = 0;
    for (size_t i = 0; i < group_count; ++i) {
        long double degree = 0.0L;
        for (size_t j = i + 1; j < group_count; ++j) {
            degree += edge[i * group_count + j];
        }
        if (!(degree > 0.0L) || !isfinite(degree)) {
            continue;
        }
        ++degrees_of_freedom;
        chi_square += score_state[i] * score_state[i] / degree;
        for (size_t j = i + 1; j < group_count; ++j) {
            long double share = edge[i * group_count + j] / degree;
            score_state[j] += share * score_state[i];
            for (size_t k = j + 1; k < group_count; ++k) {
                edge[j * group_count + k] +=
                    share * edge[i * group_count + k];
            }
        }
    }
    if (!isfinite(chi_square) || chi_square < 0.0L) {
        chi_square = 0.0L;
    }

    result->rows = row_count;
    result->group_count = group_count;
    result->groups = labels;
    labels = NULL;
    result->query_count = query_count;
    result->survival = survival_out;
    survival_out = NULL;
    result->stderr_values = stderr_out;
    stderr_out = NULL;
    result->rmst = rmst_out;
    rmst_out = NULL;
    result->chi2 = chi_square >= (long double)DBL_MAX ? DBL_MAX
                                                     : (double)chi_square;
    result->df = degrees_of_freedom;

cleanup:
    free(records);
    free(labels);
    free(query_order);
    free(survival_state);
    free(greenwood_state);
    free(risk_state);
    free(score_state);
    free(covariance);
    free(event_sum);
    free(censor_sum);
    free(area);
    free(edge);
    free(last_record);
    free(survival_out);
    free(stderr_out);
    free(rmst_out);
    return status;
}

void surv_result_free(SurvResult *result) {
    if (result == NULL) return;
    free(result->groups);
    free(result->survival);
    free(result->stderr_values);
    free(result->rmst);
    memset(result, 0, sizeof(*result));
}

int surv_limits(size_t groups, size_t queries) {
    (void)groups;
    (void)queries;
    return SURV_OK;
}

double surv_tick(double time) {
    return time;
}

double surv_advance(Curve *curve, double time, double risk, double observed) {
    if (curve == NULL) return NAN;
    if (time > curve->time) {
        curve->area += (time - curve->time) * curve->survival;
        curve->time = time;
    }
    if (observed > 0.0 && risk > 0.0) {
        double remaining = risk - observed;
        if (remaining < 0.0) remaining = 0.0;
        curve->survival *= remaining / risk;
        if (remaining > 0.0) {
            curve->greenwood += observed / (risk * remaining);
        }
    }
    double variance = curve->survival * curve->survival * curve->greenwood;
    if (!isfinite(variance) || variance < 0.0) variance = 0.0;
    return sqrt(variance);
}

double surv_joint(double adjustment, double probability, double other, int same) {
    return adjustment * probability * (same - other);
}
