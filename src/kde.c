#include "kde.h"
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>

#ifndef M_PI
#define M_PI 3.14159265358979323846
#endif

/* Return codes. */
#define KDE_OK 0
#define KDE_ERR_ARG (-1)
#define KDE_ERR_MEM (-2)
#define KDE_ERR_IO (-3)
#define KDE_ERR_RANGE (-4)

#define KDE_HEADER_SIZE 24
#define KDE_RECORD_SIZE 16
/* Kernel truncation in units of h: exp(-0.5 * 8^2) ~ 1.3e-14, negligible. */
#define KDE_KERNEL_CUTOFF 8.0

typedef struct {
    double x;
    double w;
} rec_t;

static void kahan_add(double *sum, double *comp, double v) {
    double y = v - *comp;
    double t = *sum + y;
    *comp = (t - *sum) - y;
    *sum = t;
}

/* Canonical ordering makes every reduction independent of the input record
 * order and of how the sample was split into batches before concatenation. */
static int rec_cmp(const void *a, const void *b) {
    const rec_t *ra = (const rec_t *)a;
    const rec_t *rb = (const rec_t *)b;
    if (ra->x < rb->x) return -1;
    if (ra->x > rb->x) return 1;
    if (ra->w < rb->w) return -1;
    if (ra->w > rb->w) return 1;
    return 0;
}

static size_t lower_bound_x(const rec_t *r, size_t m, double key) {
    size_t lo = 0, hi = m;
    while (lo < hi) {
        size_t mid = lo + (hi - lo) / 2;
        if (r[mid].x < key) lo = mid + 1;
        else hi = mid;
    }
    return lo;
}

static size_t upper_bound_x(const rec_t *r, size_t m, double key) {
    size_t lo = 0, hi = m;
    while (lo < hi) {
        size_t mid = lo + (hi - lo) / 2;
        if (r[mid].x <= key) lo = mid + 1;
        else hi = mid;
    }
    return lo;
}

/* Weighted quantile on merged unique values using cumulative-weight midpoints
 * u_k = (C_<k + 0.5 * W_k) / W with linear interpolation and end clamping. */
static double weighted_quantile(const rec_t *r, size_t m, double W, double p) {
    double cum = 0.0;
    double prev_x = 0.0;
    double prev_u = 0.0;
    int have_prev = 0;
    size_t k = 0;
    while (k < m) {
        double xk = r[k].x;
        double wg = 0.0;
        size_t j = k;
        while (j < m && r[j].x == xk) {
            wg += r[j].w;
            ++j;
        }
        double uk = (cum + 0.5 * wg) / W;
        if (p <= uk) {
            if (!have_prev) return r[0].x;
            double t = (p - prev_u) / (uk - prev_u);
            return prev_x + t * (xk - prev_x);
        }
        prev_x = xk;
        prev_u = uk;
        have_prev = 1;
        cum += wg;
        k = j;
    }
    return r[m - 1].x;
}

int kde_audit_buffer(const double *rows, size_t n, size_t grid_size, double bw_scale, kde_result_t *out) {
    if (!rows || !out || n == 0 || grid_size < KDE_MIN_GRID || grid_size > KDE_MAX_GRID) return KDE_ERR_ARG;
    if (!isfinite(bw_scale) || bw_scale < 0.1 || bw_scale > 10.0) return KDE_ERR_ARG;
    if (n > SIZE_MAX / sizeof(rec_t)) return KDE_ERR_MEM;

    rec_t *rec = (rec_t *)malloc(n * sizeof(rec_t));
    if (!rec) return KDE_ERR_MEM;

    /* Pass 1: validate every record and compact the positive-weight ones. */
    size_t pos = 0;
    double W = 0.0, cW = 0.0;
    for (size_t i = 0; i < n; ++i) {
        double x = rows[2 * i];
        double w = rows[2 * i + 1];
        if (!isfinite(x) || !isfinite(w) || w < 0.0) {
            free(rec);
            return KDE_ERR_ARG;
        }
        if (w > 0.0) {
            rec[pos].x = x;
            rec[pos].w = w;
            ++pos;
            kahan_add(&W, &cW, w);
        }
    }
    if (pos == 0 || !isfinite(W) || W <= 0.0) {
        free(rec);
        return KDE_ERR_ARG;
    }

    /* Canonical ordering: identical results for any record permutation. */
    qsort(rec, pos, sizeof(rec_t), rec_cmp);

    /* Work in coordinates centered on the smallest reading. This keeps every
     * arithmetic operand on the scale of the sample spread, so arbitrary
     * baseline translations cannot erode the moments or the density grid. */
    double origin = rec[0].x;

    /* Pass 2: weighted mean of the centered values with compensated summation. */
    double swy = 0.0, cswy = 0.0;
    for (size_t i = 0; i < pos; ++i)
        kahan_add(&swy, &cswy, rec[i].w * (rec[i].x - origin));
    if (!isfinite(swy)) {
        free(rec);
        return KDE_ERR_RANGE;
    }
    double mean_y = swy / W;
    double mu = origin + mean_y;
    if (!isfinite(mu) || !isfinite(mean_y)) {
        free(rec);
        return KDE_ERR_RANGE;
    }

    /* Pass 3: two-pass weighted variance and sum of squared weights. */
    double sxx = 0.0, csxx = 0.0;
    double sw2 = 0.0, csw2 = 0.0;
    for (size_t i = 0; i < pos; ++i) {
        double d = (rec[i].x - origin) - mean_y;
        kahan_add(&sxx, &csxx, rec[i].w * d * d);
        kahan_add(&sw2, &csw2, rec[i].w * rec[i].w);
    }
    if (!isfinite(sxx) || !isfinite(sw2) || sw2 <= 0.0) {
        free(rec);
        return KDE_ERR_RANGE;
    }
    double var = sxx / W;
    if (var < 0.0) var = 0.0;
    double sigma = sqrt(var);

    double n_eff = (W * W) / sw2;
    if (!isfinite(n_eff) || n_eff <= 0.0) {
        free(rec);
        return KDE_ERR_RANGE;
    }

    double q25 = weighted_quantile(rec, pos, W, 0.25);
    double q75 = weighted_quantile(rec, pos, W, 0.75);
    double iqr = q75 - q25;

    double s_rob;
    if (iqr > 0.0) {
        double si = iqr / 1.349;
        s_rob = (sigma < si) ? sigma : si;
    } else {
        s_rob = sigma;
    }

    memset(out, 0, sizeof(*out));
    out->n = (uint64_t)n;
    out->positive = (uint64_t)pos;
    out->n_eff = n_eff;
    out->mean = mu;
    out->std = sigma;
    out->iqr = iqr;

    /* Degenerate sample: all positive-weight readings coincide. */
    if (sigma == 0.0) {
        out->bandwidth = 0.0;
        out->grid_mass = 0.0;
        out->roughness = 0.0;
        out->peak_scaled_density = 0.0;
        out->has_entropies = 0;
        out->differential_entropy = 0.0;
        out->renyi2_entropy = 0.0;
        out->mode_z = 0.0;
        free(rec);
        return KDE_OK;
    }

    double h = bw_scale * 0.9 * s_rob * pow(n_eff, -0.2);
    if (!isfinite(h) || h <= 0.0) {
        free(rec);
        return KDE_ERR_RANGE;
    }

    /* All grid geometry is built in centered coordinates (origin removed). */
    double a_y = mean_y - 4.0 * sigma;
    double delta = (8.0 * sigma) / (double)(grid_size - 1);
    double norm = 1.0 / (W * h * sqrt(2.0 * M_PI));
    double radius = KDE_KERNEL_CUTOFF * h;

    double *dens = (double *)malloc(grid_size * sizeof(double));
    if (!dens) {
        free(rec);
        return KDE_ERR_MEM;
    }

    for (size_t j = 0; j < grid_size; ++j) {
        double tj_y = a_y + (double)j * delta;
        size_t lo = lower_bound_x(rec, pos, origin + tj_y - radius);
        size_t hi = upper_bound_x(rec, pos, origin + tj_y + radius);
        double acc = 0.0, comp = 0.0;
        double inv_h = 1.0 / h;
        for (size_t i = lo; i < hi; ++i) {
            double z = (tj_y - (rec[i].x - origin)) * inv_h;
            kahan_add(&acc, &comp, rec[i].w * exp(-0.5 * z * z));
        }
        dens[j] = acc * norm;
        if (!isfinite(dens[j])) {
            free(dens);
            free(rec);
            return KDE_ERR_RANGE;
        }
    }

    double mass = 0.0, cmass = 0.0;
    double rough = 0.0, crough = 0.0;
    double ent = 0.0, cent = 0.0;
    double max_d = -1.0;
    size_t best_j = 0;
    for (size_t j = 0; j < grid_size; ++j) {
        double cw = (j == 0 || j + 1 == grid_size) ? 0.5 : 1.0;
        double f = dens[j];
        kahan_add(&mass, &cmass, cw * delta * f);
        kahan_add(&rough, &crough, cw * delta * f * f);
        if (f > 0.0)
            kahan_add(&ent, &cent, -cw * delta * f * log(f));
        if (f > max_d) {
            max_d = f;
            best_j = j;
        }
    }
    free(dens);

    if (!(rough > 0.0) || !isfinite(mass) || !isfinite(rough) || !isfinite(ent) || !isfinite(max_d)) {
        free(rec);
        return KDE_ERR_RANGE;
    }
    double renyi2 = -log(rough);
    double mode_z = ((a_y + (double)best_j * delta) - mean_y) / sigma;
    double peak_scaled = sigma * max_d;
    if (!isfinite(renyi2) || !isfinite(mode_z) || !isfinite(peak_scaled)) {
        free(rec);
        return KDE_ERR_RANGE;
    }

    out->bandwidth = h;
    out->grid_mass = mass;
    out->roughness = sigma * rough;
    out->has_entropies = 1;
    out->differential_entropy = ent;
    out->renyi2_entropy = renyi2;
    out->mode_z = mode_z;
    out->peak_scaled_density = peak_scaled;

    if (!isfinite(out->grid_mass) || !isfinite(out->roughness) || !isfinite(out->bandwidth)) {
        free(rec);
        return KDE_ERR_RANGE;
    }
    free(rec);
    return KDE_OK;
}

int kde_audit_file(const char *path, size_t grid_size, double bw_scale, kde_result_t *out) {
    if (!path || !out) return KDE_ERR_ARG;
    FILE *fp = fopen(path, "rb");
    if (!fp) return KDE_ERR_IO;

    char hdr[KDE_HEADER_SIZE];
    if (fread(hdr, 1, KDE_HEADER_SIZE, fp) != KDE_HEADER_SIZE ||
        memcmp(hdr, "KDEST01\0", 8) != 0) {
        fclose(fp);
        return KDE_ERR_ARG;
    }
    uint64_t n = 0, reserved = 0;
    memcpy(&n, hdr + 8, 8);
    memcpy(&reserved, hdr + 16, 8);
    if (n == 0 || reserved != 0) {
        fclose(fp);
        return KDE_ERR_ARG;
    }

    struct stat st;
    if (fstat(fileno(fp), &st) != 0 || st.st_size < 0) {
        fclose(fp);
        return KDE_ERR_IO;
    }
    uint64_t expected = (uint64_t)KDE_HEADER_SIZE + n * (uint64_t)KDE_RECORD_SIZE;
    if ((uint64_t)st.st_size != expected) {
        fclose(fp);
        return KDE_ERR_ARG;
    }
    if (n > SIZE_MAX / (2u * sizeof(double))) {
        fclose(fp);
        return KDE_ERR_MEM;
    }

    double *buf = (double *)malloc((size_t)n * 2u * sizeof(double));
    if (!buf) {
        fclose(fp);
        return KDE_ERR_MEM;
    }
    size_t got = fread(buf, sizeof(double), (size_t)n * 2u, fp);
    int read_bad = ferror(fp);
    fclose(fp);
    if (got != (size_t)n * 2u || read_bad) {
        free(buf);
        return KDE_ERR_ARG;
    }

    int rc = kde_audit_buffer(buf, (size_t)n, grid_size, bw_scale, out);
    free(buf);
    return rc;
}
