/* 确定性语料、更新日志与查询批生成器。相同种子产出逐字节一致的文件。 */
#include "bmcore.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define GEN_MAX_TERMS 64

static uint64_t gen_mix(uint64_t *state) {
  uint64_t z = (*state += 0x9E3779B97F4A7C15ULL);
  z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ULL;
  z = (z ^ (z >> 27)) * 0x94D049BB133111EBULL;
  return z ^ (z >> 31);
}

static double gen_unit(uint64_t *state) {
  return (double)(gen_mix(state) >> 11) * (1.0 / 9007199254740992.0);
}

/* 词频分布明显偏斜：低编号词项出现得远比高编号频繁。 */
static uint32_t gen_clamp(double value, int64_t vocab) {
  int64_t t = (int64_t)value;
  if (t < 0) t = 0;
  if (t >= vocab) t = vocab - 1;
  return (uint32_t)t;
}

static uint32_t gen_term(uint64_t *state, int64_t vocab) {
  double u = gen_unit(state);
  return gen_clamp(u * u * u * (double)vocab, vocab);
}

/* 查询词项的分布比正文平缓，热词与长尾词都会被问到。 */
static uint32_t gen_asked_term(uint64_t *state, int64_t vocab) {
  double u = gen_unit(state);
  return gen_clamp(u * u * (double)vocab, vocab);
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

/* 抽样后按词项编号升序去重，重复词项合并为更高的词频。 */
static int gen_body(uint64_t *state, int64_t vocab, int want, uint32_t *terms, uint16_t *tfs) {
  int n = 0;
  for (int k = 0; k < want; k++) {
    uint32_t term = gen_term(state, vocab);
    uint16_t tf = (uint16_t)(1 + gen_mix(state) % 4);
    int pos = 0;
    while (pos < n && terms[pos] < term) pos++;
    if (pos < n && terms[pos] == term) {
      if (tfs[pos] + tf <= 1000) tfs[pos] = (uint16_t)(tfs[pos] + tf);
      continue;
    }
    for (int j = n; j > pos; j--) {
      terms[j] = terms[j - 1];
      tfs[j] = tfs[j - 1];
    }
    terms[pos] = term;
    tfs[pos] = tf;
    n++;
  }
  return n;
}

static int gen_doc_record(uint64_t *state, int64_t vocab, uint32_t doc_id, unsigned char *out,
                          int *bytes) {
  uint32_t terms[GEN_MAX_TERMS];
  uint16_t tfs[GEN_MAX_TERMS];
  int want = 2 + (int)(gen_mix(state) % 5);
  int n = gen_body(state, vocab, want, terms, tfs);
  int32_t tenant = (int32_t)(gen_mix(state) % 8);
  int64_t ts = 1700000000 + (int64_t)doc_id * 37 + (int64_t)(gen_mix(state) % 900);
  uint32_t tags = (1u << (gen_mix(state) % 12)) | (uint32_t)(gen_mix(state) & 0x3Fu);
  int sum = 0;
  for (int j = 0; j < n; j++) sum += tfs[j];
  int len = sum + (int)(gen_mix(state) % 12);
  put32(out + 0, doc_id);
  put32(out + 4, (uint32_t)tenant);
  put64(out + 8, (uint64_t)ts);
  put32(out + 16, tags);
  put16(out + 20, (uint16_t)n);
  put16(out + 22, (uint16_t)len);
  for (int j = 0; j < n; j++) {
    put32(out + 24 + 6 * j, terms[j]);
    put16(out + 28 + 6 * j, tfs[j]);
  }
  *bytes = 24 + 6 * n;
  return n;
}

int bm_gen_corpus(const char *path, int64_t docs, int64_t vocab, uint64_t seed) {
  if (!path || docs <= 0 || docs > 4000000 || vocab <= 0 || vocab > 4000000) return BM_ERR_ARGUMENT;
  FILE *f = fopen(path, "wb");
  if (!f) return BM_ERR_IO;
  unsigned char head[32];
  memcpy(head, BM_CORPUS_MAGIC, 8);
  put64(head + 8, (uint64_t)docs);
  put64(head + 16, (uint64_t)vocab);
  put64(head + 24, 0);
  int ok = fwrite(head, 1, 32, f) == 32;
  uint64_t state = seed ^ 0x5DEECE66DULL;
  unsigned char record[24 + GEN_MAX_TERMS * 6];
  int64_t postings = 0;
  for (int64_t i = 0; ok && i < docs; i++) {
    int bytes = 0;
    postings += gen_doc_record(&state, vocab, (uint32_t)(i + 1), record, &bytes);
    ok = fwrite(record, 1, (size_t)bytes, f) == (size_t)bytes;
  }
  if (ok) {
    put64(head, (uint64_t)postings);
    ok = fseek(f, 24, SEEK_SET) == 0 && fwrite(head, 1, 8, f) == 8;
  }
  if (fclose(f) != 0) ok = 0;
  return ok ? BM_OK : BM_ERR_IO;
}

int bm_gen_updates(const char *path, int64_t docs, int64_t vocab, int64_t count, uint64_t seed) {
  if (!path || docs <= 0 || vocab <= 0 || count < 0 || count > 4000000) return BM_ERR_ARGUMENT;
  FILE *f = fopen(path, "wb");
  if (!f) return BM_ERR_IO;
  unsigned char head[16];
  memcpy(head, BM_UPDATE_MAGIC, 8);
  put64(head + 8, (uint64_t)count);
  int ok = fwrite(head, 1, 16, f) == 16;
  uint64_t state = seed ^ 0x2545F4914F6CDD1DULL;
  unsigned char record[26 + GEN_MAX_TERMS * 6];
  for (int64_t i = 0; ok && i < count; i++) {
    uint32_t doc_id = (uint32_t)(1 + gen_mix(&state) % (uint64_t)docs);
    int drop = (gen_mix(&state) % 5) < 2;
    if (drop) {
      put16(record + 0, 1);
      put32(record + 2, doc_id);
      memset(record + 6, 0, 20);
      ok = fwrite(record, 1, 26, f) == 26;
      continue;
    }
    unsigned char body[24 + GEN_MAX_TERMS * 6];
    int bytes = 0;
    gen_doc_record(&state, vocab, doc_id, body, &bytes);
    put16(record + 0, 2);
    put32(record + 2, doc_id);
    memcpy(record + 6, body + 4, 20);
    memcpy(record + 26, body + 24, (size_t)(bytes - 24));
    ok = fwrite(record, 1, (size_t)(bytes + 2), f) == (size_t)(bytes + 2);
  }
  if (fclose(f) != 0) ok = 0;
  return ok ? BM_OK : BM_ERR_IO;
}

int bm_gen_queries(const char *path, int64_t count, int64_t vocab, int32_t top_k, int32_t terms,
                   uint64_t seed) {
  if (!path || count < 0 || count > 4000000 || vocab <= 0) return BM_ERR_ARGUMENT;
  if (top_k < 0 || top_k > BM_MAX_TOP_K || terms < 0 || terms > GEN_MAX_TERMS) return BM_ERR_ARGUMENT;
  FILE *f = fopen(path, "wb");
  if (!f) return BM_ERR_IO;
  unsigned char head[16];
  memcpy(head, BM_QUERY_MAGIC, 8);
  put64(head + 8, (uint64_t)count);
  int ok = fwrite(head, 1, 16, f) == 16;
  uint64_t state = seed ^ 0x9E3779B97F4A7C15ULL;
  unsigned char record[28 + GEN_MAX_TERMS * 4];
  for (int64_t i = 0; ok && i < count; i++) {
    int n = terms > 0 ? terms : 2 + (int)(gen_mix(&state) % 5);
    int32_t tenant = (gen_mix(&state) % 2) ? -1 : (int32_t)(gen_mix(&state) % 8);
    int64_t ts_min = 0;
    int64_t ts_max = 4000000000LL;
    if (gen_mix(&state) % 4 == 0) {
      ts_min = 1700000000 + (int64_t)(gen_mix(&state) % 7000000);
      ts_max = ts_min + 400000;
    }
    uint32_t tags = (gen_mix(&state) % 2) ? 0u : (1u << (gen_mix(&state) % 12));
    put16(record + 0, (uint16_t)n);
    put16(record + 2, (uint16_t)top_k);
    put32(record + 4, (uint32_t)tenant);
    put64(record + 8, (uint64_t)ts_min);
    put64(record + 16, (uint64_t)ts_max);
    put32(record + 24, tags);
    for (int j = 0; j < n; j++) put32(record + 28 + 4 * j, gen_asked_term(&state, vocab));
    ok = fwrite(record, 1, (size_t)(28 + 4 * n), f) == (size_t)(28 + 4 * n);
  }
  if (fclose(f) != 0) ok = 0;
  return ok ? BM_OK : BM_ERR_IO;
}
