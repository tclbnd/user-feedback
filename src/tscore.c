#define _DARWIN_C_SOURCE
#define _POSIX_C_SOURCE 200809L

#include "tsfile.h"

#include <math.h>
#include <stdlib.h>
#include <unistd.h>

enum { ACF, EWMA, SEASON };
enum { LAG_LIMIT = 16 };

typedef struct { double weight, sum; } Phase;

typedef struct {
    int kind, lag, used, cursor;
    int64_t rows, seen, part, boundary, option;
    double alpha, weight, sum, squares, origin;
    double pair_weight[LAG_LIMIT + 1], product[LAG_LIMIT + 1];
    TSRow recent[LAG_LIMIT + 1];
    Phase *phases;
} Accumulator;

int ts_acc_open(int kind, int lag, int64_t rows, int64_t option, double alpha, void **out)
{
    if (kind < ACF || kind > SEASON || rows <= 0 || option <= 0 || lag < 0)
        return TS_ARGUMENT;
    if (kind == ACF && lag > LAG_LIMIT)
        return TS_LAG_CAP;
    if (kind == EWMA && !(alpha > 0 && alpha < 1))
        return TS_ARGUMENT;
    if (kind != SEASON && option > rows)
        return TS_SHARDS;
    Accumulator *a = calloc(1, sizeof *a);
    if (!a)
        return TS_MEMORY;
    a->kind = kind;
    a->rows = rows;
    a->lag = lag;
    a->option = option;
    a->alpha = alpha;
    a->boundary = rows / option + (rows % option != 0);
    if (kind == SEASON && option < rows) {
        if ((uint64_t)option > SIZE_MAX / sizeof *a->phases) {
            free(a);
            return TS_MEMORY;
        }
        a->phases = calloc((size_t)option, sizeof *a->phases);
        if (!a->phases) {
            free(a);
            return TS_MEMORY;
        }
    }
    *out = a;
    return TS_OK;
}

static void add_pair(Accumulator *a, int lag, TSRow left, TSRow right)
{
    double pair = sqrt(left.w) * sqrt(right.w);
    a->pair_weight[lag] += pair;
    a->product[lag] += pair * left.x * right.x;
}

int ts_acc_lag(void *context, int lag)
{
    Accumulator *a = context;
    if (!a || a->kind != ACF || lag < 1)
        return TS_ARGUMENT;
    if (lag > LAG_LIMIT)
        return TS_LAG_CAP;
    a->lag = lag;
    a->pair_weight[lag] = a->product[lag] = 0;
    return TS_OK;
}

void ts_acc_pair(void *context, double lw, double lx, double rw, double rx)
{
    Accumulator *a = context;
    if (a && a->kind == ACF && a->lag >= 1 && a->lag <= LAG_LIMIT)
        add_pair(a, a->lag, (TSRow){lw, lx}, (TSRow){rw, rx});
}

static void add_lags(Accumulator *a, double weight, double value)
{
    a->weight += weight;
    a->sum += weight * value;
    a->squares += weight * value * value;
    for (int k = 1; k <= a->used; ++k) {
        int previous = (a->cursor + LAG_LIMIT + 1 - k) % (LAG_LIMIT + 1);
        add_pair(a, k, a->recent[previous], (TSRow){weight, value});
    }
    a->recent[a->cursor] = (TSRow){weight, value};
    a->cursor = (a->cursor + 1) % (LAG_LIMIT + 1);
    if (a->used < a->lag)
        ++a->used;
}

static void add_ewma(Accumulator *a, double weight, double value)
{
    double new_mass = a->used ? a->alpha * weight : weight;
    double decay = 1 - a->alpha;
    a->weight = decay * a->weight + new_mass;
    a->sum = decay * a->sum + new_mass * value;
    a->squares = decay * a->squares + new_mass * value * value;
    a->used = 1;
}

static void add_phase(Accumulator *a, double weight, double value)
{
    if (a->seen == 0)
        a->origin = value;
    double delta = value - a->origin;
    a->weight += weight;
    a->sum += weight * delta;
    a->squares += weight * delta * delta;
    if (a->phases) {
        Phase *phase = &a->phases[a->seen % a->option];
        phase->weight += weight;
        phase->sum += weight * delta;
    }
}

int ts_acc_push(void *context, double weight, double value)
{
    Accumulator *a = context;
    if (!a || a->seen >= a->rows)
        return TS_ARGUMENT;
    if (ts_row_check(weight, value) != TS_OK)
        return TS_FORMAT;
    if (a->kind != SEASON && a->seen == a->boundary) {
        ++a->part;
        a->boundary += a->rows / a->option + (a->part < a->rows % a->option);
        a->used = 0;
        if (a->kind == EWMA)
            a->weight = a->sum = a->squares = 0;
    }
    if (a->kind == ACF)
        add_lags(a, weight, value);
    else if (a->kind == EWMA)
        add_ewma(a, weight, value);
    else
        add_phase(a, weight, value);
    ++a->seen;
    return TS_OK;
}

static int read_lags(const Accumulator *a, TSAcf *out)
{
    double mean = a->sum / a->weight;
    double energy = a->squares - a->weight * mean * mean;
    double norm = energy / (a->weight > 1 ? a->weight - 1 : a->weight) + 1e-6;
    out->rows = a->rows;
    out->shards = a->option;
    out->acf[0] = energy == 0 ? 0 : 1;
    out->autocov[0] = energy / a->weight;
    if (!isfinite(out->autocov[0]))
        return TS_RANGE;
    for (int k = 1; k <= a->lag; ++k) {
        double centered = a->product[k] - a->pair_weight[k] * mean * mean;
        out->autocov[k] = centered / a->weight;
        out->acf[k] = energy == 0 ? 0 : out->autocov[k] / norm;
        if (!isfinite(out->autocov[k]) || !isfinite(out->acf[k]))
            return TS_RANGE;
    }
    return TS_OK;
}

int ts_acc_read(const void *context, void *result)
{
    const Accumulator *a = context;
    if (!a || a->seen != a->rows)
        return TS_ARGUMENT;
    if (a->kind == ACF)
        return read_lags(a, result);
    if (a->kind == EWMA) {
        double mean = a->sum / a->weight;
        double variance = a->squares / a->weight - mean * mean;
        TSEwma *out = result;
        *out = (TSEwma){a->rows, a->option, mean, variance, sqrt(fmax(0, variance))};
        return isfinite(mean) && isfinite(variance) ? TS_OK : TS_RANGE;
    }
    double mean_energy = (a->sum / a->weight) * a->sum;
    double energy = a->squares - mean_energy;
    double explained = energy;
    if (a->phases) {
        explained = -mean_energy;
        for (int64_t i = 0; i < a->option; ++i)
            explained += (a->phases[i].sum / a->phases[i].weight) * a->phases[i].sum;
    }
    if (!isfinite(energy) || !isfinite(explained))
        return TS_RANGE;
    TSSeason *out = result;
    *out = (TSSeason){a->rows, a->option, energy <= 0 ? 0 : fmin(1, fmax(0, explained / energy))};
    return TS_OK;
}

void ts_acc_close(void *context)
{
    Accumulator *a = context;
    if (a)
        free(a->phases);
    free(a);
}

static int scan(const char *path, int kind, int lag, int64_t option, double alpha, void *out)
{
    TSFile file;
    int status = ts_open(&file, path);
    if (status != TS_OK)
        return status;
    void *context = NULL;
    status = ts_acc_open(kind, lag, file.rows, option, alpha, &context);
    TSRow rows[TS_TILE];
    for (int64_t start = 0; status == TS_OK && start < file.rows; start += TS_TILE) {
        size_t n = file.rows - start < TS_TILE ? (size_t)(file.rows - start) : TS_TILE;
        status = ts_read(&file, start, n, rows);
        for (size_t i = 0; status == TS_OK && i < n; ++i)
            status = ts_acc_push(context, rows[i].w, rows[i].x);
    }
    if (status == TS_OK)
        status = ts_acc_read(context, out);
    ts_acc_close(context);
    close(file.fd);
    return status;
}

int ts_acf(const char *path, int lag, int64_t shards, TSAcf *out)
{
    return scan(path, ACF, lag, shards, 0, out);
}

int ts_ewma(const char *path, double alpha, int64_t shards, TSEwma *out)
{
    return scan(path, EWMA, 0, shards, alpha, out);
}

int ts_season(const char *path, int64_t period, TSSeason *out)
{
    return scan(path, SEASON, 0, period, 0, out);
}
