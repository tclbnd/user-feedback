#include "anova.h"
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

int anova_audit_buffer(const double *rows, size_t n, anova_result_t *out) {
    if (!rows || !out || n == 0) return -1;

    double gw[16];
    double gwy[16];
    double gwy2[16];
    int gcnt[16];
    int gseen[16];
    memset(gw, 0, sizeof(gw));
    memset(gwy, 0, sizeof(gwy));
    memset(gwy2, 0, sizeof(gwy2));
    memset(gcnt, 0, sizeof(gcnt));
    memset(gseen, 0, sizeof(gseen));

    double total_w = 0.0, total_wy = 0.0, total_wy2 = 0.0;
    uint64_t pos = 0;

    for (size_t i = 0; i < n; ++i) {
        double gd = rows[3 * i];
        double y = rows[3 * i + 1];
        double w = rows[3 * i + 2];
        if (!isfinite(gd) || !isfinite(y) || !isfinite(w)) return -1;
        int g = (int)gd;
        if ((double)g != gd || g < 0 || g >= ANOVA_MAX_GROUPS || w < 0.0) return -1;
        gseen[g] = 1;
        if (w == 0.0) continue;
        pos++;
        gw[g] += w;
        gwy[g] += w * y;
        gwy2[g] += w * y * y;
        gcnt[g]++;
        total_w += w;
        total_wy += w * y;
        total_wy2 += w * y * y;
    }

    uint64_t K = 0;
    for (int g = 0; g < 16; ++g) {
        if (gseen[g]) K++;
    }
    if (K < 2 || total_w <= 0.0) return -1;

    double mu = total_wy / total_w;
    double var_total = total_wy2 / total_w - mu * mu;
    double var_between = 0.0;
    double var_within = 0.0;
    double min_mu = 1e300, max_mu = -1e300;
    double sum_a = 0.0, sum_amu = 0.0;
    int can_welch = 1;
    double a_arr[16], mu_arr[16];
    int idx = 0;

    for (int g = 0; g < 16; ++g) {
        if (gw[g] <= 0.0) continue;
        double mug = gwy[g] / gw[g];
        double vg = gwy2[g] / gw[g] - mug * mug;
        var_between += (gw[g] / total_w) * (mug - mu) * (mug - mu);
        var_within += (gw[g] / total_w) * vg;
        if (mug < min_mu) min_mu = mug;
        if (mug > max_mu) max_mu = mug;
        if (gcnt[g] <= 1 || vg <= 0.0) {
            can_welch = 0;
        } else {
            double s2 = vg * (double)gcnt[g] / (double)(gcnt[g] - 1);
            double ag = (double)gcnt[g] / s2;
            a_arr[idx] = ag;
            mu_arr[idx] = mug;
            sum_a += ag;
            sum_amu += ag * mug;
            idx++;
        }
    }

    double n_eff = total_w;
    double eta_sq = (var_total > 0.0) ? (var_between / var_total) : 0.0;
    double msb = n_eff * var_between / (double)(K - 1);
    double msw = (n_eff > (double)K) ? (n_eff * var_within / (n_eff - (double)K)) : 0.0;

    memset(out, 0, sizeof(*out));
    out->n = (uint64_t)n;
    out->positive = pos;
    out->active_groups = K;
    out->n_eff = n_eff;
    out->grand_mean = mu;
    out->var_total = var_total;
    out->var_between = var_between;
    out->var_within = var_within;
    out->eta_sq = eta_sq;
    if (n_eff > (double)K && msw > 0.0) {
        out->has_f_classic = 1;
        out->f_classic = msb / msw;
        out->has_omega_sq = 1;
        out->omega_sq = (n_eff * var_between - (double)(K - 1) * msw) / (n_eff * var_total + msw);
    }
    if (can_welch && idx == (int)K) {
        double mu_w = sum_amu / sum_a;
        double num = 0.0, lam = 0.0;
        int j = 0;
        for (int g = 0; g < 16; ++g) {
            if (gw[g] <= 0.0) continue;
            num += a_arr[j] * (mu_arr[j] - mu_w) * (mu_arr[j] - mu_w);
            double t = 1.0 - a_arr[j] / sum_a;
            lam += (t * t) / (double)(gcnt[g] - 1);
            j++;
        }
        lam *= 3.0 / (double)(K * K - 1);
        out->has_welch = 1;
        out->welch_f = (num / (double)(K - 1)) / (1.0 + (2.0 * (double)(K - 2) / 3.0) * lam);
        out->welch_df2 = 1.0 / lam;
    }
    if (var_within > 0.0) {
        out->has_max_g = 1;
        out->max_pairwise_g = (max_mu - min_mu) / sqrt(var_within);
    }
    return 0;
}

int anova_audit_file(const char *path, anova_result_t *out) {
    if (!path || !out) return -1;
    FILE *fp = fopen(path, "rb");
    if (!fp) return -3;
    char hdr[24];
    if (fread(hdr, 1, 24, fp) != 24 || memcmp(hdr, "ANVST01\0", 8) != 0) {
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
    int rc = anova_audit_buffer(buf, (size_t)n, out);
    free(buf);
    return rc;
}
