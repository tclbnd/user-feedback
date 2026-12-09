#include <math.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>

#define HS_MAX_BINS 256
#define HS_METRIC_COUNT 8
#define HS_LN2 0.693147180559945309417232121458176568L

enum hs_status {
    HS_OK = 0,
    HS_ERR_NULL = 1,
    HS_ERR_SIZE = 2,
    HS_ERR_BINS = 3,
    HS_ERR_CATEGORY = 4,
    HS_ERR_WEIGHT = 5,
    HS_ERR_ZERO_WEIGHT = 6,
    HS_ERR_NOMEM = 7
};

enum hs_metric_index {
    HS_M_H_A = 0,
    HS_M_H_B = 1,
    HS_M_H_AB = 2,
    HS_M_MI = 3,
    HS_M_NMI = 4,
    HS_M_JSD = 5,
    HS_M_GINI_A = 6,
    HS_M_N_EFF = 7
};

/* Kahan summation keeps accumulated entropy stable when many bins are used. */
static long double hs_kahan_add(long double sum, long double *compensation, long double value) {
    long double y = value - *compensation;
    long double next = sum + y;
    *compensation = (next - sum) - y;
    return next;
}

static long double hs_entropy(const long double *counts, int n_bins, long double total) {
    long double entropy = 0.0L;
    long double compensation = 0.0L;

    for (int k = 0; k < n_bins; ++k) {
        long double count = counts[k];
        if (count <= 0.0L) {
            continue;
        }

        long double probability = count / total;
        if (probability > 1.0L) {
            probability = 1.0L;
        }
        if (probability <= 0.0L) {
            continue;
        }

        entropy = hs_kahan_add(entropy, &compensation, -probability * logl(probability));
    }

    /* Entropy is non-negative; this also removes a possible negative signed zero. */
    if (entropy < 0.0L) {
        entropy = 0.0L;
    }
    return entropy;
}

static long double hs_jensen_shannon(const long double *pa, const long double *pb,
                                     int n_bins, long double total) {
    long double jsd = 0.0L;
    long double compensation = 0.0L;

    for (int k = 0; k < n_bins; ++k) {
        long double p = pa[k] / total;
        long double q = pb[k] / total;

        if (p > 1.0L) {
            p = 1.0L;
        }
        if (q > 1.0L) {
            q = 1.0L;
        }
        if (p < 0.0L) {
            p = 0.0L;
        }
        if (q < 0.0L) {
            q = 0.0L;
        }

        long double middle = (p + q) * 0.5L;
        if (middle <= 0.0L) {
            continue;
        }

        long double divergence = 0.0L;
        if (p > 0.0L) {
            divergence += p * logl(p / middle);
        }
        if (q > 0.0L) {
            divergence += q * logl(q / middle);
        }

        jsd = hs_kahan_add(jsd, &compensation, 0.5L * divergence);
    }

    /* The theoretical range is [0, ln 2]; roundoff must not leave the contract. */
    if (jsd < 0.0L) {
        jsd = 0.0L;
    } else if (jsd > HS_LN2) {
        jsd = HS_LN2;
    }
    return jsd;
}

static long double hs_gini(const long double *counts, int n_bins, long double total) {
    long double square_sum = 0.0L;
    long double compensation = 0.0L;

    for (int k = 0; k < n_bins; ++k) {
        long double probability = counts[k] / total;
        if (probability > 1.0L) {
            probability = 1.0L;
        }
        if (probability < 0.0L) {
            probability = 0.0L;
        }
        square_sum = hs_kahan_add(square_sum, &compensation, probability * probability);
    }

    long double gini = 1.0L - square_sum;
    if (gini < 0.0L) {
        gini = 0.0L;
    } else if (gini > 1.0L) {
        gini = 1.0L;
    }
    return gini;
}

int hkernel_analyze(const int32_t *a, const int32_t *b, const double *w, size_t n,
                    int n_bins, double *out_metrics, size_t *out_npos) {
    if (a == NULL || b == NULL || w == NULL || out_metrics == NULL || out_npos == NULL) {
        return HS_ERR_NULL;
    }
    if (n == 0U) {
        return HS_ERR_SIZE;
    }
    if (n_bins < 1 || n_bins > HS_MAX_BINS) {
        return HS_ERR_BINS;
    }

    /*
     * Validate every record before producing a result.  Category checks are
     * deliberately independent of weight: a zero-weight row still has to obey
     * the public input contract.
     */
    long double max_weight = 0.0L;
    size_t n_positive = 0U;

    for (size_t i = 0; i < n; ++i) {
        int32_t ai = a[i];
        int32_t bi = b[i];
        if (ai < 0 || ai >= n_bins || bi < 0 || bi >= n_bins) {
            return HS_ERR_CATEGORY;
        }

        double wi = w[i];
        if (!isfinite(wi) || wi < 0.0) {
            return HS_ERR_WEIGHT;
        }

        if (wi > 0.0) {
            ++n_positive;
            long double wide_weight = (long double)wi;
            if (wide_weight > max_weight) {
                max_weight = wide_weight;
            }
        }
    }

    if (max_weight == 0.0L) {
        return HS_ERR_ZERO_WEIGHT;
    }

    /*
     * One allocation holds A marginals, B marginals and the dense joint table.
     * Normalizing every weight by the largest positive weight removes the
     * common scale before any sum or square is formed.  This makes the metrics
     * invariant to multiplying all weights by finite huge/tiny positive
     * factors and prevents overflow in sum(w)^2 / sum(w^2).
     */
    size_t histogram_count = (size_t)n_bins * (size_t)n_bins + 2U * (size_t)n_bins;
    long double *histograms = (long double *)calloc(histogram_count, sizeof(long double));
    if (histograms == NULL) {
        return HS_ERR_NOMEM;
    }

    long double *pa = histograms;
    long double *pb = pa + n_bins;
    long double *pab = pb + n_bins;

    long double total_weight = 0.0L;
    long double total_compensation = 0.0L;
    long double square_weight_sum = 0.0L;
    long double square_compensation = 0.0L;

    for (size_t i = 0; i < n; ++i) {
        double raw_weight = w[i];
        if (raw_weight == 0.0) {
            continue;
        }

        long double weight = (long double)raw_weight / max_weight;
        int32_t ai = a[i];
        int32_t bi = b[i];

        pa[ai] += weight;
        pb[bi] += weight;
        pab[(size_t)ai * (size_t)n_bins + (size_t)bi] += weight;

        total_weight = hs_kahan_add(total_weight, &total_compensation, weight);
        square_weight_sum = hs_kahan_add(square_weight_sum, &square_compensation,
                                         weight * weight);
    }

    long double h_a = hs_entropy(pa, n_bins, total_weight);
    long double h_b = hs_entropy(pb, n_bins, total_weight);
    long double h_ab = hs_entropy(pab, n_bins * n_bins, total_weight);

    /*
     * The entropy identity is the specified MI estimator.  Long double and
     * the final non-negativity clamp remove cancellation artifacts on almost
     * independent inputs; the clamp cannot change a genuinely positive MI.
     */
    long double mi = h_a + h_b - h_ab;
    if (mi < 0.0L) {
        mi = 0.0L;
    }

    long double entropy_sum = h_a + h_b;
    long double nmi;
    if (entropy_sum == 0.0L) {
        nmi = 0.0L;
    } else {
        nmi = (2.0L * mi) / entropy_sum;
        if (nmi < 0.0L) {
            nmi = 0.0L;
        } else if (nmi > 1.0L) {
            nmi = 1.0L;
        }
    }

    long double jsd = hs_jensen_shannon(pa, pb, n_bins, total_weight);
    long double gini_a = hs_gini(pa, n_bins, total_weight);

    long double n_eff;
    if (square_weight_sum > 0.0L) {
        n_eff = (total_weight * total_weight) / square_weight_sum;
        if (n_eff < 0.0L) {
            n_eff = 0.0L;
        }
    } else {
        n_eff = 0.0L;
    }

    out_metrics[HS_M_H_A] = (double)h_a;
    out_metrics[HS_M_H_B] = (double)h_b;
    out_metrics[HS_M_H_AB] = (double)h_ab;
    out_metrics[HS_M_MI] = (double)mi;
    out_metrics[HS_M_NMI] = (double)nmi;
    out_metrics[HS_M_JSD] = (double)jsd;
    out_metrics[HS_M_GINI_A] = (double)gini_a;
    out_metrics[HS_M_N_EFF] = (double)n_eff;
    *out_npos = n_positive;

    free(histograms);
    return HS_OK;
}
