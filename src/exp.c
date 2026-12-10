#include "exp.h"

#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifndef SIZE_MAX
#define SIZE_MAX ((size_t)-1)
#endif

#ifndef IRLS_CAP
#define IRLS_CAP 256
#endif

/* ---- small helpers ---------------------------------------------------- */

static int fin(double v) { return isfinite(v); }

struct IdxCtx {
    const double *z;
};

static int idx_less(const struct IdxCtx *c, size_t a, size_t b)
{
    double x = c->z[a], y = c->z[b];
    return (x > y) - (x < y);
}

/*
 * qsort_r argument order differs across libcs: the context pointer is the
 * first comparator argument on Apple/BSD, but the last on glibc/musl.
 */
#if defined(__GLIBC__) || defined(__MUSL__) || defined(__linux__)
#define EXP_QSORT_GLIBC 1
#else
#define EXP_QSORT_GLIBC 0
#endif

#if EXP_QSORT_GLIBC
static int idx_cmp(const void *a, const void *b, void *ctx)
{
    return idx_less((const struct IdxCtx *)ctx,
                    *(const size_t *)a, *(const size_t *)b);
}
#else
static int idx_cmp(void *ctx, const void *a, const void *b)
{
    return idx_less((const struct IdxCtx *)ctx,
                    *(const size_t *)a, *(const size_t *)b);
}
#endif

static void sort_index(size_t *order, size_t m, const double *z)
{
    struct IdxCtx ctx = { z };
#if EXP_QSORT_GLIBC
    qsort_r(order, m, sizeof(size_t), idx_cmp, &ctx);
#else
    qsort_r(order, m, sizeof(size_t), &ctx, idx_cmp);
#endif
}

/*
 * Exact one-dimensional weighted tau-expectile via an O(m log m) sorted-kink
 * scan. Always terminates and never depends on an iteration budget, so it is
 * used both as the IRLS fallback and inside the 2D safety net.
 */
static double expectile_1d_exact(const double *z, const double *w, size_t m,
                                 double tau)
{
    size_t *order = malloc(m * sizeof(size_t));
    if (!order) return 0.0;
    for (size_t i = 0; i < m; i++) order[i] = i;
    sort_index(order, m, z);

    double Wall = 0.0, Sall = 0.0;
    for (size_t i = 0; i < m; i++) {
        Wall += w[i];
        Sall += w[i] * z[i];
    }

    /* weighted mass strictly below the current kink */
    double Wlo = 0.0, Slo = 0.0;
    double e = z[order[m - 1]];
    for (size_t k = 0; k < m;) {
        size_t oi = order[k];
        double zk = z[oi];
        double Wk = 0.0, Sk = 0.0;
        size_t j = k;
        while (j < m && z[order[j]] == zk) {
            size_t idx = order[j];
            Wk += w[idx];
            Sk += w[idx] * zk;
            j++;
        }
        double Whi = Wall - Wlo;            /* mass at zk and above */
        double Shi = Sall - Slo;
        double Wbelow = Wlo;                /* mass strictly below zk */
        double Sbelow = Slo;

        /* self-consistent mean with zk assigned to the upper side */
        double e_up = ((1.0 - tau) * Sbelow + tau * Shi) /
                      ((1.0 - tau) * Wbelow + tau * Whi);
        /* self-consistent mean with zk assigned to the lower side */
        double e_dn = ((1.0 - tau) * (Sbelow + Sk) + tau * (Shi - Sk)) /
                      ((1.0 - tau) * (Wbelow + Wk) + tau * (Whi - Wk));

        if (e_up >= zk && e_dn <= zk) {
            e = zk;                         /* expectile sits on the kink */
            break;
        }
        if (e_up > zk) {
            /* expectile lies above zk: in the open gap it equals e_dn */
            if (j == m || e_dn < z[order[j]]) {
                e = e_dn;
                break;
            }
        }
        Wlo += Wk;
        Slo += Sk;
        k = j;
    }
    free(order);
    return e;
}

/*
 * One-dimensional weighted tau-expectile of z with (already canonical)
 * weights w, plus its minimum asymmetric loss. Strictly convex, hence a
 * unique solution. IRLS is the primary solver; the sorted-kink scan is an
 * exact fallback that always terminates.
 */
static double expectile_1d(const double *z, const double *w, size_t m,
                           double tau, double *loss_out)
{
    unsigned char *sign = malloc(m);
    if (sign) {
        for (size_t i = 0; i < m; i++) sign[i] = 1;
        for (int it = 0; it < IRLS_CAP; it++) {
            double sw = 0.0, swz = 0.0;
            for (size_t i = 0; i < m; i++) {
                double wi = w[i] * (sign[i] ? tau : 1.0 - tau);
                sw += wi;
                swz += wi * z[i];
            }
            double e = swz / sw;
            int changed = 0;
            for (size_t i = 0; i < m; i++) {
                unsigned char ns = (z[i] >= e) ? 1u : 0u;
                changed |= (ns != sign[i]);
                sign[i] = ns;
            }
            if (!changed) {
                free(sign);
                double loss = 0.0;
                for (size_t i = 0; i < m; i++) {
                    double d = z[i] - e;
                    loss += w[i] * ((d < 0.0) ? 1.0 - tau : tau) * d * d;
                }
                *loss_out = loss;
                return e;
            }
        }
        free(sign);
    }

    double e = expectile_1d_exact(z, w, m, tau);
    double loss = 0.0;
    for (size_t i = 0; i < m; i++) {
        double d = z[i] - e;
        loss += w[i] * ((d < 0.0) ? 1.0 - tau : tau) * d * d;
    }
    *loss_out = loss;
    return e;
}

/*
 * Profile sub-gradient of phi(alpha) = min_beta L in the canonical centered
 * frame (cx, cy, cw). Non-increasing in probe because the original problem
 * is convex. The intercept is solved with the exact (cap-independent)
 * one-dimensional expectile so this stays correct even on the safety net.
 * zbuf is m-element scratch storage.
 */
static double profile_subgrad(const double *cx, const double *cy,
                              const double *cw, size_t m, double tau,
                              double probe, double *zbuf, double *beta_out)
{
    for (size_t i = 0; i < m; i++)
        zbuf[i] = cy[i] - probe * cx[i];
    double beta = expectile_1d_exact(zbuf, cw, m, tau);
    if (beta_out) *beta_out = beta;

    double g = 0.0;
    for (size_t i = 0; i < m; i++) {
        double r = cy[i] - (probe * cx[i] + beta);
        /* r == 0 contributes zero regardless of the chosen sub-gradient */
        double q = (r >= 0.0) ? tau : (1.0 - tau);
        g += cw[i] * q * (-cx[i]) * r;
    }
    return g;
}

/*
 * Core solver on packed positive-weight rows (x, y, w), all finite, w > 0.
 * All hardening (canonical scaling, invariant fitting, range checks) lives
 * here so the flat and file front-ends share one implementation.
 */
static int solve_core(const double *rows, size_t m, uint64_t total_n,
                      double tau, ExpResult *out)
{
    /* ---- anchor and extrema over positive rows ----------------------- */
    double x0 = rows[0], y0 = rows[1];
    double ax = fabs(x0), ay = fabs(y0), aw = rows[2];
    double ymin = y0, ymax = y0;
    for (size_t i = 1; i < m; i++) {
        double x = rows[3 * i], y = rows[3 * i + 1], w = rows[3 * i + 2];
        if (fabs(x) > ax) ax = fabs(x);
        if (fabs(y) > ay) ay = fabs(y);
        if (w > aw) aw = w;
        if (y < ymin) ymin = y;
        if (y > ymax) ymax = y;
    }
    if (!(ax > 0.0)) return EXP_INVALID;               /* all x identical */
    int ex, ey, ew;
    (void)frexp(ax, &ex);
    (void)frexp(ay, &ey);
    (void)frexp(aw, &ew);
    /*
     * Clamp to the normal binary exponent range. For subnormal inputs frexp
     * reports -1073..-1022, whose reciprocal power of two would overflow;
     * scaling against the smallest normal exponent keeps every canonical
     * value finite (subnormals simply stay small).
     */
    if (ex < -1021) ex = -1021;
    if (ey < -1021) ey = -1021;
    if (ew < -1021) ew = -1021;
    double ix = ldexp(1.0, -ex), iy = ldexp(1.0, -ey);
    double iw = ldexp(1.0, -ew);
    double sy = ldexp(1.0, ey);

    /*
     * Center in raw space while close values are still representable, then
     * apply the exact power-of-two canonical scale. The subtraction of two
     * same-sign nearby doubles is Sterbenz-exact, so high-baseline shifts
     * cannot destroy the low-order variation.
     */
    double *cx = malloc(3 * m * sizeof(double));
    double *cy = cx + m;
    double *cw = cx + 2 * m;
    if (!cx) return EXP_IO;
    double span_x = 0.0;
    for (size_t i = 0; i < m; i++) {
        double dx = rows[3 * i] - x0;
        double dy = rows[3 * i + 1] - y0;
        cx[i] = dx * ix;
        cy[i] = dy * iy;
        cw[i] = rows[3 * i + 2] * iw;
        if (fabs(cx[i]) > span_x) span_x = fabs(cx[i]);
    }
    if (!(span_x > 0.0)) { free(cx); return EXP_INVALID; }

    unsigned char *sign = malloc(m);
    if (!sign) { free(cx); return EXP_IO; }

    /* ---- IRLS: global optimum of the strictly convex objective ------- */
    double alpha = 0.0, beta = 0.0, Wtot = 0.0;
    int converged = 0;
    for (size_t i = 0; i < m; i++) sign[i] = 1;

    for (int it = 0; it < IRLS_CAP; it++) {
        /* pass 1: total effective weight */
        double SW = 0.0;
        for (size_t i = 0; i < m; i++)
            SW += cw[i] * (sign[i] ? tau : 1.0 - tau);
        /* pass 2: weighted means of the centered coordinates */
        double mx = 0.0, my = 0.0;
        for (size_t i = 0; i < m; i++) {
            double wi = cw[i] * (sign[i] ? tau : 1.0 - tau) / SW;
            mx += wi * cx[i];
            my += wi * cy[i];
        }
        /* pass 3: cancellation-free centered cross-products */
        double Cxx = 0.0, Cxy = 0.0;
        for (size_t i = 0; i < m; i++) {
            double wi = cw[i] * (sign[i] ? tau : 1.0 - tau);
            double ux = cx[i] - mx;
            double uy = cy[i] - my;
            Cxx += wi * ux * ux;
            Cxy += wi * ux * uy;
        }
        if (!(Cxx > 0.0) || !isfinite(Cxx) || !isfinite(Cxy)) {
            free(sign);
            free(cx);
            return EXP_RANGE;
        }
        alpha = Cxy / Cxx;
        beta = my - alpha * mx;                         /* through the mean */
        Wtot = SW;

        int changed = 0;
        for (size_t i = 0; i < m; i++) {
            double r = cy[i] - (alpha * cx[i] + beta);
            unsigned char ns = (r >= 0.0) ? 1u : 0u;
            changed |= (ns != sign[i]);
            sign[i] = ns;
        }
        if (!changed) { converged = 1; break; }
    }

    /*
     * Deterministic safety net (normally never reached): bisection on the
     * slope against the monotone profile sub-gradient, each evaluation
     * solving the intercept-only expectile exactly.
     */
    if (!converged) {
        double *zbuf = malloc(m * sizeof(double));
        if (!zbuf) { free(sign); free(cx); return EXP_IO; }
        /* bracket wide enough to cover any canonical-frame slope */
        double span = 0.0;
        for (size_t i = 0; i < m; i++) {
            double axy = fabs(cy[i]) + fabs(cx[i]);
            if (axy > span) span = axy;
        }
        double lo = -8.0 * (span + 1.0);
        double hi = 8.0 * (span + 1.0);
        for (int step = 0; step < 4096; step++) {
            double glo = profile_subgrad(cx, cy, cw, m, tau, lo, zbuf, NULL);
            double ghi = profile_subgrad(cx, cy, cw, m, tau, hi, zbuf, NULL);
            if (glo <= 0.0 && ghi >= 0.0) break;
            if (glo > 0.0) lo -= (hi - lo);
            else hi += (hi - lo);
        }
        for (int step = 0; step < 160; step++) {
            double mid = 0.5 * (lo + hi);
            double gm = profile_subgrad(cx, cy, cw, m, tau, mid, zbuf, NULL);
            if (gm >= 0.0) hi = mid;
            else lo = mid;
        }
        alpha = 0.5 * (lo + hi);
        (void)profile_subgrad(cx, cy, cw, m, tau, alpha, zbuf, &beta);
        free(zbuf);
    }
    free(sign);

    /* ---- back to physical units -------------------------------------- */
    /* a = alpha * sy/sx, ratio of powers of two -> exact */
    double a = alpha * ldexp(1.0, ey - ex);
    double b = y0 - a * x0 + beta * sy;
    if (!isfinite(a) || !isfinite(b)) { free(cx); return EXP_RANGE; }

    /* ---- final statistics in the canonical centered frame ------------- */
    double *z = malloc(m * sizeof(double));
    if (!z) { free(cx); return EXP_IO; }

    double lopt = 0.0, wabove = 0.0;
    int y_const = (ymin == ymax);
    Wtot = 0.0;
    for (size_t i = 0; i < m; i++) {
        double r = cy[i] - (alpha * cx[i] + beta);
        double q = (r < 0.0) ? 1.0 - tau : tau;
        double term = cw[i] * q * r * r;
        if (!isfinite(term)) { free(z); free(cx); return EXP_RANGE; }
        lopt += term;
        if (r > 0.0) wabove += cw[i];
        Wtot += cw[i];
        z[i] = cy[i];
    }
    if (!isfinite(lopt) || !(Wtot > 0.0)) { free(z); free(cx); return EXP_RANGE; }

    double lnull = 0.0;
    if (!y_const) (void)expectile_1d(z, cw, m, tau, &lnull);
    free(z);

    double loss = sqrt(lopt / Wtot) * sy;
    double r2 = 0.0;
    uint32_t flags = 0;
    if (!y_const) {
        if (!(lnull > 0.0) || !isfinite(lnull)) { free(cx); return EXP_RANGE; }
        r2 = 1.0 - lopt / lnull;
        if (r2 < 0.0 && r2 > -1e-12) r2 = 0.0;
        if (r2 > 1.0 && r2 < 1.0 + 1e-12) r2 = 1.0;
        if (!(r2 >= 0.0 && r2 <= 1.0)) { free(cx); return EXP_RANGE; }
        flags = EXP_PSEUDO_R2;
    }
    double share = wabove / Wtot;
    if (!isfinite(loss) || !isfinite(share) || loss < 0.0) {
        free(cx);
        return EXP_RANGE;
    }

    free(cx);
    *out = (ExpResult){
        total_n, (uint64_t)m, flags, tau, a, b, loss, r2, share
    };
    return EXP_OK;
}

/* ---- public flat front-end -------------------------------------------- */

int exp_flat(const double *flat, size_t n, double tau, size_t shard_rows,
             ExpResult *out)
{
    (void)shard_rows;
    if (!flat || !out) return EXP_INVALID;
    if (!fin(tau) || tau <= 0.0 || tau >= 1.0) return EXP_INVALID;

    size_t m = 0;
    for (size_t i = 0; i < n; i++) {
        double x = flat[3 * i], y = flat[3 * i + 1], w = flat[3 * i + 2];
        if (!fin(x) || !fin(y) || !fin(w) || w < 0.0) return EXP_INVALID;
        if (w > 0.0) m++;
    }
    if (m < 2) return EXP_INVALID;

    double *rows = malloc(m * 3 * sizeof(double));
    if (!rows) return EXP_IO;
    size_t k = 0;
    double first_x = 0.0;
    int have = 0, varied = 0;
    for (size_t i = 0; i < n; i++) {
        double w = flat[3 * i + 2];
        if (w <= 0.0) continue;
        double x = flat[3 * i], y = flat[3 * i + 1];
        rows[3 * k] = x;
        rows[3 * k + 1] = y;
        rows[3 * k + 2] = w;
        if (!have) { first_x = x; have = 1; }
        else if (x != first_x) varied = 1;
        k++;
    }
    if (!varied) { free(rows); return EXP_INVALID; }

    int rc = solve_core(rows, m, (uint64_t)n, tau, out);
    free(rows);
    return rc;
}

/* ---- little-endian decoding for the binary file layout ---------------- */

static uint64_t load_u64le(const unsigned char *p)
{
    uint64_t v = 0;
    for (int i = 7; i >= 0; i--) v = (v << 8) | (uint64_t)p[i];
    return v;
}

static double load_f64le(const unsigned char *p)
{
    uint64_t u = load_u64le(p);
    double d;
    memcpy(&d, &u, sizeof(d));
    return d;
}

int exp_file(const char *path, double tau, size_t shard_rows, ExpResult *out)
{
    if (!path || !out) return EXP_INVALID;
    if (!fin(tau) || tau <= 0.0 || tau >= 1.0) return EXP_INVALID;
    if (shard_rows == 0) shard_rows = 1;

    FILE *f = fopen(path, "rb");
    if (!f) return EXP_IO;

    unsigned char hdr[24];
    size_t hgot = fread(hdr, 1, 24, f);
    if (hgot != 24 || memcmp(hdr, "EXPR01\0\0", 8) != 0) {
        fclose(f);
        /* opening a directory typically succeeds but cannot be read */
        return hgot == 0 ? EXP_IO : EXP_INVALID;
    }
    uint64_t n = load_u64le(hdr + 8);
    uint64_t layout = load_u64le(hdr + 16);
    if (layout > 1u) { fclose(f); return EXP_INVALID; }
    if (n > SIZE_MAX / 24u) { fclose(f); return EXP_INVALID; }

    if (fseeko(f, 0, SEEK_END) != 0) { fclose(f); return EXP_IO; }
    long fsz = ftello(f);
    if (fsz < 0) { fclose(f); return EXP_IO; }
    if ((uint64_t)fsz != 24u + 24u * n) { fclose(f); return EXP_INVALID; }
    if (fseeko(f, 24, SEEK_SET) != 0) { fclose(f); return EXP_IO; }

    double *all = malloc((size_t)n * 3 * sizeof(double));
    if (!all) { fclose(f); return EXP_IO; }

    size_t chunk = shard_rows;
    if (chunk > (size_t)n) chunk = (size_t)n;
    if (chunk == 0) chunk = 1;
    unsigned char *buf = malloc(chunk * 24u);
    if (!buf) { free(all); fclose(f); return EXP_IO; }

    int rc = EXP_OK;
    size_t done = 0;
    while (done < (size_t)n) {
        size_t want = (size_t)n - done;
        if (want > chunk) want = chunk;
        size_t got = fread(buf, 24, want, f);
        if (got != want) { rc = EXP_IO; break; }
        for (size_t j = 0; j < got; j++) {
            const unsigned char *r = buf + 24 * j;
            double x = load_f64le(r);
            double y = load_f64le(r + 8);
            double w;
            if (layout == 0u) {
                w = load_f64le(r + 16);
            } else {
                uint64_t c = load_u64le(r + 16);
                if (c > (uint64_t)1 << 53) { rc = EXP_INVALID; break; }
                w = (double)c;
            }
            if (!fin(x) || !fin(y) || !fin(w) || w < 0.0) {
                rc = EXP_INVALID;
                break;
            }
            size_t idx = done + j;
            all[3 * idx] = x;
            all[3 * idx + 1] = y;
            all[3 * idx + 2] = w;
        }
        if (rc != EXP_OK) break;
        done += got;
    }
    free(buf);
    fclose(f);
    if (rc != EXP_OK) { free(all); return rc; }

    rc = exp_flat(all, (size_t)n, tau, shard_rows, out);
    free(all);
    return rc;
}
