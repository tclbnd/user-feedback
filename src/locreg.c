#include "locreg.h"
#include <math.h>

int locreg_audit(const double *a, size_t n, double h, size_t g, size_t shard, locreg_result *r) {
    if (!a || !r || !n || n > SIZE_MAX / (3 * sizeof(double)) ||
        g < 2 || g > LOCREG_MAX_GRID || !shard || !(h == 0 || (isfinite(h) && h > 0))) return 1;
    double lo = INFINITY, hi = -INFINITY, mass = 0, sum = 0, squares = 0;
    *r = (locreg_result){.n = n};
    for (size_t i = 0; i < n; ++i) {
        double x = a[3*i], y = a[3*i+1], w = a[3*i+2];
        if (!isfinite(x) || !isfinite(y) || !isfinite(w) || w < 0) return 1;
        if (w == 0) continue;
        if (x < lo) lo = x;
        if (x > hi) hi = x;
        mass += w;
        sum += w*x;
        squares += w*x*x;
        ++r->positive;
    }
    if (!r->positive) return 1;
    r->bandwidth = h ? h : sqrt(squares/mass - (sum/mass)*(sum/mass));
    for (size_t j = 0; j < g; ++j) {
        double t = lo + (hi-lo)*j/(g-1), numerator = 0, denominator = 0;
        for (size_t i = 0; i < n; ++i) {
            if (!a[3*i+2]) continue;
            double d = r->bandwidth > 0 ? (a[3*i]-t)/r->bandwidth : 0;
            double w = a[3*i+2]*exp(-0.5*d*d);
            numerator += w*a[3*i+1];
            denominator += w;
        }
        r->grid[j][0] = t;
        r->grid[j][1] = r->grid[j][2] = numerator / denominator;
    }
    r->edf_nw = r->edf_ll = r->rdf_nw = r->rdf_ll = NAN;
    r->residual_nw = r->residual_ll = r->r2_nw = r->r2_ll = NAN;
    r->adjusted_nw = r->adjusted_ll = r->loo_residual = r->loo_r2 = NAN;
    return 0;
}
