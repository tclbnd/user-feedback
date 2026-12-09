#include "deming.h"
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define HEADER_BYTES 24u
#define ROW_BYTES 24u
#define MAX_SHARD_ROWS 16384u
#define COUNT_MAX (UINT64_C(1) << 53)
/* Once |log2(lambda*Sxx/Syy)| exceeds this, the limiting single-axis
 * solution is used; the neglected terms are below 2^-1000 relative. */
#define REGIME_GAP 1000

/* ---- compensated (Kahan) summation ------------------------------------ */

typedef struct {
    double s, c;
} KSum;

static void kadd(KSum *k, double v) {
    double y = v - k->c;
    double t = k->s + y;
    k->c = (t - k->s) - y;
    k->s = t;
}

/* ---- pass 1: validation plus bounding statistics ----------------------- */

typedef struct {
    uint64_t pos;
    double wmax, xmin, xmax, ymin, ymax;
} Scan;

static int scan_row(Scan *sc, double x, double y, double w) {
    if (!isfinite(x) || !isfinite(y) || !isfinite(w) || w < 0.0) return -1;
    if (w > 0.0) {
        if (sc->pos == 0) {
            sc->xmin = sc->xmax = x;
            sc->ymin = sc->ymax = y;
            sc->wmax = w;
        } else {
            if (x < sc->xmin) sc->xmin = x;
            if (x > sc->xmax) sc->xmax = x;
            if (y < sc->ymin) sc->ymin = y;
            if (y > sc->ymax) sc->ymax = y;
            if (w > sc->wmax) sc->wmax = w;
        }
        sc->pos++;
    }
    return 0;
}

/* ---- normalisation context ----------------------------------------------
 * Statistics are invariant to weight rescaling and to affine changes of
 * coordinates, so moments are accumulated for v = w/wmax, u = (x-cx)/sx,
 * t = (y-cy)/sy, all of which are bounded by 1 in magnitude. */

typedef struct {
    double wmax, cx, cy, sx, sy;
} Ctx;

static void make_ctx(const Scan *sc, Ctx *c) {
    double sx, sy;
    c->wmax = sc->wmax;
    c->cx = sc->xmin * 0.5 + sc->xmax * 0.5;
    c->cy = sc->ymin * 0.5 + sc->ymax * 0.5;
    sx = sc->xmax > sc->xmin ? sc->xmax * 0.5 - sc->xmin * 0.5 : 1.0;
    sy = sc->ymax > sc->ymin ? sc->ymax * 0.5 - sc->ymin * 0.5 : 1.0;
    if (!(sx > 0.0) || !isfinite(sx)) sx = 1.0;
    if (!(sy > 0.0) || !isfinite(sy)) sy = 1.0;
    c->sx = sx;
    c->sy = sy;
}

/* ---- pass 2: normalised moments ----------------------------------------- */

typedef struct {
    KSum V, U, T, UU, TT, UT;
} Acc;

static void acc_row(Acc *a, const Ctx *c, double x, double y, double w) {
    double v, u, t;
    if (!(w > 0.0)) return;
    v = w / c->wmax;
    u = (x - c->cx) / c->sx;
    t = (y - c->cy) / c->sy;
    kadd(&a->V, v);
    kadd(&a->U, v * u);
    kadd(&a->T, v * t);
    kadd(&a->UU, v * u * u);
    kadd(&a->TT, v * t * t);
    kadd(&a->UT, v * u * t);
}

/* ---- scaled-floating helpers ---------------------------------------------
 * Quantities that may exceed the double exponent range are carried as a
 * mantissa in [1, 2) (sign preserved) plus a power-of-two exponent. */

static double fnorm(double m, int *e) {
    double a = fabs(m);
    if (a == 0.0) return m;
    while (a >= 2.0) {
        m *= 0.5;
        a *= 0.5;
        *e += 1;
    }
    while (a < 1.0) {
        m *= 2.0;
        a *= 2.0;
        *e -= 1;
    }
    return m;
}

/* ---- final statistics ---------------------------------------------------- */

static int finish(uint64_t n, uint64_t pos, double ratio, const Ctx *c,
                  const Acc *ac, DemingResult *res) {
    DemingResult out;
    double V, U, T, mU, mT, a0, b0, c0;
    double slope, intercept, rmse, ve;
    int el, ex, ey, ea, eb, cmpAB;
    double ml, mx, my, qm, ma, mb;

    out.n = n;
    out.positive = pos;
    out.flags = 0;
    out.slope = out.intercept = out.orth_rmse = NAN;
    out.pearson_r = out.var_explained = NAN;

    V = ac->V.s;
    U = ac->U.s;
    T = ac->T.s;
    mU = U / V;
    mT = T / V;
    a0 = ac->UU.s - U * mU; /* Sxx / (wmax*sx^2) */
    b0 = ac->TT.s - T * mT; /* Syy / (wmax*sy^2) */
    c0 = ac->UT.s - U * mT; /* Sxy / (wmax*sx*sy) */
    if (a0 < 0.0) a0 = 0.0;
    if (b0 < 0.0) b0 = 0.0;
    if (a0 == 0.0 || b0 == 0.0) c0 = 0.0;

    /* All positive-weight rows coincide: nothing is defined. */
    if (a0 == 0.0 && b0 == 0.0) {
        *res = out;
        return DEMING_OK;
    }

    if (a0 > 0.0 && b0 > 0.0) {
        double r = c0 / sqrt(a0 * b0);
        if (r > 1.0) r = 1.0;
        if (r < -1.0) r = -1.0;
        out.pearson_r = r;
        out.flags |= DEMING_LINEAR;
    }

    /* A = lambda*Sxx and B = Syy, as mantissa/exponent pairs. */
    ml = frexp(ratio, &el);
    mx = frexp(c->sx, &ex);
    my = frexp(c->sy, &ey);
    qm = mx / my;
    ea = 0;
    eb = 0;
    ma = 0.0;
    mb = 0.0;
    if (a0 > 0.0) {
        int es;
        double ms = frexp(a0, &es);
        ea = el + 2 * (ex - ey) + es;
        ma = fnorm(ml * qm * qm * ms, &ea);
    }
    if (b0 > 0.0) {
        mb = fnorm(frexp(b0, &eb), &eb);
    }
    if (ma == 0.0) cmpAB = mb == 0.0 ? 0 : -1;
    else if (mb == 0.0) cmpAB = 1;
    else cmpAB = ea > eb ? 1 : (ea < eb ? -1 : (ma > mb ? 1 : (ma < mb ? -1 : 0)));

    /* Sxy == 0 with lambda*Sxx <= Syy: vertical or non-unique direction. */
    if (c0 == 0.0 && cmpAB <= 0) {
        *res = out;
        return DEMING_OK;
    }
    out.flags |= DEMING_FIT;

    if (mb == 0.0) {
        /* All positive-weight rows share one y: horizontal line. */
        slope = 0.0;
        rmse = 0.0;
        ve = 1.0;
    } else if (cmpAB > 0 && ea - eb > REGIME_GAP) {
        /* Errors effectively confined to the y axis: b = Sxy/Sxx. */
        int ec0 = 0, ea0 = 0;
        double mc0 = fnorm(frexp(c0, &ec0), &ec0);
        double ma0 = fnorm(frexp(a0, &ea0), &ea0);
        double d0 = a0 * b0 - c0 * c0;
        slope = ldexp((my / mx) * (mc0 / ma0), (ey - ex) + (ec0 - ea0));
        if (d0 < 0.0) d0 = 0.0;
        rmse = ldexp(my * sqrt(d0 / (a0 * V)), ey);
        ve = 1.0;
    } else if (cmpAB < 0 && eb - ea > REGIME_GAP) {
        /* Errors effectively confined to the x axis: b = Syy/Sxy. */
        int ec0 = 0, eb0 = 0;
        double mc0 = fnorm(frexp(c0, &ec0), &ec0);
        double mb0 = fnorm(frexp(b0, &eb0), &eb0);
        double d0 = a0 * b0 - c0 * c0;
        double g;
        int E, k, rr;
        slope = ldexp((my / mx) * (mb0 / mc0), (ey - ex) + (eb0 - ec0));
        if (d0 < 0.0) d0 = 0.0;
        g = ml * mx * mx * (d0 / (b0 * V));
        E = el + 2 * ex;
        k = (int)floor(E / 2.0);
        rr = E - 2 * k;
        rmse = ldexp(sqrt(g * (rr ? 2.0 : 1.0)), k);
        ve = 1.0;
    } else {
        /* General case on the matrix [[A, C], [C, B]] scaled by 2^-emax. */
        int eL, ec, emax, ed, ep, ec0, em, E, k, rr;
        double mL, mc, as, bs, cs, root, mup, det, mum, md, mp, mc0, mm, g;
        eL = el + 2 * (ex - ey);
        mL = fnorm(ml * qm * qm, &eL);
        ec = 0;
        mc = 0.0;
        if (c0 != 0.0) {
            int et;
            double mt = frexp(fabs(c0), &et);
            int h = (int)floor(eL / 2.0);
            int r2 = eL - 2 * h;
            ec = h + et;
            mc = fnorm(sqrt(mL * (r2 ? 2.0 : 1.0)) * mt, &ec);
        }
        emax = ea > eb ? ea : eb;
        if (mc != 0.0 && ec > emax) emax = ec;
        as = ldexp(ma, ea - emax);
        bs = ldexp(mb, eb - emax);
        cs = ldexp(mc, ec - emax);
        if (c0 < 0.0) cs = -cs;
        root = hypot(as - bs, 2.0 * cs);
        mup = 0.5 * (as + bs + root);
        det = as * bs - cs * cs;
        if (det < 0.0) det = 0.0;
        mum = mup > 0.0 ? det / mup : 0.0;
        ed = 0;
        ep = 0;
        ec0 = 0;
        if (cmpAB >= 0) {
            /* b = lambda*Sxy / (mu+ - Syy) */
            md = fnorm(frexp(mup - bs, &ed), &ed);
            mp = fnorm(ml * qm, &ep);
            mc0 = fnorm(frexp(c0, &ec0), &ec0);
            slope = ldexp(mp * (mc0 / md), ep + el + ex - ey + ec0 - ed - emax);
        } else {
            /* b = (mu+ - lambda*Sxx) / Sxy */
            md = fnorm(frexp(mup - as, &ed), &ed);
            mc0 = fnorm(frexp(c0, &ec0), &ec0);
            slope = ldexp((my / mx) * (md / mc0), (ey - ex) + emax + ed - ec0);
        }
        em = 0;
        mm = fnorm(frexp(mum, &em), &em);
        g = mm / V;
        E = 2 * ey + em + emax;
        k = (int)floor(E / 2.0);
        rr = E - 2 * k;
        rmse = ldexp(my * sqrt(g * (rr ? 2.0 : 1.0)), k);
        ve = mup > 0.0 ? 1.0 - mum / mup : 0.0;
        if (ve < 0.0) ve = 0.0;
        if (ve > 1.0) ve = 1.0;
    }
    if (!isfinite(slope) || !isfinite(rmse)) return DEMING_RANGE;
    intercept = (c->cy + c->sy * mT) - slope * (c->cx + c->sx * mU);
    if (!isfinite(intercept)) return DEMING_RANGE;
    out.slope = slope;
    out.intercept = intercept;
    out.orth_rmse = rmse;
    out.var_explained = ve;
    *res = out;
    return DEMING_OK;
}

/* ---- entry points -------------------------------------------------------- */

int deming_flat(const double *flat, size_t n, double ratio, size_t shard_rows,
                DemingResult *res) {
    Scan sc = {0, 0.0, 0.0, 0.0, 0.0, 0.0};
    Ctx c;
    Acc a = {{0.0, 0.0}, {0.0, 0.0}, {0.0, 0.0},
             {0.0, 0.0}, {0.0, 0.0}, {0.0, 0.0}};
    size_t i;
    if (!res) return DEMING_INVALID;
    if (!isfinite(ratio) || ratio <= 0.0) return DEMING_INVALID;
    if (shard_rows == 0) return DEMING_INVALID;
    if (n == 0 || !flat) return DEMING_INVALID;
    for (i = 0; i < n; i++) {
        if (scan_row(&sc, flat[3 * i], flat[3 * i + 1], flat[3 * i + 2]))
            return DEMING_INVALID;
    }
    if (sc.pos == 0) return DEMING_INVALID;
    make_ctx(&sc, &c);
    for (i = 0; i < n; i++)
        acc_row(&a, &c, flat[3 * i], flat[3 * i + 1], flat[3 * i + 2]);
    return finish((uint64_t)n, sc.pos, ratio, &c, &a, res);
}

static int parse_row(const unsigned char *p, uint64_t layout, double *x,
                     double *y, double *w) {
    memcpy(x, p, 8);
    memcpy(y, p + 8, 8);
    if (layout == 0) {
        memcpy(w, p + 16, 8);
    } else {
        uint64_t cnt;
        memcpy(&cnt, p + 16, 8);
        if (cnt > COUNT_MAX) return -1;
        *w = (double)cnt;
    }
    return 0;
}

int deming_file(const char *path, double ratio, size_t shard_rows,
                DemingResult *res) {
    FILE *f;
    unsigned char hdr[HEADER_BYTES];
    unsigned char *buf;
    uint64_t n, layout, left;
    size_t shard;
    long sz;
    Scan sc = {0, 0.0, 0.0, 0.0, 0.0, 0.0};
    Ctx c;
    Acc a = {{0.0, 0.0}, {0.0, 0.0}, {0.0, 0.0},
             {0.0, 0.0}, {0.0, 0.0}, {0.0, 0.0}};
    int rc = DEMING_OK;

    if (!path || !res) return DEMING_INVALID;
    if (!isfinite(ratio) || ratio <= 0.0) return DEMING_INVALID;
    if (shard_rows == 0) return DEMING_INVALID;
    f = fopen(path, "rb");
    if (!f) return DEMING_IO;
    if (fread(hdr, 1, HEADER_BYTES, f) != HEADER_BYTES ||
        memcmp(hdr, "DEMG01\0\0", 8) != 0) {
        fclose(f);
        return DEMING_INVALID;
    }
    memcpy(&n, hdr + 8, 8);
    memcpy(&layout, hdr + 16, 8);
    if (layout > 1 || n > (UINT64_MAX - HEADER_BYTES) / ROW_BYTES) {
        fclose(f);
        return DEMING_INVALID;
    }
    if (fseek(f, 0, SEEK_END) != 0 || (sz = ftell(f)) < 0) {
        fclose(f);
        return DEMING_IO;
    }
    if ((uint64_t)sz != HEADER_BYTES + ROW_BYTES * n) {
        fclose(f);
        return DEMING_INVALID;
    }
    shard = shard_rows > MAX_SHARD_ROWS ? MAX_SHARD_ROWS : shard_rows;
    buf = (unsigned char *)malloc(shard * ROW_BYTES);
    if (!buf) {
        fclose(f);
        return DEMING_IO;
    }
    if (fseek(f, HEADER_BYTES, SEEK_SET) != 0) rc = DEMING_IO;
    left = n;
    while (rc == DEMING_OK && left > 0) {
        size_t want = left < shard ? (size_t)left : shard;
        size_t got = fread(buf, ROW_BYTES, want, f);
        size_t i;
        if (got != want) {
            rc = ferror(f) ? DEMING_IO : DEMING_INVALID;
            break;
        }
        for (i = 0; i < got; i++) {
            double x, y, w;
            if (parse_row(buf + i * ROW_BYTES, layout, &x, &y, &w) ||
                scan_row(&sc, x, y, w)) {
                rc = DEMING_INVALID;
                break;
            }
        }
        left -= got;
    }
    if (rc == DEMING_OK && sc.pos == 0) rc = DEMING_INVALID;
    if (rc == DEMING_OK) make_ctx(&sc, &c);
    if (rc == DEMING_OK && fseek(f, HEADER_BYTES, SEEK_SET) != 0)
        rc = DEMING_IO;
    left = n;
    while (rc == DEMING_OK && left > 0) {
        size_t want = left < shard ? (size_t)left : shard;
        size_t got = fread(buf, ROW_BYTES, want, f);
        size_t i;
        if (got != want) {
            rc = ferror(f) ? DEMING_IO : DEMING_INVALID;
            break;
        }
        for (i = 0; i < got; i++) {
            double x, y, w;
            if (parse_row(buf + i * ROW_BYTES, layout, &x, &y, &w) ||
                !isfinite(x) || !isfinite(y) || !isfinite(w) || w < 0.0) {
                rc = DEMING_INVALID;
                break;
            }
            acc_row(&a, &c, x, y, w);
        }
        left -= got;
    }
    if (rc == DEMING_OK) {
        rc = finish(n, sc.pos, ratio, &c, &a, res);
    }
    free(buf);
    fclose(f);
    return rc;
}

