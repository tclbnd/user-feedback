#include "ineq.h"
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    double y;   /* raw value while validating; normalized ratio y/mu later */
    double w;   /* raw weight while validating; normalized share w/W later */
    int g;
} rec_t;

static int cmp_rec(const void *a, const void *b) {
    const rec_t *ra = (const rec_t *)a;
    const rec_t *rb = (const rec_t *)b;
    if (ra->y < rb->y) return -1;
    if (ra->y > rb->y) return 1;
    return 0;
}

static double clamp01(double x) {
    if (x < 0.0) return 0.0;
    if (x > 1.0) return 1.0;
    return x;
}

/*
 * Core audit over n records laid out as (group, value, weight) doubles.
 * All dimensionless indices are computed from normalized weight shares
 * p_i = w_i / W and value ratios r_i = y_i / mu, which makes Gini, the
 * entropy indices, Atkinson and the Lorenz ordinates exactly invariant to
 * uniform value scaling, uniform positive weight scaling, population
 * replication, group renumbering and row permutation -- including extreme
 * magnitudes where raw totals would overflow or underflow.
 */
int ineq_audit_buffer(const double *rows, size_t n, double epsilon, ineq_result_t *out) {
    if (!rows || !out || n == 0) return -1;
    if (!isfinite(epsilon) || epsilon <= 0.0 || epsilon > 10.0 ||
        fabs(epsilon - 1.0) < 1e-6) {
        return -1;
    }
    if (n > SIZE_MAX / (3 * sizeof(double)) ||
        n > SIZE_MAX / sizeof(rec_t)) {
        return -1;
    }

    double *grp_w = (double *)calloc(INEQ_MAX_GROUPS, sizeof(double));
    double *grp_wy = (double *)calloc(INEQ_MAX_GROUPS, sizeof(double));
    rec_t *arr = (rec_t *)malloc(n * sizeof(rec_t));
    if (!grp_w || !grp_wy || !arr) {
        free(grp_w);
        free(grp_wy);
        free(arr);
        return -2;
    }

    /* ---- pass 1: validate, ignore zero-weight rows, track scale maxima ---- */
    double wmax = 0.0;
    double ymax = 0.0;
    size_t pos = 0;

    for (size_t i = 0; i < n; ++i) {
        double gd = rows[3 * i];
        double y = rows[3 * i + 1];
        double w = rows[3 * i + 2];
        if (!isfinite(gd) || !isfinite(y) || !isfinite(w)) {
            free(grp_w);
            free(grp_wy);
            free(arr);
            return -1;
        }
        int g = (int)gd;
        if ((double)g != gd || g < 0 || g >= INEQ_MAX_GROUPS ||
            y < 0.0 || w < 0.0) {
            free(grp_w);
            free(grp_wy);
            free(arr);
            return -1;
        }
        if (w == 0.0) {
            /* stopped meter: fully ignored, never touches group counts */
            continue;
        }
        arr[pos].y = y;
        arr[pos].w = w;
        arr[pos].g = g;
        pos++;
        if (w > wmax) wmax = w;
        if (y > ymax) ymax = y;
    }

    if (pos == 0 || wmax <= 0.0 || ymax <= 0.0) {
        free(grp_w);
        free(grp_wy);
        free(arr);
        return -1;
    }

    /*
     * Normalize weights and values independently against their own maxima.
     * Because every index depends only on weight shares w_i/W and value
     * ratios y_i/mu, uniform value scaling and uniform weight scaling cancel
     * exactly, and the two scales never interact in a way that could
     * overflow or underflow -- even when they point to opposite extremes of
     * the floating-point exponent range.
     */
    double wsum_rel = 0.0;
    double wysum_rel = 0.0;
    for (size_t i = 0; i < pos; ++i) {
        arr[i].w = arr[i].w / wmax;          /* in (0, 1] */
        arr[i].y = arr[i].y / ymax;          /* in [0, 1] */
        wsum_rel += arr[i].w;
        wysum_rel += arr[i].w * arr[i].y;
    }
    if (!(wsum_rel > 0.0) || !(wysum_rel > 0.0)) {
        free(grp_w);
        free(grp_wy);
        free(arr);
        return -1;
    }

    qsort(arr, pos, sizeof(rec_t), cmp_rec);

    /* ---- pass 2: weight shares p, value ratios r, group accumulations ---- */
    int has_zero = 0;
    for (size_t i = 0; i < pos; ++i) {
        double p = arr[i].w / wsum_rel;
        double r = arr[i].y * (wsum_rel / wysum_rel);   /* r = y'/mu' */
        arr[i].w = p;
        arr[i].y = r;
        int g = arr[i].g;
        grp_w[g] += p;
        grp_wy[g] += p * r;
        if (r == 0.0) has_zero = 1;
    }
    /* weighted mean expressed on the normalized value scale; the physical
     * mean mu is mu_norm * ymax, which we report directly */
    double mu_norm = wysum_rel / wsum_rel;
    double mu = mu_norm * ymax;
    if (!isfinite(mu) || mu <= 0.0) {
        free(grp_w);
        free(grp_wy);
        free(arr);
        return -1;
    }

    /* ---- Gini, GE(1), GE(0) and Atkinson log-sum-exp accumulator ---- */
    double gini_num = 0.0;
    double cum_p = 0.0;
    double theil_t = 0.0;
    double theil_l = 0.0;
    double alpha = 1.0 - epsilon;
    double atk_lse = 0.0;      /* running log-sum-exp, anchored at first term */
    double atk_sum = 0.0;
    int atk_have = 0;
    double atk_zero_mass = 0.0;   /* weight share on zero values, eps > 1 */
    for (size_t i = 0; i < pos; ++i) {
        double p = arr[i].w;
        double r = arr[i].y;
        cum_p += p;
        /* G = sum_k p_k r_k (2 C_<k + p_k - 1); invariant to tie ordering */
        gini_num += p * r * (2.0 * cum_p - p - 1.0);
        if (r > 0.0) {
            double lr = log(r);
            theil_t += p * r * lr;             /* GE(1), q_i = p_i r_i */
            theil_l += p * (-lr);              /* GE(0) / MLD */
            double le = log(p) + alpha * lr;
            if (!atk_have) {
                atk_lse = le;
                atk_sum = 1.0;
                atk_have = 1;
            } else if (le > atk_lse) {
                atk_sum = atk_sum * exp(atk_lse - le) + 1.0;
                atk_lse = le;
            } else {
                atk_sum += exp(le - atk_lse);
            }
        } else if (epsilon > 1.0) {
            atk_zero_mass += p;
        }
    }
    double gini = gini_num;
    if (gini < 0.0 && gini > -1e-12) gini = 0.0;
    if (gini > 1.0) gini = 1.0;

    /* ---- between-group components ---- */
    double theil_tb = 0.0;
    double theil_lb = 0.0;
    uint64_t active = 0;

    for (int g = 0; g < INEQ_MAX_GROUPS; ++g) {
        double pg = grp_w[g];                         /* group weight share */
        if (pg <= 0.0) continue;
        active++;
        double rg = grp_wy[g] / grp_w[g];            /* mean ratio mu_g/mu */
        if (!(rg > 0.0)) continue;                   /* zero-income group */
        double sg = pg * rg;                          /* group income share */
        double lrg = log(rg);
        theil_tb += sg * lrg;
        theil_lb += pg * (-lrg);
    }

    /*
     * The within components are the exact residuals of the decompositions,
     * which guarantees T = T_B + T_W and L = L_B + L_W bit-for-bit while
     * remaining identical to the textbook group sums up to rounding.
     */
    double theil_tw = theil_t - theil_tb;
    double theil_lw = has_zero ? 0.0 : theil_l - theil_lb;

    /* ---- Atkinson evaluated entirely in log space ---- */
    double atkinson;
    if (epsilon > 1.0 && atk_zero_mass > 0.0) {
        atkinson = 1.0;                             /* limit A_eps -> 1 */
    } else if (!atk_have) {
        atkinson = 1.0;            /* all positive mass below fp floor */
    } else {
        double log_esum = atk_lse + log(atk_sum);
        double log_ede = log_esum / alpha;
        atkinson = clamp01(1.0 - exp(log_ede));
    }

    /* ---- Lorenz deciles with within-record linear interpolation ---- */
    double lorenz[10];
    double cp = 0.0;       /* cumulative weight share before record k */
    double cl = 0.0;       /* cumulative income share before record k */
    size_t k = 0;
    for (int d = 1; d <= 10; ++d) {
        if (d == 10) {
            lorenz[d - 1] = 1.0;
            continue;
        }
        double target = (double)d / 10.0;
        while (k < pos && cp + arr[k].w < target) {
            cp += arr[k].w;
            cl += arr[k].w * arr[k].y;
            k++;
        }
        if (k >= pos) {
            lorenz[d - 1] = 1.0;
        } else {
            double frac = (target - cp) / arr[k].w;
            lorenz[d - 1] = cl + frac * arr[k].w * arr[k].y;
        }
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
    out->atkinson = atkinson;
    memcpy(out->lorenz, lorenz, sizeof(lorenz));

    free(grp_w);
    free(grp_wy);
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
    if (n > SIZE_MAX / 24) {
        fclose(fp);
        return -1;
    }

    double *buf = (double *)malloc((size_t)n * 3 * sizeof(double));
    if (!buf) {
        fclose(fp);
        return -2;
    }
    size_t rd = fread(buf, sizeof(double), (size_t)n * 3, fp);
    if (rd != (size_t)n * 3) {
        free(buf);
        fclose(fp);
        return -1;
    }
    int rc = ineq_audit_buffer(buf, (size_t)n, epsilon, out);
    free(buf);
    if (rc == 0 && fgetc(fp) != EOF) {
        rc = -1;                                   /* trailing bytes */
    }
    fclose(fp);
    return rc;
}
