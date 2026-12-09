#define _POSIX_C_SOURCE 200809L
#include "beta.h"

#include <fcntl.h>
#include <math.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

enum { HEADER_BYTES = 24, ROW_BYTES = 24 };
static const unsigned char MAGIC[8] = {'B', 'E', 'T', 'A', '0', '1', 0, 0};

typedef struct {
    const unsigned char *bytes;
    const double *flat;
    size_t n;
    unsigned layout;
} Source;

typedef struct {
    double b, p, w;
} Row;

/* Double-double (two-term) compensated summation.  The residual term
   carries the rounding error of every partial sum, so the accumulated
   value keeps roughly twice the working precision.  That makes final
   results insensitive to shard boundaries, record order, and how a single
   weight happens to be split across rows. */
typedef struct {
    double hi;
    double lo;
} Acc;

static inline void acc_add(Acc *acc, double term)
{
    /* TwoSum(hi, term) -> (s, e) with an exact error term. */
    double s = acc->hi + term;
    double pivot = s - acc->hi;
    double e = (acc->hi - (s - pivot)) + (term - pivot);
    /* TwoSum(s, lo) -> (t, e2); then fold both residuals into the tail. */
    double t = s + acc->lo;
    double pivot2 = t - s;
    double e2 = (s - (t - pivot2)) + (acc->lo - pivot2);
    acc->hi = t;
    acc->lo = e2 + e;
}

static inline double acc_value(const Acc *acc)
{
    return acc->hi + acc->lo;
}

/* Sign of (value - ref) - (m_hi + m_lo), computed with TwoSum chains so
   low-order terms survive.  Deciding the strict b_i < mean_b test this way
   keeps rows sitting exactly on the weighted mean out of the downside
   subset, even when a large public baseline would swallow the difference
   in plain binary64 arithmetic. */
static inline int strictly_below_mean(double value, double ref,
                                      double m_hi, double m_lo)
{
    double lhs = value - ref;
    /* TwoSum(lhs, -m_hi) -> (s1, e1), representing lhs - m_hi exactly. */
    double s1 = lhs - m_hi;
    double pivot1 = s1 - lhs;
    double e1 = (lhs - (s1 - pivot1)) + (-m_hi - pivot1);
    /* TwoSum(e1, -m_lo) -> (s2, e2), representing e1 - m_lo exactly. */
    double s2 = e1 - m_lo;
    double pivot2 = s2 - e1;
    double e2 = (e1 - (s2 - pivot2)) + (-m_lo - pivot2);
    /* The exact difference is s1 + s2 + e2.  Pair the two leading terms
       with TwoSum and keep the residual together with e2. */
    double total = s1 + s2;
    double pivot3 = total - s1;
    double e3 = (s1 - (total - pivot3)) + (s2 - pivot3);
    double tail = e3 + e2;
    if (total != 0.0)
        return total < 0.0;
    return tail < 0.0;
}

/* Smallest power of two not below m, so m / scale lands in [1, 2).
   Division by a power of two is exact for every normal result, which lets
   extreme unit systems be normalised without perturbing ratios.  The
   exponent is clamped so the scale itself is always a finite, positive
   binary64 value even for subnormal or near-maximal inputs. */
static inline double pow2_scale(double m)
{
    if (!(m > 0.0) || !isfinite(m))
        return 1.0;
    int exponent = 0;
    frexp(m, &exponent);
    if (exponent < -1073)
        exponent = -1073;
    if (exponent > 1024)
        exponent = 1024;
    return ldexp(1.0, exponent - 1);
}

#define COUNT_LIMIT (UINT64_C(1) << 53)

static inline uint64_t read_u64(const unsigned char *p)
{
#if defined(__BYTE_ORDER__) && __BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__
    uint64_t value;
    memcpy(&value, p, sizeof value);
    return value;
#else
    uint64_t v = 0;
    for (unsigned i = 0; i < 8; ++i)
        v |= (uint64_t)p[i] << (8 * i);
    return v;
#endif
}

static inline double as_double(uint64_t bits)
{
    double value;
    memcpy(&value, &bits, sizeof(value));
    return value;
}

static int read_row(const Source *source, size_t index, Row *out)
{
    if (source->flat) {
        const double *p = source->flat + 3 * index;
        out->b = p[0];
        out->p = p[1];
        out->w = p[2];
        return 1;
    }
    const unsigned char *p = source->bytes + ROW_BYTES * index;
    uint64_t wbits = read_u64(p + 16);
    double weight;
    if (source->layout) {
        if (wbits > COUNT_LIMIT)
            return 0;
        weight = (double)wbits;
    } else {
        weight = as_double(wbits);
    }
    out->b = as_double(read_u64(p));
    out->p = as_double(read_u64(p + 8));
    out->w = weight;
    return 1;
}

static int compute(const Source *source, size_t shard_rows, BetaResult *out)
{
    if (!out || !source->n || !shard_rows)
        return BETA_INVALID;

    *out = (BetaResult){0};
    out->n = source->n;

    /* Pass 1: validate every row, including zero-weight rows, and collect
       magnitudes.  The reference point is the smallest represented bench
       and portfolio value; that choice is independent of record order, so
       sharding or shuffling cannot move the arithmetic origin.  Scaling
       returns and weights before any products are formed keeps a large
       public baseline from destroying precision and keeps wide
       positive/negative spans from overflowing. */
    double ref_b = 0.0, ref_p = 0.0, max_b = 0.0, max_p = 0.0;
    double max_w = 0.0;
    int have_ref = 0;
    uint64_t positive = 0;

    for (size_t i = 0; i < source->n; ++i) {
        Row r;
        if (!read_row(source, i, &r))
            return BETA_INVALID;
        if (!isfinite(r.b) || !isfinite(r.p) || !isfinite(r.w) || r.w < 0.0)
            return BETA_INVALID;
        if (r.w == 0.0)
            continue;
        if (!have_ref) {
            ref_b = max_b = r.b;
            ref_p = max_p = r.p;
            have_ref = 1;
        } else {
            if (r.b < ref_b)
                ref_b = r.b;
            if (r.b > max_b)
                max_b = r.b;
            if (r.p < ref_p)
                ref_p = r.p;
            if (r.p > max_p)
                max_p = r.p;
        }
        ++positive;
        if (r.w >= max_w)
            max_w = r.w;
    }
    if (!positive)
        return BETA_INVALID;
    out->positive = positive;

    double range_b = max_b - ref_b;
    double range_p = max_p - ref_p;
    double max_span = range_b + range_p;
    if (!isfinite(max_span) || !(max_span > 0.0)) {
        /* The span itself overflowed or the sample is a single point; fall
           back to the largest magnitude so scaling stays meaningful. */
        max_span = fmax(fmax(fabs(ref_b), fabs(max_b)),
                        fmax(fabs(ref_p), fabs(max_p)));
    }
    if (!(max_span > 0.0))
        max_span = 1.0;

    /* Both scales are powers of two: division is exact for normal results,
       so normalising units adds no extra rounding.  Weights are normalised
       because every statistic is a ratio of weight sums; returns share one
       scale so variance products stay in range and results are scaled
       back. */
    double rs = pow2_scale(max_span);
    double ws = pow2_scale(max_w);
    if (!isfinite(rs) || !isfinite(ws) || rs <= 0.0 || ws <= 0.0)
        return BETA_RANGE;

    /* Pass 2: first-order weighted sums in normalised coordinates. */
    Acc sum_w = {0.0, 0.0}, sum_b = {0.0, 0.0};
    Acc sum_p = {0.0, 0.0}, sum_d = {0.0, 0.0};

    for (size_t i = 0; i < source->n; ++i) {
        Row r;
        if (!read_row(source, i, &r))
            return BETA_INVALID;
        if (r.w == 0.0)
            continue;
        double w = r.w / ws;
        double xb = (r.b - ref_b) / rs;
        double xp = (r.p - ref_p) / rs;
        acc_add(&sum_w, w);
        acc_add(&sum_b, w * xb);
        acc_add(&sum_p, w * xp);
        acc_add(&sum_d, w * ((r.p - r.b) / rs));
    }

    double w_total = acc_value(&sum_w);
    if (!isfinite(w_total) || !(w_total > 0.0))
        return BETA_RANGE;
    double mean_b_hi = sum_b.hi / w_total;
    double mean_b_lo = sum_b.lo / w_total;
    double shift_b = mean_b_hi + mean_b_lo;
    double shift_p = acc_value(&sum_p) / w_total;
    double shift_d = acc_value(&sum_d) / w_total;
    double mean_b = ref_b + shift_b * rs;
    double mean_p = ref_p + shift_p * rs;
    if (!isfinite(shift_b) || !isfinite(shift_p) || !isfinite(shift_d) ||
        !isfinite(mean_b) || !isfinite(mean_p))
        return BETA_RANGE;

    /* The downside subset is chosen with the strict comparison
       b_i < mean_b.  mean_b is the weighted bench mean rebuilt from the
       same accumulation as the reported statistics.  The test is done on
       offset - (mean_b_hi + mean_b_lo) * rs so rows whose represented bench
       value equals the mean, including samples that land exactly on it
       after encoding, stay out of the subset as the specification
       requires. */
    double cut_hi = mean_b_hi * rs;
    double cut_lo = mean_b_lo * rs;

    /* Pass 3: centred second-order sums for the full sample and first-order
       sums for the downside subset b_i < mean_b.  Deviations come from the
       already shifted values, so variance never suffers the cancellation of
       E[x^2] - E[x]^2. */
    Acc sum_bb = {0.0, 0.0}, sum_bp = {0.0, 0.0}, sum_dd = {0.0, 0.0};
    Acc down_w = {0.0, 0.0}, down_b = {0.0, 0.0}, down_p = {0.0, 0.0};
    int have_down = 0;

    for (size_t i = 0; i < source->n; ++i) {
        Row r;
        if (!read_row(source, i, &r))
            return BETA_INVALID;
        if (r.w == 0.0)
            continue;
        double w = r.w / ws;
        double xb = (r.b - ref_b) / rs;
        double xp = (r.p - ref_p) / rs;
        double dev_b = xb - shift_b;
        double dev_p = xp - shift_p;
        double dev_d = ((r.p - r.b) / rs) - shift_d;
        acc_add(&sum_bb, w * dev_b * dev_b);
        acc_add(&sum_bp, w * dev_b * dev_p);
        acc_add(&sum_dd, w * dev_d * dev_d);
        if (strictly_below_mean(r.b, ref_b, cut_hi, cut_lo)) {
            have_down = 1;
            acc_add(&down_w, w);
            acc_add(&down_b, w * xb);
            acc_add(&down_p, w * xp);
        }
    }

    double s_bb = acc_value(&sum_bb);
    double s_bp = acc_value(&sum_bp);
    double s_dd = acc_value(&sum_dd);
    if (!isfinite(s_bb) || !isfinite(s_bp) || !isfinite(s_dd))
        return BETA_RANGE;
    if (s_bb < 0.0)
        s_bb = 0.0;
    if (s_dd < 0.0)
        s_dd = 0.0;

    if (s_bb > 0.0) {
        out->beta = s_bp / s_bb;
        if (!isfinite(out->beta))
            return BETA_RANGE;
        /* alpha = mean_p - beta * mean_b.  Writing it as
           mean_d + (1 - beta) * mean_b keeps the error of the large mean_b
           damped by (1 - beta) whenever alpha itself is small. */
        double alpha = shift_d * rs + (1.0 - out->beta) * mean_b;
        if (!isfinite(alpha))
            return BETA_RANGE;
        out->alpha = alpha;
        out->flags |= BETA_DEFINED;
    }

    double te = s_dd > 0.0 ? sqrt(s_dd / w_total) * rs : 0.0;
    if (!isfinite(te))
        return BETA_RANGE;
    out->tracking_error = te;
    /* Whether the true tracking error vanishes is decided by the centred
       sum, not by whether the scaled standard deviation happened to round
       down to zero: a tiny but real dispersion must still yield a ratio. */
    if (s_dd > 0.0) {
        double ir = shift_d / sqrt(s_dd / w_total);
        if (!isfinite(ir))
            return BETA_RANGE;
        out->info_ratio = ir;
        out->flags |= BETA_INFO_DEFINED;
    }

    if (have_down) {
        double dw = acc_value(&down_w);
        if (!isfinite(dw) || !(dw > 0.0))
            return BETA_RANGE;
        double dshift_b = acc_value(&down_b) / dw;
        double dshift_p = acc_value(&down_p) / dw;
        if (!isfinite(dshift_b) || !isfinite(dshift_p))
            return BETA_RANGE;

        /* Pass 4: centred sums inside the downside subset.  The subset uses
           the same global scales, so its selection and means agree no matter
           how rows are ordered or sharded. */
        Acc down_bb = {0.0, 0.0}, down_bp = {0.0, 0.0};
        for (size_t i = 0; i < source->n; ++i) {
            Row r;
            if (!read_row(source, i, &r))
                return BETA_INVALID;
            if (r.w == 0.0 ||
                !strictly_below_mean(r.b, ref_b, cut_hi, cut_lo))
                continue;
            double w = r.w / ws;
            double dev_b = ((r.b - ref_b) / rs) - dshift_b;
            double dev_p = ((r.p - ref_p) / rs) - dshift_p;
            acc_add(&down_bb, w * dev_b * dev_b);
            acc_add(&down_bp, w * dev_b * dev_p);
        }
        double dbb = acc_value(&down_bb);
        double dbp = acc_value(&down_bp);
        if (!isfinite(dbb) || !isfinite(dbp))
            return BETA_RANGE;
        if (dbb > 0.0) {
            out->downside_beta = dbp / dbb;
            if (!isfinite(out->downside_beta))
                return BETA_RANGE;
            out->flags |= BETA_DOWNSIDE_DEFINED;
        }
    }
    return BETA_OK;
}

int beta_flat(const double *flat, size_t n, size_t shard_rows, BetaResult *out)
{
    if (!flat || !n || n > SIZE_MAX / 3)
        return BETA_INVALID;
    Source source = {.flat = flat, .n = n};
    return compute(&source, shard_rows, out);
}

int beta_file(const char *path, size_t shard_rows, BetaResult *out)
{
    if (!path || !out || !shard_rows)
        return BETA_INVALID;
    int fd = open(path, O_RDONLY | O_NONBLOCK);
    if (fd < 0)
        return BETA_IO;
    struct stat st;
    if (fstat(fd, &st) != 0 || !S_ISREG(st.st_mode)) {
        close(fd);
        return BETA_IO;
    }
    if (st.st_size < HEADER_BYTES || (uintmax_t)st.st_size > SIZE_MAX) {
        close(fd);
        return BETA_INVALID;
    }
    size_t length = (size_t)st.st_size;
    const unsigned char *raw = mmap(NULL, length, PROT_READ, MAP_PRIVATE, fd, 0);
    close(fd);
    if (raw == MAP_FAILED)
        return BETA_IO;

    uint64_t n = read_u64(raw + 8), layout = read_u64(raw + 16);
    int status = BETA_INVALID;
    if (memcmp(raw, MAGIC, sizeof(MAGIC)) == 0 && layout <= 1 &&
        (length - HEADER_BYTES) % ROW_BYTES == 0 &&
        n == (length - HEADER_BYTES) / ROW_BYTES) {
        Source source = {.bytes = raw + HEADER_BYTES, .n = (size_t)n, .layout = (unsigned)layout};
        status = compute(&source, shard_rows, out);
    }
    munmap((void *)raw, length);
    return status;
}
