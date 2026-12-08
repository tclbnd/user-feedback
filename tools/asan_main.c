/* 原生诊断入口：在生成器、打分、选取与批量检索路径上运行边界输入。 */
#include "bmcore.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static char base[480];
static char corpus_path[560];
static char update_path[560];
static char query_path[560];
static char alt_corpus[560];
static char alt_update[560];
static char alt_query[560];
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

static void put16(unsigned char *p, uint16_t v) {
  p[0] = (unsigned char)(v & 0xFFu);
  p[1] = (unsigned char)((v >> 8) & 0xFFu);
}

static void put32(unsigned char *p, uint32_t v) {
  for (int i = 0; i < 4; i++) p[i] = (unsigned char)((v >> (8 * i)) & 0xFFu);
}

static void put64(unsigned char *p, uint64_t v) {
  for (int i = 0; i < 8; i++) p[i] = (unsigned char)((v >> (8 * i)) & 0xFFu);
}

/* 手工构造小型语料：4 篇文档、6 个词项，方便逐值核对。 */
static void write_small_corpus(const char *path) {
  FILE *f = fopen(path, "wb");
  unsigned char head[32];
  memcpy(head, BM_CORPUS_MAGIC, 8);
  put64(head + 8, 4);
  put64(head + 16, 6);
  put64(head + 24, 8);
  fwrite(head, 1, 32, f);
  /* doc 1: tenant0 ts10 tags1 len6, (1:2)(2:1) */
  unsigned char rec[64];
  memset(rec, 0, sizeof rec);
  put32(rec, 1); put32(rec + 4, 0); put64(rec + 8, 10); put32(rec + 16, 1);
  put16(rec + 20, 2); put16(rec + 22, 6);
  put32(rec + 24, 1); put16(rec + 28, 2); put32(rec + 30, 2); put16(rec + 34, 1);
  fwrite(rec, 1, 36, f);
  /* doc 2: tenant1 ts20 tags3 len5, (2:1)(3:2) */
  memset(rec, 0, sizeof rec);
  put32(rec, 2); put32(rec + 4, 1); put64(rec + 8, 20); put32(rec + 16, 3);
  put16(rec + 20, 2); put16(rec + 22, 5);
  put32(rec + 24, 2); put16(rec + 28, 1); put32(rec + 30, 3); put16(rec + 34, 2);
  fwrite(rec, 1, 36, f);
  /* doc 3: tenant0 ts30 tags1 len4, (3:1)(4:1) */
  memset(rec, 0, sizeof rec);
  put32(rec, 3); put32(rec + 4, 0); put64(rec + 8, 30); put32(rec + 16, 1);
  put16(rec + 20, 2); put16(rec + 22, 4);
  put32(rec + 24, 3); put16(rec + 28, 1); put32(rec + 30, 4); put16(rec + 34, 1);
  fwrite(rec, 1, 36, f);
  /* doc 4: tenant0 ts40 tags7 len8, (0:1)(4:3) */
  memset(rec, 0, sizeof rec);
  put32(rec, 4); put32(rec + 4, 0); put64(rec + 8, 40); put32(rec + 16, 7);
  put16(rec + 20, 2); put16(rec + 22, 8);
  put32(rec + 24, 0); put16(rec + 28, 1); put32(rec + 30, 4); put16(rec + 34, 3);
  fwrite(rec, 1, 36, f);
  fclose(f);
}

/* 构造查询批：覆盖空词项、零 top_k、闭区间边界、标签掩码、重复词项与租户过滤。 */
static void write_small_queries(const char *path) {
  FILE *f = fopen(path, "wb");
  unsigned char head[16];
  memcpy(head, BM_QUERY_MAGIC, 8);
  put64(head + 8, 8);
  fwrite(head, 1, 16, f);
  unsigned char row[28 + BM_MAX_QUERY_TERMS * 4];
  /* q0: 词项 4，闭区间 [40,40]，应只命中 doc4（ts=40 为闭区间上界）。 */
  memset(row, 0, sizeof row);
  put16(row, 1); put16(row + 2, 10); put32(row + 4, (uint32_t)-1);
  put64(row + 8, 40); put64(row + 16, 40); put32(row + 24, 0); put32(row + 28, 4);
  fwrite(row, 1, 32, f);
  /* q1: 空词项，返回空。 */
  memset(row, 0, sizeof row);
  put16(row, 0); put16(row + 2, 10); put32(row + 4, (uint32_t)-1);
  put64(row + 8, 0); put64(row + 16, 1000);
  fwrite(row, 1, 28, f);
  /* q2: 零 top_k，返回空。 */
  memset(row, 0, sizeof row);
  put16(row, 1); put16(row + 2, 0); put32(row + 4, (uint32_t)-1);
  put64(row + 8, 0); put64(row + 16, 1000); put32(row + 28, 2);
  fwrite(row, 1, 32, f);
  /* q3: 重复词项 2,2,2，命中 doc1、doc2，qtf=3。 */
  memset(row, 0, sizeof row);
  put16(row, 3); put16(row + 2, 10); put32(row + 4, (uint32_t)-1);
  put64(row + 8, 0); put64(row + 16, 1000);
  put32(row + 28, 2); put32(row + 32, 2); put32(row + 36, 2);
  fwrite(row, 1, 40, f);
  /* q4: 租户 1 精确过滤，只命中 doc2。 */
  memset(row, 0, sizeof row);
  put16(row, 1); put16(row + 2, 10); put32(row + 4, 1);
  put64(row + 8, 0); put64(row + 16, 1000); put32(row + 28, 3);
  fwrite(row, 1, 32, f);
  /* q5: 标签掩码要求 bit2(=4)，doc2(tags3) 不满足，doc4(tags7) 满足。 */
  memset(row, 0, sizeof row);
  put16(row, 1); put16(row + 2, 10); put32(row + 4, (uint32_t)-1);
  put64(row + 8, 0); put64(row + 16, 1000); put32(row + 24, 4); put32(row + 28, 4);
  fwrite(row, 1, 32, f);
  /* q6: ts_min > ts_max，无候选。 */
  memset(row, 0, sizeof row);
  put16(row, 1); put16(row + 2, 10); put32(row + 4, (uint32_t)-1);
  put64(row + 8, 500); put64(row + 16, 400); put32(row + 28, 1);
  fwrite(row, 1, 32, f);
  /* q7: 未在任何文档出现的词项 5，返回空。 */
  memset(row, 0, sizeof row);
  put16(row, 1); put16(row + 2, 10); put32(row + 4, (uint32_t)-1);
  put64(row + 8, 0); put64(row + 16, 1000); put32(row + 28, 5);
  fwrite(row, 1, 32, f);
  fclose(f);
}

static void write_all_deleted_updates(const char *path) {
  FILE *f = fopen(path, "wb");
  unsigned char head[16];
  memcpy(head, BM_UPDATE_MAGIC, 8);
  put64(head + 8, 4);
  fwrite(head, 1, 16, f);
  unsigned char row[26];
  for (uint32_t id = 1; id <= 4; id++) {
    memset(row, 0, sizeof row);
    put16(row, 1); put32(row + 2, id);
    fwrite(row, 1, 26, f);
  }
  fclose(f);
}

static void write_override_updates(const char *path) {
  FILE *f = fopen(path, "wb");
  unsigned char head[16];
  memcpy(head, BM_UPDATE_MAGIC, 8);
  put64(head + 8, 3);
  fwrite(head, 1, 16, f);
  unsigned char row[64];
  /* 先删 doc1，再用新正文覆盖 doc1（含词项 5），验证删除后覆盖可复活。 */
  memset(row, 0, sizeof row);
  put16(row, 1); put32(row + 2, 1);
  fwrite(row, 1, 26, f);
  memset(row, 0, sizeof row);
  put16(row, 2); put32(row + 2, 1); put32(row + 6, 0); put64(row + 10, 11);
  put32(row + 18, 1); put16(row + 22, 1); put16(row + 24, 4);
  put32(row + 26, 5); put16(row + 30, 2);
  fwrite(row, 1, 32, f);
  /* 覆盖 doc3，正文替换为词项 5。 */
  memset(row, 0, sizeof row);
  put16(row, 2); put32(row + 2, 3); put32(row + 6, 0); put64(row + 10, 30);
  put32(row + 18, 1); put16(row + 22, 1); put16(row + 24, 3);
  put32(row + 26, 5); put16(row + 30, 1);
  fwrite(row, 1, 32, f);
  fclose(f);
}

static void check_engine_smoke(void) {
  write_small_corpus(corpus_path);
  write_small_queries(query_path);
  bm_batch_result *res = NULL;
  expect("small batch ok", bm_run_search(corpus_path, NULL, query_path, &res), BM_OK);
  if (res) {
    expect("active docs", (int)res->docs_active, 4);
    expect("active postings", (int)res->postings, 8);
    expect_close("avgdl", res->avgdl, (6.0 + 5.0 + 4.0 + 8.0) / 4.0);
    expect("query count", (int)res->query_count, 8);
    expect("q0 upper-bound hit", res->out_doc_id[res->offsets[0]], 4);
    expect("q1 empty terms", res->offsets[2] - res->offsets[1], 0);
    expect("q2 zero topk", res->offsets[3] - res->offsets[2], 0);
    expect("q3 dup-term first id", res->out_doc_id[res->offsets[3]], 2);
    expect("q3 dup-term hit count", res->offsets[4] - res->offsets[3], 2);
    expect("q4 tenant filter", res->offsets[5] - res->offsets[4], 1);
    expect("q4 only doc2", res->out_doc_id[res->offsets[4]], 2);
    expect("q5 tag mask only doc4", res->out_doc_id[res->offsets[5]], 4);
    expect("q6 inverted window", res->offsets[7] - res->offsets[6], 0);
    expect("q7 unused term", res->offsets[8] - res->offsets[7], 0);
    bm_batch_free(res);
  }
  bm_batch_free(NULL);

  /* 全部删空：活文档为零，所有查询返回空且不报错。 */
  write_all_deleted_updates(update_path);
  res = NULL;
  expect("all-deleted ok", bm_run_search(corpus_path, update_path, query_path, &res), BM_OK);
  if (res) {
    expect("all-deleted active zero", (int)res->docs_active, 0);
    expect("all-deleted postings zero", (int)res->postings, 0);
    expect_close("all-deleted avgdl", res->avgdl, 0.0);
    expect("all-deleted no hits", (int)res->total_hits, 0);
    bm_batch_free(res);
  }

  /* 删除后覆盖复活、重复覆盖以最后一条为准，统计随之更新。 */
  write_override_updates(update_path);
  res = NULL;
  expect("override ok", bm_run_search(corpus_path, update_path, query_path, &res), BM_OK);
  if (res) {
    expect("override keeps 4 active", (int)res->docs_active, 4);
    bm_batch_free(res);
  }
}

/* 容量边界：批量条数、单词项数、top_k 与 top_k 总和的限制。 */
static void check_capacity_limits(void) {
  write_small_corpus(alt_corpus);
  unsigned char head[16];
  unsigned char row[28 + (BM_MAX_QUERY_TERMS + 1) * 4];
  FILE *f;

  /* 批量条数超过 BM_MAX_BATCH -> ERR_QUERY_CAP。 */
  f = fopen(alt_query, "wb");
  memcpy(head, BM_QUERY_MAGIC, 8);
  put64(head + 8, BM_MAX_BATCH + 1);
  fwrite(head, 1, 16, f);
  memset(row, 0, sizeof row);
  put16(row, 1); put16(row + 2, 1); put32(row + 4, (uint32_t)-1);
  put64(row + 8, 0); put64(row + 16, 1000); put32(row + 28, 1);
  for (int i = 0; i < BM_MAX_BATCH + 1; i++) fwrite(row, 1, 32, f);
  fclose(f);
  bm_batch_result *res = NULL;
  expect("batch over cap", bm_run_search(alt_corpus, NULL, alt_query, &res), BM_ERR_QUERY_CAP);

  /* 单条词项数超过 BM_MAX_QUERY_TERMS -> ERR_QUERY_CAP。 */
  f = fopen(alt_query, "wb");
  put64(head + 8, 1);
  fwrite(head, 1, 16, f);
  memset(row, 0, sizeof row);
  put16(row, BM_MAX_QUERY_TERMS + 1); put16(row + 2, 1); put32(row + 4, (uint32_t)-1);
  put64(row + 8, 0); put64(row + 16, 1000);
  for (int i = 0; i < BM_MAX_QUERY_TERMS + 1; i++) put32(row + 28 + 4 * i, 1);
  fwrite(row, 1, 28 + 4 * (BM_MAX_QUERY_TERMS + 1), f);
  fclose(f);
  expect("query terms over cap", bm_run_search(alt_corpus, NULL, alt_query, &res),
         BM_ERR_QUERY_CAP);

  /* top_k 超过 BM_MAX_TOP_K -> ERR_ARGUMENT。 */
  f = fopen(alt_query, "wb");
  put64(head + 8, 1);
  fwrite(head, 1, 16, f);
  memset(row, 0, sizeof row);
  put16(row, 1); put16(row + 2, BM_MAX_TOP_K + 1); put32(row + 4, (uint32_t)-1);
  put64(row + 8, 0); put64(row + 16, 1000); put32(row + 28, 1);
  fwrite(row, 1, 32, f);
  fclose(f);
  expect("topk over cap", bm_run_search(alt_corpus, NULL, alt_query, &res), BM_ERR_ARGUMENT);

  /* 词项编号越界 -> ERR_FORMAT。 */
  f = fopen(alt_query, "wb");
  put64(head + 8, 1);
  fwrite(head, 1, 16, f);
  memset(row, 0, sizeof row);
  put16(row, 1); put16(row + 2, 1); put32(row + 4, (uint32_t)-1);
  put64(row + 8, 0); put64(row + 16, 1000); put32(row + 28, 6);
  fwrite(row, 1, 32, f);
  fclose(f);
  expect("term out of vocab", bm_run_search(alt_corpus, NULL, alt_query, &res), BM_ERR_FORMAT);

  /* 恰好等于上限的批量应被接受。 */
  f = fopen(alt_query, "wb");
  put64(head + 8, BM_MAX_BATCH);
  fwrite(head, 1, 16, f);
  memset(row, 0, sizeof row);
  put16(row, 1); put16(row + 2, 1); put32(row + 4, (uint32_t)-1);
  put64(row + 8, 0); put64(row + 16, 1000); put32(row + 28, 1);
  for (int i = 0; i < BM_MAX_BATCH; i++) fwrite(row, 1, 32, f);
  fclose(f);
  expect("batch at cap accepted", bm_run_search(alt_corpus, NULL, alt_query, &res), BM_OK);
  if (res) {
    expect("batch at cap count", (int)res->query_count, BM_MAX_BATCH);
    bm_batch_free(res);
  }
}

/* 截断与损坏输入：缺文件、坏魔数、截断、尾随字节。 */
static void check_corrupt_inputs(void) {
  write_small_corpus(alt_corpus);
  write_small_queries(alt_query);
  bm_batch_result *res = NULL;
  expect("missing corpus", bm_run_search("./no-such-corpus.bin", NULL, alt_query, &res),
         BM_ERR_IO);
  expect("missing query", bm_run_search(alt_corpus, NULL, "./no-such-query.bin", &res),
         BM_ERR_IO);
  expect("missing updates", bm_run_search(alt_corpus, "./no-such-updates.bin", alt_query, &res),
         BM_ERR_IO);

  FILE *src = fopen(alt_corpus, "rb");
  fseek(src, 0, SEEK_END);
  long full = ftell(src);
  unsigned char *buf = (unsigned char *)malloc((size_t)full);
  fseek(src, 0, SEEK_SET);
  fread(buf, 1, (size_t)full, src);
  fclose(src);

  /* 坏魔数。 */
  FILE *bad = fopen(alt_corpus, "wb");
  unsigned char *copy = (unsigned char *)malloc((size_t)full);
  memcpy(copy, buf, (size_t)full);
  copy[0] = 'X';
  fwrite(copy, 1, (size_t)full, bad);
  fclose(bad);
  expect("bad magic", bm_run_search(alt_corpus, NULL, alt_query, &res), BM_ERR_FORMAT);

  /* 截断。 */
  bad = fopen(alt_corpus, "wb");
  fwrite(buf, 1, (size_t)(full - 7), bad);
  fclose(bad);
  expect("truncated corpus", bm_run_search(alt_corpus, NULL, alt_query, &res), BM_ERR_FORMAT);

  /* 尾随字节。 */
  bad = fopen(alt_corpus, "wb");
  fwrite(buf, 1, (size_t)full, bad);
  unsigned char extra = 0;
  fwrite(&extra, 1, 1, bad);
  fclose(bad);
  expect("trailing bytes", bm_run_search(alt_corpus, NULL, alt_query, &res), BM_ERR_FORMAT);

  /* 更新日志引用不存在的 doc_id -> ERR_FORMAT。 */
  bad = fopen(alt_update, "wb");
  unsigned char uhead[16];
  memcpy(uhead, BM_UPDATE_MAGIC, 8);
  put64(uhead + 8, 1);
  fwrite(uhead, 1, 16, bad);
  unsigned char urow[26];
  memset(urow, 0, sizeof urow);
  put16(urow, 1); put32(urow + 2, 99);
  fwrite(urow, 1, 26, bad);
  fclose(bad);
  write_small_corpus(alt_corpus);
  expect("update unknown doc", bm_run_search(alt_corpus, alt_update, alt_query, &res),
         BM_ERR_FORMAT);

  free(buf);
  free(copy);
}


int main(void) {
  const char *tmp = getenv("TMPDIR");
  snprintf(base, sizeof(base), "%s", (tmp && tmp[0]) ? tmp : ".");
  size_t tail = strlen(base);
  while (tail > 1 && base[tail - 1] == '/') base[--tail] = '\0';
  build_path(corpus_path, "asan_corpus.bin");
  build_path(update_path, "asan_updates.bin");
  build_path(query_path, "asan_queries.bin");
  build_path(alt_corpus, "asan_alt_corpus.bin");
  build_path(alt_update, "asan_alt_updates.bin");
  build_path(alt_query, "asan_alt_queries.bin");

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

  /* 并列时 doc_id 小者排前：构造完全同分的集合。 */
  int32_t tie_ids[6] = {6, 5, 4, 3, 2, 1};
  double tie_scores[6] = {1.0, 1.0, 1.0, 1.0, 1.0, 1.0};
  int32_t tie_out[6];
  double tie_oscore[6];
  expect("tie select count", bm_select_topk(tie_ids, tie_scores, 6, 6, tie_out, tie_oscore), 6);
  int tie_ok = 1;
  for (int i = 0; i < 6; i++)
    if (tie_out[i] != i + 1) tie_ok = 0;
  expect("tie ordered by doc id", tie_ok, 1);

  check_engine_smoke();
  check_capacity_limits();
  check_corrupt_inputs();

  printf("diagnostics %s\n", failures ? "incomplete" : "complete");
  return failures ? 1 : 0;
}
