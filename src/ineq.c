#include "ineq.h"
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    double y;
    double w;
    int g;
} rec_t;

static int cmp_rec(const void *a, const void *b) {
    const rec_t *ra = (const rec_t *)a;
    const rec_t *rb = (const rec_t *)b;
    if (ra->y < rb->y) return -1;
    if (ra->y > rb->y) return 1;
    return 0;
}

int ineq_audit_buffer(const double *rows, size_t n, double epsilon, ineq_result_t *out) {
    if (!rows || !out || n == 0) return -1;
    if (!isfinite(epsilon) || epsilon <= 0.0 || epsilon > 10.0 || fabs(epsilon - 1.0) < 1e-6) return -1;

    double grp_w[32];
    double grp_wy[32];
    int grp_seen[32];
    memset(grp_w, 0, sizeof(grp_w));
    memset(grp_wy, 0, sizeof(grp_wy));
    memset(grp_seen, 0, sizeof(grp_seen));

    rec_t *arr = (rec_t *)malloc(n * sizeof(rec_t));
    if (!arr) return -2;

    double total_w = 0.0;
    double total_wy = 0.0;
    size_t pos = 0;

    for (size_t i = 0; i < n; ++i) {
        double gd = rows[3 * i];
        double y = rows[3 * i + 1];
        double w = rows[3 * i + 2];
        if (!isfinite(gd) || !isfinite(y) || !isfinite(w)) {
            free(arr);
            return -1;
        }
        int g = (int)gd;
        if ((double)g != gd || g < 0 || g >= INEQ_MAX_GROUPS || y < 0.0 || w < 0.0) {
            free(arr);
            return -1;
        }
        grp_seen[g] = 1;
        if (w == 0.0) continue;
        arr[pos].y = y;
        arr[pos].w = w;
        arr[pos].g = g;
        pos++;
        total_w += w;
        total_wy += w * y;
        grp_w[g] += w;
        grp_wy[g] += w * y;
    }

    if (pos == 0 || total_w <= 0.0 || total_wy <= 0.0) {
        free(arr);
        return -1;
    }

    double mu = total_wy / total_w;
    qsort(arr, pos, sizeof(rec_t), cmp_rec);

    double gini_num = 0.0;
    double cum_w = 0.0;
    double theil_t = 0.0;
    double theil_l = 0.0;
    double atk_sum = 0.0;
    int has_zero = 0;

    for (size_t i = 0; i < pos; ++i) {
        double y = arr[i].y;
        double w = arr[i].w;
        cum_w += w;
        gini_num += w * y * (2.0 * cum_w - total_w);
        if (y == 0.0) {
            has_zero = 1;
        } else {
            theil_t += (w * y / total_wy) * log(y / mu);
            theil_l += (w / total_w) * log(mu / y);
        }
        atk_sum += (w / total_w) * pow(y, 1.0 - epsilon);
    }

    double gini = gini_num / (total_w * total_wy);
    double theil_tb = 0.0;
    double theil_tw = 0.0;
    double theil_lb = 0.0;
    double theil_lw = 0.0;
    uint64_t active = 0;

    for (int g = 0; g < 32; ++g) {
        if (grp_seen[g]) active++;
        if (grp_w[g] > 0.0 && grp_wy[g] > 0.0) {
            double mug = grp_wy[g] / grp_w[g];
            theil_tb += (grp_w[g] / total_w) * log(mug / mu);
            theil_lb += (grp_w[g] / total_w) * log(mu / mug);
        }
    }

    for (size_t i = 0; i < pos; ++i) {
        int g = arr[i].g;
        double y = arr[i].y;
        double w = arr[i].w;
        double mug = grp_wy[g] / grp_w[g];
        if (y > 0.0 && mug > 0.0) {
            theil_tw += (w / total_w) * log(y / mug);
            theil_lw += (w / total_w) * log(mug / y);
        }
    }

    double atk = 1.0 - pow(atk_sum, 1.0 / (1.0 - epsilon)) / mu;

    for (int d = 0; d < 10; ++d) {
        size_t idx = (size_t)((double)(d + 1) / 10.0 * (double)pos);
        if (idx > pos) idx = pos;
        double s = 0.0;
        for (size_t j = 0; j < idx; ++j) s += arr[j].w * arr[j].y;
        out->lorenz[d] = s / total_wy;
    }

    out->n = (uint64_t)n;
    out->positive = (uint64_t)pos;
    out->active_groups = active;
    out->mean = mu;
    out->gini = gini;
    out->theil_t = theil_t;
    out->theil_t_between = theil_tb;
    out->theil_t_within = theil_tw;
    out->has_theil_l = has_zero ? 0 : 1;
    out->theil_l = has_zero ? 0.0 : theil_l;
    out->theil_l_between = has_zero ? 0.0 : theil_lb;
    out->theil_l_within = has_zero ? 0.0 : theil_lw;
    out->atkinson = atk;
    free(arr);
    return 0;
}

int ineq_audit_file(const char *path, double epsilon, ineq_result_t *out) {
    if (!path || !out) return -1;
    FILE *fp = fopen(path, "rb");
    if (!fp) return -3;
    char hdr[24];
    if (fread(hdr, 1, 24, fp) != 24) {
        fclose(fp);
        return -1;
    }
    if (memcmp(hdr, "INQST01\0", 8) != 0) {
        fclose(fp);
        return -1;
    }
    uint64_t n = 0, reserved = 0;
    memcpy(&n, hdr + 8, 8);
    memcpy(&reserved, hdr + 16, 8);
    if (n == 0 || reserved != 0) {
        fclose(fp);
        return -1;
    }
    double *buf = (double *)malloc((size_t)n * 3 * sizeof(double));
    if (!buf) {
        fclose(fp);
        return -2;
    }
    if (fread(buf, sizeof(double), (size_t)n * 3, fp) != (size_t)n * 3) {
        free(buf);
        fclose(fp);
        return -1;
    }
    fclose(fp);
    int rc = ineq_audit_buffer(buf, (size_t)n, epsilon, out);
    free(buf);
    return rc;
}
