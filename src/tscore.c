#define _DARWIN_C_SOURCE
#define _POSIX_C_SOURCE 200809L

#include "tsfile.h"

#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

/*
 * Numerical design notes
 * ----------------------
 * Every statistic is computed from *centered* quantities.  An origin value
 * (the first observation) is subtracted before accumulation so that adding a
 * constant offset to every sample, or rescaling the unit by a positive
 * factor, only changes the well-scaled final expression.  Weighted means use
 * the running ratio  sum(w*c)/sum(w), never a difference of large raw
 * moments, which keeps a 1e9 shift and 1e-4/1e3 unit changes within a few
 * ULPs.  Uniform weight rescaling cancels exactly because both numerator and
 * denominator carry the same factor.
 *
 * Shards are a scheduling hint only.  The results are independent of the
 * shard count: no state is reset at shard boundaries, so every valid shard
 * value produces the same numbers.  Shard counts larger than the row count
 * are clamped to the row count and the clamped value is reported.
 *
 * All scans stream the file in fixed tiles.  Working memory is bounded by a
 * 4096-row tile plus, for ACF, a 256-entry ring and lag arrays, and for
 * season, one phase slot per candidate period.
 */

/* Power-of-two ring that always holds the most recent TS_MAX_LAG rows. */
enum { RING_CAP = TS_MAX_LAG, RING_MASK = RING_CAP - 1 };

/* Kahan compensated running sum: keeps long accumulations accurate to a
 * handful of ULPs even when thousands of shifted terms are added. */
typedef struct {
    double sum;
    double comp;
} Kahan;

static inline void kahan_add(Kahan *acc, double value)
{
    double adjusted = value - acc->comp;
    double total = acc->sum + adjusted;
    acc->comp = (total - acc->sum) - adjusted;
    acc->sum = total;
}

typedef struct {
    double c;     /* centered value, relative to the origin observation */
    double sw;    /* sqrt(weight) */
} RingItem;

typedef struct {
    double weight;
    double sum;   /* weighted sum of centered values */
} PhaseStat;

static size_t tile_count(int64_t remaining)
{
    return remaining < TS_TILE ? (size_t)remaining : (size_t)TS_TILE;
}

static int fetch_tile(TSFile *file, int64_t start, size_t count, TSRow *rows)
{
    int status = ts_read(file, start, count, rows);
    if (status != TS_OK)
        return status;
    for (size_t i = 0; i < count; ++i) {
        if (ts_row_check(rows[i].w, rows[i].x) != TS_OK)
            return TS_FORMAT;
    }
    return TS_OK;
}

/*
 * Weighted autocovariance / autocorrelation.
 *
 * Pass 1 derives the single full-series weighted mean from shifted values.
 * Pass 2 accumulates the central second moment D and, through a lag ring,
 * each cross lag sum Q_k with the shared geometric pair weight
 * sqrt(w[t]*w[t+k]).  Pair weights are computed once per row and reused for
 * every lag touching that row.
 */
int ts_acf(const char *path, int lag, int64_t shards, TSAcf *out)
{
    if (lag < 0)
        return TS_ARGUMENT;
    if (lag > TS_MAX_LAG)
        return TS_LAG_CAP;
    if (shards <= 0)
        return TS_ARGUMENT;

    TSFile file;
    int status = ts_open(&file, path);
    if (status != TS_OK)
        return status;

    const int64_t n = file.rows;
    int64_t used_shards = shards < n ? shards : n;
    TSRow tile[TS_TILE];

    double origin = 0.0;
    Kahan wsum = {0.0, 0.0};
    Kahan wsum_c = {0.0, 0.0};
    int have_origin = 0;

    for (int64_t start = 0; start < n; start += TS_TILE) {
        size_t count = tile_count(n - start);
        status = fetch_tile(&file, start, count, tile);
        if (status != TS_OK)
            goto fail;
        for (size_t i = 0; i < count; ++i) {
            double w = tile[i].w;
            double x = tile[i].x;
            if (!have_origin) {
                origin = x;
                have_origin = 1;
            }
            double c = x - origin;
            kahan_add(&wsum, w);
            kahan_add(&wsum_c, w * c);
        }
    }
    if (!(wsum.sum > 0.0)) {
        status = TS_FORMAT;
        goto fail;
    }
    double mean_c = wsum_c.sum / wsum.sum;

    Kahan d_moment = {0.0, 0.0};
    Kahan qw[TS_MAX_LAG + 1];
    Kahan qc[TS_MAX_LAG + 1];
    memset(qw, 0, sizeof qw);
    memset(qc, 0, sizeof qc);
    RingItem ring[RING_CAP];
    int64_t seen = 0;

    for (int64_t start = 0; start < n; start += TS_TILE) {
        size_t count = tile_count(n - start);
        status = fetch_tile(&file, start, count, tile);
        if (status != TS_OK)
            goto fail;
        for (size_t i = 0; i < count; ++i) {
            double w = tile[i].w;
            double c = tile[i].x - origin - mean_c;
            double sw = sqrt(w);
            kahan_add(&d_moment, w * c * c);
            int64_t avail = seen < lag ? seen : lag;
            for (int64_t k = avail; k >= 1; --k) {
                const RingItem *left = &ring[(int)((seen - k) & RING_MASK)];
                double pair = left->sw * sw;
                kahan_add(&qw[k], pair);
                kahan_add(&qc[k], pair * left->c * c);
            }
            ring[(int)(seen & RING_MASK)].c = c;
            ring[(int)(seen & RING_MASK)].sw = sw;
            ++seen;
        }
    }

    memset(out, 0, sizeof *out);
    out->rows = n;
    out->shards = used_shards;
    if (!isfinite(d_moment.sum) || !isfinite(mean_c)) {
        status = TS_RANGE;
        goto fail;
    }

    if (d_moment.sum > 0.0) {
        out->autocov[0] = d_moment.sum / wsum.sum;
        out->acf[0] = 1.0;
        for (int k = 1; k <= lag; ++k) {
            if (k >= n) {
                out->autocov[k] = 0.0;
                out->acf[k] = 0.0;
                continue;
            }
            out->autocov[k] = qc[k].sum / wsum.sum;
            out->acf[k] = qc[k].sum / d_moment.sum;
            if (!isfinite(out->autocov[k]) || !isfinite(out->acf[k]) ||
                !isfinite(qw[k].sum)) {
                status = TS_RANGE;
                goto fail;
            }
        }
    }
    if (!isfinite(out->autocov[0]) || !isfinite(out->acf[0])) {
        status = TS_RANGE;
        goto fail;
    }
    close(file.fd);
    return TS_OK;

fail:
    close(file.fd);
    return status;
}

/*
 * Weighted exponential smoothing.
 *
 * The effective mass at the final row is
 *   b[0] = w[0] q^(n-1),  b[t] = alpha w[t] q^(n-1-t).
 * Pass 1 keeps the mass and weighted sum through the equivalent online
 * recursion on shifted values, yielding the final weighted mean without
 * forming large raw moments.  Pass 2 walks the same mass schedule again to
 * accumulate the population variance around that mean directly.
 */
int ts_ewma(const char *path, double alpha, int64_t shards, TSEwma *out)
{
    if (!(alpha > 0.0 && alpha < 1.0))
        return TS_ARGUMENT;
    if (shards <= 0)
        return TS_ARGUMENT;

    TSFile file;
    int status = ts_open(&file, path);
    if (status != TS_OK)
        return status;

    const int64_t n = file.rows;
    int64_t used_shards = shards < n ? shards : n;
    const double decay = 1.0 - alpha;
    TSRow tile[TS_TILE];

    double origin = 0.0;
    double mass = 0.0;
    double mass_c = 0.0;
    int have_origin = 0;
    int64_t idx = 0;

    for (int64_t start = 0; start < n; start += TS_TILE) {
        size_t count = tile_count(n - start);
        status = fetch_tile(&file, start, count, tile);
        if (status != TS_OK)
            goto fail;
        for (size_t i = 0; i < count; ++i, ++idx) {
            double w = tile[i].w;
            double x = tile[i].x;
            if (!have_origin) {
                origin = x;
                have_origin = 1;
            }
            double c = x - origin;
            if (idx == 0) {
                mass = w;
                mass_c = w * c;
            } else {
                double incoming = alpha * w;
                mass = decay * mass + incoming;
                mass_c = decay * mass_c + incoming * c;
            }
        }
    }
    if (!(mass > 0.0)) {
        status = TS_FORMAT;
        goto fail;
    }
    double mean_c = mass_c / mass;
    double mean = mean_c + origin;

    /*
     * Second pass: reconstruct the exact final-horizon weights
     *   b[0] = w[0] q^(n-1),  b[t] = alpha w[t] q^(n-1-t)
     * and add them directly.  Tiles are read back to front so each weight
     * is reached by a multiplication by q; no division by q is needed and
     * values of alpha close to 1 stay well behaved.
     */
    Kahan total_mass = {0.0, 0.0};
    Kahan variance_num = {0.0, 0.0};
    double horizon = 1.0;   /* q^(n-1-t) for the row currently visited */
    for (int64_t end = n; end > 0;) {
        int64_t start = end - TS_TILE;
        if (start < 0)
            start = 0;
        size_t count = tile_count(end - start);
        status = fetch_tile(&file, start, count, tile);
        if (status != TS_OK)
            goto fail;
        for (size_t i = count; i-- > 0;) {
            int64_t t = start + (int64_t)i;
            double w = tile[i].w;
            double c = tile[i].x - origin;
            double bt = (t == 0 ? w : alpha * w) * horizon;
            kahan_add(&total_mass, bt);
            double dev = c - mean_c;
            kahan_add(&variance_num, bt * dev * dev);
            horizon *= decay;
        }
        end = start;
    }
    if (!(total_mass.sum > 0.0)) {
        status = TS_FORMAT;
        goto fail;
    }
    double variance = variance_num.sum / total_mass.sum;
    if (!isfinite(mean) || !isfinite(variance)) {
        status = TS_RANGE;
        goto fail;
    }

    out->rows = n;
    out->shards = used_shards;
    out->mean = mean;
    out->variance = variance;
    out->stddev = sqrt(fmax(0.0, variance));
    if (!isfinite(out->stddev)) {
        status = TS_RANGE;
        goto fail;
    }
    close(file.fd);
    return TS_OK;

fail:
    close(file.fd);
    return status;
}

/*
 * Fraction of the weighted variance explained by phase means under
 * t % period.  The explained term
 *   E = sum_j W_j (mu_j - mu)^2
 * is assembled from per-phase shifted moments (one pass), while the total
 * weighted variance D is accumulated with explicit centering in a second
 * pass to remain shift invariant.
 */
int ts_season(const char *path, int64_t period, TSSeason *out)
{
    if (period <= 0)
        return TS_ARGUMENT;

    TSFile file;
    int status = ts_open(&file, path);
    if (status != TS_OK)
        return status;

    const int64_t n = file.rows;
    int64_t slots = period < n ? period : n;
    if ((uint64_t)slots > SIZE_MAX / sizeof(PhaseStat)) {
        close(file.fd);
        return TS_MEMORY;
    }
    PhaseStat *phases = calloc((size_t)slots, sizeof *phases);
    if (!phases) {
        close(file.fd);
        return TS_MEMORY;
    }
    TSRow tile[TS_TILE];

    double origin = 0.0;
    Kahan wsum = {0.0, 0.0};
    Kahan wsum_c = {0.0, 0.0};
    int have_origin = 0;
    int64_t row = 0;

    for (int64_t start = 0; start < n; start += TS_TILE) {
        size_t count = tile_count(n - start);
        status = fetch_tile(&file, start, count, tile);
        if (status != TS_OK)
            goto done;
        for (size_t i = 0; i < count; ++i, ++row) {
            double w = tile[i].w;
            double x = tile[i].x;
            if (!have_origin) {
                origin = x;
                have_origin = 1;
            }
            double c = x - origin;
            kahan_add(&wsum, w);
            kahan_add(&wsum_c, w * c);
            PhaseStat *p = &phases[(size_t)(row % slots)];
            p->weight += w;
            p->sum += w * c;
        }
    }
    if (!(wsum.sum > 0.0)) {
        status = TS_FORMAT;
        goto done;
    }
    double mean_c = wsum_c.sum / wsum.sum;

    Kahan d_moment = {0.0, 0.0};
    for (int64_t start = 0; start < n; start += TS_TILE) {
        size_t count = tile_count(n - start);
        status = fetch_tile(&file, start, count, tile);
        if (status != TS_OK)
            goto done;
        for (size_t i = 0; i < count; ++i) {
            double dev = tile[i].x - origin - mean_c;
            kahan_add(&d_moment, tile[i].w * dev * dev);
        }
    }

    if (!isfinite(d_moment.sum) || !isfinite(mean_c)) {
        status = TS_RANGE;
        goto done;
    }

    out->rows = n;
    out->period = period;
    if (d_moment.sum <= 0.0 || period == 1) {
        out->season_r2 = 0.0;
    } else if (period >= n) {
        out->season_r2 = 1.0;
    } else {
        Kahan explained = {0.0, 0.0};
        for (int64_t j = 0; j < slots; ++j) {
            if (phases[j].weight > 0.0) {
                double phase_mean = phases[j].sum / phases[j].weight;
                double gap = phase_mean - mean_c;
                kahan_add(&explained, phases[j].weight * gap * gap);
            }
        }
        if (!isfinite(explained.sum)) {
            status = TS_RANGE;
            goto done;
        }
        double r2 = explained.sum / d_moment.sum;
        if (r2 < 0.0)
            r2 = 0.0;
        else if (r2 > 1.0)
            r2 = 1.0;
        out->season_r2 = r2;
    }
    status = TS_OK;

done:
    free(phases);
    close(file.fd);
    return status;
}
