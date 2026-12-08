/* Sanitizer diagnostic driver: exercises the core on wide and shifted inputs. */
#include "../src/statcore.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>

#define WIDE_CLASSES 1024
#define WIDE_ROWS 4

static void diag_accumulator(void)
{
    sc_acc a;
    sc_acc b;
    sc_acc merged;
    sc_acc_init(&a);
    sc_acc_init(&b);
    for (int i = 0; i < 4096; i++) {
        double x = 1.0e9 + (double)(i % 23) * 0.125;
        double w = 0.25 + (double)(i % 7) * 0.5;
        if (i % 2 == 0) {
            sc_acc_push(&a, x, w);
        } else {
            sc_acc_push(&b, x, w);
        }
    }
    sc_acc_merge(&a, &b, &merged);
    printf("diag acc n=%lld mean=%.9f var=%.9f neff=%.4f\n",
           merged.n, sc_acc_mean(&merged), sc_acc_variance(&merged), sc_acc_neff(&merged));
}

static void diag_wide_classes(void)
{
    double *z = (double *)malloc((size_t)WIDE_ROWS * WIDE_CLASSES * sizeof(double));
    double *out = (double *)malloc((size_t)WIDE_CLASSES * sizeof(double));
    if (z == NULL || out == NULL) {
        free(z);
        free(out);
        return;
    }
    for (int r = 0; r < WIDE_ROWS; r++) {
        for (int i = 0; i < WIDE_CLASSES; i++) {
            double base = (double)((i + r) % 89) * 0.25;
            if ((i + r) % 311 == 0) {
                base += 1000.0;
            }
            if ((i + r) % 197 == 0) {
                base -= 1000.0;
            }
            z[(size_t)r * WIDE_CLASSES + i] = base;
        }
    }
    for (int r = 0; r < WIDE_ROWS; r++) {
        int rc = sc_log_softmax(z + (size_t)r * WIDE_CLASSES, WIDE_CLASSES, out);
        double total = 0.0;
        for (int i = 0; i < WIDE_CLASSES; i++) {
            total += exp(out[i]);
        }
        printf("diag wide row=%d rc=%d mass=%.12f first=%.9f last=%.9f\n",
               r, rc, total, out[0], out[WIDE_CLASSES - 1]);
    }
    free(z);
    free(out);
}

static void diag_robust_scale(void)
{
    size_t n = 5001;
    double *xs = (double *)malloc(n * sizeof(double));
    if (xs == NULL) {
        return;
    }
    for (size_t i = 0; i < n; i++) {
        xs[i] = (double)((i * 37) % 1001) - 500.0;
    }
    printf("diag robust scale=%.9f\n", sc_robust_scale(xs, n));
    free(xs);
}

static void diag_stream_round_trip(void)
{
    const char *path = "asan_stream.bin";
    if (sc_gen_stream(path, 20000, 7, 1.0e9, 2.0, 1.0) != 0) {
        printf("diag stream write failed\n");
        return;
    }
    FILE *f = fopen(path, "rb");
    if (f == NULL) {
        return;
    }
    unsigned char head[SC_HEADER_BYTES];
    size_t got = fread(head, 1, SC_HEADER_BYTES, f);
    double *pair = (double *)malloc(2 * sizeof(double));
    sc_acc acc;
    sc_acc_init(&acc);
    while (pair != NULL && fread(pair, sizeof(double), 2, f) == 2) {
        sc_acc_push(&acc, pair[0], pair[1]);
    }
    free(pair);
    fclose(f);
    remove(path);
    printf("diag stream head=%zu n=%lld mean=%.6f var=%.9f\n",
           got, acc.n, sc_acc_mean(&acc), sc_acc_variance(&acc));
}

int main(void)
{
    diag_accumulator();
    diag_wide_classes();
    diag_robust_scale();
    diag_stream_round_trip();
    printf("diagnostics complete\n");
    return 0;
}
