#include "circ.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* Binary64 exact multiples: pi/2, pi, 2*pi share one mantissa. */
#define CIRC_HPI 0x1.921fb54442d18p+0
#define CIRC_PI  0x1.921fb54442d18p+1
#define CIRC_TAU 0x1.921fb54442d18p+2

/* Unit vector for the direction of x, reduced modulo CIRC_TAU.
 * The four axial directions yield exact unit vectors, and angles
 * separated by exactly CIRC_PI as binary64 values yield exactly
 * opposite vectors, so opposite pairs cancel without residue. */
static void circ_vec(double x, double *c, double *s) {
    double a = (x >= -CIRC_PI && x <= CIRC_PI) ? x : remainder(x, CIRC_TAU);
    int flip = 0;
    if (a > CIRC_HPI) {
        a -= CIRC_PI; /* exact by Sterbenz: pi/2 < a <= pi */
        flip = 1;
    } else if (a < -CIRC_HPI) {
        a += CIRC_PI;
        flip = 1;
    }
    if (a == 0.0) {
        *c = 1.0; *s = 0.0;
    } else if (a == CIRC_HPI) {
        *c = 0.0; *s = 1.0;
    } else if (a == -CIRC_HPI) {
        *c = 0.0; *s = -1.0;
    } else {
        *c = cos(a);
        *s = sin(a);
    }
    if (flip) {
        *c = -*c;
        *s = -*s;
    }
}

typedef struct {
    double w, c1, s1, c2, s2;    /* compensated weighted sums */
    double kw, kc1, ks1, kc2, ks2;
    uint64_t positive;
    int all_same;                /* every positive row holds one vector */
    double first_c, first_s;
} circ_accum;

static void kahan_add(double *sum, double *comp, double term) {
    double y = term - *comp;
    double t = *sum + y;
    *comp = (t - *sum) - y;
    *sum = t;
}

static void circ_row(circ_accum *a, double x, double w) {
    double c, s;
    circ_vec(x, &c, &s);
    kahan_add(&a->w, &a->kw, w);
    kahan_add(&a->c1, &a->kc1, w * c);
    kahan_add(&a->s1, &a->ks1, w * s);
    kahan_add(&a->c2, &a->kc2, w * (c * c - s * s)); /* exact on axes */
    kahan_add(&a->s2, &a->ks2, w * (2.0 * s * c));
    if (a->positive) {
        if (c != a->first_c || s != a->first_s) a->all_same = 0;
    } else {
        a->first_c = c;
        a->first_s = s;
    }
    ++a->positive;
}

static double circ_mean_angle(double mu, double offset) {
    double m = remainder(mu + offset, CIRC_TAU);
    if (m == CIRC_PI) m = -CIRC_PI; /* keep [−pi, pi) */
    return m == 0.0 ? 0.0 : m;      /* drop negative zero */
}

static int circ_finish(const circ_accum *a, double offset, circ_result *out) {
    if (!a->positive) return -1; /* empty input or all-zero weights */
    double w = a->w;
    double r, r2, mu, skew, kurt, s_circ;
    int has_mean;
    if (a->all_same) {
        /* Coincident directions: exact degenerate moments. */
        r = 1.0; r2 = 1.0; s_circ = 0.0; skew = 0.0; kurt = 1.0;
        mu = atan2(a->first_s, a->first_c);
        has_mean = 1;
    } else {
        double rn = hypot(a->c1, a->s1);
        r = fmin(1.0, rn / w);
        r2 = fmin(1.0, hypot(a->c2, a->s2) / w);
        has_mean = rn > 0.0;
        if (has_mean) {
            /* Center the second moment on mu via (conj M1 / |M1|)^2. */
            double ua = a->c1 / rn, ub = -a->s1 / rn;
            double u2r = ua * ua - ub * ub, u2i = 2.0 * ua * ub;
            mu = atan2(a->s1, a->c1);
            skew = (a->c2 * u2i + a->s2 * u2r) / w;
            kurt = (a->c2 * u2r - a->s2 * u2i) / w;
            s_circ = sqrt(-2.0 * log(r));
        } else {
            mu = 0.0; skew = 0.0; kurt = 0.0; s_circ = 0.0;
        }
    }
    *out = (circ_result){
        .n = 0, .positive = a->positive, .has_mean = has_mean,
        .R_bar = r, .mean_angle = has_mean ? circ_mean_angle(mu, offset) : 0.0,
        .V = 1.0 - r, .s_circ = s_circ, .R2_bar = r2,
        .skewness = skew, .kurtosis = kurt,
    };
    return 0;
}

int circ_audit_buffer(const double *rows, size_t n, double offset, size_t shard, circ_result *out) {
    if (!rows || !out || !isfinite(offset) || !shard || n > SIZE_MAX / 16) return -1;
    circ_accum a = {.all_same = 1};
    for (size_t i = 0; i < n; ++i) {
        double x = rows[2 * i], w = rows[2 * i + 1];
        if (!isfinite(x) || !isfinite(w) || w < 0.0) return -1;
        if (w == 0.0) continue; /* zero-weight rows only raise the row count */
        circ_row(&a, x, w);
    }
    int status = circ_finish(&a, offset, out);
    if (!status) out->n = n;
    return status;
}

static uint64_t get_le64(const unsigned char *p) {
    uint64_t v = 0;
    for (int i = 7; i >= 0; --i) v = (v << 8) | p[i];
    return v;
}

int circ_audit_file(const char *path, double offset, size_t shard, circ_result *out) {
    if (!path || !out || !isfinite(offset) || !shard) return -1;
    FILE *file = fopen(path, "rb");
    if (!file) return -3;
    int status = -2; /* malformed capture */
    unsigned char header[24];
    double *buf = NULL;
    circ_accum a = {.all_same = 1};
    uint64_t total, left;
    size_t chunk = shard < 65536 ? shard : 65536;
    if (fread(header, 1, sizeof header, file) != sizeof header) goto done;
    if (memcmp(header, "CIRC01\0\0", 8) != 0) goto done;
    if (get_le64(header + 16) != 0) goto done; /* reserved field */
    total = get_le64(header + 8);
    buf = malloc(chunk * 16);
    if (!buf) goto done;
    for (left = total; left;) {
        size_t want = left < chunk ? (size_t)left : chunk;
        if (fread(buf, 16, want, file) != want) goto done; /* truncated rows */
        for (size_t i = 0; i < want; ++i) {
            double x = buf[2 * i], w = buf[2 * i + 1];
            if (!isfinite(x) || !isfinite(w) || w < 0.0) {
                status = -1;
                goto done;
            }
            if (w) circ_row(&a, x, w);
        }
        left -= want;
    }
    if (fgetc(file) != EOF || ferror(file)) goto done; /* trailing bytes */
    status = circ_finish(&a, offset, out);
    if (!status) out->n = total;
done:
    free(buf);
    fclose(file);
    return status;
}
