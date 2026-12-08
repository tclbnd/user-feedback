/* 原生诊断入口：在生成器与打分、选取路径上运行边界输入。 */
#include "bmcore.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static char base[480];
static char corpus_path[560];
static char update_path[560];
static char query_path[560];
static int failures;

static void build_path(char *out, const char *name) {
  snprintf(out, 560, "%s/%s", base, name);
}

static void expect(const char *label, int got, int want) {
  if (got != want) {
    printf("MISMATCH %s: got %d want %d\n", label, got, want);
    failures++;
  } else {
    printf("ok %s (%d)\n", label, got);
  }
}

static void expect_close(const char *label, double got, double want) {
  double delta = got - want;
  if (delta < 0) delta = -delta;
  if (delta > 1e-12) {
    printf("MISMATCH %s: got %.17g want %.17g\n", label, got, want);
    failures++;
  } else {
    printf("ok %s (%.6f)\n", label, got);
  }
}

int main(void) {
  const char *tmp = getenv("TMPDIR");
  snprintf(base, sizeof(base), "%s", (tmp && tmp[0]) ? tmp : ".");
  size_t tail = strlen(base);
  while (tail > 1 && base[tail - 1] == '/') base[--tail] = '\0';
  build_path(corpus_path, "asan_corpus.bin");
  build_path(update_path, "asan_updates.bin");
  build_path(query_path, "asan_queries.bin");

  expect("gen corpus", bm_gen_corpus(corpus_path, 400, 150, 31), BM_OK);
  expect("gen updates", bm_gen_updates(update_path, 400, 150, 90, 31), BM_OK);
  expect("gen queries", bm_gen_queries(query_path, 48, 150, 8, 0, 31), BM_OK);
  expect("gen rejects zero docs", bm_gen_corpus(corpus_path, 0, 150, 31), BM_ERR_ARGUMENT);
  expect("gen rejects wide query", bm_gen_queries(query_path, 4, 150, 8, 4096, 31),
         BM_ERR_ARGUMENT);
  expect("gen into missing folder", bm_gen_corpus("./absent-folder/corpus.bin", 4, 4, 1),
         BM_ERR_IO);
  expect("gen queries", bm_gen_queries(query_path, 48, 150, 8, 0, 31), BM_OK);

  double idf = bm_idf(1000, 25);
  expect_close("idf definition", idf, log(1.0 + (1000.0 - 25.0 + 0.5) / (25.0 + 0.5)));
  expect_close("idf without matches", bm_idf(1000, 0), 0.0);
  expect_close("single term weight", bm_term_score(idf, 3, 20, 20.0),
               idf * (3.0 * (BM_K1 + 1.0)) / (3.0 + BM_K1));
  expect_close("empty document", bm_term_score(idf, 0, 20, 20.0), 0.0);
  expect_close("unset average", bm_term_score(idf, 2, 20, 0.0), 0.0);

  enum { WIDE = 5000 };
  int32_t *ids = (int32_t *)malloc(sizeof(int32_t) * WIDE);
  double *scores = (double *)malloc(sizeof(double) * WIDE);
  int32_t *out_ids = (int32_t *)malloc(sizeof(int32_t) * WIDE);
  double *out_scores = (double *)malloc(sizeof(double) * WIDE);
  if (!ids || !scores || !out_ids || !out_scores) return 2;
  for (int i = 0; i < WIDE; i++) {
    ids[i] = (int32_t)(WIDE - i);
    scores[i] = (double)((i * 37) % 211) / 8.0;
  }
  expect("select beyond candidates", bm_select_topk(ids, scores, 12, 40, out_ids, out_scores), 12);
  expect("select exact top", bm_select_topk(ids, scores, WIDE, 10, out_ids, out_scores), 10);
  expect("select whole set", bm_select_topk(ids, scores, WIDE, BM_MAX_TOP_K, out_ids, out_scores),
         BM_MAX_TOP_K);
  expect("select nothing", bm_select_topk(ids, scores, 0, 8, out_ids, out_scores), 0);
  expect("select rejects zero width", bm_select_topk(ids, scores, WIDE, 0, out_ids, out_scores), 0);
  expect("select rejects wide width",
         bm_select_topk(ids, scores, WIDE, BM_MAX_TOP_K + 1, out_ids, out_scores), 0);
  int ordered = 1;
  for (int i = 1; i < 10; i++)
    if (out_scores[i - 1] < out_scores[i]) ordered = 0;
  expect("selection is ordered", ordered, 1);
  free(ids);
  free(scores);
  free(out_ids);
  free(out_scores);

  printf("diagnostics %s\n", failures ? "incomplete" : "complete");
  return failures ? 1 : 0;
}
