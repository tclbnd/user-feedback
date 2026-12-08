#include "lreg.h"
#include <float.h>
#include <math.h>
#include <stdint.h>
#include <string.h>

#define D (LREG_MAX + 1)

typedef struct { double sum, error; } Sum;

static inline void add(Sum *s, double x) {
    double adjusted = x - s->error;
    double total = s->sum + adjusted;
    s->error = (total - s->sum) - adjusted;
    s->sum = total;
}

typedef struct {
    double origin[D];
    Sum mass, mean[D], scatter[D][D];
    size_t count, p;
} Moments;

static int collect(void *context, size_t first, size_t n, const double *rows) {
    (void)first;
    Moments *m = context;
    const size_t d = m->p + 1, stride = d + 1;
    for (size_t i = 0; i < n; ++i) {
        const double *row = rows + stride * i;
        for (size_t j = 0; j < stride; ++j)
            if (!isfinite(row[j])) return LREG_INPUT;
        double w = row[d];
        if (w < 0.0) return LREG_INPUT;
        if (w == 0.0) continue;

        /* Anchor every coordinate at the first billed observation.  The
           shift is algebraically removed by centering, but keeps large sensor
           zero offsets from turning the raw second moments into a
           catastrophic-cancellation subtraction. */
        if (m->count == 0) {
            for (size_t j = 0; j < d; ++j) m->origin[j] = row[j];
        }
        double shifted[D];
        for (size_t j = 0; j < d; ++j) shifted[j] = row[j] - m->origin[j];

        add(&m->mass, w);
        ++m->count;
        for (size_t j = 0; j < d; ++j) {
            double weighted = w * shifted[j];
            add(&m->mean[j], weighted);
            for (size_t k = 0; k <= j; ++k)
                add(&m->scatter[j][k], weighted * shifted[k]);
        }
    }
    return LREG_OK;
}

static void finish_moments(Moments *m) {
    const double mass = m->mass.sum;
    for (size_t j = 0; j <= m->p; ++j) m->mean[j].sum /= mass;
    for (size_t j = 0; j <= m->p; ++j) {
        for (size_t k = 0; k <= j; ++k) {
            m->scatter[j][k].sum -=
                mass * m->mean[j].sum * m->mean[k].sum;
            m->scatter[j][k].error = 0.0;
        }
    }
}

typedef struct {
    const Moments *m;
    double inverse_scale[LREG_MAX], coefficient[LREG_MAX];
    double inverse[LREG_MAX][LREG_MAX];
    Sum mse, loo, df;
    double *residuals, *leverage;
    int undefined;
} Model;

static int solve(Model *model, double alpha, int isotropic, LregResult *result) {
    const Moments *m = model->m;
    const size_t p = m->p;
    const double mass = m->mass.sum;
    /* Moments below are divided by the raw positive-weight sum, so the
       fitted objective already uses w_i / sum(w).  Alpha is therefore
       independent of a common rescaling of all credibility weights. */
    double l[LREG_MAX][LREG_MAX] = {{0}};
    double li[LREG_MAX][LREG_MAX] = {{0}};
    double rhs[LREG_MAX], tmp[LREG_MAX];
    for (size_t j = 0; j < p; ++j) {
        double variance = m->scatter[j][j].sum / mass;
        if (!isfinite(variance)) return LREG_RANGE;
        model->inverse_scale[j] = !isotropic && variance > 0 ? 1 / sqrt(variance) : 1;
        rhs[j] = (m->scatter[p][j].sum / mass) * model->inverse_scale[j];
    }
    for (size_t j = 0; j < p; ++j) {
        for (size_t k = 0; k <= j; ++k) {
            double value = ((m->scatter[j][k].sum / mass) * model->inverse_scale[j]) *
                           model->inverse_scale[k];
            if (k == j) value = fmax(0.0, value) + alpha;
            for (size_t t = 0; t < k; ++t) value -= l[j][t] * l[k][t];
            if (!isfinite(value) || (k == j && value <= 0)) return LREG_RANGE;
            l[j][k] = k == j ? sqrt(value) : value / l[k][k];
        }
        for (size_t k = 0; k <= j; ++k) {
            double entry = j == k;
            for (size_t t = k; t < j; ++t) entry -= l[j][t] * li[t][k];
            li[j][k] = entry / l[j][j];
        }
        double value = rhs[j];
        for (size_t k = 0; k < j; ++k) value -= l[j][k] * tmp[k];
        tmp[j] = value / l[j][j];
    }
    for (size_t j = p; j-- > 0;) {
        double value = tmp[j];
        for (size_t k = j + 1; k < p; ++k) value -= l[k][j] * model->coefficient[k];
        model->coefficient[j] = value / l[j][j];
        result->coefficients[j] = model->coefficient[j] * model->inverse_scale[j];
    }
    memcpy(model->inverse, li, sizeof li);
    result->intercept = m->origin[p] + m->mean[p].sum;
    for (size_t j = 0; j < p; ++j) {
        result->intercept = fma(-result->coefficients[j], m->origin[j], result->intercept);
        result->intercept = fma(-result->coefficients[j], m->mean[j].sum, result->intercept);
        if (!isfinite(result->coefficients[j])) return LREG_RANGE;
    }
    return isfinite(result->intercept) ? LREG_OK : LREG_RANGE;
}

static int residuals(void *context, size_t first, size_t n, const double *rows) {
    Model *model = context;
    const Moments *m = model->m;
    const size_t p = m->p, stride = p + 2;
    for (size_t i = 0; i < n; ++i) {
        const double *row = rows + i * stride;
        if (row[p + 1] == 0.0 && !model->residuals && !model->leverage) continue;
        double z[LREG_MAX];
        double err = (row[p] - m->origin[p]) - m->mean[p].sum;
        for (size_t j = 0; j < p; ++j) {
            z[j] = ((row[j] - m->origin[j]) - m->mean[j].sum) * model->inverse_scale[j];
            err -= z[j] * model->coefficient[j];
        }
        if (!isfinite(err)) return LREG_RANGE;
        double h = 0.0;
        double w = row[p + 1] / m->mass.sum;
        if (w > 0.0) {
            double norm = 1.0;
            for (size_t j = 0; j < p; ++j) {
                double v = 0.0;
                for (size_t k = 0; k <= j; ++k) v += model->inverse[j][k] * z[k];
                norm += v * v;
            }
            h = fmin(1.0, w * norm);
            add(&model->df, h);
            add(&model->mse, (w * err) * err);
            double left = 1.0 - h;
            if (left <= 8 * DBL_EPSILON) model->undefined = 1;
            else {
                double loo = err / left;
                add(&model->loo, (w * loo) * loo);
            }
        }
        if (model->residuals) model->residuals[first + i] = err;
        if (model->leverage) model->leverage[first + i] = h;
    }
    return LREG_OK;
}

int lreg_scan_audit(LregScan scan, void *source, size_t n, size_t p, double alpha, size_t step,
                    int isotropic, LregResult *result, double *errors, double *leverage) {
    if (!n || !p || p > LREG_MAX || !step || !isfinite(alpha) || alpha < 1e-8 || alpha > 1e8)
        return LREG_INPUT;
    if (step > 4096) step = 4096;
    Moments m = {.p = p};
    int status = scan(source, step, collect, &m);
    if (status) return status;
    if (!m.count) return LREG_INPUT;
    finish_moments(&m);
    memset(result, 0, sizeof *result);
    Model model = {.m = &m, .residuals = errors, .leverage = leverage};
    status = solve(&model, alpha, isotropic, result);
    if (status) return status;
    status = scan(source, step < 4096 ? 4096 : step, residuals, &model);
    if (status) return status;
    result->positive = m.count;
    result->df = model.df.sum;
    result->mse = model.mse.sum;
    result->press = model.undefined ? NAN : model.loo.sum * m.count;
    double gap = 1.0 - result->df / m.count;
    result->gcv = gap > 8 * DBL_EPSILON ? result->mse / (gap * gap) : NAN;
    if (!isfinite(result->mse) || !isfinite(result->df) ||
        (!model.undefined && !isfinite(result->press)) || isinf(result->gcv)) return LREG_RANGE;
    return LREG_OK;
}

typedef struct { const double *rows; size_t n, stride; } Buffer;

static int scan_buffer(void *source, size_t step, LregVisit visit, void *context) {
    const Buffer *buffer = source;
    for (size_t at = 0; at < buffer->n;) {
        size_t n = buffer->n - at;
        if (n > step) n = step;
        int status = visit(context, at, n, buffer->rows + at * buffer->stride);
        if (status) return status;
        at += n;
    }
    return LREG_OK;
}

int lreg_audit(const double *rows, size_t n, size_t p, double alpha, size_t step, int isotropic,
               LregResult *result, double *errors, double *leverage) {
    if (!rows || p > LREG_MAX || n > SIZE_MAX / sizeof(double) / (p + 2)) return LREG_INPUT;
    Buffer source = {rows, n, p + 2};
    return lreg_scan_audit(scan_buffer, &source, n, p, alpha, step, isotropic,
                           result, errors, leverage);
}
