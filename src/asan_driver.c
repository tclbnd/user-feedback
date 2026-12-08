#include <stdio.h>
#include <stddef.h>

int ekernel_ewm(const double *ts, const double *xs, const double *ys, size_t n, double half_life, double *out7);

int main(void) {
    double ts[4] = {0, 0, 0, 0}, xs[4] = {1, 2, 3, 4}, ys[4] = {2, 4, 6, 8}, out[7] = {0};
    (void)ekernel_ewm(ts, xs, ys, 4, 5.0, out);
    printf("asan ok\n");
    return 0;
}
