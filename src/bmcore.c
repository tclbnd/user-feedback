/* BM25 分量计算与 Top-K 选取。 */
#include "bmcore.h"

#include <math.h>
#include <stddef.h>

double bm_idf(int64_t active, int64_t df) {
  if (df <= 0 || active <= 0) return 0.0;
  return log(1.0 + ((double)(active - df) + 0.5) / ((double)df + 0.5));
}

double bm_term_score(double idf, int32_t tf, int32_t doc_len, double avgdl) {
  if (tf <= 0 || doc_len <= 0 || !(avgdl > 0.0)) return 0.0;
  double weight = (double)tf;
  double norm = BM_K1 * (1.0 - BM_B + BM_B * (double)doc_len / avgdl);
  return idf * (weight * (BM_K1 + 1.0)) / (weight + norm);
}

double bm_doc_score(const int32_t *doc_terms, const int32_t *doc_tfs, int32_t doc_term_count,
                    const int32_t *query_terms, const double *query_idf, int32_t query_count,
                    int32_t doc_len, double avgdl) {
  if (!doc_terms || !doc_tfs || !query_terms || !query_idf) return 0.0;
  if (doc_term_count <= 0 || query_count <= 0) return 0.0;
  double score = 0.0;
  int32_t at = 0;
  for (int32_t j = 0; j < query_count; j++) {
    while (at < doc_term_count && doc_terms[at] < query_terms[j]) at++;
    if (at >= doc_term_count) break;
    if (doc_terms[at] == query_terms[j])
      score += bm_term_score(query_idf[j], doc_tfs[at], doc_len, avgdl);
  }
  return score;
}

static int ranks_above(double score, int32_t id, double other, int32_t other_id) {
  if (score > other + BM_TIE_EPS) return 1;
  if (other > score + BM_TIE_EPS) return 0;
  /* 并列（得分差不超过 1e-12）时 doc_id 小者排前。 */
  return id < other_id;
}

int bm_select_topk(const int32_t *ids, const double *scores, int64_t count, int32_t top_k,
                   int32_t *out_ids, double *out_scores) {
  if (!ids || !scores || !out_ids || !out_scores || count < 0) return 0;
  if (top_k <= 0 || top_k > BM_MAX_TOP_K) return 0;
  int filled = 0;
  for (int64_t k = 0; k < count; k++) {
    double score = scores[k];
    int32_t id = ids[k];
    if (filled == top_k && !ranks_above(score, id, out_scores[filled - 1], out_ids[filled - 1]))
      continue;
    int slot = filled < top_k ? filled : top_k - 1;
    while (slot > 0 && ranks_above(score, id, out_scores[slot - 1], out_ids[slot - 1])) {
      out_scores[slot] = out_scores[slot - 1];
      out_ids[slot] = out_ids[slot - 1];
      slot--;
    }
    out_scores[slot] = score;
    out_ids[slot] = id;
    if (filled < top_k) filled++;
  }
  return filled;
}
