/* 紧凑内存布局的批量 BM25 检索引擎：严格格式校验、更新日志应用、倒排索引与 Top-K。 */
#include "bmcore.h"

#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* 解析阶段记录每篇文档的最终正文（语料版本或最后一次覆盖版本）。字段按大小排列以消除填充。 */
typedef struct bm_doc {
  int64_t ts;            /* 8 */
  uint32_t doc_id;       /* 4 */
  int32_t tenant;        /* 4 */
  uint32_t tags;         /* 4 */
  uint32_t body_start;   /* 4 */
  uint16_t term_count;   /* 2 */
  uint16_t doc_len;      /* 2 */
  uint8_t alive;         /* 1 + 3 填充 = 24 字节 */
} bm_doc_t;

typedef struct bm_posting {
  uint32_t term_id;
  uint16_t tf;
} bm_posting_t;

typedef struct bm_engine {
  bm_doc_t *docs;
  int64_t doc_count;
  int64_t vocab;
  int64_t header_postings;

  bm_posting_t *pool;
  int64_t pool_count;
  int64_t pool_cap;

  /* 倒排索引（CSR）：词项 t 的表项位于 slots[off[t] .. off[t+1])，按 doc_id 升序。 */
  uint32_t *slot_doc;
  uint16_t *slot_tf;
  int64_t *offset;
  int64_t *df;
  int64_t active_count;
  int64_t active_postings;
  double avgdl;

  /*
   * 逐查询复用的候选标记：低 6 位存查询代号（回绕时整体清零），高 2 位存状态
   * （1=通过过滤的候选，2=被过滤拒绝）。
   */
  uint8_t *stamp;
  double *scores;
  double *doc_norm;
  uint32_t *cand;
  int64_t cand_cap;
  uint32_t *wide;
  double *wide_scores;
  int64_t wide_cap;
  uint32_t heap_id[BM_MAX_TOP_K];
  double heap_score[BM_MAX_TOP_K];
} bm_engine_t;

/* ----------------------------- 基础工具 ----------------------------- */

static void *bm_xmalloc(size_t n, size_t size) {
  if (n != 0 && size > (size_t)-1 / n) return NULL;
  return calloc(n, size);
}

static void *bm_xrealloc(void *p, size_t n, size_t size) {
  if (n != 0 && size > (size_t)-1 / n) return NULL;
  return realloc(p, n * size);
}

static uint16_t rd16(const uint8_t *p) {
  return (uint16_t)((uint16_t)p[0] | ((uint16_t)p[1] << 8));
}

static uint32_t rd32(const uint8_t *p) {
  return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) |
         ((uint32_t)p[3] << 24);
}

static int64_t rd64s(const uint8_t *p) {
  uint64_t v = 0;
  for (int i = 0; i < 8; i++) v |= (uint64_t)p[i] << (8 * i);
  return (int64_t)v;
}

static int read_full(FILE *f, void *buf, size_t need) {
  return fread(buf, 1, need, f) == need;
}

/* 64 KiB 读缓冲，显著降低定长记录密集读取时的系统调用次数。 */
static void open_buffered(FILE *f) {
  setvbuf(f, NULL, _IOFBF, 1 << 16);
}

static long file_size(FILE *f) {
  long cur = ftell(f);
  if (cur < 0 || fseek(f, 0, SEEK_END) != 0) return -1;
  long size = ftell(f);
  if (size < 0 || fseek(f, cur, SEEK_SET) != 0) return -1;
  return size;
}

static int pool_push(bm_engine_t *e, uint32_t term, uint16_t tf) {
  /* body_start 以 uint32 存储，池容量必须可在 32 位内索引，超限按格式错误拒绝。 */
  if (e->pool_count >= (int64_t)1 << 31) return BM_ERR_FORMAT;
  if (e->pool_count == e->pool_cap) {
    int64_t cap = e->pool_cap ? e->pool_cap * 2 : 4096;
    if (cap > (int64_t)1 << 31) cap = (int64_t)1 << 31;
    bm_posting_t *p = bm_xrealloc(e->pool, (size_t)cap, sizeof(*p));
    if (!p) return BM_ERR_MEMORY;
    e->pool = p;
    e->pool_cap = cap;
  }
  e->pool[e->pool_count].term_id = term;
  e->pool[e->pool_count].tf = tf;
  e->pool_count++;
  return BM_OK;
}

/* doc_id 严格递增，直接二分定位语料文档。 */
static int64_t find_doc(const bm_engine_t *e, uint32_t doc_id) {
  int64_t lo = 0, hi = e->doc_count - 1;
  while (lo <= hi) {
    int64_t mid = lo + (hi - lo) / 2;
    if (e->docs[mid].doc_id == doc_id) return mid;
    if (e->docs[mid].doc_id < doc_id) lo = mid + 1;
    else hi = mid - 1;
  }
  return -1;
}

/* ----------------------------- 语料解析 ----------------------------- */

static int load_corpus(bm_engine_t *e, const char *path) {
  FILE *f = fopen(path, "rb");
  if (!f) return BM_ERR_IO;
  open_buffered(f);
  int status = BM_OK;
  long size = file_size(f);
  if (size < 32) { status = BM_ERR_FORMAT; goto done; }
  uint8_t head[32];
  if (!read_full(f, head, sizeof head)) { status = BM_ERR_IO; goto done; }
  if (memcmp(head, BM_CORPUS_MAGIC, 8) != 0) { status = BM_ERR_FORMAT; goto done; }
  int64_t doc_count = rd64s(head + 8);
  int64_t vocab = rd64s(head + 16);
  int64_t postings = rd64s(head + 24);
  if (doc_count <= 0 || vocab <= 0 || postings < doc_count ||
      doc_count > BM_MAX_SLOTS || vocab > BM_MAX_SLOTS || postings > (1LL << 30)) {
    status = BM_ERR_FORMAT;
    goto done;
  }
  e->docs = bm_xmalloc((size_t)doc_count, sizeof(*e->docs));
  if (!e->docs) { status = BM_ERR_MEMORY; goto done; }
  e->doc_count = doc_count;
  e->vocab = vocab;
  e->header_postings = postings;

  uint64_t previous_id = 0;
  int64_t seen = 0;
  uint8_t rec[24 + BM_MAX_DOC_TERMS * 6];
  for (int64_t d = 0; d < doc_count; d++) {
    if (!read_full(f, rec, 24)) { status = BM_ERR_FORMAT; goto done; }
    uint32_t doc_id = rd32(rec + 0);
    int32_t tenant = (int32_t)rd32(rec + 4);
    int64_t ts = rd64s(rec + 8);
    uint32_t tags = rd32(rec + 16);
    uint16_t term_count = rd16(rec + 20);
    uint16_t doc_len = rd16(rec + 22);
    if (doc_id == 0 || (uint64_t)doc_id <= previous_id || tenant < 0 ||
        term_count < 1 || term_count > BM_MAX_DOC_TERMS ||
        doc_len < 1 || doc_len > BM_MAX_DOC_LEN) {
      status = BM_ERR_FORMAT;
      goto done;
    }
    previous_id = doc_id;
    if (!read_full(f, rec + 24, (size_t)term_count * 6u)) {
      status = BM_ERR_FORMAT;
      goto done;
    }
    bm_doc_t *doc = &e->docs[d];
    doc->doc_id = doc_id;
    doc->tenant = tenant;
    doc->ts = ts;
    doc->tags = tags;
    doc->term_count = term_count;
    doc->doc_len = doc_len;
    doc->body_start = (uint32_t)e->pool_count;
    doc->alive = 1;
    int32_t weight = 0;
    uint32_t last = 0;
    int first = 1;
    for (uint16_t j = 0; j < term_count; j++) {
      uint32_t term = rd32(rec + 24 + 6 * j);
      uint16_t tf = rd16(rec + 24 + 6 * j + 4);
      if (term >= (uint32_t)vocab || tf == 0 || (!first && term <= last)) {
        status = BM_ERR_FORMAT;
        goto done;
      }
      first = 0;
      last = term;
      weight += tf;
      if (weight > doc_len) { status = BM_ERR_FORMAT; goto done; }
      int rc = pool_push(e, term, tf);
      if (rc) { status = rc; goto done; }
    }
    seen += term_count;
  }
  if (seen != postings || ftell(f) != size) { status = BM_ERR_FORMAT; goto done; }
done:
  if (fclose(f) != 0 && status == BM_OK) status = BM_ERR_IO;
  return status;
}

/* ----------------------------- 更新日志 ----------------------------- */

static int load_updates(bm_engine_t *e, const char *path) {
  FILE *f = fopen(path, "rb");
  if (!f) return BM_ERR_IO;
  open_buffered(f);
  int status = BM_OK;
  long size = file_size(f);
  if (size < 16) { status = BM_ERR_FORMAT; goto done; }
  uint8_t head[16];
  if (!read_full(f, head, sizeof head)) { status = BM_ERR_IO; goto done; }
  if (memcmp(head, BM_UPDATE_MAGIC, 8) != 0) { status = BM_ERR_FORMAT; goto done; }
  int64_t count = rd64s(head + 8);
  if (count < 0 || count > (1LL << 30)) { status = BM_ERR_FORMAT; goto done; }

  uint8_t rec[26 + BM_MAX_DOC_TERMS * 6];
  for (int64_t u = 0; u < count; u++) {
    if (!read_full(f, rec, 26)) { status = BM_ERR_FORMAT; goto done; }
    uint16_t op = rd16(rec + 0);
    uint32_t doc_id = rd32(rec + 2);
    int32_t tenant = (int32_t)rd32(rec + 6);
    int64_t ts = rd64s(rec + 10);
    uint32_t tags = rd32(rec + 18);
    uint16_t term_count = rd16(rec + 22);
    uint16_t doc_len = rd16(rec + 24);
    int64_t at = find_doc(e, doc_id);
    if (at < 0 || (op != 1 && op != 2)) { status = BM_ERR_FORMAT; goto done; }
    if (op == 1) {
      if (term_count != 0) { status = BM_ERR_FORMAT; goto done; }
      e->docs[at].alive = 0;
      continue;
    }
    if (term_count < 1 || term_count > BM_MAX_DOC_TERMS || doc_len < 1 ||
        doc_len > BM_MAX_DOC_LEN || tenant < 0) {
      status = BM_ERR_FORMAT;
      goto done;
    }
    if (!read_full(f, rec + 26, (size_t)term_count * 6u)) {
      status = BM_ERR_FORMAT;
      goto done;
    }
    uint32_t body_start = (uint32_t)e->pool_count;
    int32_t weight = 0;
    uint32_t last = 0;
    int first = 1;
    for (uint16_t j = 0; j < term_count; j++) {
      uint32_t term = rd32(rec + 26 + 6 * j);
      uint16_t tf = rd16(rec + 26 + 6 * j + 4);
      if (term >= (uint32_t)e->vocab || tf == 0 || (!first && term <= last)) {
        status = BM_ERR_FORMAT;
        goto done;
      }
      first = 0;
      last = term;
      weight += tf;
      if (weight > doc_len) { status = BM_ERR_FORMAT; goto done; }
      int rc = pool_push(e, term, tf);
      if (rc) { status = rc; goto done; }
    }
    bm_doc_t *doc = &e->docs[at];
    doc->tenant = tenant;
    doc->ts = ts;
    doc->tags = tags;
    doc->body_start = body_start;
    doc->term_count = term_count;
    doc->doc_len = doc_len;
    doc->alive = 1;
  }
  if (ftell(f) != size) { status = BM_ERR_FORMAT; goto done; }
done:
  if (fclose(f) != 0 && status == BM_OK) status = BM_ERR_IO;
  return status;
}

/* ----------------------------- 倒排索引构建 ----------------------------- */

static int build_index(bm_engine_t *e) {
  int64_t vocab = e->vocab;
  e->df = bm_xmalloc((size_t)vocab, sizeof(int64_t));
  e->offset = bm_xmalloc((size_t)(vocab + 1), sizeof(int64_t));
  e->stamp = bm_xmalloc((size_t)e->doc_count, sizeof(uint8_t));
  e->scores = bm_xmalloc((size_t)e->doc_count, sizeof(double));
  e->doc_norm = bm_xmalloc((size_t)e->doc_count, sizeof(double));
  if (!e->offset || !e->stamp || !e->scores || !e->doc_norm) return BM_ERR_MEMORY;

  int64_t active = 0;
  int64_t total_len = 0;
  int64_t active_postings = 0;
  for (int64_t d = 0; d < e->doc_count; d++) {
    bm_doc_t *doc = &e->docs[d];
    if (!doc->alive) continue;
    active++;
    total_len += doc->doc_len;
    active_postings += doc->term_count;
    for (uint16_t j = 0; j < doc->term_count; j++)
      e->df[e->pool[doc->body_start + j].term_id]++;
  }
  e->active_count = active;
  e->active_postings = active_postings;
  e->avgdl = active > 0 ? (double)total_len / (double)active : 0.0;
  /* 预算每篇活文档的长度归一化因子，查询热路径上不再重复除法。 */
  if (active > 0) {
    for (int64_t d = 0; d < e->doc_count; d++) {
      if (!e->docs[d].alive) continue;
      e->doc_norm[d] = BM_K1 * (1.0 - BM_B + BM_B * (double)e->docs[d].doc_len / e->avgdl);
    }
  }

  int64_t acc = 0;
  for (int64_t t = 0; t < vocab; t++) {
    e->offset[t] = acc;
    acc += e->df[t];
  }
  e->offset[vocab] = acc;
  if (acc > (1LL << 31)) return BM_ERR_FORMAT;

  e->slot_doc = bm_xmalloc((size_t)(acc > 0 ? acc : 1), sizeof(uint32_t));
  e->slot_tf = bm_xmalloc((size_t)(acc > 0 ? acc : 1), sizeof(uint16_t));
  if (!e->slot_doc || !e->slot_tf) return BM_ERR_MEMORY;

  int64_t *cursor = bm_xmalloc((size_t)vocab, sizeof(int64_t));
  if (!cursor) return BM_ERR_MEMORY;
  for (int64_t t = 0; t < vocab; t++) cursor[t] = e->offset[t];
  /* 文档按 doc_id 升序遍历，同一词项的表项天然按 doc_id 升序填充。 */
  for (int64_t d = 0; d < e->doc_count; d++) {
    bm_doc_t *doc = &e->docs[d];
    if (!doc->alive) continue;
    for (uint16_t j = 0; j < doc->term_count; j++) {
      bm_posting_t *p = &e->pool[doc->body_start + j];
      int64_t pos = cursor[p->term_id]++;
      e->slot_doc[pos] = (uint32_t)d;
      e->slot_tf[pos] = p->tf;
    }
  }
  free(cursor);
  /* 倒排表建成后 df 可由相邻 offset 之差得到，释放独立 df 数组节省常驻内存。 */
  free(e->df);
  e->df = NULL;
  return BM_OK;
}

static void release_bodies(bm_engine_t *e) {
  free(e->pool);
  e->pool = NULL;
  e->pool_count = e->pool_cap = 0;
}

static void engine_free(bm_engine_t *e) {
  if (!e) return;
  free(e->docs);
  free(e->pool);
  free(e->offset);
  free(e->slot_doc);
  free(e->slot_tf);
  free(e->stamp);
  free(e->scores);
  free(e->doc_norm);
  free(e->cand);
  free(e->wide);
  free(e->wide_scores);
  free(e);
}

static bm_engine_t *engine_new(void) {
  bm_engine_t *e = (bm_engine_t *)calloc(1, sizeof(*e));
  return e;
}

/* ----------------------------- Top-K 选取 ----------------------------- */

static int hit_better(double s1, uint32_t id1, double s2, uint32_t id2) {
  if (s1 > s2) return 1;
  if (s1 < s2) return 0;
  return id1 < id2;
}

static int hit_worse(double s1, uint32_t id1, double s2, uint32_t id2) {
  return hit_better(s2, id2, s1, id1);
}

/* 小根堆：堆顶是当前保留集合里最差的元素（低分优先；同分 doc_id 大者更差）。 */
static void sift_up(uint32_t *hid, double *hsc, int64_t child) {
  while (child > 0) {
    int64_t parent = (child - 1) / 2;
    if (!hit_worse(hsc[child], hid[child], hsc[parent], hid[parent])) break;
    double ts = hsc[child]; hsc[child] = hsc[parent]; hsc[parent] = ts;
    uint32_t ti = hid[child]; hid[child] = hid[parent]; hid[parent] = ti;
    child = parent;
  }
}

static void sift_down(uint32_t *hid, double *hsc, int64_t n, int64_t parent) {
  for (;;) {
    int64_t left = parent * 2 + 1;
    if (left >= n) break;
    int64_t right = left + 1;
    int64_t pick = left;
    if (right < n && hit_worse(hsc[right], hid[right], hsc[left], hid[left])) pick = right;
    if (!hit_worse(hsc[pick], hid[pick], hsc[parent], hid[parent])) break;
    double ts = hsc[pick]; hsc[pick] = hsc[parent]; hsc[parent] = ts;
    uint32_t ti = hid[pick]; hid[pick] = hid[parent]; hid[parent] = ti;
    parent = pick;
  }
}

static void heap_add(uint32_t *hid, double *hsc, int64_t *filled, int32_t top_k,
                     uint32_t id, double score) {
  if (*filled < top_k) {
    hid[*filled] = id;
    hsc[*filled] = score;
    sift_up(hid, hsc, *filled);
    (*filled)++;
    return;
  }
  if (!hit_better(score, id, hsc[0], hid[0])) return;
  hid[0] = id;
  hsc[0] = score;
  sift_down(hid, hsc, top_k, 0);
}

/* 并列判定下的排序比较：分高者在前，分差不超过 1e-12 时 doc_id 小者在前。 */
static int tie_ranks_above(uint32_t a_id, double sa, uint32_t b_id, double sb) {
  if (sa > sb + BM_TIE_EPS) return 1;
  if (sb > sa + BM_TIE_EPS) return 0;
  return a_id < b_id;
}

/* 对扩入集合做插入排序：元素个数只在并列密集时增大，常规情况下仅 top_k 量级。 */
static void wide_sort(uint32_t *ids, double *scores, int64_t n) {
  for (int64_t i = 1; i < n; i++) {
    uint32_t key_id = ids[i];
    double key_score = scores[i];
    int64_t j = i - 1;
    while (j >= 0 && tie_ranks_above(key_id, key_score, ids[j], scores[j])) {
      ids[j + 1] = ids[j];
      scores[j + 1] = scores[j];
      j--;
    }
    ids[j + 1] = key_id;
    scores[j + 1] = key_score;
  }
}

static int ensure_wide(bm_engine_t *e, int64_t need) {
  if (need <= e->wide_cap) return BM_OK;
  int64_t cap = e->wide_cap ? e->wide_cap : 64;
  while (cap < need) cap *= 2;
  uint32_t *ids = (uint32_t *)bm_xrealloc(e->wide, (size_t)cap, sizeof(uint32_t));
  double *sc = (double *)bm_xrealloc(e->wide_scores, (size_t)cap, sizeof(double));
  if (!ids || !sc) {
    if (ids) e->wide = ids;
    if (sc) e->wide_scores = sc;
    return BM_ERR_MEMORY;
  }
  e->wide = ids;
  e->wide_scores = sc;
  e->wide_cap = cap;
  return BM_OK;
}

static int ensure_cand(bm_engine_t *e, int64_t need) {
  if (need <= e->cand_cap) return BM_OK;
  int64_t cap = e->cand_cap ? e->cand_cap : 64;
  while (cap < need) cap *= 2;
  uint32_t *p = (uint32_t *)bm_xrealloc(e->cand, (size_t)cap, sizeof(uint32_t));
  if (!p) return BM_ERR_MEMORY;
  e->cand = p;
  e->cand_cap = cap;
  return BM_OK;
}

/* ----------------------------- 查询批处理 ----------------------------- */

typedef struct bm_raw_query {
  uint16_t term_count;
  uint16_t top_k;
  int32_t tenant;
  int64_t ts_min;
  int64_t ts_max;
  uint32_t tags;
  uint32_t terms[BM_MAX_QUERY_TERMS];
} bm_raw_query_t;

/* 首遍：完整校验并累计 top_k 总量，保证任何一条非法时整批失败且不留半成品。 */
static int validate_queries(FILE *f, int64_t vocab, int64_t *out_count, int64_t *out_topk_sum) {
  long size = file_size(f);
  if (size < 16) return BM_ERR_FORMAT;
  uint8_t head[16];
  if (!read_full(f, head, sizeof head)) return BM_ERR_IO;
  if (memcmp(head, BM_QUERY_MAGIC, 8) != 0) return BM_ERR_FORMAT;
  int64_t count = rd64s(head + 8);
  if (count < 0) return BM_ERR_FORMAT;
  if (count > BM_MAX_BATCH) return BM_ERR_QUERY_CAP;
  int64_t topk_sum = 0;
  uint8_t row[28];
  for (int64_t q = 0; q < count; q++) {
    if (!read_full(f, row, sizeof row)) return BM_ERR_FORMAT;
    uint16_t term_count = rd16(row + 0);
    uint16_t top_k = rd16(row + 2);
    if (term_count > BM_MAX_QUERY_TERMS) return BM_ERR_QUERY_CAP;
    if (top_k > BM_MAX_TOP_K) return BM_ERR_ARGUMENT;
    topk_sum += top_k;
    if (topk_sum > BM_MAX_SLOTS) return BM_ERR_QUERY_CAP;
    for (uint16_t j = 0; j < term_count; j++) {
      uint8_t idb[4];
      if (!read_full(f, idb, 4)) return BM_ERR_FORMAT;
      if (rd32(idb) >= (uint32_t)vocab) return BM_ERR_FORMAT;
    }
  }
  if (ftell(f) != size) return BM_ERR_FORMAT;
  *out_count = count;
  *out_topk_sum = topk_sum;
  return BM_OK;
}

static int read_query(FILE *f, bm_raw_query_t *q) {
  uint8_t row[28];
  if (!read_full(f, row, sizeof row)) return BM_ERR_FORMAT;
  q->term_count = rd16(row + 0);
  q->top_k = rd16(row + 2);
  q->tenant = (int32_t)rd32(row + 4);
  q->ts_min = rd64s(row + 8);
  q->ts_max = rd64s(row + 16);
  q->tags = rd32(row + 24);
  for (uint16_t j = 0; j < q->term_count; j++) {
    uint8_t idb[4];
    if (!read_full(f, idb, 4)) return BM_ERR_FORMAT;
    q->terms[j] = rd32(idb);
  }
  return BM_OK;
}

static int passes_filter(const bm_doc_t *doc, const bm_raw_query_t *q) {
  if (q->tenant >= 0 && doc->tenant != q->tenant) return 0;
  if (doc->ts < q->ts_min || doc->ts > q->ts_max) return 0;
  if (q->tags != 0 && (doc->tags & q->tags) != q->tags) return 0;
  return 1;
}

/* 对一条查询打分并选出 Top-K，把命中写入结果数组的 out_pos 起始位置。 */
static int run_one(bm_engine_t *e, const bm_raw_query_t *q, uint8_t generation,
                   bm_batch_result *res, int64_t qidx, int64_t *out_pos) {
  int64_t start = *out_pos;
  if (q->top_k == 0 || q->term_count == 0 || q->ts_min > q->ts_max || e->active_count == 0) {
    res->offsets[qidx + 1] = (int32_t)start;
    return BM_OK;
  }

  /* 词项升序去重并统计 qtf；原始顺序允许重复与乱序。先计数再排序，避免插入移位丢重。 */
  uint32_t uniq[BM_MAX_QUERY_TERMS];
  uint16_t qtf[BM_MAX_QUERY_TERMS];
  int32_t width = 0;
  for (uint16_t j = 0; j < q->term_count; j++) {
    uint32_t term = q->terms[j];
    int32_t found = -1;
    for (int32_t k = 0; k < width; k++) {
      if (uniq[k] == term) { found = k; break; }
    }
    if (found >= 0) {
      qtf[found]++;
    } else {
      uniq[width] = term;
      qtf[width] = 1;
      width++;
    }
  }
  /* 插入排序，词项与对应 qtf 同步移动。 */
  for (int32_t a = 1; a < width; a++) {
    uint32_t kt = uniq[a];
    uint16_t kf = qtf[a];
    int32_t b = a - 1;
    while (b >= 0 && uniq[b] > kt) {
      uniq[b + 1] = uniq[b];
      qtf[b + 1] = qtf[b];
      b--;
    }
    uniq[b + 1] = kt;
    qtf[b + 1] = kf;
  }

  int rc = ensure_cand(e, 64);
  if (rc) return rc;
  int64_t n_cand = 0;
  const double k1_plus = BM_K1 + 1.0;
  /*
   * 按词项升序扫描各词项的倒排表，每条表项只触碰一次：首次见到的文档记入候选并做
   * 过滤，随后把 qtf 倍乘的 BM25 分量直接累加进该文档得分。
   */
  for (int32_t j = 0; j < width; j++) {
    uint32_t term = uniq[j];
    int64_t df = e->offset[term + 1] - e->offset[term];
    double idf = bm_idf(e->active_count, df);
    double qscale = (double)qtf[j] * idf * k1_plus;
    int64_t begin = e->offset[term];
    int64_t end = e->offset[term + 1];
    for (int64_t p = begin; p < end; p++) {
      uint32_t d = e->slot_doc[p];
      if ((e->stamp[d] & BM_STAMP_GEN_MASK) != generation) {
        e->stamp[d] = generation | (passes_filter(&e->docs[d], q) ? BM_STAMP_KEEP
                                                                  : BM_STAMP_DROP);
        if (n_cand >= e->cand_cap) {
          rc = ensure_cand(e, n_cand + 1);
          if (rc) return rc;
        }
        e->cand[n_cand++] = d;
        e->scores[d] = 0.0;
      }
      if ((e->stamp[d] & BM_STAMP_STATE_MASK) == BM_STAMP_DROP) continue;
      double tf = (double)e->slot_tf[p];
      /* qtf 倍乘：重复词项按出现次数累加权重；求和顺序按词项编号升序。 */
      e->scores[d] += qscale * tf / (tf + e->doc_norm[d]);
    }
  }

  int64_t filled = 0;
  for (int64_t c = 0; c < n_cand; c++) {
    uint32_t d = e->cand[c];
    if ((e->stamp[d] & BM_STAMP_STATE_MASK) == BM_STAMP_DROP) continue;
    heap_add(e->heap_id, e->heap_score, &filled, q->top_k, d, e->scores[d]);
  }

  int64_t kept_n = filled;
  if (kept_n == 0) {
    res->offsets[qidx + 1] = (int32_t)start;
    *out_pos = start;
    return BM_OK;
  }
  rc = ensure_wide(e, kept_n);
  if (rc) return rc;

  /*
   * 堆顶是保留集合里最差（截断线）的分数。先判断是否存在落在截断线 1e-12 容差内、却未
   * 进堆的候选：没有时直接堆内抽取，省掉第二次全候选扫描。
   */
  double cutoff = e->heap_score[0];
  int boundary_tie = 0;
  if (n_cand > kept_n) {
    for (int64_t c = 0; c < n_cand; c++) {
      uint32_t d = e->cand[c];
      if ((e->stamp[d] & BM_STAMP_STATE_MASK) == BM_STAMP_DROP) continue;
      double sc = e->scores[d];
      if (sc <= cutoff + BM_TIE_EPS && sc >= cutoff - BM_TIE_EPS) {
        boundary_tie = 1;
        break;
      }
    }
  }

  int64_t wide_n;
  if (boundary_tie) {
    /* 扩入与截断线并列（含容差）的全部候选，再按并列规则排序后截断。 */
    double threshold = cutoff - BM_TIE_EPS;
    wide_n = 0;
    for (int64_t c = 0; c < n_cand; c++) {
      uint32_t d = e->cand[c];
      if ((e->stamp[d] & BM_STAMP_STATE_MASK) == BM_STAMP_DROP) continue;
      if (e->scores[d] + BM_TIE_EPS >= threshold) {
        if (wide_n >= e->wide_cap) {
          rc = ensure_wide(e, wide_n + 1);
          if (rc) return rc;
        }
        e->wide[wide_n] = d;
        e->wide_scores[wide_n] = e->scores[d];
        wide_n++;
      }
    }
    wide_sort(e->wide, e->wide_scores, wide_n);
  } else {
    /*
     * 无边界并列：反复取小根堆堆顶得到从差到好的精确序列，原地逆序即从好到差，
     * O(k log k) 且只触碰 top_k 量级元素。
     */
    int64_t heap_n = kept_n;
    for (int64_t i = kept_n - 1; i >= 0; i--) {
      e->wide[i] = e->heap_id[0];
      e->wide_scores[i] = e->heap_score[0];
      e->heap_id[0] = e->heap_id[heap_n - 1];
      e->heap_score[0] = e->heap_score[heap_n - 1];
      heap_n--;
      if (heap_n > 0) sift_down(e->heap_id, e->heap_score, heap_n, 0);
    }
    /* 对这 k 条按 1e-12 并列比较器稳定排序，使并列文档按 doc_id 升序。 */
    wide_sort(e->wide, e->wide_scores, kept_n);
    wide_n = kept_n;
  }
  int64_t emit_n = wide_n < kept_n ? wide_n : kept_n;
  if (start + emit_n > (int64_t)res->total_hits) return BM_ERR_MEMORY;
  for (int64_t i = 0; i < emit_n; i++) {
    res->out_doc_id[start + i] = (int32_t)e->docs[e->wide[i]].doc_id;
    res->out_score[start + i] = e->wide_scores[i];
  }
  res->offsets[qidx + 1] = (int32_t)(start + emit_n);
  *out_pos = start + emit_n;
  return BM_OK;
}

static int execute_queries(bm_engine_t *e, const char *query_path,
                           bm_batch_result **out_result) {
  FILE *f = fopen(query_path, "rb");
  if (!f) return BM_ERR_IO;
  open_buffered(f);
  int status = BM_OK;
  int64_t query_count = 0;
  int64_t topk_sum = 0;
  status = validate_queries(f, e->vocab, &query_count, &topk_sum);
  if (status) goto done;
  if (fseek(f, 16, SEEK_SET) != 0) { status = BM_ERR_IO; goto done; }

  bm_batch_result *res = (bm_batch_result *)calloc(1, sizeof(*res));
  if (!res) { status = BM_ERR_MEMORY; goto done; }
  res->out_doc_id = bm_xmalloc((size_t)(topk_sum > 0 ? topk_sum : 1), sizeof(int32_t));
  res->out_score = bm_xmalloc((size_t)(topk_sum > 0 ? topk_sum : 1), sizeof(double));
  res->offsets = bm_xmalloc((size_t)(query_count + 1), sizeof(int32_t));
  if (!res->out_doc_id || !res->out_score || !res->offsets) {
    bm_batch_free(res);
    status = BM_ERR_MEMORY;
    goto done;
  }
  res->query_count = query_count;
  res->total_hits = topk_sum;
  res->docs_total = e->doc_count;
  res->docs_active = e->active_count;
  res->postings = e->active_postings;
  res->avgdl = e->avgdl;
  res->offsets[0] = 0;

  int64_t out_pos = 0;
  /* 标记只有 6 位查询代号，每 63 条查询整体清零一次，避免代号回绕造成误判。 */
  uint8_t generation = 0;
  for (int64_t qidx = 0; qidx < query_count; qidx++) {
    bm_raw_query_t raw;
    status = read_query(f, &raw);
    if (status) break;
    generation++;
    if ((generation & BM_STAMP_GEN_MASK) == 0) {
      memset(e->stamp, 0, (size_t)e->doc_count);
      generation = 1;
    }
    status = run_one(e, &raw, generation, res, qidx, &out_pos);
    if (status) break;
  }
  if (status) {
    bm_batch_free(res);
    goto done;
  }
  res->total_hits = out_pos;
  *out_result = res;
done:
  if (fclose(f) != 0 && status == BM_OK) status = BM_ERR_IO;
  return status;
}

/* ----------------------------- 公开入口 ----------------------------- */

int bm_run_search(const char *corpus_path, const char *update_path, const char *query_path,
                  bm_batch_result **out_result) {
  if (!corpus_path || !query_path || !out_result) return BM_ERR_ARGUMENT;
  *out_result = NULL;
  bm_engine_t *e = engine_new();
  if (!e) return BM_ERR_MEMORY;
  int status = load_corpus(e, corpus_path);
  if (status == BM_OK && update_path) status = load_updates(e, update_path);
  if (status == BM_OK) status = build_index(e);
  if (status == BM_OK) {
    release_bodies(e);
    status = execute_queries(e, query_path, out_result);
  }
  engine_free(e);
  return status;
}

void bm_batch_free(bm_batch_result *result) {
  if (!result) return;
  free(result->out_doc_id);
  free(result->out_score);
  free(result->offsets);
  free(result);
}

/* ----------------------------- 原生 JSON 序列化 ----------------------------- */

typedef struct bm_jsonbuf {
  char *data;
  size_t len;
  size_t cap;
} bm_jsonbuf_t;

static int jb_reserve(bm_jsonbuf_t *b, size_t extra) {
  if (b->len + extra + 1 <= b->cap) return BM_OK;
  size_t cap = b->cap ? b->cap : 4096;
  while (cap < b->len + extra + 1) cap *= 2;
  char *p = (char *)realloc(b->data, cap);
  if (!p) return BM_ERR_MEMORY;
  b->data = p;
  b->cap = cap;
  return BM_OK;
}

static int jb_put(bm_jsonbuf_t *b, const char *s) {
  size_t n = strlen(s);
  if (jb_reserve(b, n)) return BM_ERR_MEMORY;
  memcpy(b->data + b->len, s, n);
  b->len += n;
  b->data[b->len] = '\0';
  return BM_OK;
}

static int jb_printf(bm_jsonbuf_t *b, const char *fmt, ...) {
  char local[128];
  va_list ap;
  va_start(ap, fmt);
  int need = vsnprintf(local, sizeof local, fmt, ap);
  va_end(ap);
  if (need < 0) return BM_ERR_MEMORY;
  if ((size_t)need < sizeof local) return jb_put(b, local);
  char *big = (char *)malloc((size_t)need + 1);
  if (!big) return BM_ERR_MEMORY;
  va_start(ap, fmt);
  vsnprintf(big, (size_t)need + 1, fmt, ap);
  va_end(ap);
  int rc = jb_put(b, big);
  free(big);
  return rc;
}

/* %.17g 能往返还原任意 double，且不产生 NaN/Infinity 字面量（得分均为有限值）。 */
static int jb_double(bm_jsonbuf_t *b, double v) {
  return jb_printf(b, "%.17g", v);
}

static int build_result_json(const bm_batch_result *r, bm_jsonbuf_t *b, uint64_t *checksum,
                             double *score_sum) {
  uint64_t hash = 0xCBF29CE484222325ULL;
  double sum = 0.0;
  int rc = jb_put(b, "[");
  if (rc) return rc;
  for (int64_t q = 0; q < r->query_count && !rc; q++) {
    if (q) rc = jb_put(b, ",");
    if (rc) break;
    rc = jb_put(b, "[");
    if (rc) break;
    int32_t hit_count = r->offsets[q + 1] - r->offsets[q];
    /* 与宿主侧 FNV-1a 摘要完全一致：先异或命中数，再逐条异或 doc_id。 */
    hash = ((hash ^ (uint32_t)hit_count) * 0x100000001B3ULL);
    for (int32_t i = r->offsets[q]; i < r->offsets[q + 1]; i++) {
      if (i > r->offsets[q]) rc = jb_put(b, ",");
      if (rc) break;
      hash = ((hash ^ (uint32_t)r->out_doc_id[i]) * 0x100000001B3ULL);
      sum += r->out_score[i];
      rc = jb_printf(b, "{\"doc_id\":%d,\"score\":", r->out_doc_id[i]);
      if (rc) break;
      rc = jb_double(b, r->out_score[i]);
      if (rc) break;
      rc = jb_put(b, "}");
      if (rc) break;
    }
    if (rc) break;
    rc = jb_put(b, "]");
  }
  if (!rc) rc = jb_put(b, "]");
  if (checksum) *checksum = hash;
  if (score_sum) *score_sum = sum;
  return rc;
}

int bm_run_search_json(const char *corpus_path, const char *update_path,
                       const char *query_path, char **out_json, int64_t *out_doc_count,
                       int64_t *out_active, int64_t *out_postings, double *out_avgdl,
                       int64_t *out_queries, int64_t *out_returned, uint64_t *out_checksum,
                       double *out_score_sum) {
  if (!out_json) return BM_ERR_ARGUMENT;
  *out_json = NULL;
  bm_batch_result *res = NULL;
  int status = bm_run_search(corpus_path, update_path, query_path, &res);
  if (status) return status;
  bm_jsonbuf_t b;
  memset(&b, 0, sizeof b);
  uint64_t checksum = 0;
  double score_sum = 0.0;
  status = build_result_json(res, &b, &checksum, &score_sum);
  if (status == BM_OK) {
    *out_json = b.data;
    if (out_doc_count) *out_doc_count = res->docs_total;
    if (out_active) *out_active = res->docs_active;
    if (out_postings) *out_postings = res->postings;
    if (out_avgdl) *out_avgdl = res->avgdl;
    if (out_queries) *out_queries = res->query_count;
    if (out_returned) *out_returned = res->total_hits;
    if (out_checksum) *out_checksum = checksum;
    if (out_score_sum) *out_score_sum = score_sum;
  } else {
    free(b.data);
  }
  bm_batch_free(res);
  return status;
}

void bm_json_free(char *json) { free(json); }
