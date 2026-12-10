#include "evt.h"
#include <math.h>
#include <stdio.h>

static int near(double a, double b) { return fabs(a - b) <= 1e-10 * (1.0 + fabs(b)); }

int main(void) {
    evt_result out;

    /* Equal weights: threshold 8, Hill = ln(2)/2 from values 8 and 16. */
    double rows[] = {2, 1, 4, 1, 8, 1, 16, 1};
    if (evt_audit_buffer(rows, 4, 0.5, 20, 2, &out) || out.threshold != 8 ||
        !near(out.hill, log(2.0) / 2) || !near(out.mean_excess, 4.0)) {
        return 1;
    }

    /* A huge zero-weight observation must not move any statistic. */
    double with_zero[] = {1e9, 0, 2, 1, 4, 1, 8, 1, 16, 1};
    evt_result zout;
    if (evt_audit_buffer(with_zero, 5, 0.5, 20, 1, &zout) ||
        zout.n != 5 || zout.positive != 4 ||
        zout.threshold != out.threshold ||
        !near(zout.mean_excess, out.mean_excess) ||
        !near(zout.hill, out.hill)) {
        return 2;
    }

    /* Tie group at the threshold shares one inclusion fraction. */
    double tied[] = {10, 2, 6, 8, 4, 2}; /* W=12, f=0.5 target 6 */
    evt_result tout;
    if (evt_audit_buffer(tied, 3, 0.5, 50, 3, &tout) || tout.threshold != 6.0 ||
        !near(tout.mean_excess, (2.0 / 6.0) * 4.0) ||
        tout.pickands == tout.pickands) {
        return 3;
    }

    /* Constant positive sample: degenerate, return level equals threshold. */
    double constant[] = {7, 1, 7, 2, 7, 3, 7, 4};
    if (evt_audit_buffer(constant, 4, 0.25, 10, 2, &out) ||
        out.threshold != 7.0 || out.mean_excess != 0.0 || out.hill != 0.0 ||
        out.moment == out.moment || out.pickands == out.pickands ||
        out.return_level != 7.0) {
        return 4;
    }

    /* Sharding and ordering must not change the results. */
    double shuffled[] = {4, 2, 6, 8, 10, 2};
    evt_result s_out;
    if (evt_audit_buffer(shuffled, 3, 0.5, 50, 1, &s_out) ||
        s_out.threshold != tout.threshold ||
        !near(s_out.mean_excess, tout.mean_excess) ||
        !near(s_out.hill, tout.hill) ||
        !near(s_out.return_level, tout.return_level)) {
        return 5;
    }

    /* Illegal observations and parameters must be rejected. */
    double bad_weight[] = {1, -1, 2, 1};
    double all_zero[] = {1, 0, 2, 0};
    double bad_value[] = {0, 1, 2, 1};
    if (!evt_audit_buffer(bad_weight, 2, 0.5, 20, 2, &out) ||
        !evt_audit_buffer(all_zero, 2, 0.5, 20, 2, &out) ||
        !evt_audit_buffer(bad_value, 2, 0.5, 20, 2, &out) ||
        !evt_audit_buffer(rows, 4, 0.0, 20, 2, &out) ||
        !evt_audit_buffer(rows, 4, 0.5, 1.0, 2, &out) ||
        !evt_audit_buffer(rows, 4, 0.5, 20, 0, &out)) {
        return 6;
    }

    puts("native diagnostics passed");
    return 0;
}

